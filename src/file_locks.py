"""Файловые локи: общие приёмы пробы и захвата (партия D-П6).

Пять контуров держат flock по-своему, и это НЕ дубль: проба ночного
фона, замок мутатора, очередь пересборок (блокирующий EX), deadline
замка графа и одиночность демона — разные политики. Сюда сведены только
приёмы, которые дублировались дословно. Всё остальное — blocking или
nonblocking, таймауты, что писать в файл лока — остаётся у вызывающего
(бриф партии, #407).

Политика функций модуля — одной таблицей:

| функция | flock | «занято» | ФС без flock (OSError) |
|---|---|---|---|
| `held_by_someone` | проба SH, одна попытка | чужой эксклюзив | «свободно» |
| `held_by_anyone` | проба EX, 3 попытки через 0,1 с | любой держатель, SH или EX | «свободно» |
| `acquire_exclusive` | EX, `attempts` через `pause` | чужой лок любого вида | отказ сразу (демон: `busy=(OSError,)` — ретраи) |
| `acquire_shared` | SH, `attempts` через `pause` | чужой эксклюзив | отказ сразу |
| `acquire_outcome` | EX или `op`, `attempts` через `pause` | исход `BUSY` | исход `NO_FLOCK` |

Пробы берут лок на микросекунды и сразу отпускают — поэтому у захватов и у
пробы эксклюзивом есть ретраи: чужая проба не должна читаться как держатель.
"""
from __future__ import annotations

import contextlib
import errno
import os
import pathlib
import time

_LOCKFILE_FAIL_IMMEDIATELY = 0x00000001
_LOCKFILE_EXCLUSIVE_LOCK = 0x00000002
_ERROR_LOCK_VIOLATION = 33
_ERROR_NOT_LOCKED = 158
_ERROR_IO_PENDING = 997
# Сторожевой байт за пределами PID/JSON-данных: mandatory LockFileEx не мешает
# читателям (`running_elsewhere`, `model_lease`) читать содержимое файла под чужим локом.
_WIN_LOCK_OFFSET = 0x7FFFFFFF


def _make_win_fcntl(kernel32=None, msvcrt_mod=None, get_last_error=None):
    """Собрать Windows-шим `fcntl` поверх WinAPI `LockFileEx`/`UnlockFileEx`."""
    import ctypes

    class _OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_void_p),
            ("InternalHigh", ctypes.c_void_p),
            ("Offset", ctypes.c_uint32),
            ("OffsetHigh", ctypes.c_uint32),
            ("hEvent", ctypes.c_void_p),
        ]

    if msvcrt_mod is None:
        import msvcrt as msvcrt_mod  # type: ignore[no-redef]
    if kernel32 is None:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if get_last_error is None:
        get_last_error = ctypes.get_last_error
    win_error = getattr(ctypes, "WinError", lambda code: OSError(code, f"WinError {code}"))

    lock_ex = kernel32.LockFileEx
    lock_ex.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(_OVERLAPPED),
    ]
    lock_ex.restype = ctypes.c_int
    unlock_ex = kernel32.UnlockFileEx
    unlock_ex.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(_OVERLAPPED),
    ]
    unlock_ex.restype = ctypes.c_int

    class _WinFcntl:
        LOCK_SH = 1
        LOCK_EX = 2
        LOCK_NB = 4
        LOCK_UN = 8

        @staticmethod
        def flock(f, op: int) -> None:
            fd = f if isinstance(f, int) else f.fileno()
            handle = msvcrt_mod.get_osfhandle(fd)
            ov = _OVERLAPPED(Offset=_WIN_LOCK_OFFSET, OffsetHigh=0)
            if op & _WinFcntl.LOCK_UN:
                if not unlock_ex(handle, 0, 1, 0, ctypes.byref(ov)):
                    err = get_last_error()
                    if err != _ERROR_NOT_LOCKED:
                        raise win_error(err)
                return
            flags = 0
            if op & _WinFcntl.LOCK_EX:
                flags |= _LOCKFILE_EXCLUSIVE_LOCK
            if op & _WinFcntl.LOCK_NB:
                flags |= _LOCKFILE_FAIL_IMMEDIATELY
            if not lock_ex(handle, flags, 0, 1, 0, ctypes.byref(ov)):
                err = get_last_error()
                if err in (_ERROR_LOCK_VIOLATION, _ERROR_IO_PENDING):
                    raise BlockingIOError(
                        errno.EWOULDBLOCK, "Resource temporarily unavailable")
                raise win_error(err)

    return _WinFcntl()


try:
    import fcntl
except ImportError:  # Windows: WinAPI LockFileEx на сторожевом байте (не блокирует read())
    fcntl = _make_win_fcntl()  # type: ignore[assignment]

LOCK_SH = fcntl.LOCK_SH
LOCK_EX = fcntl.LOCK_EX
LOCK_NB = fcntl.LOCK_NB
LOCK_UN = fcntl.LOCK_UN


def flock(f, op: int) -> None:
    """Кроссплатформенный flock: POSIX fcntl.flock или WinAPI LockFileEx.

    Контракт: один захват на открытый дескриптор до `LOCK_UN` или `close()`;
    повторный захват/апгрейд режима (`LOCK_SH` → `LOCK_EX`) на уже запертом
    том же дескрипторе на Windows не поддерживается.
    """
    fcntl.flock(f, op)


def held_by_someone(f) -> bool:
    """True — лок держит чужой эксклюзив; False — свободен ИЛИ судить не по чему.

    Разделяемая неблокирующая проба: с эксклюзивным локом владельца она
    конфликтует, с такими же проверяющими — нет. «Занято» — только когда
    flock честно отказал из-за чужого лока (BlockingIOError); ФС без
    flock (SMB/NFS) — не повод останавливать фон (ревью 18.08 ×2 и
    круг-2 по PR #399: `except OSError: return True` превращал сетевой
    том в вечное «уступаю»). Взятая проба отпускается сразу.
    """
    try:
        fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    fcntl.flock(f, fcntl.LOCK_UN)
    return False


#: Исходы попытки взять лок: взят; занят держателем (ретраи кончились); ФС
#: без flock — судить не по чему. Три значения, а не bool: проба эксклюзивом
#: читает «занят» и «без flock» по-разному, а захваты — одинаково (отказ).
#: Публичные имена — для исхода `acquire_outcome`: установщику важно их
#: различить (занято — дождаться соседа, без flock — отказ с причиной).
TAKEN, BUSY, NO_FLOCK = "taken", "busy", "no-flock"
_TAKEN, _BUSY, _NO_FLOCK = TAKEN, BUSY, NO_FLOCK


def _try_lock(f, op: int, *, attempts: int, pause: float,
              busy: tuple[type[BaseException], ...], sleep) -> str:
    """Одна механика неблокирующего захвата с короткими ретраями для всех
    приёмов модуля: `op` — `LOCK_EX` или `LOCK_SH`. При busy=(OSError,) вторая
    ветка except мертва намеренно — порядок клауз менять нельзя (круг-1 по
    #415, DS: перестановка молча сменила бы политику ENOLCK; вызов демона
    пиннит структурный тест)."""
    if attempts < 1:
        # «0 ретраев» читается как «одна попытка», а range(0) молча не делал
        # ни одной — для демона это ложное «уже слушает» (круг-1 по #415, GLM).
        raise ValueError(f"attempts must be >= 1, got {attempts}")
    for attempt in range(attempts):
        try:
            fcntl.flock(f, op | fcntl.LOCK_NB)
            return _TAKEN
        except busy:
            if attempt == attempts - 1:
                return _BUSY
            sleep(pause)
        except OSError:
            return _NO_FLOCK
    # сюда не доходит: attempts ≥ 1, и последняя попытка возвращает в каждой ветке
    raise AssertionError("unreachable")  # pragma: no cover


def acquire_exclusive(f, *, attempts: int = 5, pause: float = 0.2,
                      busy: tuple[type[BaseException], ...] = (BlockingIOError,),
                      sleep=time.sleep) -> bool:
    """Неблокирующий эксклюзивный захват с короткими ретраями.

    Ретраи — потому что пробы (held_by_someone, held_by_anyone) держат файл
    микросекунды, и единственная попытка ложно отказывала при свободном
    локе (круг-2 по PR #399, DS). `busy` — что считать «занято и стоит
    повторить»: по умолчанию только честный BlockingIOError, прочие
    OSError (ФС без flock) — отказ сразу; демон передаёт (OSError,) —
    он не различает причины и одинаково не стартует вторым. Взятый лок
    остаётся на f: закрытие файла или смерть процесса освобождает его
    ядром.
    """
    return _try_lock(f, fcntl.LOCK_EX, attempts=attempts, pause=pause,
                     busy=busy, sleep=sleep) == _TAKEN


def acquire_shared(f, *, attempts: int = 5, pause: float = 0.2, sleep=time.sleep) -> bool:
    """Неблокирующий разделяемый захват — как `acquire_exclusive`, но `LOCK_SH`:
    держателей может быть сколько угодно, конфликтует он только с чужим
    эксклюзивом. Эксклюзивом файл берёт лишь проба `held_by_anyone` — на
    микросекунды, отсюда ретраи. ФС без flock — отказ сразу. Взятый лок
    остаётся на f до закрытия файла или смерти процесса."""
    return _try_lock(f, fcntl.LOCK_SH, attempts=attempts, pause=pause,
                     busy=(BlockingIOError,), sleep=sleep) == _TAKEN


def acquire_outcome(f, op: int = fcntl.LOCK_EX, *, attempts: int = 5, pause: float = 0.2,
                    busy: tuple[type[BaseException], ...] = (BlockingIOError,),
                    sleep=time.sleep) -> str:
    """Исход попытки взять лок: `TAKEN` / `BUSY` / `NO_FLOCK`.

    Та же механика, что у булевых захватов, но «занято» и «том без flock» —
    разные исходы: установщику первый говорит «дождитесь соседа», второй — «лок
    здесь не берётся вовсе». Умолчания — как у `acquire_exclusive` (пять попыток
    через 0,2 с): чужая проба держит файл микросекунды, и одна попытка ложно
    отвечала бы «занято». Булевы `acquire_exclusive`/`acquire_shared` не трогаем:
    их читают демон и замок мутации, и им обоих отказов довольно.
    """
    return _try_lock(f, op, attempts=attempts, pause=pause, busy=busy, sleep=sleep)


def held_by_anyone(f, *, sleep=time.sleep) -> bool:
    """True — лок держит хоть кто-то, разделяемо или эксклюзивно; False —
    свободен ИЛИ судить не по чему.

    Проба эксклюзивом: он конфликтует с любым держателем. Три попытки через
    0,1 с — такая же проба соседа держит файл микросекунды, и одна попытка
    ложно отвечала бы «занято». «Занято» — только когда все попытки упёрлись
    в BlockingIOError; ФС без flock — «свободно», фон не останавливается (как
    у held_by_someone). Взятый эксклюзив отпускается сразу.
    """
    got = _try_lock(f, fcntl.LOCK_EX, attempts=3, pause=0.1,
                    busy=(BlockingIOError,), sleep=sleep)
    if got == _TAKEN:
        fcntl.flock(f, fcntl.LOCK_UN)
    return got == _BUSY


GRAPH_LOCK_POLL = 5.0


@contextlib.contextmanager
def graph_locks(lock_dirs, wait: float, *, now=time.monotonic, **kwargs):
    """One ordered group, one total deadline, reverse release on partial failure."""
    deadline = now() + max(0, wait)
    with contextlib.ExitStack() as stack:
        for directory in sorted(set(lock_dirs)):
            if not stack.enter_context(graph_lock(directory, max(0, deadline - now()),
                                                   now=now, **kwargs)):
                yield False
                return
        yield True


@contextlib.contextmanager
def graph_lock(lock_dir: pathlib.Path, wait: float, *,
               poll: float = GRAPH_LOCK_POLL,
               log=print, sleep=time.sleep, now=time.monotonic):
    """Один пишущий в граф за раз: `cloud.lock` рядом со снимками.

    Замок делят ВСЕ контуры, пишущие в файлы графа: разбор встречи
    (cloud_review) и ночная ревизия досье. Пока он жил в одном скрипте,
    ночная ревизия правила досье без него, и сверка соседа принимала её
    правки за правки облака и убирала их в карантин, отчитавшись при этом
    «✓ применены» (аудит облака 26.08, GLM I3).

    Даёт True, если замок взят; False — если за `wait` секунд сосед не
    освободил граф, каталог недоступен или ФС не умеет flock. False — не
    авария, и судить о занятости по ошибке ФС нельзя (та же логика, что в
    held_by_someone). Лог говорит только причину: следствие — читать
    (`cloud_review`) или отказать (ночь, «забыть», утилиты) — пишет вызывающий.
    """
    try:
        fd = os.open(pathlib.Path(lock_dir) / "cloud.lock",
                     os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as e:
        log(f"замок графа не взять ({e})")
        yield False
        return
    try:
        deadline = now() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:        # занято соседом — ждём
                if now() >= deadline:
                    yield False
                    return
                sleep(min(poll, max(0.0, deadline - now())))
            except OSError as e:           # ENOLCK и прочее — не «занято»
                log(f"замок графа не взять ({e})")
                yield False
                return
        yield True
    finally:
        os.close(fd)
