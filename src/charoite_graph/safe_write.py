"""Запись файла, которая не оставляет пустоты вместо данных.

`write_text` открывает файл на «w» и УСЕКАЕТ его до нуля прежде, чем что-то
записать. Полный том, исчерпанная квота iCloud, kill ночного цикла посреди
записи — и вместо узла графа, копившегося год, остаётся файл в 0 байт.
Восстанавливать неоткуда: это единственный экземпляр.

Паттерн «во временный файл, потом replace» проект знал и раньше — он был
скопирован руками в пяти местах (стенограмма, минутки, досье, забывание
встречи, wav), а десяток записей в граф жили без него. Здесь он один на
всех, потому что копия рядом с копией разъезжается: в одной есть finally,
в другой нет.

`replace` на POSIX атомарен в пределах файловой системы: читатель видит либо
старую версию целиком, либо новую целиком. Временный файл — рядом с целевым,
не в /tmp: перенос между томами атомарным не бывает.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import stat
import sys
import time
import uuid
from collections.abc import Callable


def _replace_file(tmp: pathlib.Path, path: pathlib.Path) -> None:
    if sys.platform != "win32":
        tmp.replace(path)
        return
    for _ in range(7):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            time.sleep(0.025)
    tmp.replace(path)


#: Версия файла для expect-гейта: `(st_mtime_ns, st_size, st_ino)`.
Snapshot = tuple[int, int, int]


def snapshot_of(st: os.stat_result) -> Snapshot:
    """Снимок из уже снятого `stat` — один вид на всех, кто сравнивает версии файла.

    `st_ino`: запись с сохранённым mtime и тем же размером (`copy_if_changed` — copy2
    в tmp + replace, `write_text(times=)` у канона встречи) пары (mtime, size) не
    меняла, и гейт пропускал чужую версию (Haiku M3 n841-opus-fix3, №853). replace
    всегда даёт новый inode; на APFS номер не вернулся ни разу за 5000 записей.
    ctime не берём: в iCloud-графе его сдвигают метаданные после записи
    (`com.apple.macl`, выгрузка) — ложные отказы (замер 30.10, вход n853-in1).
    Не видна только перезапись НА МЕСТЕ с восстановленным mtime и тем же размером
    (`shutil.copy2` поверх пути в откате `merge_graphs`).
    """
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def stat_snapshot(path: pathlib.Path) -> Snapshot | None:
    """Снимок `snapshot_of` ОДНИМ stat — для expect-гейта write_text.

    Два подряд вызова stat дают химеру: чужой replace между ними — и mtime
    от старой версии склеивается с размером новой (DS r2 по #464).
    """
    try:
        st = path.stat()
    except OSError:
        return None
    return snapshot_of(st)


def write_text(path: pathlib.Path, text: str, *, encoding: str = "utf-8",
               expect: Snapshot | None = None,
               expect_absent: bool = False,
               times: tuple[int, int] | None = None,
               mode: int | None = None,
               before_replace: Callable[[os.stat_result], None] | None = None) -> bool:
    """Записать текст так, чтобы обрыв не уничтожил прежнее содержимое.

    `expect` — снимок `stat_snapshot`, взятый ДО чтения исходника: если к
    моменту записи файл уже не тот, запись не делается и возвращается False.
    `expect_absent` — гейт для «файла не было»: `expect=None` означает
    свободную запись, а не «пиши, только если его по-прежнему нет» — и
    документ, появившийся за время долгой генерации, затирался бы молча
    (GLM Critical по #483). С флагом чужой файл, возникший в окне, остаётся.
    Гейт потери обновления жил копиями в демоне и пересборке (у каждого свой
    протокол — критика DS по #464); здесь он один на всех писателей.
    Проверка — перед самым replace: окно гонки сжато до минимума, но не до
    нуля — это защита от затирания, не замок.
    `times` — `(atime_ns, mtime_ns)` для нового файла. Нужен производной, чья
    свежесть читается по времени источника: канон минуток в архиве встречи
    (`summary_adoptable` сравнивает mtime материалов с саммари, №366). Без
    него времена — время записи, как всегда (правило `_carry_over_metadata`).
    `mode` — права нового файла, заданные при создании (`os.open` с режимом, под
    umask процесса), а не перенесённые со старого: кэш пакета графа хранит пути
    заметок, и старый 0644 пережил бы любую маску (входной круг 1 по №323 PR 2,
    I7). Атрибуты Finder переносятся и тогда. Без `mode` — права старого файла.
    `before_replace` получает stat временного файла после CAS: вызывающий может
    сохранить его точную идентичность для восстановления после обрыва. Исключение
    отменяет запись; после callback CAS проверяется повторно.
    """
    # Симлинк в графе ведёт к настоящему файлу, и писать надо в него: иначе
    # `replace` подменил бы саму ссылку обычным файлом, а цель осталась со
    # старым текстом (DS, круг-1 по PR #441).
    if path.is_symlink():
        path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Имя на вызов: потоки одного процесса не забирают и не удаляют tmp соседа.
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}-{uuid.uuid4().hex}")
    try:
        if mode is None:
            tmp.write_text(text, encoding=encoding)
        else:
            # Сохраняем уборку сироты прежнего формата после обновления.
            # unlink по симлинку не идёт; tmp текущих вызовов не трогаем.
            path.with_name(f"{path.name}.tmp{os.getpid()}").unlink(missing_ok=True)
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            with os.fdopen(fd, "wb") as fh:
                fh.write(text.encode(encoding))
        _carry_over_metadata(path, tmp, keep_mode=mode is None)
        if times is not None:
            os.utime(tmp, ns=times)
        if expect is not None and stat_snapshot(path) != expect:
            return False
        if expect_absent and path.exists():
            return False
        if before_replace is not None:
            before_replace(tmp.stat())
            if expect is not None and stat_snapshot(path) != expect:
                return False
            if expect_absent and path.exists():
                return False
        _replace_file(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)   # replace уже унёс файл — это не ошибка
    return True


# Граф живёт в iCloud Drive, и перезапись файла, которую никто не заметил бы на
# обычном диске, там не бесплатна. В архиве встреч 23.09 нашлось 7594 копии
# «Имя 2.md … Имя 12.md»; наш код таких имён не создаёт. Копии оказались ровно у
# файлов, которые архиватор писал `shutil.copy2` поверх существующего пути и при
# каждом проходе, даже без изменений: около 1400 на вид файла. У файлов,
# записанных тем же проходом через tmp и replace, их одна-две (№361). Поэтому
# писатели графа записывают только то, что изменилось, и никогда на месте.

def write_bytes(path: pathlib.Path, data: bytes) -> None:
    """Записать готовые байты так, чтобы обрыв не уничтожил прежнее содержимое.

    То же «tmp рядом с целью, потом replace», что у `write_text`, но источник —
    БАЙТЫ, а не путь: вызывающий прочитал их сам. Так `.prev` получает копию
    прежней производной, и от файла-источника здесь не берётся ничего.
    `copy_if_changed` для этой роли не годится: она копирует через
    `shutil.copy2` и тащит на копию права и времена источника — это её
    контракт («копия документа в граф», `summary_adoptable` читает mtime), —
    а `.prev` должен получить права по маске процесса: минутки 0644 (записаны
    до `harden_umask` или правлены в редакторе) оставляли бы читаемую всем
    копию. Прежняя база `.prev` писалась `write_text`, то есть создавалась по
    маске процесса (№663).

    Без гейтов `expect`/`expect_absent`/`times`/`mode`: у `.prev` нет ни
    ожидаемого снимка, ни своих времён, ни задаваемых при создании прав. У
    существующего файла сохраняются его прежние права и метки Finder, времена
    не переносятся — правило `_carry_over_metadata` с `keep_mode=True`, как у
    `write_text` без `mode`.
    """
    if path.is_symlink():
        path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    # Имя на вызов: потоки одного процесса не забирают и не удаляют tmp соседа.
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}-{uuid.uuid4().hex}")
    try:
        tmp.write_bytes(data)
        _carry_over_metadata(path, tmp, keep_mode=True)
        _replace_file(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)   # replace уже унёс файл — это не ошибка


def _same_bytes(path: pathlib.Path, data: bytes) -> bool:
    """Лежат ли на диске ровно эти байты. Размер проверяем первым: файл
    стенограммы читать целиком ради «не совпало» незачем."""
    try:
        if path.stat().st_size != len(data):
            return False
        return path.read_bytes() == data
    except OSError:
        return False


def write_text_if_changed(path: pathlib.Path, text: str, *, encoding: str = "utf-8") -> bool:
    """`write_text`, но только если на диске другой текст. True — записали.

    Без изменений файл остаётся нетронутым: тот же inode, тот же mtime, iCloud
    нечего синхронизировать. С изменениями запись идёт через `write_text`, то есть
    через tmp и replace, с переносом прав и меток Finder и без переноса времён
    (правило `_carry_over_metadata`)."""
    if _same_bytes(path.resolve() if path.is_symlink() else path, text.encode(encoding)):
        return False
    return write_text(path, text, encoding=encoding)


def copy_if_changed(src: pathlib.Path, dst: pathlib.Path) -> bool:
    """Скопировать документ в граф, только если байты отличаются. True — скопировали.

    Копия — производная источника, поэтому права и времена берутся у него, как
    у `copy2`: по mtime читатели архива считают свежесть
    (`meeting_archive.summary_adoptable` сравнивает материалы с саммари). Этим
    она отличается от `write_text`, который бережёт права правленого руками узла
    (критика Sonnet круга 2 по №361). Запись идёт через tmp рядом с целью и
    `replace`, не на месте. Метки Finder не переносятся: на macOS у Python нет
    `os.listxattr`, и `_carry_over_metadata` их тоже не переносит.
    """
    if dst.is_symlink():
        dst = dst.resolve()
    data = src.read_bytes()
    if _same_bytes(dst, data):
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{dst.name}.tmp{os.getpid()}-{uuid.uuid4().hex}")
    try:
        shutil.copy2(src, tmp)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def claim(path: pathlib.Path) -> bool:
    """Занять имя файла: `O_CREAT|O_EXCL` — единственная атомарная проверка «файла
    не было» в POSIX. `write_text(expect_absent=True)` сжимает окно гонки, но
    проверка и `replace` там — две операции: две диктовки в одну минуту с одним
    заголовком могли обе пройти «файла нет» и затереть друг друга (DS r2 M2 /
    GLM r2 M4 по #559). Занятое имя — False, вызывающий берёт следующее. Файл
    остаётся пустым до `write_text`, который заменит его целиком."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return False
    os.close(fd)
    return True


def _carry_over_metadata(src: pathlib.Path, dst: pathlib.Path, *, keep_mode: bool) -> None:
    """Перенести на новый файл права и метки Finder со старого.

    `replace` создаёт новый inode, и без этого шага узел после первой же
    правки терял бы цветные метки, комментарии Spotlight и выставленные
    вручную права (GLM, круг-1 по PR #441). Ни одна из потерь не роняет
    конвейер, поэтому сбой переноса не должен рушить саму запись.

    Времена НЕ переносим — только права и атрибуты. Иначе узел, обновлённый
    сегодня, но записанный до того неделю назад, выглядел бы недельным, а по
    mtime ночь отбирает работу: `tier3.changed_since` берёт ядра свежее
    прошлого прогона, и такое ядро выпадало бы из инкремента до следующего
    полного прохода. Тем же mtime живёт кэш `graph_nodes.NodeIndex`
    (DS, круг-2 по PR #441).

    Права ставим явным `chmod`, а не `shutil.copymode`: они делают одно и то
    же, но здесь важно, чего мы НЕ делаем, и это должно читаться в строке, а
    не в документации shutil. `copystat` в этом месте — готовая ловушка:
    отличается одной буквой, а тащит времена.
    """
    if not src.exists():
        return
    if keep_mode:     # права, заданные писателем при создании (`write_text(mode=)`), не перебиваются старыми
        try:
            os.chmod(dst, stat.S_IMODE(src.stat().st_mode))
        except OSError:
            pass
    try:                              # расширенные атрибуты: теги и комментарии
        for name in os.listxattr(src):
            try:
                os.setxattr(dst, name, os.getxattr(src, name))
            except OSError:
                continue
    except (OSError, AttributeError):
        pass


class LostRace(RuntimeError):
    """Запись не сделана, на диске осталась чужая версия. Машинный сигнал
    вызывающему: лог не должен выдавать это за «нечего дописывать» (GLM I2 /
    DS I2 по #553); строки с PREFIX в списках `dropped` — тот же сигнал там,
    где исключение не проходит.

    Причина — ЗНАЧЕНИЕ (`kind`), а не текст: ТРИ вида, и каждый требует от
    вызывающего разного.

    `CHANGED` — версия файла (`snapshot_of`) сменилась под рукой дважды подряд:
    наша правка не легла на живой файл — поверх писал кто-то ещё или файл
    заменили (новый inode) тем же текстом. `GONE` — файла нет (исчез до снимка
    или между снимком и чтением): править нечего, и упрекнуть его не в чем. Это
    конец состояния, а не отсутствие истории: на второй попытке `GONE` приходит
    ПОСЛЕ проигранной записи, то есть чужая правка была — но файла всё равно
    больше нет (GLM M1 r1 по №277). `UNREACHABLE` — до файла не дотянулись
    (права, том, ввод-вывод), он остался как был, и сказать об этом надо вслух;
    подробность системы лежит в `detail` ОТДЕЛЬНЫМ полем.

    Человеческий текст (`reason`, и через него сообщение) собирается здесь, в
    одном месте, из вида и подробности. Вызывающий спрашивает `gone` /
    `unreachable` / `kind` и НИКОГДА не разбирает текст: он за один круг
    менялся дважды, и сравнение с литералом в чужом модуле ломалось бы молча.
    Первая версия этого набора оставила `UNREACHABLE` префиксом текста — и
    третий вид немедленно снова начали опознавать через `startswith`, то есть
    дефект воспроизвёлся внутри решения (DS C1/I3 и GLM I1, критика 1, r1)."""

    PREFIX = "запись не состоялась: "
    CHANGED = "changed"
    GONE = "gone"
    UNREACHABLE = "unreachable"

    _SAID = {CHANGED: "сменились под рукой",
             GONE: "файла нет",
             UNREACHABLE: "снимок не снят"}

    def __init__(self, path: pathlib.Path, what: str, kind: str, detail: str = ""):
        # Вид обязателен и без умолчания: умолчанием был CHANGED — самая
        # обвинительная из трёх причин, и новое место отказа получало
        # «поверх писал кто-то ещё» бесплатно, ничем не подтверждённое
        # (DS I2 r2). Неизвестный вид — своя ошибка, а не KeyError поверх
        # настоящей причины отказа записи (DS M3 r2).
        said = self._SAID.get(kind)
        if said is None:
            raise ValueError(f"неизвестный вид причины: {kind!r}")
        self.path = path
        self.kind = kind              # вид причины — значение, его и спрашивают
        self.detail = detail          # подробность системы, отдельно от вида
        self.reason = said + (f": {detail}" if detail else "")
        super().__init__(f"{self.PREFIX}{path.name} {self.reason} — {what}")

    @property
    def gone(self) -> bool:
        """Файла нет — в нём нечего править и не в чем его упрекнуть."""
        return self.kind == self.GONE

    @property
    def unreachable(self) -> bool:
        """До файла не дотянулись — он остался как был, и это надо сказать."""
        return self.kind == self.UNREACHABLE


def _snapshot_or_raise(path: pathlib.Path, what: str) -> Snapshot:
    """Снимок ОДНИМ stat — или LostRace с причиной из ошибки этого же stat.

    «Файла нет» и «не дотянулись» — разные факты, и вызывающему важна именно
    эта разница: в исчезнувшем файле нечего править, а недоступный остаётся
    как был. Второй опрос диска для различения не годится — это тот же `stat`,
    который только что отказал, и он либо соврёт на гонке, либо бросит сам
    (DS r4 и r5 по №273). Поэтому причину берём прямо из ошибки первого.

    Бросает сама, а не возвращает пару «снимок или причина»: причина без
    исключения — значение, которое вызывающий может забыть проверить, и
    «причины нет» пришлось бы кодировать пустой строкой, неотличимой от
    настоящей (DS M5 r6).
    """
    try:
        st = path.stat()
    except FileNotFoundError:
        raise LostRace(path, what, kind=LostRace.GONE) from None
    except OSError as exc:
        raise LostRace(path, what, kind=LostRace.UNREACHABLE,
                       detail=str(exc.strerror or exc)) from None
    return snapshot_of(st)       # тот же вид, что у stat_snapshot в write_text: иначе отказ всегда


def rewrite_file(path: pathlib.Path, transform, what: str) -> int:
    """Чтение → преобразование → запись с гейтом expect по снимку до чтения,
    две попытки — как canonize_file и restamp_minutes пересборки: чужой
    процесс замка демона не видит, а одноразовый прогон ревизии повторять
    некому (DS I3 по #553). `transform(text) -> (new_text, n)`; n == 0 —
    менять нечего, записи нет. Снимок не снялся — отказ, не свободная запись
    (DS M5). После второй неудачи — LostRace. Читаем ВСЕГДА строго: файл
    переписывается целиком, и замена нечитаемого байта записала бы «�» в него
    навсегда. Параметра `errors` здесь нет намеренно — именно лояльное чтение
    у вызывающего и было дефектом №263, а параметр документировал бы способ
    вернуть его одной правкой вызова (GLM r2, критика 1). Живёт здесь, рядом с
    write_text: гейт потери обновления один на всех писателей, и цикл повтора
    тоже (критика DS r2 по #553)."""
    for _attempt in (1, 2):
        snap = _snapshot_or_raise(path, what)
        try:
            before = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            # Файл исчез между снимком и чтением. Это тот же факт «файла нет»,
            # и называть его надо так же: иначе вызывающий обвинит в мёртвых
            # ссылках файл, которого нет (DS r5 Critical 2).
            raise LostRace(path, what, kind=LostRace.GONE) from None
        after, n = transform(before)
        if not n:
            return 0
        if write_text(path, after, expect=snap):
            return n
    raise LostRace(path, what, kind=LostRace.CHANGED)
