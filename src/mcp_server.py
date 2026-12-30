"""MCP-сервер суфлёра: даёт Claude Code живой доступ к встрече.

Инструменты читают файлы transcripts/ (пишутся атомарно) и Ollama —
работают независимо от того, запущен ли демон из UI.
Запуск, пути — от корня репозитория:
  CHAROITE_ROOT=/путь/к/данным .venv/bin/python src/mcp_server.py
Команду регистрации в клиенте MCP и блок для его конфига даёт `_recipe()` —
тот же текст приходит владельцу ошибкой инструмента (`isError`), когда корень
не назван: отказ не путается с рабочим ответом и не роняет процесс.
"""
from __future__ import annotations

import functools
import json
import pathlib
import re
import shlex
import subprocess
import sys
import weakref

import requests
from charoite_graph import dossier, safe_write, text_norm
from charoite_graph.graph_schema import name_date
import action_items
import brain
import channel_trace
import charoite_schema
import llm as llm_mod
import meeting_archive
import task_line
import transcript

import graphs
import live_gate
import live_sidecar
import meeting_source
import meeting_stamp
import privacy
from config_loader import fingerprint, load_user_or_example
from llm import LLM, LLMHTTPError, forget_fit

# pyproject разрешает mcp>=1.0, а в 2.0 класс переехал: FastMCP из
# mcp.server.fastmcp стал MCPServer в mcp.server. Оба дают .tool() и .run(),
# то есть весь файл ниже работает одинаково — расходится только имя импорта.
# Без этого «pip install -r» проходил, а сервер падал на первой же строке.
# `ToolError` переехал вместе с классом и живёт в парном `exceptions` — развилка
# одна на оба импорта, чтобы версия не могла разойтись между ними.
try:
    from mcp.server.fastmcp import FastMCP          # mcp 1.x
    from mcp.server.fastmcp.exceptions import ToolError
except ModuleNotFoundError:  # pragma: no cover — ветка зависит от версии пакета
    from mcp.server import MCPServer as FastMCP     # mcp 2.x
    from mcp.server.mcpserver.exceptions import ToolError

from charoite_paths import RootNotNamed, code_root, harden_umask, require_data_root


def _root() -> pathlib.Path:
    """Require an explicitly named data root at call time; never infer it from code."""
    return require_data_root(__file__)


CODE = code_root(__file__)


def _transcripts() -> pathlib.Path:
    """Каталог стенограмм — производная корня данных, считается на вызове (№329)."""
    return _root() / "transcripts"


_cfg_кэш: tuple[tuple, dict] | None = None


def _cfg() -> dict:
    """Конфиг владельца — по корню НА ВЫЗОВЕ, через общий загрузчик, с кэшем.

    Читать файл своими руками этот модуль не вправе: правило «нет своего —
    возьми пример из поставки» живёт в `config_loader.load_user_or_example`, и
    им пользуются семь других модулей. Своё чтение здесь молча подменяло
    отсутствующий конфиг пустым словарём, а пустой словарь — константой модели
    на 23 ГБ, от которой поставка сознательно ушла (в примере `qwen3.5:4b`,
    круг 5 по коду №329, DS C1/I4).

    Кэш отличается от снимка наличием канала отзыва — здесь это отпечаток от
    загрузчика (`config_loader.fingerprint`): какие файлы он охватывает, решает
    тот, кто их выбирает. Без кэша один `sufler_make_minutes` читал
    файл четыре раза, и чтения могли лечь по разные стороны правки конфига
    приложением (DS M1 = GLM Minor 5); с ключом по одному корню правка вообще
    не долетала бы до перезапуска сервера.

    `or {}` — политика вызывающего: загрузчик сознательно отдаёт `None` за
    пустой файл, а битый YAML — исключением, и обе вещи остаются видимыми.
    """
    global _cfg_кэш
    корень = _root()
    отпечаток = fingerprint(корень)
    if _cfg_кэш is None or _cfg_кэш[0] != отпечаток:
        _cfg_кэш = (отпечаток, load_user_or_example(корень) or {})
    return _cfg_кэш[1]


def _llm_cfg() -> dict:
    """Раздел `llm` конфига — на вызове, а не на импорте.

    Раньше конфиг снимался на импорте (`_CFG = _cfg()`), то есть по корню,
    который никто ещё не назвал: сервер регистрируется через `claude mcp add`
    без окружения, и на импорте канон отвечал положением файла. Гейт этого не
    видел — снимок шёл через СВОЙ хелпер (круг по решению №332, DS C3;
    четвёртая форма в `ROOT_SHAPES` теперь его ловит).

    Имя модели отсюда не подменяется: своего дефолта у модуля нет, его требует
    `LLM.__init__` (`l["model"]`), и ни один другой потребитель конфига такой
    константы не держит.
    """
    return _cfg().get("llm") or {}


def _client() -> LLM:
    """LLM-клиент по конфигу владельца или по примеру из поставки.

    `sufler.role` у движка обязателен, а в примере он может быть пуст —
    только этот ключ и достраивается. Модель приходит из конфига как есть:
    подстановка своего дефолта здесь однажды увела свежую установку на
    23-гигабайтную модель мимо примера (круг 5 по коду №329, DS I4).
    """
    base = dict(_cfg())
    base["llm"] = _llm_cfg()
    base["sufler"] = {"role": "", **(base.get("sufler") or {})}
    return LLM(base)

mcp = FastMCP("sufler")


#: Плейсхолдер корня данных в рецепте — тот же, что в шапке модуля и в отказе канона.
DATA_PLACEHOLDER = "/путь/к/данным"


def _registration() -> tuple[list[str], dict]:
    """Регистрация сервера одной записью: команда клиента и блок его конфига.

    Обе половины рецепта собираются из одних и тех же частей, а команда — через
    `shlex.join`, а не склейкой строк: путь к интерпретатору или к серверу с
    пробелом (`My Projects`) иначе ломал вставку в терминал, а команда, в которой
    выпал `-e`, выглядела бы целой (DS C1/I1 круга 1 по PR №628).

    Путь к коду сервер знает сам (`CODE` — корень кода от `__file__` через
    канон, интерпретатор — этого процесса), а путь к данным — нет: его знает
    только владелец, поэтому в рецепте плейсхолдер, а не догадка.
    """
    сервер = str(CODE / "src" / "mcp_server.py")
    env = {"CHAROITE_ROOT": DATA_PLACEHOLDER}
    argv = ["claude", "mcp", "add", "sufler",
            *(часть for ключ, значение in env.items() for часть in ("-e", f"{ключ}={значение}")),
            "--", sys.executable, сервер]
    блок = {"mcpServers": {"sufler": {"command": sys.executable, "args": [сервер], "env": env}}}
    return argv, блок


def _recipe() -> str:
    """Как зарегистрировать сервер с корнем данных — одно место для шапки и отказа."""
    argv, блок = _registration()
    return (
        f"Зарегистрируйте сервер заново, назвав корень данных (вместо {DATA_PLACEHOLDER}):\n"
        f"  {shlex.join(argv)}\n"
        "Другим клиентам MCP — блок в их конфиг:\n"
        + json.dumps(блок, ensure_ascii=False, indent=2))


class _ОтказБезКорня(ToolError):
    """Отказ инструмента без названного корня данных — с причиной и рецептом.

    Свой подкласс `ToolError`, а не голый `RuntimeError`: клиент отличает отказ
    от ответа по `isError`, а mcp 2.1+ любое исключение, кроме `ToolError`,
    подменяет на `UnexpectedToolError("Error executing tool <имя>")` — причина и
    рецепт до клиента не доходят (замер 22.10: 2.3.0 — подменяет, 2.0.0 из
    `requirements-runtime.lock` и 1.x — нет, текст доходит и у голого
    исключения; подкласс там безвреден).
    """


def _tool(fn):
    """Регистратор инструментов: без корня данных — ошибка инструмента с рецептом.

    Отказ приходит ОШИБКОЙ инструмента (`isError` у ответа), а не падением
    процесса: клиент MCP stderr упавшего сервера владельцу не показывает, и
    дверь `name_data_root_or_exit` (stderr и код выхода) осталась бы невидимой.
    Строкой в рабочем ответе отказ тоже быть не должен — по ней клиент отличал
    бы отказ от ответа только текстом.

    Корень спрашивается на каждом вызове — снимка на импорте нет (№329), и
    отказ случается раньше тела: `sufler_update_graph` без корня не запускает
    ребёнка, которому иначе досталась бы догадка (№336).

    `functools.wraps` обязателен: схему параметров MCP строит по сигнатуре, и
    без него `max_chars` у `sufler_live_transcript` превратился бы в
    `*args, **kwargs`.
    """
    @functools.wraps(fn)
    def с_корнем(*args, **kwargs):
        # Единственный шов всех инструментов: клиент MCP отдаёт текст модели, а
        # в нём бывали пути этой машины (вывод ребёнка, корень данных в отказе).
        # Дом → «~», корень данных вне дома → метка. Не строку не трогаем.
        # Наружу два канала — ответ и текст исключения (на mcp 1.x и 2.0 он доходит
        # до клиента как есть: `[Errno 2] … '/Users/…'`), чистятся оба, и
        # проверка корня стоит под тем же перехватом, что и тело.
        try:
            _root()
            ответ = fn(*args, **kwargs)
        except RootNotNamed as отказ:
            # Причина отказа может назвать корень (внутри бандла и т. п.) — её
            # чистим; рецепт называет путь к коду сервера намеренно.
            причина = _чисто(str(отказ))
            if причина is None:
                причина = _НЕ_ПРОВЕРЕНО
            raise _ОтказБезКорня(f"{fn.__name__} не выполнен: {причина}\n\n{_recipe()}") from отказ
        except _ОтветСкрыт:
            raise                       # свой текст без путей: скрабить нечего
        except ToolError as отказ:
            # Отказ, адресованный клиенту, — его текст без имени класса впереди.
            текст = _чисто(str(отказ))
            raise ToolError(_НЕ_ПРОВЕРЕНО if текст is None else текст) from отказ
        except Exception as сбой:
            текст = _чисто(f"{type(сбой).__name__}: {сбой}")
            if текст is None:
                текст = f"{type(сбой).__name__}: {_НЕ_ПРОВЕРЕНО}"
            raise ToolError(текст) from сбой
        if isinstance(ответ, str):
            чистый = _чисто(ответ)
            if чистый is None:
                raise _ОтветСкрыт()
            ответ = чистый
        return ответ
    return mcp.tool()(с_корнем)


_НЕ_ПРОВЕРЕНО = "текст скрыт — пути в нём не проверены"


class _ОтветСкрыт(ToolError):
    """Скраб рабочего ответа упал — отказ с постоянным текстом, в нём путей нет."""

    def __init__(self) -> None:
        super().__init__(f"ответ не показан: {_НЕ_ПРОВЕРЕНО}")


def _срез(текст: str, часть: slice) -> str:
    """Срез текста после скраба: срез до скраба режет путь, и игла его уже не
    узнаёт (`/Users/an` в начале, `ers/имя/…` в хвосте уходят наружу).

    Сбой скраба — отказ, как в шве: пометка строкой ушла бы рабочим ответом
    (в ней нет «/», внешний скраб её пропускает)."""
    чистый = _чисто(текст)
    if чистый is None:
        raise _ОтветСкрыт()
    return чистый[часть]


def _чисто(текст: str) -> str | None:
    """Текст без путей машины или None, если скраб сам упал.

    Скраб спрашивает корень данных тем же путём, что и `_root()`: петля
    симлинков в `CHAROITE_ROOT` роняет его тем же `RuntimeError` с путём, и
    исключение из обработчика ушло бы мимо шва. Тогда наружу не идёт ничего
    из исходного текста."""
    try:
        return privacy.scrub_local_paths(текст, extra=_иглы_шва())[0]
    except Exception as сбой:  # noqa: BLE001 — любой сбой скраба: текст не проверен, наружу его нельзя
        # причину — владельцу в журнал сервера, без текста: в нём пути. Без
        # stderr print ушёл бы в stdout — транспорт протокола; сбой записи
        # (закрытый канал) не должен уронить шов
        if sys.stderr is not None:
            try:
                print(f"[privacy] скраб не отработал: {type(сбой).__name__}", file=sys.stderr)
            except Exception:  # noqa: BLE001
                pass
        return None


def _иглы_шва() -> dict[str, str] | None:
    """Каталог графа — меткой: ребёнок `graph_updater` печатает пути узлов, а
    граф бывает вне дома и корня данных. Граф не назван или конфиг не
    прочитан — иглы нет, дом и корень скраб чистит и без неё."""
    try:
        каталог = graphs.graph_dir(_cfg())
    except Exception:  # noqa: BLE001 — без иглы графа, но не без ответа
        return None
    return {str(каталог): privacy.GRAPH_MARK} if каталог is not None else None


# Производные файлы, которые пишутся ПОЗЖЕ стенограммы и не должны считаться
# «последней». Список НЕ свой: формат хвостов живёт в meeting_stamp, и этот
# кортеж уже отставал от него (не знал _live/_debrief/_спикеры — «последней
# встречей» мог оказаться файл разбора; аудит 0.46.0).
_DERIVED = tuple(f"{s}.md" for s in meeting_stamp.AUX_SUFFIXES)


def _latest(pattern: str = "*.md") -> pathlib.Path | None:
    files = []
    for p in _transcripts().glob(pattern):
        if p.name.endswith(_DERIVED):
            continue
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            continue        # ретеншн демона убрал файл между glob и stat (аудит 13.09, GLM M3)
    return max(files)[1] if files else None


GRAPH_UPDATE_TIMEOUT = 20 * 60   # худший ensure_alive при SLOW ≈ 10 мин до первого куска разбора (GLM M5)


@_tool
def sufler_status() -> str:
    """Статус суфлёра: идёт ли встреча, какой файл стенограммы, размер."""
    # только процесс python с этим скриптом: голый «src/daemon.py» совпадал с редактором,
    # в котором открыт файл, и статус врал «работает» (аудит 13.09, GLM M4); шаблон — в live_gate
    running = bool(live_gate.daemon_process())
    f = _latest()
    if not f:
        return f"Демон: {'работает' if running else 'остановлен'}. Стенограмм нет."
    return (
        f"Демон: {'работает — встреча идёт' if running else 'остановлен'}.\n"
        f"Последняя стенограмма: {f.name} ({f.stat().st_size} байт, "
        f"обновлена {f.stat().st_mtime:.0f})"
    )


@_tool
def sufler_live_transcript(max_chars: int = 6000) -> str:
    """Живая стенограмма текущей/последней встречи (хвост, реплики по спикерам)."""
    f = _latest()
    if not f:
        return "Стенограмм нет."
    max_chars = max(1, int(max_chars))       # 0 давал срез body[0:] — всю стенограмму (GLM M4)
    text = f.read_text(encoding="utf-8")
    # граница заметок — канон transcript.notes_start: самодельный split("---") резал
    # стенограмму на первом же «---» внутри сказанного (аудит 13.09, DS M4)
    body = text[:transcript.notes_start(text)]
    return f"[{f.name}]\n" + _срез(body, slice(-max_chars, None))


@_tool
def sufler_notes() -> str:
    """Ко-мышление встречи: 📌 контрольные точки, 💎 ценные факты, 💭 мысли модели."""
    f = _latest()
    if not f:
        return "Стенограмм нет."
    text = f.read_text(encoding="utf-8")
    if f"## {transcript.NOTES_TITLE}" not in text:
        return "Заметок ко-мышления пока нет."
    return text.split(f"## {transcript.NOTES_TITLE}", 1)[1].strip()


@_tool
def sufler_make_minutes() -> str:
    """Сгенерировать минутки последней встречи локальной моделью и сохранить файлом."""
    f = _latest()
    if not f:
        return "Стенограмм нет."
    transcript = f.read_text(encoding="utf-8")
    # источник — речь + оговорка о записи (№317): раньше этот путь отдавал модели
    # ВЕСЬ файл с хвостом «Ко-мышления», и след канала читался как сказанное
    source = meeting_source.of(f, transcript)
    mpath = f.with_name(f.stem + "_minutes.md")
    before = safe_write.stat_snapshot(mpath)  # версия до свёртки и ответа модели
    # Ни статус, ни непустоту раньше никто не проверял: удалённая или
    # переименованная модель давала 404, `.get("message", {})` превращал ошибку
    # в пустую строку, и она безусловно ложилась ПОВЕРХ готовых минуток — а
    # инструмент отвечал «Минутки сохранены». Дальше пустышку подхватывал
    # архив, и документ встречи пропадал до ручного повторного прогона.
    # Пустой ответ модели — это неудача, а не новые минутки.
    # сборка клиента — под теми же обработчиками, что и генерация: битый YAML
    # и конфиг без `llm.model` иначе уходили владельцу голым исключением MCP
    # («MCP error: 'model'»), мимо всех веток «минутки НЕ тронуты»
    # (круг 6 по коду №329, DS I2 = GLM I1)
    try:
        client = _client()
    except Exception as e:                    # noqa: BLE001 — причина важнее типа, она в тексте
        return (f"конфиг не прочитан ({type(e).__name__}: {e}) — минутки НЕ тронуты "
                f"({mpath.name}). Проверьте {_root()}/config/config.yaml: "
                f"нужен раздел llm с ключом model")
    try:
        # длинная встреча — через ту же свёртку частей, что у демона: иначе Ollama
        # молча обрезала промпт, и минутки без первого часа ложились поверх полных
        # (аудит 13.09, GLM I1)
        fitted = client.fit(source.speech)
        out = client.complete(
            f"Стенограмма:\n\n{fitted}\n\n"
            + client.recording_block(source.recording_note)   # блок снаружи речи, после свёртки
            + "Составь минутки: участники, темы, решения, поручения списком «- **Кто** — что — срок» (только участникам; дела для отсутствующих — в открытые вопросы), открытые вопросы, риски. Только факты. ЖЁСТКИЙ ЛИМИТ: не длиннее 900 знаков, максимум 3 пункта в разделе, каждый — одна строка.",
            system="Ты секретарь встречи. Пишешь точные, сухие минутки по-русски, markdown. Оформляешь всё списками «- …» с жирным ключом.",
            # модель — назначенная конфигом, а не выбранная лестницей: без
            # этого минутки молча писались бы fallback-моделью, если основная
            # не скачана (круг 6 по коду №329, DS I1)
            model=client.document_model(),
            think=None,   # умолчание модели — как исторически у этого инструмента
            num_ctx=8192, num_predict=420,
            timeout=600)
    except LLMHTTPError as e:
        return (f"модель ответила {e.status} — минутки НЕ тронуты "
                f"({mpath.name}). Проверьте настройку модели: {_срез(e.detail, slice(None, 200))}")
    except ValueError:
        return f"модель вернула не JSON — минутки НЕ тронуты ({mpath.name})"
    except requests.RequestException as e:
        return (f"модель недоступна ({type(e).__name__}) — минутки НЕ тронуты "
                f"({mpath.name})")
    if not out:
        return f"Модель вернула пустой ответ — минутки НЕ тронуты ({mpath.name})"
    # Сводки частей этой встречи живут в памяти процесса (кэш свёртки) и нужны
    # только до ответа модели. Раньше их снимали ПОСЛЕ записи, и новый ранний
    # возврат при отказе (RACE/PREV) оставлял их до конца срока кэша; теперь
    # `finally` от ответа и до конца записи снимает их на любом исходе. Отказы
    # ДО ответа (модель недоступна или пуста) кэш сохраняют: он заведён ради
    # повтора, и трогать договорённость нельзя (№265, PRIVACY; №663).
    try:
        # Механические шаги — общим входом минуток (№732): сверка фактов
        # (раньше этот путь шёл без неё), чекбоксы (№141), владелец одним
        # написанием до пометки «не участник» (#536), строка итога и скраб
        # пути машины — до записи и паспорта: хеш снимается с тех же байтов,
        # что лягут на диск (№504).
        _sufler = _cfg().get("sufler") or {}
        user_name = str(_sufler.get("user_name") or "")
        out = meeting_source.finish_minutes(
            out, source, owner=user_name,
            participants=action_items.participants_of(transcript, owner=user_name),
            lang=str(_sufler.get("language") or "ru"))
        # Общий писатель хранит прежнюю версию, проверяет правку за время модели
        # и выдаёт паспорт той же записью, что остальные производные встречи.
        wrote = live_sidecar.write_derivative(f, mpath, "minutes", out, source.sha(),
                                              expect=before, expect_absent=before is None,
                                              cut=source.cut)
        if not wrote.written:
            return f"{wrote.refusal_words} — минутки НЕ тронуты ({mpath.name})"
        # Паспорт производной (№309): машинные минутки без него читались пересборкой
        # как UNKNOWN; с ним они STALE ровно тогда, когда речь или оговорка
        # изменились. Хеш источника — тем же объектом, что у пересборки.
        tail = "" if wrote.state == live_sidecar.FRESH else (
            "\n(паспорт производной не подтверждён: проверьте сайдкар стенограммы)")
        return f"Минутки сохранены: {mpath.name}{tail}\n\n{_срез(out, slice(None, 2000))}"
    finally:
        # Сводки частей снимаются на ЛЮБОМ исходе ПОСЛЕ ответа модели — это
        # решение в пользу приватности: кэш свёртки хранит речь встречи и без
        # этого жил бы 30 минут (№265, PRIVACY). Отказ записи исход не отменяет:
        # RACE и PREV — тот же «после ответа», и кэш уходит. Повтор после PREV
        # заново пересчитает свёртку речи, и это принятая цена.
        forget_fit(source.speech)


def _cut_in(f: pathlib.Path) -> bool | None:
    """Строка среза в финале — признак, переживающий удаление файла хвоста
    (I2 DS проверки правок Opus по №733); None — не прочиталось."""
    try:
        text = f.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return any(channel_trace.is_after_call_cut(n) for n in transcript.notes_of(text))


@_tool
def sufler_hints() -> str:
    """Сохранённые подсказки последней встречи (авто и ручные)."""
    f = _latest()
    if not f:
        return "Стенограмм нет."
    h = f.with_name(f.stem + "_hints.md")
    # Подсказки встречи с записью после звонка демон писал и по быту: выход в
    # чат — тот же выход из машины, правило то же, что у архива (M3 Opus по №733)
    after = f.with_name(f.stem + meeting_stamp.AFTER_CALL_SUFFIX + ".md")
    if not h.exists():
        return "Подсказок пока нет."
    cut = _cut_in(f)
    if cut is None:
        return "Стенограмма не прочиталась — подсказки не выдаются: не проверить запись после конца звонка."
    if cut or not meeting_stamp.publishable([h, after] if after.exists() else [h]):
        return "Подсказки встречи с записью после конца звонка не выдаются: демон писал их и по ней."
    return _срез(h.read_text(encoding="utf-8"), slice(-4000, None))


@_tool
def sufler_update_graph() -> str:
    """Обновить Obsidian-граф по последней встрече (сущности, связи, решения)."""
    try:
        r = subprocess.run(
            [sys.executable, str(CODE / "src" / "graph_updater.py")],
            capture_output=True, text=True, timeout=GRAPH_UPDATE_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        # сырой краш инструмента вместо ответа; отцеплённый облачный воркер
        # graph_updater переживёт, локальный прогон остаётся без отчёта (GLM M5)
        return (f"разбор не уложился в {GRAPH_UPDATE_TIMEOUT // 60} мин и прерван — повторите позже "
                "или запустите graph_updater.py вручную")
    return (r.stdout + r.stderr).strip() or "готово"


_MEMORY_STATUS_LABELS = {
    brain.Verdict.CONFIDENT: "уверенно",
    brain.Verdict.WEAK: "слабые совпадения",
    brain.Verdict.UNVERIFIED: "лексический подбор (семантика не проверена)",
    brain.Verdict.EMPTY: "пусто",
}
_TASK_STATUS_FILTER = {
    "open": frozenset({task_line.OPEN, task_line.RETURNED}),
    "done": frozenset({task_line.DONE}),
    "closed": frozenset({task_line.CLOSED}),
    "all": frozenset({task_line.OPEN, task_line.RETURNED, task_line.DONE, task_line.CLOSED, task_line.OTHER}),
}
_SEARCH_SCANNED: weakref.WeakSet[object] = weakref.WeakSet()
_ARCHIVE_DIR_DT = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[ _](\d{2})-(\d{2})(?:-(\d{2}))?)?")
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)


def _clamp_int(raw: object, *, default: int, lo: int, hi: int, name: str) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ToolError(f"Параметр {name} должен быть целым числом.")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"Параметр {name} должен быть целым числом.") from exc
    return max(lo, min(hi, val))


def _safe_folder(folder: pathlib.Path, *, root: pathlib.Path | None = None) -> pathlib.Path | None:
    """Проверить, что папка существует и не уводит симлинком за пределы `root`."""
    try:
        if not folder.is_dir():
            return None
        resolved = folder.resolve()
        if root is not None and not resolved.is_relative_to(root.resolve()):
            return None
        return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def _safe_child_md(
    folder: pathlib.Path, *, root: pathlib.Path | None = None,
    skip_names: frozenset[str] = frozenset(),
) -> list[tuple[pathlib.Path, pathlib.Path, int, float]]:
    """Обычные .md файлы внутри `folder` (без симлинков наружу и служебных файлов): (path, resolved, size, mtime)."""
    base = _safe_folder(folder, root=root)
    if base is None:
        return []
    schema = charoite_schema.CHAROITE
    out: list[tuple[pathlib.Path, pathlib.Path, int, float]] = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    for p in entries:
        if p.suffix.lower() != ".md" or p.name in skip_names:
            continue
        if schema.is_service_name(p.name):
            continue
        try:
            resolved = p.resolve()
            if not resolved.is_relative_to(base) or not resolved.is_file():
                continue
            if resolved.suffix.lower() != ".md" or resolved.name in skip_names:
                continue
            if schema.is_service_name(resolved.name):
                continue
            st = resolved.stat()
        except (OSError, RuntimeError, ValueError):
            continue
        out.append((p, resolved, st.st_size, st.st_mtime))
    return out


def _strip_folder_prefix(rel_name: str, folder_name: str) -> str:
    """Снять один ведущий префикс `<folder_name>/`, как его пишет `dossier.refresh_index`."""
    norm = rel_name.replace("\\", "/")
    if "/" not in norm:
        return rel_name
    head, tail = norm.split("/", 1)
    if text_norm.fold(head) == text_norm.fold(folder_name):
        return tail
    return rel_name


def _safe_file_inside(
    folder: pathlib.Path, rel_name: str, *, root: pathlib.Path | None = None,
    allow_folder_prefix: bool = False,
) -> pathlib.Path | None:
    """Проверить, что относительное имя — обычный .md файл строго внутри `folder` (без traversal/служебных)."""
    if not rel_name or "\x00" in rel_name:
        return None
    name = _strip_folder_prefix(rel_name, folder.name) if allow_folder_prefix else rel_name
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        return None
    base = _safe_folder(folder, root=root)
    if base is None:
        return None
    schema = charoite_schema.CHAROITE
    try:
        candidate = (folder / name).resolve()
        if not candidate.is_relative_to(base) or not candidate.is_file():
            return None
        if candidate.suffix.lower() != ".md" or candidate.name == dossier.INDEX_MD:
            return None
        if schema.is_service_name(candidate.name):
            return None
        return candidate
    except (OSError, RuntimeError, ValueError):
        return None


def _safe_dossier_dir(gdir: pathlib.Path) -> pathlib.Path | None:
    """Найти папку досье в графе без привязки к регистру имени папки на case-sensitive ФС."""
    base = _safe_folder(gdir)
    if base is None:
        return None
    schema = charoite_schema.CHAROITE
    if not schema.dossier_dir:
        return None
    direct = gdir / schema.dossier_dir
    if _safe_folder(direct, root=base) is not None:
        return direct
    try:
        children = sorted(base.iterdir(), key=lambda x: x.name)
    except OSError:
        return None
    for child in children:
        if schema.is_dossier(f"{child.name}/x.md") and _safe_folder(child, root=base) is not None:
            return child
    return None


def _safe_dossier_index(ddir: pathlib.Path, *, root: pathlib.Path) -> list[dict]:
    """Загрузить `_index.json`, только если это обычный файл внутри `ddir` (без симлинка)."""
    base = _safe_folder(ddir, root=root)
    if base is None:
        return []
    idx = ddir / dossier.INDEX_JSON
    try:
        if idx.is_symlink() or not idx.is_file():
            return []
        if not idx.resolve().is_relative_to(base):
            return []
    except (OSError, RuntimeError, ValueError):
        return []
    return dossier.load_index(ddir)


def _meeting_time_key(name: str) -> tuple[str, str]:
    """(ключ сортировки с временем, дата YYYY-MM-DD) по штампу или имени папки встречи."""
    parts = meeting_stamp.decompose(name)
    if parts is not None:
        dt_val = meeting_stamp.started_at(parts[0])
        if dt_val is not None:
            return dt_val.strftime("%Y-%m-%d %H:%M:%S"), dt_val.strftime("%Y-%m-%d")
    m = _ARCHIVE_DIR_DT.match(name)
    if m:
        day = m.group(1)
        if m.group(2) and m.group(3):
            sec = m.group(4) or "00"
            return f"{day} {m.group(2)}:{m.group(3)}:{sec}", day
        return day, day
    d = name_date(name) or ""
    return d, d


def _graph_meeting_files(gdir: pathlib.Path) -> list[tuple[str, str, float, int, pathlib.Path]]:
    """Актуальные файлы встреч в графе (исключая архивы `exclude_dirs`), от свежих к старым."""
    base = _safe_folder(gdir)
    if base is None:
        return []
    schema = charoite_schema.CHAROITE
    seen: set[pathlib.Path] = set()
    rows: list[tuple[str, str, float, int, pathlib.Path]] = []
    try:
        children = sorted(base.iterdir(), key=lambda x: x.name)
    except OSError:
        return []
    for child in children:
        if not schema.is_meeting_folder(child.name) or schema.excluded(child.name):
            continue
        for p, rp, size, mtime in _safe_child_md(child, root=base):
            if rp in seen:
                continue
            seen.add(rp)
            sort_key, day_key = _meeting_time_key(p.stem)
            rows.append((sort_key, day_key, mtime, size, p))
    rows.sort(key=lambda item: (item[0], item[2], item[4].stem), reverse=True)
    return rows


def _graph_task_sources(gdir: pathlib.Path) -> list[tuple[int, str, float, str, pathlib.Path]]:
    """Источники поручений в порядке приоритета (0: канон `Минутки.md`, 1: заметки встреч, 2: копии документации)."""
    base = _safe_folder(gdir)
    if base is None:
        return []
    out: list[tuple[int, str, float, str, pathlib.Path]] = []
    seen_files: set[pathlib.Path] = set()
    archive_folded = text_norm.fold(meeting_archive.ARCHIVE_DIR)
    try:
        children = sorted(base.iterdir(), key=lambda x: x.name)
    except OSError:
        children = []

    # 0. Канонические Минутки.md внутри папок архива встреч
    for child in children:
        if text_norm.fold(child.name) != archive_folded:
            continue
        adir = _safe_folder(child, root=base)
        if adir is None:
            continue
        try:
            meeting_dirs = sorted(adir.iterdir(), key=lambda x: x.name)
        except OSError:
            continue
        for mdir in meeting_dirs:
            if mdir.is_symlink() or mdir.name.startswith((".", "_")):
                continue
            if _safe_folder(mdir, root=adir) is None:
                continue
            canon = _safe_file_inside(mdir, meeting_archive.CANON_NAME, root=adir)
            if canon is None or canon in seen_files:
                continue
            seen_files.add(canon)
            try:
                mtime = canon.stat().st_mtime
            except OSError:
                continue
            sort_key, _day = _meeting_time_key(mdir.name)
            out.append((0, sort_key, mtime, mdir.name, canon))

    # 1. Заметки встреч в неисключённых папках встреч
    for sort_key, _day, mtime, _size, p in _graph_meeting_files(gdir):
        try:
            rp = p.resolve()
        except (OSError, RuntimeError):
            continue
        if rp in seen_files:
            continue
        seen_files.add(rp)
        out.append((1, sort_key, mtime, p.stem, rp))

    # 2. Копии документации (`Документация/Стенограммы встреч`)
    docs_dir = gdir / meeting_archive.DOCS_DIR
    if _safe_folder(docs_dir, root=base) is not None:
        for p, rp, _size, mtime in _safe_child_md(docs_dir, root=base):
            if rp in seen_files:
                continue
            seen_files.add(rp)
            sort_key, _day = _meeting_time_key(p.stem)
            out.append((2, sort_key, mtime, p.stem, rp))

    # Внутри каждого ранга — от свежих к старым; ранг 0 идёт первым, чтобы канон выигрывал дедуп
    out.sort(key=lambda item: (-item[0], item[1], item[2], item[3]), reverse=True)
    return out


def _assignee_matches(assignee_text: str, query: str) -> bool:
    """Совпадение исполнителя по целым словам (как `TasksScreenPolicy.isMine`): «анна» != «Жанна»."""
    q_tokens = _WORD_RE.findall(text_norm.fold(query))
    if not q_tokens:
        return False
    a_tokens = _WORD_RE.findall(text_norm.fold(assignee_text))
    if not a_tokens or len(q_tokens) > len(a_tokens):
        return False
    n = len(q_tokens)
    return any(a_tokens[i:i + n] == q_tokens for i in range(len(a_tokens) - n + 1))


def _score_dossier_entries(entries: list[tuple[dict, pathlib.Path]], query: str, limit: int = 5) -> list[tuple[dict, pathlib.Path, float]]:
    """Подбор безопасных досье по уже загруженному индексу без повторного чтения `_index.json`."""
    qkeys = dossier.keywords(query, limit=14)
    if not qkeys:
        return []
    q_norm = dossier._norm(query)
    hits: list[tuple[dict, pathlib.Path, float]] = []
    for e, path in entries:
        keys = e.get("ключи", [])
        matched = {q for q in qkeys if any(dossier._match(q, k) for k in keys)}
        if not matched:
            continue
        score = len(matched) / len(qkeys)
        if dossier._norm(e["тема"]) in q_norm:
            score += 0.5
        hits.append((e, path, round(score, 3)))
    hits.sort(key=lambda item: (-item[2], item[0]["тема"]))
    return hits[:limit]


@_tool
def sufler_search_memory(query: str = "", limit: int = 5, max_chars: int = 4000, as_of: str = "") -> str:
    """Поиск по памяти прошлых встреч, графу и досье (read-only; с опциональным срезом as_of YYYY-MM-DD)."""
    q = str(query or "").strip()
    if not q:
        raise ToolError("Укажите непустой поисковый запрос query.")
    lim = _clamp_int(limit, default=5, lo=1, hi=20, name="limit")
    cap = _clamp_int(max_chars, default=4000, lo=1, hi=20000, name="max_chars")
    cutoff = str(as_of or "").strip() or None
    cfg = _cfg()
    gdir = graphs.graph_dir(cfg)
    if gdir is None:
        return "Граф не настроен — поиск по памяти недоступен."
    if not gdir.is_dir():
        return "Каталог графа не найден — поиск по памяти недоступен."
    mem = brain.shared(cfg, gdir, embedder=llm_mod.embedder(cfg))
    if mem is None:
        return "Граф не настроен — поиск по памяти недоступен."
    if not mem.ready:
        refreshed = mem.refresh(force=False)
        if refreshed:
            try:
                _SEARCH_SCANNED.add(mem)
            except TypeError:
                pass
        mem.load_vectors()
        scanned = refreshed or (mem in _SEARCH_SCANNED) or (getattr(mem, "_refreshed_at", 0.0) > 0)
        if not mem.ready and scanned:
            gaps = mem.coverage_gaps() if hasattr(mem, "coverage_gaps") else []
            if gaps:
                return _срез(
                    f"Проиндексированных заметок нет (пропущено: {', '.join(gaps)}).",
                    slice(None, cap),
                )
            return "Граф пуст — проиндексированных заметок пока нет."
    try:
        result = mem.search(q, limit=lim, snippet_chars=600, dossiers=True,
                            dossier_limit=2, embed_timeout=3.0, as_of=cutoff)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if not result.ready:
        return "Индекс памяти графа не готов — повторите запрос позже."
    if result.empty or not result.fragments.strip():
        return _срез(f"Ничего не найдено: {brain.absence_note(result)}.", slice(None, cap))
    status_label = _MEMORY_STATUS_LABELS.get(result.status, result.status.value)
    head_parts = [f"Статус: {status_label}"]
    if result.reason:
        head_parts.append(result.reason)
    scope = brain.scope_note(result)
    if scope:
        head_parts.append(scope)
    header = " · ".join(head_parts)
    return _срез(f"{header}\n\n{result.fragments}", slice(None, cap))


@_tool
def sufler_dossier(topic: str = "", max_chars: int = 6000) -> str:
    """Список досье графа (без topic) или текст досье по теме (read-only)."""
    cap = _clamp_int(max_chars, default=6000, lo=1, hi=20000, name="max_chars")
    gdir = graphs.graph_dir(_cfg())
    if gdir is None:
        return "Граф не настроен — досье недоступны."
    ddir = _safe_dossier_dir(gdir)
    if ddir is None:
        return "Досье пока нет."
    safe_entries: list[tuple[dict, pathlib.Path]] = []
    for e in _safe_dossier_index(ddir, root=gdir):
        fname = str(e.get("файл") or f"{e['тема']}.md")
        resolved = _safe_file_inside(ddir, fname, root=gdir, allow_folder_prefix=True)
        if resolved is not None:
            safe_entries.append((e, resolved))
    wanted = str(topic or "").strip()
    if not wanted:
        if safe_entries:
            lines = []
            for e, _path in sorted(
                safe_entries,
                key=lambda item: (str(item[0].get("обновлён") or item[0].get("собрано") or ""),
                                  str(item[0].get("тема") or "")),
                reverse=True,
            ):
                meta = []
                updated = e.get("обновлён") or e.get("собрано")
                if updated:
                    meta.append(str(updated))
                if e.get("источников") is not None:
                    meta.append(f"источников: {e['источников']}")
                suffix = f" ({', '.join(meta)})" if meta else ""
                lines.append(f"- {e['тема']}{suffix}")
            return _срез(f"Досье ({len(lines)}):\n" + "\n".join(lines), slice(None, cap))
        files = sorted(
            _safe_child_md(ddir, root=gdir, skip_names=frozenset({dossier.INDEX_MD})),
            key=lambda item: item[0].stem,
        )
        if not files:
            return "Досье пока нет."
        lines = [f"- {p.stem}" for p, _rp, _sz, _mt in files]
        return _срез(f"Досье ({len(lines)}):\n" + "\n".join(lines), slice(None, cap))

    norm_wanted = dossier._norm(wanted)
    target: pathlib.Path | None = None
    for e, path in safe_entries:
        if dossier._norm(e["тема"]) == norm_wanted:
            target = path
            break
    if target is None:
        for p, rp, _sz, _mt in _safe_child_md(ddir, root=gdir, skip_names=frozenset({dossier.INDEX_MD})):
            if dossier._norm(p.stem) == norm_wanted:
                target = rp
                break
    if target is None:
        hits = _score_dossier_entries(safe_entries, wanted, limit=5)
        if not hits:
            return f"Досье по теме «{wanted}» не найдено."
        if len(hits) == 1 or (hits[0][2] >= 1.0 and hits[0][2] > hits[1][2]):
            target = hits[0][1]
        else:
            lines = [f"- {e['тема']} (совпадение {score})" for e, _p, score in hits]
            return _срез(f"Найдено несколько досье по «{wanted}» — уточните тему:\n" + "\n".join(lines),
                         slice(None, cap))

    loaded = dossier.load_dossier(target)
    if loaded.state == "missing" or not loaded.text:
        return f"Досье «{target.stem}» недоступно для чтения."
    return _срез(f"[{target.stem}]\n\n{loaded.text}", slice(None, cap))


@_tool
def sufler_meetings(query: str = "", limit: int = 15) -> str:
    """Список последних встреч из графа или каталога стенограмм (read-only)."""
    lim = _clamp_int(limit, default=15, lo=1, hi=100, name="limit")
    q = text_norm.fold(str(query or "").strip())
    gdir = graphs.graph_dir(_cfg())
    rows: list[tuple[str, str, float, int, str]] = []
    source_label = "граф"
    if gdir is not None:
        for sort_key, day_key, mtime, size, p in _graph_meeting_files(gdir):
            rows.append((sort_key, day_key, mtime, size, p.stem))
    if not rows:
        source_label = "transcripts"
        for p, _rp, size, mtime in _safe_child_md(_transcripts()):
            if p.name.endswith(_DERIVED):
                continue
            sort_key, day_key = _meeting_time_key(p.stem)
            rows.append((sort_key, day_key, mtime, size, p.stem))
        rows.sort(key=lambda item: (item[0], item[2], item[4]), reverse=True)
    if q:
        rows = [r for r in rows if q in text_norm.fold(r[4]) or q in r[1].lower()]
    if not rows:
        return "Встречи не найдены." if not q else f"Встречи по запросу «{query}» не найдены."
    lines = []
    for _sort_key, day_key, _mtime, size, stem in rows[:lim]:
        kb = max(1, (size + 1023) // 1024)
        prefix = f"{day_key} · " if day_key and not stem.startswith(day_key) else ""
        lines.append(f"- {prefix}{stem}, {kb} КБ")
    return _срез(f"Встречи ({source_label}, показано {len(lines)} из {len(rows)}):\n" + "\n".join(lines),
                 slice(None, 8000))


def _meeting_identity(name: str) -> str:
    """Полный ключ встречи для дедупа: сохраняет секунды, суффикс коллизии (`-1`)
    и различает разные заметки без времени в один день."""
    parts = meeting_stamp.decompose(name)
    if parts is not None:
        return parts[0]
    m = _ARCHIVE_DIR_DT.match(name)
    if m and m.group(2) and m.group(3):
        day = m.group(1)
        hh, mm, ss = m.group(2), m.group(3), m.group(4) or ""
        tail = name[m.end():]
        coll = re.match(r"^(-\d+)(?:\b|\s|$)", tail)
        suffix = coll.group(1) if coll else ""
        return f"{day}_{hh}{mm}{ss}{suffix}"
    return text_norm.fold(name)


@_tool
def sufler_tasks(assignee: str = "", status: str = "open", limit: int = 30) -> str:
    """Список поручений из канонических минуток и заметок встреч графа (read-only)."""
    st_key = str(status or "open").strip().lower()
    allowed = _TASK_STATUS_FILTER.get(st_key)
    if allowed is None:
        raise ToolError(f"Неизвестный статус {status!r} (ожидается open | done | closed | all).")
    lim = _clamp_int(limit, default=30, lo=1, hi=200, name="limit")
    who = str(assignee or "").strip()
    gdir = graphs.graph_dir(_cfg())
    if gdir is None:
        return "Граф не настроен — список задач недоступен."
    sources = _graph_task_sources(gdir)
    if not sources:
        return "Встреч в графе пока нет."
    seen_keys: set[tuple[str, str]] = set()
    collected: list[tuple[str, int, float, str, int, str]] = []
    for rank, sort_key, mtime, label, path in sources:
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        lines = text.splitlines()
        fenced = task_line.fence_map(lines)
        meeting_id = _meeting_identity(label)
        for idx, raw_line in enumerate(lines):
            if fenced[idx]:
                continue
            rec = task_line.parse(raw_line)
            if rec is None:
                continue
            tkey = task_line.key(raw_line)
            if tkey:
                dedup = (meeting_id, tkey)
                if dedup in seen_keys:
                    continue
                seen_keys.add(dedup)
            if rec.status not in allowed:
                continue
            if who and (not rec.assignee or not _assignee_matches(rec.assignee, who)):
                continue
            collected.append((sort_key, -rank, mtime, label, -idx, f"- [{label}] {raw_line.strip()}"))
    collected.sort(key=lambda item: (item[0], item[1], item[2], item[3], item[4]), reverse=True)
    items = [item[5] for item in collected[:lim]]
    if not items:
        return "Подходящих поручений не найдено."
    return _срез(f"Поручения ({st_key}, показано {len(items)}):\n" + "\n".join(items),
                 slice(None, 8000))


@_tool
def sufler_node(name: str = "", limit: int = 25, include_archive: bool = False, as_of: str = "") -> str:
    """Карточка узла графа с типизированными входящими/исходящими связями и активными фактами (read-only)."""
    wanted = str(name or "").strip()
    if not wanted:
        raise ToolError("Укажите имя или путь узла (name).")
    lim = _clamp_int(limit, default=25, lo=1, hi=100, name="limit")
    cutoff = str(as_of or "").strip() or None
    gdir = graphs.graph_dir(_cfg())
    if gdir is None:
        return "Граф не настроен — карточка узла недоступна."
    proj = graphs.open_projection(gdir, sync=True, min_sync_interval_s=5.0)
    try:
        card = proj.node_card(wanted, edge_limit=lim, include_archive=bool(include_archive), as_of=cutoff)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if card is None:
        return f"Узел «{wanted}» в графе не найден."
    out: list[str] = [f"# {card['title']} ({card['rel']}, роль: {card['role']})"]
    if card["doc_date"]:
        out.append(f"Дата: {card['doc_date']}")
    if card["sections"]:
        sec_str = ", ".join(f"{s['heading']} ({s['chars']} зн.)" for s in card["sections"][:12])
        out.append(f"Разделы: {sec_str}")
    if card["outgoing"]:
        out.append("\nИсходящие связи:")
        for e in card["outgoing"][:lim]:
            out.append(f"- [{e['rel_type']}] -> {e['dst_raw']}" + (f" ({e['edge_date']})" if e["edge_date"] else ""))
    if card["incoming"]:
        out.append("\nВходящие связи:")
        for e in card["incoming"][:lim]:
            out.append(f"- [{e['rel_type']}] <- {e['src_rel']}" + (f" ({e['edge_date']})" if e["edge_date"] else ""))
    if card["facts"]:
        out.append("\nФакты и решения:")
        for f in card["facts"][:lim]:
            mark = " ✓" if f.get("origin") == "owner_confirmed" else ""
            st = f"{f['kind']}/{f['status']}{mark}"
            fid = f"[{f['fact_id']}] " if f.get("fact_id") else ""
            dt = f"{f['valid_from']} · " if f["valid_from"] else ""
            out.append(f"- [{st}] {fid}{dt}{f['text']}")
    return _срез("\n".join(out), slice(None, 8000))


@_tool
def sufler_open_loops(person: str = "", topic: str = "", limit: int = 25, as_of: str = "") -> str:
    """Открытые вопросы, блокеры и висящие поручения графа по человеку или теме (read-only)."""
    lim = _clamp_int(limit, default=25, lo=1, hi=100, name="limit")
    cutoff = str(as_of or "").strip() or None
    gdir = graphs.graph_dir(_cfg())
    if gdir is None:
        return "Граф не настроен — открытые нити недоступны."
    proj = graphs.open_projection(gdir, sync=True, min_sync_interval_s=5.0)
    try:
        items = proj.open_loops(person=str(person or ""), topic=str(topic or ""), status="open",
                                limit=lim, as_of=cutoff)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if not items:
        return "Открытых вопросов, блокеров или поручений по заданному фильтру не найдено."
    lines = []
    for it in items:
        fid = f"[{it['fact_id']}] " if it.get("fact_id") else ""
        mark = " ✓" if it.get("origin") == "owner_confirmed" else ""
        dt = f"{it['valid_from']} · " if it["valid_from"] else ""
        own = f" (@{it['owner']})" if it["owner"] else ""
        lines.append(f"- [{it['kind']}{mark}] {fid}{dt}{it['text']}{own} ({it['rel']})")
    return _срез(f"Открытые нити ({len(lines)}):\n" + "\n".join(lines), slice(None, 8000))


@_tool
def sufler_timeline(topic: str = "", since: str = "", include_archive: bool = True, limit: int = 25, as_of: str = "") -> str:
    """Хронология решений графа (активных и замещённых, включая архивные встречи) (read-only)."""
    lim = _clamp_int(limit, default=25, lo=1, hi=100, name="limit")
    cutoff = str(as_of or "").strip() or None
    gdir = graphs.graph_dir(_cfg())
    if gdir is None:
        return "Граф не настроен — хронология решений недоступна."
    proj = graphs.open_projection(gdir, sync=True, min_sync_interval_s=5.0)
    try:
        items = proj.decisions(topic=str(topic or ""), since=str(since or ""),
                               include_archive=bool(include_archive), limit=lim, as_of=cutoff)
    except ValueError as exc:
        raise ToolError(str(exc)) from None
    if not items:
        return "Решений по заданному фильтру не найдено."
    lines = []
    for it in items:
        dt = it["valid_from"] or "без даты"
        fid = f"[{it['fact_id']}] " if it.get("fact_id") else ""
        mark = " ✓" if it.get("origin") == "owner_confirmed" else ""
        arch = " [архив]" if it["in_archive"] else ""
        sup = f" -> {it['superseded_by']}" if it["superseded_by"] else ""
        lines.append(f"- {dt} [{it['status']}{mark}{arch}] {fid}{it['text']}{sup} ({it['rel']})")
    return _срез(f"Хронология решений ({len(lines)}):\n" + "\n".join(lines), slice(None, 8000))


@_tool
def sufler_dossier_sections(topic: str = "", section: str = "") -> str:
    """Двуступенчатое чтение досье: без section — карта разделов, с section — полный текст раздела (read-only)."""
    wanted = str(topic or "").strip()
    if not wanted:
        raise ToolError("Укажите тему досье (topic).")
    gdir = graphs.graph_dir(_cfg())
    if gdir is None:
        return "Граф не настроен — досье недоступны."
    proj = graphs.open_projection(gdir, sync=True, min_sync_interval_s=5.0)
    info = proj.dossier_sections(wanted, section=str(section or ""), include_archive=False)
    if info is None:
        return f"Досье по теме «{wanted}» не найдено."
    if section and info["section"] is not None:
        sec = info["section"]
        return _срез(f"[{info['title']} · ## {sec['heading']}]\n\n{sec['body']}", slice(None, 12000))
    if section and info["section"] is None:
        avail = ", ".join(s["heading"] for s in info["outline"])
        return f"Раздел «{section}» в досье «{info['title']}» не найден. Доступны: {avail}"
    lines = [f"- {s['heading']} ({s['chars']} зн.)" for s in info["outline"]]
    return f"Разделы досье «{info['title']}» ({info['rel']}):\n" + "\n".join(lines)


if __name__ == "__main__":
    # 0600 на всём, что пишет сервер: минутки несут содержимое встречи, а без
    # umask tmp+replace оставлял их 0644 — единственный писатель данных встреч
    # без этой строки (GLM I7 по #464; в daemon/rebuild/main она давно есть).
    # Здесь, а не на импорте: модуль импортируют тесты, umask — состояние
    # процесса, и сайд-эффект на import ронял чужие проверки прав.
    harden_umask()
    mcp.run()
