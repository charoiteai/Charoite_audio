#!/usr/bin/env python3
"""Забыть встречу целиком: стенограмма, запись, архив, узел графа, следы в Ядрах.

`record_keep_days` удаляет только аудио — остальное живёт вечно и в шести
местах сразу. Человеку, которому нужно убрать одну встречу (записал чужой
разговор, NDA, ошибка), приходилось вспоминать все шесть и не забыть ни
одного; Ядро после такой уборки оставалось со ссылкой в пустоту и с фактом,
пришедшим из удалённой встречи. Для продукта, который продаёт приватность,
удаление — такая же функция, как запись.

    .venv/bin/python scripts/forget_meeting.py 2026-07-15          # показать план
    .venv/bin/python scripts/forget_meeting.py 2026-07-15 --yes    # забыть
    .venv/bin/python scripts/forget_meeting.py 2026-07-15_1400 --yes --keep-graph

По умолчанию скрипт НИЧЕГО не удаляет: печатает, что собирается сделать.
Необратимое требует `--yes` — не потому, что так принято, а потому что
отменить это нельзя ничем.

Что удаляется:
    transcripts/<штамп>*            стенограмма и производные (минутки, разбор)
    transcripts/.prev/<штамп>*      версия до последней пересборки
    recordings/<штамп>*             запись, если ещё не истекла по ретеншну
    <граф>/Встречи/<штамп>.md       узел встречи
    <граф>/Встречи-архив/<папка>/   папка встречи со всеми документами
    <граф>/Документация/Стенограммы встреч/<штамп>.md
    <граф>/.cloud_backup/*/…        те же файлы встречи в снимках облачной
                                    ревизии: бэкап графа копирует его целиком,
                                    и без этой строки «забыть» оставляло бы
                                    стенограмму лежать в копиях рядом
    backups/<граф>-<хеш>/cloud_backup/  те же снимки в НОВОМ месте (вне
                                    iCloud, с 21.08) — и файлы, и строки хроники
    backups/<граф>-<хеш>/cloud_quarantine/<штамп>-*/  карантин разбора ЭТОЙ
                                    встречи целиком (версии облака, убранные
                                    сверкой), а в карантинах других встреч —
                                    файлы с этим штампом

Что правится (не удаляется):
    строки хроники в Ядрах, которые ссылались на эту встречу, — уходят вместе
    с фактом, который из неё пришёл: он держался на этой встрече и проверить
    его больше нечем;
    ссылки в связном тексте (Досье, узлы людей) — заменяются пометкой, чтобы
    не осталось ссылки в пустоту и было видно, почему тут пробел.

Перед каждой правкой выжившего узла — бэкап: удаляем встречу, а не чужие
заметки. Сами файлы встречи бэкапом НЕ дублируются: копия удалённого — это
не удаление, а перемещение, и человек имеет право понимать разницу.

Чего этот скрипт не может: достать копии, которые уже уехали в iCloud или
Time Machine, и вычистить чужие устройства. Об этом сказано в PRIVACY.md.
"""
from __future__ import annotations

import json
import hashlib
import argparse
import contextlib
import dataclasses
import os
import pathlib
import re
import shlex
import shutil
import stat
import sys
import typing

# Код и данные — разные корни: CHAROITE_ROOT переносит ДАННЫЕ, а `src/`
# всегда лежит рядом с этим файлом. См. src/charoite_paths.py. Вставка —
# только чтобы импортировать сам канон.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
import privacy  # noqa: E402
import deps  # noqa: E402
import live_sidecar  # noqa: E402
from charoite_paths import resolve_root  # noqa: E402
from charoite_graph import dossier, frontmatter, graph_names, graph_projection, safe_write  # noqa: E402
from charoite_graph.graph_schema import PLAIN  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402


def _root() -> pathlib.Path:
    """Resolve the data root at call time: configuration may change after import."""
    return resolve_root(__file__)


deps.explain_missing()      # запущено не из .venv — скажем рецепт, а не трейсбек

import charoite_paths  # noqa: E402
import file_locks  # noqa: E402
import graphs  # noqa: E402
import install_profile  # noqa: E402
import meeting_stamp  # noqa: E402

ARCHIVE_DIR = "Встречи-архив"
MEETINGS_DIR = "Встречи"
DOCS_DIR = pathlib.Path("Документация") / "Стенограммы встреч"
BACKUP_DIR = ".forget_backup"
# Сколько ждать замок графа: сосед держит его на одну запись досье или на разбор
# встречи; дольше — человек повторит, а не ждёт вслепую
LOCK_WAIT = 120
CLOUD_BACKUP_DIR = ".cloud_backup"      # снимки графа перед облачной правкой
CLOUD_QUARANTINE = "cloud_quarantine"   # версии облака, убранные сверкой (№88)
DISPLACED_DIR = "вытеснено"             # тела узлов, ставших заглушками (cloud_review.DISPLACED_DIR)
REMOVED_NOTE = "(встреча удалена)"


def _forget_in_manifests(p: "Plan", run: pathlib.Path, rels: list[str]) -> None:
    """Строки манифестов прогона, называющие удаляемые файлы, — тоже след встречи: путь
    несёт тему, строка контроля задач — текст поручения. Строка узнаётся по пути файла
    (или папки архива, в которой он лежит); манифест правится, а не удаляется: остальные
    строки нужны откату других встреч."""
    if not rels:
        return
    for name in ("manifest.tsv", "manifest.jsonl"):
        manifest = run / name
        if not manifest.is_file():
            continue
        seen = safe_write.stat_snapshot(manifest)      # до чтения: гейт apply (n841-opus-fix2 DS I2)
        try:
            # newline="" распознаёт LF/CRLF/CR, сохраняя исходные окончания строк.
            with manifest.open(encoding="utf-8", newline="") as stream:
                lines = stream.readlines()
        except (OSError, UnicodeDecodeError):
            p.notes.append(f"манифест не прочитан — строки встречи в нём остались: {manifest}")
            continue
        kept = [ln for number, ln in enumerate(lines, 1)
                if not _manifest_line_matches(ln, manifest, rels, p, number)]
        if len(kept) != len(lines):
            p.edit[manifest] = "".join(kept)
            p.snaps[manifest] = seen


def _in_cloud_snapshot(path: pathlib.Path) -> bool:
    """Лежит ли файл внутри снимка облачной ревизии.

    Мест два: до 21.08 снимки жили в графе (`.cloud_backup`), теперь — в
    данных (`backups/<граф>-<хеш>/cloud_backup`); старые каталоги внешних
    установок переносятся один раз вручную (см. заметки релиза). Признак —
    принадлежность известным корням, а не имя сегмента: пользовательская
    папка `cloud_backup` в графе не должна лишать файлы страховочной копии
    (круг по PR #363: qwen + GLM + DeepSeek).
    """
    if CLOUD_BACKUP_DIR in path.parts:          # старое место, имя с точкой
        return True
    try:
        return path.resolve().is_relative_to(
            (_root() / charoite_paths.BACKUPS_DIR).resolve())
    except (OSError, ValueError):
        return False


# «- [[Встречи/2026-07-15_1400]] — выбрали ЮPay» — пункт хроники. Блоком (перенос,
# подпункты) уходит только пункт списка Markdown — `-`, `*`, `+`, `1.`, `1)`: у них
# отступ и есть граница. Строка с `•` или тире — проза для Obsidian, её `task_line`
# считает пунктом статуса, а здесь она теряет только ссылку (out1 Sonnet M4, Haiku I5)
_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d+[.)])(?:[ \t]|$)")
# строка, которая открывает свой блок и потому не ленивое продолжение пункта
_OPENS = re.compile(r"[ \t]*(?:(?:[-*+]|\d+[.)])(?:[ \t]|$)|#{1,6}(?:[ \t]|$)|>|```|~~~|\||<|\$\$|%%|\[\^|"
                    r"(?:[-*_][ \t]*){3,}$)")
_BLANK = " \t\r\n"


@dataclasses.dataclass
class Plan:
    """Что будет удалено и что переписано. Пустой план — забывать нечего."""

    stamp: str
    delete: list[pathlib.Path] = dataclasses.field(default_factory=list)
    edit: dict[pathlib.Path, str] = dataclasses.field(default_factory=dict)
    # Куда «забыть» не дотягивается, но человек должен знать (аудит 16.08,
    # п.1): копии в iCloud, Time Machine, у других участников.
    beyond_reach: list[str] = dataclasses.field(default_factory=list)
    # Ключи, под которыми факты встречи лежат в памяти Чароита (brain :8100):
    # ключ графа (минутный у владельца минуты, посекундный у соседки) и сам
    # штамп, если отличается. /forget у brain есть с 23.08 (карточка №41).
    brain_keys: list[str] = dataclasses.field(default_factory=list)
    # Ключи, у которых на диске была улика отправки — отметка или долг в logs/brain_sent.
    # Снимается до удаления: apply стирает отметки раньше, чем зовёт /forget, а решать, нужен ли
    # человеку рецепт повтора, надо по факту отправки, а не по флагу записи (Opus I2 круга 1 №249)
    brain_sent: set[str] = dataclasses.field(default_factory=set)
    # Как план решил, чьи посекундные файлы минуты: человек проверяет довод
    # ДО необратимого удаления (критика DS r4 по #499)
    notes: list[str] = dataclasses.field(default_factory=list)
    # Удаляемые с копией в `.forget_backup` до первого удаления: досье ночи, чьё
    # тело человек мог править без следа (out1 Sonnet I1, Haiku C1, I4)
    copy_first: list[pathlib.Path] = dataclasses.field(default_factory=list)
    # apply отказал до первого удаления — код возврата 1 (out3 Haiku I1)
    refused: bool = False
    # Досягаемое, но не тронутое: следы под минутой встречи, чья минута не
    # доказана, и папки архива того же дня, чья принадлежность не доказана
    # вовсе (остаток дня, №398). Это не «не дотянется» — удалить их можно,
    # решает человек (Minor DS кругов 1 и 2 по PR #622).
    check: list[str] = dataclasses.field(default_factory=list)
    # Замок графа — тот же, что у ревизии и ночной сборки досье: каталог данных графа
    # (родитель снимков). Без него правка «забыть» между сверкой соседа и его записью
    # затиралась, и ссылка с полем `ревизия:` возвращалась (круг n841-opus-fix Sonnet C2).
    # Каталог замка → граф. Обычный план блокирует весь обнаруженный scope:
    # у графа без прежних действий мог появиться след до apply.
    lock_dirs: dict[pathlib.Path, pathlib.Path] = dataclasses.field(default_factory=dict)
    graph_scope: tuple[pathlib.Path, ...] | None = None
    graph_groups: dict[pathlib.Path, charoite_paths.GraphAddresses] = dataclasses.field(default_factory=dict)
    graph_errors: dict[pathlib.Path, str] = dataclasses.field(default_factory=dict)
    # Снимок `safe_write.stat_snapshot` файла правки, взятый до чтения: под замком
    # сверяем — сменился после плана (ревизия записала) — не затираем, ничего не делаем.
    # Байты, а не текст: `read_text` переводит CRLF, и сверка отказывала всегда
    # (n841-opus-fix2 Sonnet C1 = DS C2 = Haiku C1)
    snaps: dict[pathlib.Path, tuple[int, int] | None] = dataclasses.field(default_factory=dict)
    # Повторный обход под замками дополняет план новыми путями; старые снимки сохраняются.
    rescan: typing.Callable[[], Plan] | None = None
    data_root: pathlib.Path | None = None
    # Set only by the two-process confirmation protocol; legacy CLI stays compatible.
    expected_token: str | None = None
    confirmation_context: tuple[str, ...] = ()

    def describe(self) -> str:
        out = [f"Встреча {self.stamp}"]
        out += [f"  {line}" for line in self.notes]
        if not self.delete and not self.edit and not self.beyond_reach and not self.check:
            return out[0] + ": следов не найдено — забывать нечего"
        if self.delete:
            out.append(f"  удалить ({len(self.delete)}):")
            out += [f"    {p}" for p in self.delete]
        if self.edit:
            out.append(f"  поправить ({len(self.edit)}):")
            out += [f"    {p}" for p in self.edit]
        if self.beyond_reach:
            out.append("  не дотянется:")
            out += [f"    {line}" for line in self.beyond_reach]
        if self.check:
            out.append("  проверь сам (не тронуто):")
            out += [f"    {line}" for line in self.check]
        return "\n".join(out)


def confirmation_token(p: Plan, context: tuple[str, ...] = ()) -> str:
    """Fingerprint effects and target identities, including recursive directory contents.

    lstat never follows a final symlink (unlink removes the link). Ancestor identity
    and resolved paths detect retargeting. ctime also catches same-size writes with
    restored mtime; atime is deliberately excluded so preview reads are harmless.
    This is a stale-consent guard, not an authentication credential or a filesystem lock.
    """
    def state(path: pathlib.Path) -> list:
        st = path.lstat()  # unreadable/missing targets fail closed
        result = [str(path), str(path.parent.resolve()), st.st_dev, st.st_ino,
                  st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns]
        if stat.S_ISLNK(st.st_mode):
            result.append(os.readlink(path))
        elif stat.S_ISDIR(st.st_mode):
            result.append([state(child) for child in sorted(path.iterdir())])
        return result

    paths = sorted(set(p.delete) | set(p.edit) | set(p.copy_first))
    for path, seen in p.snaps.items():
        if safe_write.stat_snapshot(path) != seen:
            raise ValueError("файл сменился во время построения плана")
    # Parent timestamps change when unrelated files/locks appear, so bind only
    # their identities. This also detects replacing an ancestor with a symlink.
    ancestors = {parent for path in paths for parent in path.parents}
    ancestors.update(p.graph_scope or ())
    if p.data_root is not None:
        ancestors.add(p.data_root)
    identities = []
    for path in sorted(ancestors):
        try:
            st = path.lstat()
        except FileNotFoundError:
            identities.append([str(path), None])
        else:
            identities.append([str(path), st.st_dev, st.st_ino, st.st_mode,
                               os.readlink(path) if stat.S_ISLNK(st.st_mode) else None])
    payload = {
        "ancestors": identities,
        "version": 1, "context": context, "stamp": p.stamp,
        "root": str(p.data_root), "graphs": sorted(map(str, p.graph_scope or ())),
        "locks": sorted((str(k), str(v)) for k, v in p.lock_dirs.items()),
        "delete": sorted(map(str, p.delete)),
        "edit": sorted((str(k), v) for k, v in p.edit.items()),
        "copy": sorted(map(str, p.copy_first)),
        "brain": sorted(p.brain_keys), "sent": sorted(p.brain_sent),
        "notes": p.notes, "check": p.check, "beyond": p.beyond_reach,
        "errors": sorted((str(k), v) for k, v in p.graph_errors.items()),
        "states": [state(path) for path in paths],
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=True, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _check_confirmation(p: Plan, fresh: Plan) -> None:
    if p.expected_token is not None and confirmation_token(fresh, p.confirmation_context) != p.expected_token:
        raise ValueError("план или состояние файлов изменились — откройте «Забыть встречу…» заново")


def _link_re(stamps: str | list[str]) -> re.Pattern[str]:
    """`[[Встречи/<штамп>]]` и `[[Встречи/<штамп>|любой алиас]]` — под любым из
    ключей встречи: граф ссылается на неё ключом графа (минутой у владельца
    минуты), а узла, по которому ключ видно, может уже не быть (круг 2 DS
    по PR #622). Граница после штампа — `]]` или `|`: посекундная соседка той
    же минуты под минутный ключ не попадает."""
    keys = [stamps] if isinstance(stamps, str) else list(stamps)
    alt = "|".join(re.escape(k) for k in keys)
    # алиас — в одной строке: `[[…]]` через перевод строки Obsidian ссылкой не считает (Opus I1)
    return re.compile(rf"\[\[{MEETINGS_DIR}/(?:{alt})(?:\|[^\]\r\n]*)?\]\]")


def _forget_membership(text: str, keys: typing.Iterable[str],
                       snapshot: dossier.GraphSnapshot) -> str:
    """Снять встречу из обоих списков, включая канонические redirect-алиасы.

    Это отдельная правка шапки: штамп без wiki-ссылки не виден `cites`, а
    удаление Markdown-пункта блок-списка оставляло бы пустое значение поля.
    Разбор/запись списков остаётся у frontmatter, канонизация — у досье.
    """
    identities = set(keys)
    canonical = {dossier._canon(key, snapshot) for key in identities}
    identities |= canonical | {name for name in snapshot.redirects
                               if dossier._canon(name, snapshot) in canonical}
    for field in (dossier.COMPOSITION_FIELD, dossier.REJECTED_FIELD):
        names = frontmatter.list_field(text, field)
        kept = [name for name in names
                if dossier.member_name(name) not in identities]
        if kept != names:
            text = frontmatter.set_list_field(text, field, kept)
    return dossier.without_rejections(text, identities)


# Строка Markdown (CommonMark, Obsidian): конец — только `\r\n`, `\r` или `\n`, с
# разделителем; U+2028, `\x0b`, `\x0c`, `\x85` — внутри строки (out7 Haiku C1, DS I2)
_MD_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


def _graph_roots(graph: pathlib.Path | None) -> list[pathlib.Path]:
    """Граф из аргумента или все графы vault — встреча живёт в одном из них.

    Графы с «Встречами» И графы, где остался только архив: от встречи бывает
    жива одна папка архива (№248), а `or` терял такой граф, стоило любому
    другому иметь «Встречи» (Minor DS кругов 1 и 2 по PR #622)."""
    if graph is not None:
        return [graph]
    out = graphs.all_graphs(MEETINGS_DIR)
    return out + [g for g in graphs.all_graphs(ARCHIVE_DIR) if g not in out]


# Суффикс коллизии «-N» — часть штампа: «2026-08-21_125812-1» — другая встреча,
# не «…125812» (круг-1 по PR #388, Codex).
# Время — четыре или шесть цифр, как у meeting_stamp: извлечение и фильтр `stamps()` одной
# грамматикой, иначе пятизначное имя извлекалось бы и тут же отбрасывалось (Minor DS, круг 2 по PR #635).
_STAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2}_\d{4}(?:\d{2})?(?:-\d+)?)(?![\d-])")
STATUS_DIR = pathlib.Path("logs") / "meeting-status"
# Журналы одной встречи в logs/ — виды реестра charoite_paths.LOG_KINDS: каждый ищется
# штампом своего правила (minute / stem / graph_key, №514).
MEETING_LOGS = tuple(e for e in charoite_paths.LOG_KINDS.values() if e.role == "meeting")


def _with_stamp(directory: pathlib.Path, stamp: str, *, prefix: str = "",
                suffix: str = "") -> list[pathlib.Path]:
    """Файлы этой встречи с границей штампа — правило живёт в meeting_stamp."""
    return meeting_stamp.files_with_stamp(directory, stamp, prefix=prefix,
                                          suffix=suffix)


_QUARANTINE_TIME_RE = re.compile(r"-\d{6,12}$")   # «-HHMMSS» или «-HHMMSSffffff»


def _quarantine_of(name: str, stamp: str) -> bool:
    """Каталог карантина `<стем>-<время>` принадлежит встрече штампа.

    `2026-07-15_1400-…` и `2026-07-15_1400_тема-…` — да; `2026-07-15_140030-…`
    (посекундная сестра той же минуты) — нет: после штампа стоит цифра.
    Суффикс времени проверяется именно как суффикс: дефис внутри темы —
    не разделитель (круг-5 по PR #381), а штамп должен быть полным.
    """
    if not _STAMP_RE.fullmatch(stamp) or not name.startswith(stamp):
        return False
    rest = name[len(stamp):]
    if rest[:1].isdigit() or not _QUARANTINE_TIME_RE.search(rest):
        return False
    return rest.startswith("-") or rest.startswith("_")


def _status_keys(statuses: list[pathlib.Path]) -> list[tuple[pathlib.Path, str]]:
    """Статус → его `key` (штамп исходного файла стенограммы), одно чтение на план.
    Нечитаемый или не-словарь — пустой ключ: статус всё равно уходит по имени."""
    import json
    out = []
    for sf in statuses:
        try:
            data = json.loads(sf.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        out.append((sf, str(data.get("key") or "") if isinstance(data, dict) else ""))
    return out


def _status_files(status_dir: pathlib.Path, stamp: str) -> list[pathlib.Path]:
    """Статусы конвейера этой встречи.

    Файл статуса назван по ЖИВОЙ стенограмме — с секундами
    (`2026-08-03_113012.json`), а штамп встречи после наката темы минутный
    (`2026-08-03_1130`): по одному имени с границей штампа такой файл не
    найти. Поэтому второй признак — `transcript_path` внутри: чей файл
    стенограммы он описывает (найдено тестом rename при переносе правила
    границы в meeting_stamp, 16.08).
    """
    if not status_dir.is_dir():
        return []
    import json
    from meeting_processing import find_final_transcript
    found = set(_with_stamp(status_dir, stamp, suffix=".json"))
    records: list[tuple[pathlib.Path, pathlib.Path]] = []       # (статус, сырой путь)
    for f in status_dir.glob("*.json"):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue                     # не-словарь — мусор, не повод ронять forget (luna r3)
        tp = str(data.get("transcript_path") or "")
        if tp:
            records.append((f, pathlib.Path(tp)))
    # 1) по сырому имени — как и раньше
    for f, raw in records:
        if f not in found and meeting_stamp.belongs(raw.name, stamp):
            found.add(f)
    # 2) по тому, куда мёртвый путь резолвится сегодня: после retitle статус мог
    # остаться с голым посекундным путём (окно до следующей записи), а минутная
    # граница его не видит (luna r3). Но резолв мёртвого пути соседки падает на
    # файл владельца минуты — принимаем совпадение, только если этот файл ещё не
    # заявлен статусом, найденным по имени (DS r4).
    claimed: set[pathlib.Path] = set()
    for f, raw in records:
        if f in found:
            try:
                claimed.add(find_final_transcript(raw))
            except OSError:
                continue
    for f, raw in records:
        if f in found or raw.is_file():
            continue
        try:
            current = find_final_transcript(raw)
        except OSError:
            continue                     # демон переименовывает файл под ногами (DS r4)
        if current not in claimed and meeting_stamp.belongs(current.name, stamp):
            found.add(f)
    return sorted(found)


def stamps(root: pathlib.Path, graph: pathlib.Path | None = None) -> list[str]:
    """Штампы всех известных встреч: по стенограммам, узлам графа и
    манифестам папок архива.

    Смотреть только в transcripts/ мало: стенограмму могли удалить руками, а
    архив и узел остались — именно их человек и хочет убрать.
    """
    found: set[str] = set()
    for p in (root / "transcripts").glob("*.md"):
        # Срез в 15 знаков резал штампы с секундами (`_140030` → `_1400`):
        # такие файлы реальны, и «забыть» тогда искал не ту встречу.
        m = _STAMP_RE.match(p.stem)
        found.add(m.group(1) if m else p.stem)
    for g in _graph_roots(graph):
        for p in (g / MEETINGS_DIR).glob("*.md"):
            if not p.name.startswith("_"):
                found.add(p.stem)
        # Папка архива бывает последним следом встречи (№248). Штамп — только
        # из манифеста: время в имени папки не всегда есть, а достроенный по
        # нему штамп мог бы назвать соседку по минуте. Папку без манифеста
        # выдача по штампу не видит: её забирает план встречи того же дня
        # (_archive_folders), если она там единственная, а иначе её называет
        # отчёт остатка дня (day_remainder, №398).
        found.update(owner for _, owner in _manifest_folders(g / ARCHIVE_DIR))
    return sorted(s for s in found if meeting_stamp.is_stamp(s))


def resolve(target: str, root: pathlib.Path,
            graph: pathlib.Path | None = None) -> list[str]:
    """Дата или штамп → список штампов встреч. Пусто — такой встречи нет."""
    target = target.strip().rstrip("/")
    known = stamps(root, graph)
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", target):
        return [s for s in known if s.startswith(target)]
    return [s for s in known if s == target]


_DAY_FOLDER_RE = re.compile(
    r"^(?P<day>\d{4}-\d{2}-\d{2})(?:"
    r" (?P<hm>\d{2}-\d{2}(?:-\d{2})?(?:-\d+)?)"      # «2026-07-15 14-00[-30][-1] — Тема»
    r"|_(?P<raw>\d{4}(?:\d{2})?(?:-\d+)?)"          # «2026-07-15_1400[30][-1] — Тема»
    r")?(?P<tail>[ \t]+—[ \t]+|\Z)?")                # пробелы вокруг тире — любые


class DayFolder(typing.NamedTuple):
    """Папка архива с префиксом даты: время в нормальном виде («14-00»,
    «14-00-30», «14-00-30-1»; None — времени нет) и почему имя не по правилам
    конвейера (None — по правилам: «дата[ время] — тема»)."""

    path: pathlib.Path
    when: str | None
    odd: str | None


def _day_grid(arch: pathlib.Path, day: str) -> list[DayFolder]:
    """ВСЕ папки архива этого дня — одна сетка на план и на отчёт остатка.

    Конвейер пишет имена только с « — » (meeting_archive, import_meeting), и
    план берёт только такие: в имени без темы время могло прийти откуда
    угодно, по нему удалять нельзя. Но и молчать о такой папке нельзя —
    это папка встречи, рукотворная или нет, и «забыть», её не назвав, —
    утечка (№398). Поэтому сетка видит любую папку с префиксом даты, а
    `odd` говорит, почему по её имени штамп не выводится. Один разбор на все
    форматы: две правки подряд с перечислением форматов по месту дали два
    Critical подряд (круг-1 и круг-2 по PR #388) — правило одно."""
    out = []
    for d in (sorted(arch.iterdir()) if arch.is_dir() else ()):
        if not d.is_dir():
            continue                    # скрытые отсекает сам регэксп: имя — с даты
        m = _DAY_FOLDER_RE.match(d.name)
        if not m or m.group("day") != day:
            continue
        if m.group("hm"):
            when: str | None = m.group("hm")
        elif m.group("raw"):
            when = meeting_stamp.archive_time(f"{day}_{m.group('raw')}")
        else:
            when = None
        tail = m.group("tail")
        if tail is None:
            # «2026-07-15_1400_тема», «2026-07-15 заметки»: после даты не время
            # или после времени не тире — время из такого имени не читается
            out.append(DayFolder(d, None, "имя не по правилам конвейера: после даты нет « — »"))
        elif not tail:
            out.append(DayFolder(d, when, "имя без « — тема»: так конвейер папки не называет"))
        else:
            out.append(DayFolder(d, when, None))
    return out


def _day_folders(arch: pathlib.Path, day: str) -> list[tuple[pathlib.Path, str | None]]:
    """Папки дня, названные по правилам конвейера, с их временем; None — папка
    без времени («дата — тема»). Остальное из сетки называет отчёт остатка."""
    return [(f.path, f.when) for f in _day_grid(arch, day) if f.odd is None]


def _manifest_folders(arch: pathlib.Path) -> list[tuple[pathlib.Path, str]]:
    """Папки архива с манифестом и их meeting_id — при любом имени папки.

    Одно правило на выдачу по штампу (stamps) и на план (_archive_folders):
    штамп, найденный по манифесту папки, обязан и забирать эту папку, даже
    если её переименовали руками или день в имени другой, — иначе «Забыть»
    находит встречу и удаляет ноль файлов (круг-1 по PR #622)."""
    out = []
    for d in (sorted(arch.iterdir()) if arch.is_dir() else ()):
        if d.name.startswith("."):
            continue
        owner = meeting_archive_id(d)       # у файла манифеста нет — None
        if isinstance(owner, str):          # в битом манифесте бывает что угодно
            out.append((d, owner))
    return out


def _manifests(arch: pathlib.Path,
               cache: dict[pathlib.Path, list[tuple[pathlib.Path, str]]] | None
               ) -> list[tuple[pathlib.Path, str]]:
    """_manifest_folders с памятью на один план: план зовёт _archive_folders
    по каждому ключу и в каждом прогоне снимков и карантина, а архив в
    iCloud — это докачка файла на каждое чтение манифеста (круг DeepSeek по
    PR #622)."""
    if cache is None:
        return _manifest_folders(arch)
    if arch not in cache:
        cache[arch] = _manifest_folders(arch)
    return cache[arch]


def _manifest_line_matches(line: str, manifest: pathlib.Path, rels: list[str],
                           p: Plan, number: int) -> bool:
    """Путь записи — сама встреча или файл внутри неё, с границей папки (№852).

    TSV: первое поле или известная запись гонки dedup; JSONL: `file`.
    Остальные поля могут упоминать соседние встречи и не задают владельца строки.
    Неразобранную запись сохраняем, называя файл и строку без её содержимого.
    """
    line = line.removesuffix("\n").removesuffix("\r")
    if not line.strip():
        path = None
    elif manifest.suffix == ".jsonl":
        try:
            record = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            record = None
        path = record.get("file") if isinstance(record, dict) else None
    elif line.startswith("#"):
        prefix = "# оставлена: "
        suffix = " — изменилась во время переноса, резерв выше лишний"
        # Тире входит и в имя встречи: снимаем только известную обёртку писателя.
        path = (line[len(prefix):-len(suffix)]
                if line.startswith(prefix) and line.endswith(suffix) else None)
    else:
        path = line.split("\t", 1)[0] if "\t" in line else None
    if not isinstance(path, str) or not path:
        if line.strip():
            p.notes.append(f"строка манифеста оставлена — путь не разобран: {manifest}:{number}")
        path = ""
    return bool(path) and any(path == rel or path.startswith(rel + "/") for rel in rels)


def _archive_folders(g: pathlib.Path, stamp: str,
                     manifests: dict[pathlib.Path, list[tuple[pathlib.Path, str]]] | None = None
                     ) -> list[pathlib.Path]:
    """Папки архива этой встречи.

    Время сравнивается целиком и в нормальном виде для всех трёх форматов
    имени: минутный ключ не забирает папку посекундной соседки («14-00-12»),
    суффикс «-N» — отдельная встреча. Папка с манифестом чужой встречи
    (meeting_id другой) — не наша. Папка без времени («дата — тема») —
    только когда сомнений нет: она единственная за день.
    """
    arch = g / ARCHIVE_DIR
    if not arch.is_dir():
        return []
    day = stamp[:10]
    mine_time = meeting_stamp.archive_time(stamp)
    folders = _day_folders(arch, day)
    out = []
    for d, when in folders:
        owner = meeting_archive_id(d)
        if owner == stamp:            # манифест называет нас — формат имени не важен
            out.append(d)
            continue
        if when != mine_time or owner is not None:
            continue                  # другое время или чужая встреча по манифесту
        out.append(d)
    # Манифест, названный нами, в папке с именем не по формату дня
    out += [d for d, owner in _manifests(arch, manifests) if owner == stamp and d not in out]
    if out:
        return out
    if len(folders) == 1 and folders[0][1] is None:
        # Единственная папка без времени — наша, если манифест не говорит
        # обратного (круг-3 по PR #388, Codex).
        owner = meeting_archive_id(folders[0][0])
        if owner is None or owner == stamp:
            return [folders[0][0]]
    return []


def meeting_archive_id(folder: pathlib.Path) -> str | None:
    """meeting_id из манифеста папки архива; None — манифеста нет или бит."""
    try:
        return json.loads((folder / "meeting.meta.json").read_text(encoding="utf-8")).get("meeting_id")
    except (OSError, ValueError, AttributeError):
        return None


MANIFEST_NONE, MANIFEST_BROKEN, MANIFEST_FOREIGN, MANIFEST_OURS = "нет", "битый", "чужой", "наш"


def manifest_verdict(folder: pathlib.Path, stamp: str) -> str:
    """Диагноз манифеста папки для встречи `stamp`: нет / битый / чужой / наш.

    meeting_archive_id отвечает «чья папка» и на отсутствие, и на порчу
    говорит одно None. Для отчёта это разные вещи: папка без манифеста —
    рукотворная или старая, а битый манифест — сломанная запись конвейера,
    и человеку, решающему, удалять ли её руками, нужна именно причина (№398).
    Чужой — только исправный: meeting_id — штамп встречи и не наш. Строка, которая
    не штамп, встречу не называет: такую папку не заберёт ни один вход инструмента,
    и отчёт обязан её назвать (Critical DeepSeek по PR #635)."""
    try:
        text = (folder / "meeting.meta.json").read_text(encoding="utf-8")
    except FileNotFoundError:
        return MANIFEST_NONE
    except (OSError, ValueError):       # не читается, не UTF-8
        return MANIFEST_BROKEN
    try:
        data = json.loads(text)
    except ValueError:
        return MANIFEST_BROKEN
    owner = data.get("meeting_id") if isinstance(data, dict) else None
    if not meeting_stamp.is_stamp(owner):
        return MANIFEST_BROKEN
    return MANIFEST_OURS if owner == stamp else MANIFEST_FOREIGN


_WHY_MANIFEST = {
    MANIFEST_NONE: "манифеста нет",
    MANIFEST_BROKEN: "манифест битый (не читается, не JSON или meeting_id не штамп встречи)",
    MANIFEST_OURS: "манифест называет эту встречу",
}


def day_remainder(day: str, roots: list[pathlib.Path], stamp: str = "",
                  gone: typing.Collection[pathlib.Path] = (),
                  named: set[pathlib.Path] | None = None) -> list[str]:
    """Папки дня, которые «забыть» не удалит и которые не принадлежат другой
    встрече по исправному манифесту, — строки «путь — почему не удаляется».

    Остаток = сетка дня минус `gone` (что удаляет план) минус папки с
    исправным манифестом другой встречи: та — другая встреча, а не остаток.
    Остальное — принадлежность не доказана, решает человек (№398).
    `named` — папки, уже названные в этом прогоне: при цели-дате план идёт по
    каждой встрече дня, а папку называем один раз (Minor DeepSeek по PR #635);
    названные сейчас в него дописываются."""
    gone = {q.resolve() for q in gone}
    out = []
    for g in roots:
        for f in _day_grid(g / ARCHIVE_DIR, day):
            where = f.path.resolve()
            if where in gone or (named is not None and where in named):
                continue
            verdict = manifest_verdict(f.path, stamp)
            if verdict == MANIFEST_FOREIGN:
                continue
            why = [f.odd] if f.odd else []
            if f.when:
                why.append(f"время в имени {f.when}")
            elif f.odd is None:
                why.append("времени в имени нет")
            why.append(_WHY_MANIFEST[verdict])
            # «наш» сюда доходит, только если план перестал забирать папку по
            # манифесту, — это не «не доказано», а расхождение плана (Minor DS по PR #635)
            tail = "план её не удаляет, проверь" if verdict == MANIFEST_OURS else "чья папка, не доказано"
            out.append(f"{f.path} — {'; '.join(why)}: {tail}")
            if named is not None:
                named.add(where)
    return out


class _Ownership:
    """Какие штампы — этой встречи: сам `stamp`, а для минутного ключа — и
    посекундные штампы его минуты, если под ними нет ДРУГОЙ встречи.

    Приложение зовёт «забыть» минутным ключом, а демон и импорт именуют
    файлы посекундно: записи владельца минуты лежат как `<минутаСС>_mic.wav`,
    копия импорта — с посекундным штампом в сайдкаре (Critical DS r1 по
    #499). Но та же минута — штатное место соседки (демон после краха
    поднимается через две секунды), и «нет заметки в графе» её не отличает:
    заметка появляется после стопа, а файлы — раньше (Critical DS r2,
    Important GLM r2). Поэтому сначала ищется ТОЧНАЯ секунда владельца
    минуты — не угадыванием, а из уже существующих источников конвейера:
    ключ `stamp` прямого сайдкара минутно названного главного файла
    (live_sidecar.exact_stamp — слово демона), строка «Стенограмма:» заметки
    `Встречи/<минута>.md` (meeting_stamp.note_transcript_stamp — по ней же
    note_is_ours решает владение), а до наката темы, когда главный файл ещё
    голый посекундный, — правило graph_key: самый ранний голый посекундный
    без собственной заметки (Critical DS r3). Любая другая секунда минуты —
    наша, только если под ней нет ни главного файла стенограммы (голый —
    тоже улика: соседка до наката темы и остаток прерванного переименования
    по именам неразличимы, а удалять чужое нельзя), ни заметки в графе, ни
    незаконченной записи (`.pcm`, `.wav.part` — соседка пишется прямо сейчас
    или ждёт восстановления, Critical GLM r3), а копия импорта без единого
    следа в transcripts/ и recordings/ — ничья, не решить (критика GLM r3).
    Спорное остаётся на диске и называется вслух (`foreign`: штамп → почему).
    """

    def __init__(self, stamp: str, root: pathlib.Path, graph: pathlib.Path | None):
        self.stamp = stamp
        self.minute = meeting_stamp.minute_of(stamp) == stamp
        self.tdir = root / "transcripts"
        self.rec = root / "recordings"
        self.graph = graph
        self.foreign: dict[str, str] = {}
        self.unsure: str | None = None       # заметку минуты не прочитать — владение не решить
        self.how: str = ""                   # чем доказано владение точной секундой
        # точная секунда — слово конвейера (сайдкар, строка «Стенограмма:»),
        # а не порядок файлов в transcripts/ (правило graph_key)
        self.by_word = False
        self.passport: dict[str, str] = {}   # штамп → файл-копия, по которому он признан своим
        self.exact: str | None = self._exact() if self.minute else None

    def _own_note(self, s: str) -> bool:
        return self.graph is not None and (self.graph / "Встречи" / f"{s}.md").is_file()

    def _note_stamp(self) -> str | None:
        """Секунда из строки «Стенограмма:» заметки минуты — только своей минуты."""
        if self.graph is None:
            return None
        note = self.graph / "Встречи" / f"{self.stamp}.md"
        if not note.is_file():
            return None
        try:
            its = meeting_stamp.note_transcript_stamp(note.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            # Не «строки нет», а «не решить»: iCloud-заминка не должна отдавать
            # владение самому раннему файлу вопреки заметке (DS r4 M1); битая
            # кодировка (UnicodeDecodeError — ValueError) — то же «не решить»,
            # а не трейсбек на кнопке «Забыть» (GLM r5 M1)
            self.unsure = f"заметку минуты не прочитать ({e.__class__.__name__}) — владение не решить"
            return None
        if its and its != self.stamp and meeting_stamp.minute_of(its) == self.stamp:
            return its
        return None

    def _bare_mains(self) -> list[str]:
        """Голые посекундные главные файлы минуты — кандидаты во владельцы до
        наката темы; порядок — по штампу, самый ранний первый."""
        if not self.tdir.is_dir():
            return []
        out = []
        for f in self.tdir.glob(f"{self.stamp}*.md"):
            s = meeting_stamp.stamp_of(f.stem)
            if s and s == f.stem and s != self.stamp and meeting_stamp.minute_of(s) == self.stamp:
                out.append(s)
        return sorted(out)

    def _exact(self) -> str | None:
        live = live_sidecar.minute_owner(self.tdir, self.stamp) if self.tdir.is_dir() else None
        if live is not None:
            # минута уже названа темой: голые посекундные рядом — соседки или
            # остатки (правило graph_key), владельца выдаёт только сайдкар
            # или заметка
            exact = live_sidecar.exact_stamp(live)
            if exact:
                self.how = f"по сайдкару {live.name}"
                self.by_word = True
                return exact
            its = self._note_stamp()
            if its:
                self.how = "по строке «Стенограмма:» заметки минуты"
                self.by_word = True
            return its
        its = self._note_stamp()
        if its:
            self.how = "по строке «Стенограмма:» заметки минуты"
            self.by_word = True
            return its
        if self.unsure:
            return None
        bare = [s for s in self._bare_mains() if not self._own_note(s)]
        if bare:
            self.how = "самый ранний голый посекундный файл минуты (правило graph_key)"
        return bare[0] if bare else None

    def owns(self, s: str, *, traced: bool = True) -> bool:
        """`traced` — штамп виден в transcripts/, recordings/ или .prev; копия
        импорта без следа решается только по точной секунде."""
        if s == self.stamp or (self.exact is not None and s == self.exact):
            return True
        if not self.minute or meeting_stamp.minute_of(s) != self.stamp:
            return False
        why = self._foreign_reason(s, traced)
        if why:
            self.foreign.setdefault(s, why)
            return False
        return True

    def _foreign_reason(self, s: str, traced: bool) -> str | None:
        if self.unsure:                  # заметку минуты не прочитать — всё посекундное замораживаем
            return self.unsure
        if live_sidecar.main_with_key(self.tdir, s) is not None or self._own_note(s):
            return ("под ним своя стенограмма или заметка — соседка (крэш-рестарт в ту же "
                    "минуту) или остаток прерванного переименования")
        if any(meeting_stamp.recording_unfinished(f.name)
               for f in meeting_stamp.files_with_stamp(self.rec, s)):
            return "под ним идёт запись или ждёт восстановления"
        if not traced:
            return "в transcripts/ и recordings/ следа нет — чья это копия, не решить"
        # Паспорт владельца до наката темы — копии его же стенограммы под
        # старым именем (`<s>_live.md`, `.prev/<s>.md`): ретитл переименовал
        # источник, копии остались. Копия write_final всегда несёт шапку
        # «# Встреча …» — файл без неё (чужая заметка, случайно названная
        # штампом) паспортом не считается (критика GLM r5). Одна запись без
        # стенограммы и заметки — не паспорт: у соседки она есть раньше
        # стенограммы (DS r4 I1); её удалит ретеншн, а план говорит вслух.
        for f in (meeting_stamp.files_with_stamp(self.tdir, s, suffix=".md")
                  + meeting_stamp.files_with_stamp(self.tdir / ".prev", s)):
            if meeting_stamp.first_line(f).startswith("# Встреча "):
                self.passport[s] = f.name
                return None
        return "под ним только запись без стенограммы и заметки — чья, не решить; аудио удалит ретеншн"


def plan(stamp: str, root: pathlib.Path,
         graph: pathlib.Path | None = None, keep_graph: bool = False,
         import_folder: pathlib.Path | None = None,
         day_named: set[pathlib.Path] | None = None, *,
         _graphs: tuple[pathlib.Path, ...] | None = None) -> Plan:
    """Собрать план: что удалить, что переписать. Ничего не меняет.

    `import_folder` — папка импорта приложения: копия аудио в её `done/` и
    сайдкар знают штамп встречи и обязаны уйти вместе с ней, иначе голоса
    участников переживают «забыть» до import_keep_days (аудит GLM 05.09).
    Путь знает только приложение — без него об этом говорим вслух.
    `day_named` — папки остатка дня, уже названные планом другой встречи этого
    прогона (day_remainder); план дописывает в него свои.
    """
    roots = tuple(_graph_roots(graph)) if _graphs is None else _graphs
    p = Plan(stamp=stamp, data_root=root, graph_scope=None if keep_graph else roots)
    named_before = set(day_named) if day_named is not None else None

    def rescan() -> Plan:
        if any(g not in roots for g in _graph_roots(graph)):
            raise OSError("появился другой граф — запустите снова")
        return plan(stamp, root, graph, keep_graph, import_folder,
                    set(named_before) if named_before is not None else None, _graphs=roots)

    p.rescan = rescan

    # Приложение зовёт «забыть» минутным ключом, а демон и импорт именуют
    # файлы посекундно: правило владения — в _Ownership (Critical DS r1 и r2
    # по #499).
    own = _Ownership(stamp, root, graph)
    seen: set[str] = set()
    for folder in (root / "transcripts", root / "recordings", root / "transcripts" / ".prev"):
        for f in (folder.iterdir() if folder.is_dir() else ()):
            s = meeting_stamp.stamp_prefix(f.name)
            if s:
                seen.add(s)
    # Минута посекундной цели — наш ключ графа, только если точная секунда
    # её владельца — мы, и это слово конвейера (сайдкар, строка
    # «Стенограмма:»), а не порядок файлов: note_is_ours без своего файла в
    # transcripts/ признавал переименованным владельцем соседку, от которой
    # осталась папка архива (круг-2 по PR #622), а правило graph_key читает
    # transcripts/, которые «забыть» удаляет (№248). Решение одно на весь
    # план: файлы в transcripts/ и «Документации», узел, папки архива,
    # снимки, отметка brain_sent (круг DeepSeek по PR #622).
    minute = meeting_stamp.minute_of(stamp)
    minute_owners = ([_Ownership(minute, root, g) for g in (roots or [None])]
                     if minute != stamp else [])
    minute_ours = any(o.exact == stamp and o.by_word for o in minute_owners)
    minute_foreign = any(o.exact not in (None, stamp) for o in minute_owners)
    keys = [stamp] + ([minute] if minute_ours else [])
    owned = keys + [s for s in sorted(seen) if s not in keys and own.owns(s)]
    if own.exact:
        p.notes.append(f"владелец минуты — секунда {own.exact}: {own.how}")
    elif own.unsure:
        p.notes.append(f"посекундные файлы минуты не тронуты: {own.unsure}")
    if own.passport:
        p.notes.append("свои по копиям стенограммы под старым именем: "
                       + ", ".join(f"{s} ({name})" for s, name in sorted(own.passport.items())))

    for folder in ("transcripts", "recordings"):
        for s in owned:
            p.delete += _with_stamp(root / folder, s)
    # версия до пересборки (transcripts/.prev/<имя>) — тот же текст встречи:
    # скрытая папка не обходится глобом, забыть обязаны и её (GLM r1 по #456).
    # Копия названа именем файла НА МОМЕНТ пересборки: до наката темы — голый
    # посекундный штамп, который минутный глоб с границей не видит (DS r2);
    # поэтому — по каждому своему штампу (GLM r2 по #499), по именам
    # удаляемых стенограмм и по ключам статусов (там лежит штамп исходного
    # файла).
    prev_dir = root / "transcripts" / ".prev"
    for s in owned:
        p.delete += [f for f in _with_stamp(prev_dir, s) if f not in p.delete]
    if prev_dir.is_dir():
        names = {f.name for f in p.delete if f.parent == root / "transcripts"}
        p.delete += [f for f in prev_dir.iterdir() if f.name in names and f not in p.delete]
    # Сайдкар live.json переехавшей встречи минутный глоб выше уносит сам.
    # Сайдкар под посекундным именем (встречи до 0.69.1) — только тот, чей
    # владелец по штампу (live_sidecar.owner_of) уходит вместе с ней:
    # «единственный в минуте — мой» удалял сайдкар живой соседки (DS r3 по
    # #489), а без уборки сирота с именами участников переживала «забыть»
    # (GLM r3).
    tdir = root / "transcripts"
    if tdir.is_dir():
        gone = {f for f in p.delete if f.parent == tdir}
        minute = meeting_stamp.minute_of(stamp)
        for sc in tdir.glob("*.md.live.json"):
            if sc in p.delete:
                continue
            owner = live_sidecar.owner_of(sc)
            sc_stem = sc.name[:-len(".md.live.json")]
            parts = meeting_stamp.decompose(sc_stem)
            base = meeting_stamp.stamp_of(sc_stem) or (parts[0] if parts else None)
            # Свой — уходит; бесхозный ПОСЕКУНДНЫЙ сайдкар этой минуты —
            # мёртвый след (живая встреча в минуте всегда даёт владельца),
            # имена участников не должны его переживать (advisory DS r5).
            # Имена с темой без файла — владельца минуты, их решает owner_of
            # (Important DS r6).
            orphan = owner is None and base and base != meeting_stamp.minute_of(base) \
                and meeting_stamp.minute_of(base) == minute
            if owner in gone or orphan:
                p.delete.append(sc)

    # Копия импорта: done/<файл> и .<файл>.imported.json со штампом встречи
    gone_stamps = {meeting_stamp.stamp_of(f.stem) for f in p.delete
                   if f.parent == root / "transcripts"} - {None}
    gone_stamps.update(owned)
    named: set[str] = set()      # чужие штампы, уже названные в блоке импорта
    done_dir = pathlib.Path(import_folder).expanduser() / "done" if import_folder else None
    if done_dir is not None and done_dir.is_dir():
        minute = meeting_stamp.minute_of(stamp)
        for sc in sorted(done_dir.glob(".*.imported.json")):
            try:
                meta = json.loads(sc.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            sc_stamp = meta.get("stamp")
            if not isinstance(sc_stamp, str):
                continue
            # Копия с посекундным штампом нашей минуты — по тому же правилу
            # владения, что стенограммы и записи выше (Important GLM r2 по #499:
            # критерий один и только для минутной цели); без следа на диске —
            # только по точной секунде
            if not (sc_stamp in gone_stamps or own.owns(sc_stamp, traced=sc_stamp in seen)):
                if meeting_stamp.minute_of(sc_stamp) == minute:
                    # Та же минута, но не эта встреча — не трогаем, говорим вслух (GLM r1)
                    why = own.foreign.get(sc_stamp, "не эта встреча")
                    named.add(sc_stamp)
                    # досягаемое, но решает человек — как совет по соседке (DS M1 круга 3 по #622)
                    p.check.append(f"в папке импорта лежит копия с штампом {sc_stamp}: "
                                   f"та же минута, но {why}; забыть отдельно по штампу "
                                   f"{sc_stamp}: {sc.name[1:-len('.imported.json')]}")
                continue
            owner = done_dir / sc.name[1:-len(".imported.json")]
            if owner.is_file() and owner not in p.delete:
                p.delete.append(owner)
            if sc not in p.delete:
                p.delete.append(sc)
    elif import_folder is None:
        p.beyond_reach.append("копия исходника в папке импорта (done/), если встреча "
                              "импортирована: путь знает приложение (--import-folder); "
                              "без него её удалит ретеншн import_keep_days")
    for s, why in own.foreign.items():
        if s in seen and s not in named:      # один голос на соседку (GLM/DS r3)
            p.check.append(f"файлы с посекундным штампом {s} той же минуты: {why}; "
                           f"забыть отдельно по штампу {s}")

    # Журналы встречи: имена участников, куски цитат, тема в именах файлов и
    # stderr CLI — «забыть» обязано дойти до них, иначе содержимое встречи
    # переживает саму встречу (аудиты 0.46.0 и 16.08). Каждый вид ищется тем
    # штампом правила своего вида (charoite_paths.LOG_KINDS, №514): одно правило
    # на все виды оставляло журналы повтора и восстановления, названные полным
    # стемом, при минутном ключе приложения (круги 1–3 по №514).
    logs = root / charoite_paths.LOGS_DIR
    # Статусы конвейера этой встречи (logs/meeting-status/<живой стем>.json) —
    # имена, которые встреча носила: файл назван живой стенограммой, `key` —
    # штампом исходного файла. После краха демона секунды нет в сайдкаре, записи
    # живут два дня, а журнал восстановления назван этой секундой — без статусов
    # он переживал «забыть» минутным ключом (выходной круг 1 по №514, I1).
    statuses = _status_files(root / STATUS_DIR, stamp)
    status_keys = _status_keys(statuses)
    worn = [s for sf, key in status_keys
            for s in (meeting_stamp.stamp_of(sf.stem), meeting_stamp.stamp_of(key)) if s]
    # Доказанные за встречей штампы: ключ, свои посекундные файлы, точная
    # секунда владельца минуты из сайдкара — даже когда файлов под ней уже нет
    # (ретеншн записей), а журнал повтора назван ею (круг 3 по №514, I2), — и
    # имена из её статусов.
    proven = owned + ([own.exact] if own.exact else []) + worn
    # Минута — ключ графа посекундной встречи только по положительной улике:
    # точная секунда владельца минуты — мы. «Не доказано чужая» — не «наша»:
    # при минутном владельце с темой graph_key отдаёт соседке секунды, и
    # журнал ревизии минуты — его (круг 3 по №514, I1).
    minute_mine = any(o.exact == stamp for o in minute_owners)
    by_rule = {"minute": [minute], "stem": proven,
               "graph_key": proven + ([minute] if minute_mine else [])}
    # общие журналы и замки — не журналы одной встречи: построчная вычистка
    # общего журнала графовых решений — №527
    for entry in MEETING_LOGS:
        for s in dict.fromkeys(by_rule[entry.rule]):
            for suffix in entry.suffixes:
                p.delete += _with_stamp(logs, s, prefix=entry.stem, suffix=suffix)
    if minute != stamp and not minute_mine and not minute_foreign:
        review = charoite_paths.LOG_KINDS["cloud_review"]
        for f in _with_stamp(logs, minute, prefix=review.stem, suffix=review.suffixes[0]):
            p.check.append(f"{f.name}: журнал облачной ревизии минуты {minute}, владелец "
                           "минуты не определён — не тронут")
    # Отметка «факты встречи отправлены в память Чароита» (graph_updater):
    # без неё повторный разбор той же встречи после забывания молчал бы.
    # Отметка «факты отправлены» (logs/brain_sent/<ключ графа>.txt) и сами
    # факты в памяти-компаньоне (brain :8100) — по ключу графа, который
    # станет известен ниже, по узлу встречи; минутная отметка соседки той
    # же минуты — не наша (карточка №39).
    p.brain_keys = [stamp]
    manifests: dict[pathlib.Path, list[tuple[pathlib.Path, str]]] = {}   # одно чтение архива на план
    # Статус конвейера (logs/meeting-status/<стенограмма>.json): путь к
    # стенограмме — с темой в имени, этап, текст ошибки; его же читает
    # список «Недавние встречи». Чистится сам через 14 дней, но «забыть»
    # обязано дойти сразу (второе мнение по #324–#328, 16.08).
    p.delete += statuses
    if prev_dir.is_dir():
        for _sf, key in status_keys:
            if key:
                p.delete += [f for f in _with_stamp(prev_dir, key) if f not in p.delete]

    if keep_graph:
        p.brain_keys = []          # граф остаётся — остаётся и память о встрече
        return p

    node_seen = False                # узел цели нашёлся: минута либо наша, либо доказанно чужая
    for g in roots:
        try:
            group = graphs.mutation_addresses(g, root=root)
        except (OSError, ValueError) as e:
            # Planning stays read-only, including missing graphs. Applying such
            # a graph scope cannot silently fall back to a lexical lock.
            p.graph_errors[g] = str(e)
            backup_bases = (charoite_paths.legacy_graph_backups(g, root=root).parent,)
        else:
            p.graph_groups[g] = group
            backup_bases = group.lock_dirs
        for base in backup_bases:
            p.lock_dirs[base] = g
        if g in p.graph_groups:
            g = p.graph_groups[g].graph
        # Узел — по ключу графа: у второй встречи той же минуты он посекундный,
        # у первой минутный; минутную заметку берём только если она наша
        # (meeting_stamp.find_note, карточка №39).
        node = meeting_stamp.find_note(g, stamp, root / "transcripts")
        if node is not None and node.stem not in keys:
            node = None                 # минутный узел, владение минутой не доказано
        # Ссылки — по всем ключам встречи, а не по узлу: узла в этом графе может
        # не быть, а строки Ядер и досье ссылаются ключом графа (минутой),
        # и с одним посекундным штампом они переживали «забыть» (круг 2 DS по #622).
        link = _link_re(keys)
        if node is not None:
            node_seen = True
            p.delete.append(node)
        for key in keys:
            if key not in p.brain_keys:
                p.brain_keys.append(key)
        # graph_updater копирует в «Стенограммы встреч» все артефакты
        # `{штамп}_*.md` (минутки, подсказки, живая нить), а не один
        # `{штамп}.md` — иначе копии стенограммы переживали забывание.
        # После наката темы они названы минутным ключом.
        for key in keys:
            p.delete += _with_stamp(g / DOCS_DIR, key, suffix=".md")
        for key in keys:
            p.delete += [d for d in _archive_folders(g, key, manifests) if d not in p.delete]
        # Снимки облачной ревизии копируют граф целиком; срез теперь один,
        # но у установок до переноса каталогов может быть несколько — обходим
        # все, что найдём. «Забыть» обязано дойти и туда — иначе оно
        # переименовывает файл, а не убирает встречу.
        # Мест два: снимки уехали из графа в данные (21.08, чтобы iCloud не
        # гонял их в облако), но у установок, где перенос ещё не сделан, они
        # лежат по-старому внутри графа. Забывание обязано дойти до обоих —
        # молча пропустить старое место значит оставить встречу в копиях.
        # Все виды копий, что лежат зеркалом графа, — из реестра канона: снимки облачной
        # ревизии, резерв уборки копий, оригиналы разовой правки поручений, копии контроля
        # задач. Пока виды здесь перечислялись руками, три последних «забыть» не видело
        # (Opus I1 круга 2 по коду №366).
        mirrors = [(g / CLOUD_BACKUP_DIR, "")] + [
            (base / kind, inner)
            for base in backup_bases
            for kind, inner in charoite_paths.GRAPH_BACKUP_KINDS.items() if inner is not None]
        for base, inner in mirrors:
            if not base.is_dir():
                continue
            for run in sorted(d for d in base.iterdir() if d.is_dir()):
                snap = run / inner if inner else run
                found: list[pathlib.Path] = []
                for key in keys:        # копия узла и папки — под теми же ключами
                    node_copy = snap / MEETINGS_DIR / f"{key}.md"
                    if node_copy.exists():
                        found.append(node_copy)
                for key in keys:        # копия стенограммы после наката темы — под минутой
                    found += [f for f in _with_stamp(snap / DOCS_DIR, key, suffix=".md")
                              if f not in found]
                for key in keys:
                    found += [d for d in _archive_folders(snap, key, manifests) if d not in found]
                p.delete += found
                _forget_in_manifests(p, run, [str(f.relative_to(snap)) for f in found])

        # Карантин облачного разбора: каталог запуска ЭТОЙ встречи — целиком
        # (в нём версии облака, сделанные по её стенограмме), в карантинах
        # остальных запусков — файлы с её штампом (круг-1 по PR #381, Codex).
        # Каталог запуска назван стемом стенограммы (`<штамп>`, с секундами
        # или с темой после «_») плюс «-<время>». Граница — та же, что у всех
        # файлов встречи (meeting_stamp): после штампа не цифра, иначе
        # забывание минутной встречи уносило бы посекундную сестру (круг-3 и
        # круг-4 по PR #381). Для чужих запусков — точечно, по файлам со
        # штампом.
        for backup_base in backup_bases:
            quarantine = backup_base / CLOUD_QUARANTINE
            if quarantine.is_dir():
                for run_dir in sorted(d for d in quarantine.iterdir() if d.is_dir()):
                    # каталог запуска назван стемом стенограммы на момент разбора —
                    # после наката темы это минута, поэтому по каждому ключу
                    if any(_quarantine_of(run_dir.name, key) for key in keys):
                        p.delete.append(run_dir)
                        continue
                    for key in keys:
                        node_copy = run_dir / MEETINGS_DIR / f"{key}.md"
                        if node_copy.exists():
                            p.delete.append(node_copy)
                    for key in keys:
                        p.delete += [f for f in _with_stamp(run_dir / DOCS_DIR, key, suffix=".md")
                                     if f not in p.delete]
                    for key in keys:
                        p.delete += [d for d in _archive_folders(run_dir, key, manifests)
                                     if d not in p.delete]
                # Тела узлов, вытесненные заглушками по ревизии ЭТОЙ встречи, лежат
                # мимо ротации прогонов — `вытеснено/<прогон>/`; каталог её
                # прогона уходит целиком, чужие прогоны не трогаем (#550).
                displaced = quarantine / DISPLACED_DIR
                if displaced.is_dir():
                    for run_dir in sorted(d for d in displaced.iterdir() if d.is_dir()):
                        if any(_quarantine_of(run_dir.name, key) for key in keys):
                            p.delete.append(run_dir)

        # Файлы внутри удаляемой папки править не нужно и нельзя: папка уйдёт
        # целиком, а запись в неё после удаления — FileNotFoundError.
        doomed = {q.resolve() for q in p.delete}
        doomed_dirs = [q.resolve() for q in p.delete if q.is_dir()]
        # Хроники правим и в СНИМКАХ нового места: rglob по графу их больше
        # не видит (снимки уехали из графа), а строка «[[Встречи/…]] — …»
        # в копии ядра — такой же след встречи, как в самом ядре (круг по
        # PR #363, GLM+DeepSeek: старое место правилось, новое — нет).
        snapshot_roots = tuple(base / CLOUD_BACKUP_DIR.lstrip(".") for base in backup_bases)
        membership_snapshots: dict[pathlib.Path, dossier.GraphSnapshot] = {}
        editable = sorted({*g.rglob("*.md"), *(f for snap in snapshot_roots for f in snap.rglob("*.md"))})
        for f in editable:
            real = f.resolve()
            if real in doomed or BACKUP_DIR in f.parts:
                continue
            if any(real.is_relative_to(d) for d in doomed_dirs):
                continue
            # Досье с полем `ревизия:` ночь не пересобирает (№841): поле снимаем,
            # иначе пересказ забытой встречи пережил бы её — тема пересоберётся
            # без неё, состав кластера уже другой. Только у досье: у узла людей
            # или документа это поле владельца (выход n841-out4 DS I2). Досье ли
            # это — решает схема по пути внутри графа, как у `scan` (out5 DS C2);
            # у копии путь берётся от графа внутри снимка — без штампа прогона
            # и без `.cloud_backup/<штамп>` старого места (out6 DS C1)
            snap = next((base for base in snapshot_roots if f.is_relative_to(base)), None)
            in_snap = snap is not None
            parts = f.relative_to(snap if in_snap else g).parts
            if in_snap:
                parts = parts[1:]
            elif parts[:1] == (CLOUD_BACKUP_DIR,):
                in_snap, parts = True, parts[2:]
            rel = "/".join(parts)
            in_dossier = CHAROITE.is_dossier(rel)
            # владельцу — путь со штампом прогона: копий в снимках до десяти (out8 DS M2)
            where = (f.relative_to(snap) if snap is not None else f.relative_to(g)).as_posix() \
                + (" (снимок)" if in_snap else "")
            seen = safe_write.stat_snapshot(f)     # до чтения — гейт apply
            try:
                raw = f.read_bytes()        # одно чтение: файл не исчезнет между двумя (out5 DS I4)
            except OSError:
                if in_dossier:
                    p.check.append(f"{where}: досье не прочитано — проверь след встречи вручную; файл не тронут")
                continue
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                # переписать нечитаемое нельзя, промолчать — держать след вечно (out4 DS M2);
                # кириллицу без UTF-8 не прочесть — довольно штампа, он ASCII (out5 DS C1, out8 Sonnet I1)
                if any(k.encode("ascii", "ignore") in raw for k in keys):
                    p.check.append(f"{where}: ссылается на встречу, но не в UTF-8 — убери след руками"
                                   + ("; строка «ревизия:» не даст ночи пересобрать досье" if in_dossier else ""))
                continue
            if in_dossier and (why := dossier.membership_refusal(text)):
                p.check.append(f"{where}: {why} — проверь след встречи вручную; досье не тронуто")
                continue
            membership_text = text
            if in_dossier and any(frontmatter.has_field(text, field) for field in (
                    dossier.COMPOSITION_FIELD, dossier.REJECTED_FIELD, dossier.REJECTION_VERSIONS_FIELD)):
                # Historical snapshots may contain redirects already removed
                # from the live graph. Resolve each header against its own graph.
                member_graph = (snap / f.relative_to(snap).parts[0] if snap is not None else
                                g / CLOUD_BACKUP_DIR / f.relative_to(g).parts[1] if in_snap else g)
                if member_graph not in membership_snapshots:
                    try:
                        membership_snapshots[member_graph] = dossier.scan_snapshot(member_graph, schema=CHAROITE, strict=True)
                    except OSError:
                        p.check.append(f"{where}: канонический состав графа не прочитан — "
                                       "проверь след встречи вручную; досье не тронуто")
                        continue
                membership_text = _forget_membership(text, owned, membership_snapshots[member_graph])
            membership_changed = membership_text != text
            composition_changed = in_dossier and (
                frontmatter.list_field(text, dossier.COMPOSITION_FIELD) !=
                frontmatter.list_field(membership_text, dossier.COMPOSITION_FIELD))
            # Rejected sources are deliberately absent from the accepted body.
            # A wiki spelling in their bookkeeping must not turn them into a
            # body citation and delete the dossier or remove its revision hold.
            citation_text = text
            if in_dossier:
                for field in (dossier.REJECTED_FIELD, dossier.REJECTION_VERSIONS_FIELD):
                    citation_text = frontmatter.without_field(citation_text, field)
            cited = dossier.cites(citation_text, keys)
            represented = cited or composition_changed
            revised = in_dossier and represented and bool(dossier.revision(text))
            linked = bool(link.search(citation_text))
            if in_dossier and (cited or linked or membership_changed):
                # A deletion hold alone is insufficient: the later edit path also
                # strips meeting lines and revision fields, including snapshots.
                loaded_dossier = dossier.DossierLoad("ok", text, raw)
                if why := loaded_dossier.refusal("forget"):
                    p.check.append(f"{where}: {why} — убери след встречи руками; досье не тронуто")
                    continue
            # Досье ночи без руки человека — `Досье/<тема>.md` и его копия ночи
            # `Досье/.backup/<прогон>/<тема>.md` — уходит целиком: тема пересоберётся
            # без встречи, а выпавшая из кластеров (< MIN_CLUSTER) не оставит
            # пересказа навсегда (№844). Тело с рукой человека — правкой и в
            # «проверь сам» (n845-in1 Sonnet C1, DS C2)
            night_file = in_dossier and not in_snap and (
                len(parts) == 2 or (len(parts) == 4 and parts[1] == dossier.BACKUP_DIR))
            kept = dossier.kept_from_night(text) if night_file else "этот путь ночь не пересобирает"
            if represented and night_file and not kept:
                # с копией в `.forget_backup`: правку тела без следов в шапке и
                # «Правках автора» предикат не видит (out1 Sonnet I1, Haiku C1)
                p.delete.append(f)
                p.copy_first.append(f)
                p.snaps[f] = seen     # ревизия, записавшая тело после плана, — не удалять (гейт #881)
                p.notes.append(f"{where}: досье ночи пересказывает встречу — удаляется, копия в {BACKUP_DIR}/{p.stamp}")
                continue
            lost: list[str] = []
            told: list[str] = []
            fixed = _strip_meeting(membership_text, link, lost, keys, told) if linked else membership_text
            if lost:
                p.check.append(f"{where}: с пунктом о встрече ушли ссылки на другие встречи — "
                               + ", ".join(dict.fromkeys(lost)))
            # молчать нельзя ни о факте, оставленном у пометки, ни о строке владельца,
            # снятой как ленивое продолжение (out2 Haiku C1, I1, Sonnet I2)
            if told.count("пометка"):
                p.check.append(f"{where}: у пометки остался текст встречи ({told.count('пометка')}) — проверь сам")
            if told.count("ленивая"):
                # копию правки снимка `apply` не снимает — бэкап бэкапа (out3 Sonnet I2, Haiku I2)
                p.check.append(f"{where}: с пунктом о встрече снята строка без отступа ({told.count('ленивая')})"
                               " — проверь сам" + ("" if in_snap else f", копия в {BACKUP_DIR}/{p.stamp}"))
            if represented and in_dossier:
                # любое досье графа и снимка, не только `Досье/<тема>.md` (out1 DS I1, out3 Haiku C2)
                p.check.append(f"{where}: {kept} — пересказ встречи в теле проверь сам")
            if revised:
                fixed = dossier.without_revision(fixed)
            if dossier.cites(fixed, keys):
                # формы, которых нет в `_link_re` (`#якорь`, `.md`, голый штамп, перевод строки
                # в алиасе), — не молчать (out8 Haiku I2, Opus I1, M1; одна грамматика — №607).
                # И у живого досье: «ночь пересоберёт» верно, только пока тема остаётся
                # кластером — тема из трёх без забытой встречи выпадает (круг n841-opus-fix DS I4)
                p.check.append(f"{where}: ссылка на встречу осталась после правки — убери руками")
            if fixed != text:
                p.edit[f] = fixed
                p.snaps[f] = seen
    # Сами факты (тема, участники, решения) живут в памяти-компаньоне
    # (brain :8100): забываем их там по ключу, а не говорим «вне
    # досягаемости» (аудит 16.08 п.1 → карточка №41). Отметка brain_sent
    # названа ключом графа; без отметки тоже пробуем — отметки появились
    # позже фактов.
    for key in p.brain_keys:
        # долг переотправки после ревизии (№237) — той же встречи; `.lock`
        # отправителя НЕ трогать: unlink снимает имя, не flock, и следующий
        # отправитель взял бы новый инод поверх живого (DS r4 по #545)
        sent = (_with_stamp(logs / "brain_sent", key, suffix=".txt")
                + _with_stamp(logs / "brain_sent", key, suffix=".pending"))
        p.delete += sent
        if sent:
            p.brain_sent.add(key)
    # Минута, ни наша, ни доказанно чужая (своя папка встречи под секундами — тоже улика:
    # graph_key даёт секунды, только когда минута чужая), — называется вся: ровно то, что
    # унесло бы «забыть» по минутному ключу, тем же путём удаления. Свой список мест здесь
    # был четвёртым обходом и знал четыре места из семи — стенограмма в .prev, копии в
    # снимках и карантине оставались неназванными (круг 3 DS по PR #622). Команду не
    # выполняем: забыть по минуте чужую встречу необратимо, решает человек.
    rest: list[pathlib.Path] = []
    if minute != stamp and not minute_ours and not minute_foreign and not node_seen and not keep_graph \
            and all(owner != stamp for g in roots for _, owner in _manifests(g / ARCHIVE_DIR, manifests)):
        rest = [f for f in plan(minute, root, graph, import_folder=import_folder, _graphs=roots).delete
                if f not in p.delete]
        if rest:
            p.check.append(f"под минутой {minute} лежит встреча, чья она — не доказано ни сайдкаром, "
                           f"ни строкой «Стенограмма:» узла; «забыть» по ключу {minute} унесло бы:")
            p.check += [f"  {f}" for f in rest]
    # Остаток дня: папка встречи, которую план не удаляет и не может приписать
    # другой встрече, называется вслух — молча оставленная папка встречи есть
    # утечка (№398). Папки, уже названные выше под минутой, — второй раз нет.
    p.check += day_remainder(stamp[:10], roots, stamp, gone=p.delete + rest, named=day_named)
    return p


def _indent(line: str) -> int:
    """Отступ строки Markdown в колонках: пробел — одна, таб — до кратной четырём."""
    n = 0
    for ch in line:
        if ch == " ":
            n += 1
        elif ch == "\t":
            n += 4 - n % 4
        else:
            break
    return n


def _other_meetings(text: str, keys: typing.Iterable[str]) -> list[str]:
    """Штампы других встреч, на которые ссылается текст, — грамматикой ссылок
    досье (`dossier.LINK_RE`, голый штамп тоже: out1 Sonnet M3, DS M1)."""
    own = set(keys)
    stems = (graph_names.link_target_stem(m.group(1)) for m in dossier.LINK_RE.finditer(text))
    return [s for s in stems if meeting_stamp.is_stamp(s) and s not in own]


# строка хроники, у которой пометка оставляет текст встречи: проза с `•`/тире,
# цитата, строка таблицы, заголовок, жирное начало или ссылка первой (out2 Haiku C1,
# Sonnet I2; out3 Haiku C1, Sonnet I1) — не ссылка внутри фразы, как на базе
_ENTRY = re.compile(r"[ \t]*(?:[•–—⁃‣▪>|#]|\*\*|__|\[\[)")


def _header_lines(text: str, lines: list[str]) -> int:
    """Сколько первых строк занимает YAML-шапка (`frontmatter.split`, BOM терпим):
    блоков Markdown в ней нет — ленивое продолжение пункта шапки снимало ключ
    `aliases:` за ним (n845-opus I1)."""
    bom = 1 if text.startswith("\ufeff") else 0
    fm, body = frontmatter.split(text[bom:])
    if fm is None:
        return 0
    head, pos = len(text) - len(body), 0
    for n, line in enumerate(lines):
        if pos >= head:
            return n
        pos += len(line)
    return len(lines)


def _strip_meeting(text: str, link: re.Pattern[str], lost: list[str] | None = None,
                   keys: typing.Iterable[str] = (), told: list[str] | None = None) -> str:
    """Убрать следы встречи из текста узла, который остаётся жить.

    Пункт списка, ссылающийся на встречу, — это её след целиком (хроника
    Ядра: «- [[Встречи/…]] — выбрали ЮPay»), и уходит он блоком: перенос его
    текста и подпункты — строки с отступом больше, чем у пункта (пустая строка
    внутри — если за ней снова такой отступ). Замер 30.10: у 6 446 из 17 685
    пунктов о встрече есть продолжение, у 5 853 это перенос текста (№845).
    Ссылки на ДРУГИЕ встречи, ушедшие с блоком, — в `lost`: человек видит их в
    «проверь сам» (n845-in1 DS C4, Sonnet I2). Ссылка внутри фразы заменяется
    пометкой: удалить полфразы было бы хуже, чем оставить видимый пробел.
    """
    out = []
    # разделители строк — как были: `"\n".join` менял U+2028 и `\x0b` (out5 DS I5),
    # а одиночный `\r` склеивал файл в один пункт (out6 Haiku I2)
    lines = _MD_LINE.findall(text)
    header = _header_lines(text, lines)
    # циклы — `for` по строкам, без счётчиков: мутант `i += 1` → `i += 0` крутил
    # `out.append` без конца и ронял раннер CI по памяти раньше срока теста (№845)
    skip = 0              # строки до неё ушли блоком предыдущего пункта
    for i, line in enumerate(lines):
        if i < skip:
            continue
        if not link.search(line):
            out.append(line)
            continue
        if i < header:
            # шапка: пункт со ссылкой уходит одной строкой, как до №845; пункт со
            # ссылкой и на другую встречу теряет только ссылку (n845-opusfix Haiku I3)
            if not _ITEM.match(line.rstrip("\r\n")) or _other_meetings(link.sub("", line), keys):
                out.append(link.sub(REMOVED_NOTE, line))
            continue
        # пункт, который называет и другие встречи («Источники» досье), — не только
        # её след: теряет ссылку, а не блок (out1 Haiku I1)
        if (not _ITEM.match(line.rstrip("\r\n"))     # отступ Markdown, не `isspace` (out8 Sonnet M1)
                or _other_meetings(link.sub("", line), keys)):
            out.append(link.sub(REMOVED_NOTE, line))
            # слово остатка — буква или цифра без маркера пункта: `1. [[A]], [[B]]` и
            # `__[[A]]__` — пусто (out4 Haiku M4)
            if told is not None and (_ITEM.match(line) or _ENTRY.match(line)):
                bare = line.replace(REMOVED_NOTE, "")      # пометка прошлого раза — не текст (out5 Haiku M1)
                head = _ITEM.match(bare)                   # маркер — только в начале строки (out5 Haiku M2)
                if re.search(r"[^\W_]", dossier.LINK_RE.sub("", bare[head.end():] if head else bare)):
                    told.append("пометка")
            continue
        # после пустой строки пункт продолжает только строка от колонки его текста,
        # мельче — абзац вне списка, как в CommonMark (n845-in1 Sonnet I3)
        head = _ITEM.match(line.rstrip("\r\n")).end()
        head += len(line[head:]) - len(line[head:].lstrip(" \t"))
        # отступ и маркер в колонках — те же, что в `_indent`: колонка текста всегда
        # правее отступа пункта (страховка `max(…, отступ + 1)` была мёртвой, мутанты CI №845)
        body = len(line[:head].rstrip("\r\n").expandtabs(4))
        skip = _block_end(lines, i, body, told)
        if lost is not None:
            lost += [m for gone in lines[i:skip] for m in _other_meetings(link.sub("", gone), keys)]
    return "".join(out)


def _block_end(lines: list[str], item: int, body: int, told: list[str] | None) -> int:
    """Номер первой строки после блока пункта `lines[item]` с колонкой текста `body`.
    Пустые строки в конце блока остаются соседям."""
    gap = None            # начало серии пустых строк внутри блока
    for n in range(item + 1, len(lines)):
        if not lines[n].strip(_BLANK):
            if gap is None:
                gap = n
            continue
        if gap is not None:
            # после пустой строки пункт продолжает только строка от колонки текста
            if _indent(lines[n]) < body:
                return gap
            gap = None
            continue
        # без пустой строки пункт продолжает строка от колонки его текста или
        # ленивое продолжение — текст, который не открывает свой блок; сосед
        # « - другой» с отступом в колонку — свой пункт (out1 DS C1, Haiku I3)
        if _indent(lines[n]) < body:
            if _OPENS.match(lines[n].rstrip("\r\n")):     # `$` не видит `\r` (out2 Sonnet I1)
                return n
            if told is not None:
                told.append("ленивая")
    return len(lines) if gap is None else gap


def _backup_destination(path: pathlib.Path, stamp: str) -> pathlib.Path | None:
    """То же место копии для проверки плана и для её последующей записи."""
    for parent in path.parents:
        if (parent / MEETINGS_DIR).is_dir() or (parent / ARCHIVE_DIR).is_dir():
            # Одинаковые имена в разных папках — разные заметки. Плоская
            # копия перезаписывала предыдущий оригинал при одном забывании.
            return parent / BACKUP_DIR / stamp / path.relative_to(parent)
    return None


def _backup(path: pathlib.Path, stamp: str) -> pathlib.Path | None:
    """Копия узла до правки — рядом с графом, в скрытой папке."""
    dest = _backup_destination(path, stamp)
    if dest is not None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
    return dest


def _plan_locks(p: Plan) -> list[pathlib.Path]:
    acts = [*p.delete, *p.edit]
    active = {g for d, g in p.lock_dirs.items()
              if (g in p.graph_scope if p.graph_scope is not None
                  else any(_under(q, g, d) for q in acts))}
    return sorted(d for d, g in p.lock_dirs.items() if g in active)


def apply(p: Plan, yes: bool = False, *, brain_enabled: bool = False, brain_explicit: bool = False) -> bool:
    """Выполнить план. Без yes — только показать; вернёт False, что не делал."""
    print(p.describe())
    if yes and p.expected_token is not None:
        try:
            _check_confirmation(p, p)
        except (OSError, ValueError) as e:
            _refuse_graph_plan(p, f"ничего не сделано: {e}")
            return False
    if not p.delete and not p.edit and (not yes or p.rescan is None):
        return False
    if not yes:
        print("\nничего не сделано. Повторите с --yes, если это то, что нужно:\n"
              "  удаление стенограмм, записи, папки архива и узла встречи необратимо;\n"
              "  досье темы, пересказавшие встречу, уйдут с копией в " + BACKUP_DIR)
        return False
    # правка внутри удаляемого — её `.tmp` сотрёт удаление: отказ до всего, а не
    # «не поправлено» после (out6 Haiku I1; манифесты обходят гейт `.md` в plan)
    clash = [e for e in p.edit if any(e == d or d in e.parents for d in p.delete)]
    if clash:
        print("НЕ сделано ничего: правка внутри удаляемого — " + ", ".join(str(e) for e in clash))
        p.refused = True
        return False
    # Путь записи — лексический (симлинк в графе пишется как файл графа), поэтому сверяем
    # и его, и его цель: `resolve()` одного уводил симлинк за граф, замок не брался
    # (n841-opus-fix3 Sonnet I1 = Haiku I1)
    needed = _plan_locks(p)
    with contextlib.ExitStack() as stack:
        try:
            for d in needed:
                charoite_paths.secure_dir(d)
            taken = stack.enter_context(file_locks.graph_locks(needed, LOCK_WAIT))
            if p.graph_errors:
                raise OSError("graph identity unavailable: " + "; ".join(p.graph_errors.values()))
            for group in p.graph_groups.values():
                group.revalidate()
        except OSError as e:
            taken = False
            print(f"замок графа не взять ({e})")
        if not taken:
            print("\nничего не сделано: граф занят разбором встречи или ревизией досье "
                  "(или замок недоступен) — повторите позже")
            p.refused = True
            return False
        for path, seen in p.snaps.items():
            if safe_write.stat_snapshot(path) != seen:
                print(f"\nничего не сделано: {path} сменился после плана — запустите снова")
                p.refused = True    # отказ дня не прячется за успехом соседки
                return False
        _refresh_graph_plan(p, needed)
        if p.refused or (not p.delete and not p.edit):
            return False
        done = _apply_locked(p)
        if done is not None:
            indexed: set[pathlib.Path] = set()
            data_dir = (p.data_root or _root()) / "data"
            for d in needed:
                original_graph = p.lock_dirs[d]
                captured = p.graph_groups.get(original_graph)
                # Old manually built Plans have no captured identity. Keep their
                # existing target; only captured plans guarantee alias stability.
                graph = captured.graph if captured is not None else original_graph
                if graph in indexed:
                    continue
                indexed.add(graph)
                # Synchronize derived SQLite projection caches (shared + voice fallback)
                # under SQLite write locks without unlinking live WAL/SHM files, so
                # forgotten meeting text/facts never linger in local FTS/facts caches.
                for cache_sub in ("graph_projection", "voice_cache"):
                    try:
                        graph_projection.sync_graph_caches(
                            data_dir / cache_sub,
                            graph,
                            schemas=(CHAROITE, PLAIN),
                        )
                    except OSError as e:
                        print(f"кэш проекции {cache_sub} не синхронизирован ({e}) — повторите синхронизацию кэша")
                        p.refused = True
                        p.check.append(
                            f"{data_dir / cache_sub}: кэш проекции не синхронизирован ({e}) — повторите синхронизацию кэша"
                        )
                folder = graph / CHAROITE.dossier_dir
                if not folder.is_dir():
                    continue
                try:
                    dossier.rebuild_index(graph, schema=CHAROITE)
                except OSError as e:
                    print(f"индекс досье не обновлён ({e}) — требуется обновление индексов")
                    command = shlex.join([
                        sys.executable,
                        str(charoite_paths.code_root(__file__) / "scripts" / "nightly_dossier.py"),
                        "--graph", str(graph), "--limit", "0"])
                    print(f"обновить индексы: CHAROITE_ROOT={shlex.quote(str(p.data_root or _root()))} {command}")
                    p.refused = True
                    p.check.append(f"{folder}: индекс не обновлён — выполните команду «обновить индексы» выше")
    if done is None:
        p.refused = True
        return False
    _report_and_forget_brain(p, *done, brain_enabled=brain_enabled, brain_explicit=brain_explicit)
    return True


def _refuse_graph_plan(p: Plan, reason: str) -> None:
    print(reason)
    p.refused = True


def _refresh_graph_plan(p: Plan, needed: list[pathlib.Path]) -> None:
    """Весь старый план подтверждаем прежде, чем принять новые следы под замками."""
    if p.rescan is None:
        return
    try:
        fresh = p.rescan()
        _check_confirmation(p, fresh)
        accepted = _compatible_plan(p, fresh, needed)
        _check_confirmation(p, accepted)
    except (OSError, ValueError, TypeError, AttributeError, RuntimeError) as e:
        _refuse_graph_plan(p, f"ничего не сделано: план не подтверждён ({e}) — запустите снова")
        return
    for name in ("delete", "edit", "copy_first", "snaps", "notes", "check", "beyond_reach"):
        setattr(p, name, getattr(accepted, name))


def _addition_is_locked(path: pathlib.Path, roots: tuple[pathlib.Path, ...], *, unlink: bool = False) -> bool:
    """Фактическое место новой мутации; unlink конечной ссылки не меняет её цель."""
    return any(path.parent.resolve().is_relative_to(root) for root in roots) and (
        (unlink and path.is_symlink()) or any(path.resolve().is_relative_to(root) for root in roots))


def _compatible_plan(p: Plan, fresh: Plan, needed: list[pathlib.Path]) -> Plan:
    """Сверить все прежние эффекты и собрать допустимый результат без изменения p."""
    if not isinstance(fresh, Plan) or fresh.refused:
        raise ValueError("уточнение не вернуло допустимый план")
    kinds = {"delete": list, "edit": dict, "copy_first": list, "snaps": dict, "lock_dirs": dict,
             "brain_keys": list, "brain_sent": set, "notes": list, "check": list, "beyond_reach": list,
             "graph_groups": dict, "graph_errors": dict}
    if (any(not isinstance(getattr(fresh, name), kind) for name, kind in kinds.items())
            or (fresh.graph_scope is not None and not isinstance(fresh.graph_scope, tuple))):
        raise ValueError("неверная структура уточнённого плана")
    paths = [*fresh.delete, *fresh.edit, *fresh.copy_first, *fresh.snaps,
             *fresh.lock_dirs, *fresh.lock_dirs.values(), *(fresh.graph_scope or ())]
    if (any(not isinstance(path, pathlib.Path) for path in paths)
            or any(not isinstance(text, str) for text in fresh.edit.values())
            or any(not isinstance(item, str) for name in ("brain_keys", "brain_sent", "notes", "check", "beyond_reach")
                   for item in getattr(fresh, name))
            or not set(fresh.copy_first) <= set(fresh.delete)):
        raise ValueError("неверные операции уточнённого плана")
    if (p.stamp != fresh.stamp or p.data_root != fresh.data_root
            or (p.graph_scope is None) != (fresh.graph_scope is None)
            or set(p.graph_scope or ()) != set(fresh.graph_scope or ())
            or p.graph_groups != fresh.graph_groups or p.graph_errors != fresh.graph_errors
            or needed != _plan_locks(fresh)
            or any(p.lock_dirs[d] != fresh.lock_dirs[d] for d in needed)):
        raise ValueError("цель, корень данных или набор замков сменился")
    if (not set(p.delete) <= set(fresh.delete) or not set(p.copy_first) <= set(fresh.copy_first)
            or any(path not in fresh.edit or fresh.edit[path] != text for path, text in p.edit.items())
            or set(p.brain_keys) != set(fresh.brain_keys) or p.brain_sent != fresh.brain_sent):
        raise ValueError("прежние операции или ключи памяти сменились")

    roots = tuple(root.resolve() for d in needed for root in (d, p.lock_dirs[d]))
    added_delete = [path for path in fresh.delete if path not in p.delete]
    added_edit = {path: text for path, text in fresh.edit.items() if path not in p.edit}
    added_copy = [path for path in fresh.copy_first if path not in p.copy_first]
    for path in added_delete:
        if not _addition_is_locked(path, roots, unlink=True):
            raise ValueError("новое удаление вне взятых замков")
    for path in added_edit:
        if (not _addition_is_locked(path, roots)
                or not _addition_is_locked(path.with_suffix(path.suffix + ".tmp"), roots)):
            raise ValueError("новая запись вне взятых замков")
    copies = set(added_copy) | {path for path in added_edit if not _in_cloud_snapshot(path)}
    for path in copies:
        dest = _backup_destination(path, p.stamp)
        if (not _addition_is_locked(path, roots) or dest is None
                or not _addition_is_locked(dest, roots)):
            raise ValueError("новая копия вне взятых замков")

    accepted = dataclasses.replace(p, delete=[*p.delete, *added_delete], edit={**p.edit, **added_edit},
                                   copy_first=[*p.copy_first, *added_copy], snaps=dict(p.snaps),
                                   notes=list(fresh.notes), check=list(fresh.check),
                                   beyond_reach=list(fresh.beyond_reach))
    additions = set(added_delete) | set(added_edit) | set(added_copy)
    for path, seen in fresh.snaps.items():
        if path not in accepted.snaps:
            if path not in additions:
                raise ValueError("новый снимок не относится к допустимому дополнению")
            accepted.snaps[path] = seen
    if any(safe_write.stat_snapshot(path) != seen for path, seen in accepted.snaps.items()):
        raise ValueError("файл сменился во время уточнения плана")
    if any(e == d or d in e.parents for e in accepted.edit for d in accepted.delete):
        raise ValueError("правка внутри удаляемого")
    return accepted


def _under(path: pathlib.Path, *roots: pathlib.Path) -> bool:
    """Путь лежит под одним из корней — по написанию или по цели симлинков."""
    forms = {path, path.resolve()}
    return any(q.is_relative_to(r) for q in forms for root in roots for r in (root, root.resolve()))


def _apply_locked(p: Plan) -> tuple[list[pathlib.Path], list[pathlib.Path]] | None:
    """Копии, удаление и правки — под замками графов; отдаёт неудалённое и
    непоправленное, `None` — отказ до первого удаления. Память Чароита и печать —
    после замка: `/forget` в brain до 30 с на ключ держал бы ревизию и разбор
    встречи (n841-opus-fix2 Sonnet M1)."""
    # копии — до первого удаления: упавшая копия не оставит удалённого без копии
    # (out1 Haiku I4)
    # копии правок — тоже до удалений: упавшая копия правки после них оставляла
    # встречу забытой наполовину (out4 Haiku I2); снимки не копируются, как прежде
    for path in [*p.copy_first, *(e for e in p.edit if not _in_cloud_snapshot(e))]:
        try:
            dest = _backup(path, p.stamp)
        except OSError as e:                    # права, диск — тоже до первого удаления (out3 Haiku I1)
            why = str(e)
        else:
            # без копии удаляемого досье не удалять (out2 Sonnet I3); правка вне
            # раскладки графа и без копии — как на базе (№848)
            if dest is not None or path not in p.copy_first:
                continue
            why = "некуда положить"
        print(f"НЕ сделано ничего: копия {path} не легла ({why}) — повтори, когда граф на месте")
        return None
    # правки пишутся во временные файлы до удалений: упавшая запись после них
    # оставляла встречу удалённой наполовину и память Чароита нетронутой (out5 Haiku C1)
    staged = []
    for path, text in p.edit.items():
        # копии внутри снимка правим (там те же строки хроники), но бэкап
        # бэкапа не снимаем: он воскресил бы то, что человек забывает.
        # Имён два: старое `.cloud_backup` внутри графа и новое `cloud_backup`
        # в данных — снимки уехали из iCloud 21.08.
        tmp = path.with_suffix(path.suffix + ".tmp")
        staged.append((tmp, path))
        try:
            tmp.write_text(text, encoding="utf-8")
        except OSError as e:
            for t, _ in staged:
                with contextlib.suppress(OSError):
                    t.unlink()
            print(f"НЕ сделано ничего: правка {path} не записалась ({e}) — повтори, когда граф на месте")
            return None
        # Права узла — как были: конвейер пишет граф под harden_umask (0600),
        # а write_text давал 0644 по umask вызывающего — поправленный узел
        # становился читаемым для всех (аудит DeepSeek 16.08).
        try:
            tmp.chmod(stat.S_IMODE(path.stat().st_mode))
        except OSError:
            pass
    left = []
    for path in p.delete:
        try:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            elif os.path.lexists(path):
                path.unlink()
        except OSError:
            pass
        if os.path.lexists(path):
            left.append(path)      # права/занятый том — сказать, а не «забыто»
    unedited = []
    for tmp, path in staged:
        try:
            tmp.replace(path)
        except OSError:
            unedited.append(path)  # правка не легла — тоже не «забыто»
            with contextlib.suppress(OSError):
                tmp.unlink()       # не оставлять поправленную копию рядом (out6 Sonnet M1)
    return left, unedited


def _report_and_forget_brain(p: Plan, left: list[pathlib.Path], unedited: list[pathlib.Path], *,
                             brain_enabled: bool, brain_explicit: bool) -> None:
    if left or unedited:
        print("НЕ удалено или не поправлено (проверь права и повтори): "
              + ", ".join(str(q) for q in left + unedited))
        p.refused = True      # остаток на диске — не «забыто» и не код 0 (out4 Haiku C1)
    done = ("забыто НЕ всё (см. «НЕ удалено или не поправлено»)" if left or unedited
            else "забыто частично (см. «проверь сам»)" if p.check else "забыто")
    print(f"\n{done}: удалено {len(p.delete) - len(left)}, поправлено {len(p.edit) - len(unedited)}"
          f" (копии поправленных — в {BACKUP_DIR}/{p.stamp})")
    # улика отправки — свойство встречи, а не ключа: у владельца минуты ключей два, отметка под
    # одним, и по ключу выходили две строки, противоречащие друг другу (Opus M2 круга 2 №249)
    for key in p.brain_keys:
        said = brain_forget(key, sent=bool(p.brain_sent), enabled=brain_enabled,
                            explicit=brain_explicit)
        if said:
            print(f"  память Чароита: {said}")
    print("Что осталось вне досягаемости: копии в iCloud и бэкапах Time Machine,"
          " файлы у других участников — см. PRIVACY.md")
    for line in p.beyond_reach:
        print(f"  и ещё: {line}")
    for line in p.check:
        print(f"  проверь сам (не тронуто): {line}")


BRAIN = "http://127.0.0.1:8100"


def _brain_flags(root: pathlib.Path) -> dict:
    """Флаги внешней памяти для строки отказа — мягким чтением конфига: «забыть» обязано дойти
    до стирания при любом конфиге — пустом, битом, без файла. Строгое чтение падало на пустом
    config.yaml раньше первого удаления (круг 1 по коду №249, Opus C1)."""
    try:
        from config_loader import load_user_or_example
        cfg = load_user_or_example(root)
    except Exception:  # noqa: BLE001 — строка отказа не важнее стирания
        cfg = {}
    return {"brain_enabled": install_profile.brain_enabled(cfg),
            "brain_explicit": install_profile.brain_explicit(cfg)}


def brain_forget(key: str, *, sent: bool, enabled: bool, explicit: bool) -> str:
    """POST /forget в память Чароита; строка для человека, не исключение.

    brain может быть выключен — «забыть» файлы от этого не зависит, но
    молчать нельзя: человек должен знать, что память не чищена и как
    повторить (раньше это место честно говорило «/forget у неё нет»).

    Стирание не гасится флагом записи (`sufler.brain`, №249): факты уже
    отправленных встреч лежат на сервере, пока их не удалят, и «забыть» обязано
    до них дойти. Что сказать при отказе, решает сначала факт отправки (`sent` —
    отметка или долг этой встречи в logs/brain_sent): отправляли или запись
    включена — рецепт повтора, флаг здесь ни при чём, факты на сервере. Улик нет
    и запись выключена явно — одна строка без рецепта; ключа в конфиге нет —
    пустая строка, говорить не о чем (Opus I2 круга 1 по коду).
    """
    try:
        import requests
        r = requests.post(f"{BRAIN}/forget", json={"meeting": key}, timeout=30,
                          **privacy.proxies_for(BRAIN))
        text = (r.json() or {}).get("text", "") if r.headers.get("content-type", "").startswith("application/json") else r.text
        if r.status_code == 200:
            return text or f"забыто: {key}"
        return f"отказ ({r.status_code}): {text[:160]}"
    except Exception as e:  # noqa: BLE001 — brain выключен или не отвечает
        if not (sent or enabled):
            return (f"выключена в конфиге и не отвечает — факты встречи {key}, если их отправляли "
                    "до отметок, остаются в её данных") if explicit else ""
        return (f"недоступна ({type(e).__name__}) — факты встречи {key} остались; "
                f"повторить, когда brain поднимется: curl -X POST {BRAIN}/forget "
                f"-H 'content-type: application/json' -d '{{\"meeting\":\"{key}\"}}'")


def main() -> int:
    # Как все точки записи конвейера: новые файлы (копии в .forget_backup,
    # временные .tmp) — только владельцу. Скрипт запускает и кнопка «Забыть»
    # в приложении, а его umask — 022 из Finder.
    charoite_paths.harden_umask()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target", help="дата ГГГГ-ММ-ДД или штамп ГГГГ-ММ-ДД_ЧЧММ")
    ap.add_argument("--yes", action="store_true", help="выполнить (без него — только план)")
    ap.add_argument("--graph", type=pathlib.Path, default=None,
                    help="конкретный граф (по умолчанию — все графы vault)")
    ap.add_argument("--import-folder", type=pathlib.Path, default=None,
                    help="папка импорта приложения: копия аудио в done/ уходит вместе со встречей")
    ap.add_argument("--keep-graph", action="store_true",
                    help="только стенограмма и запись; граф не трогать")
    ap.add_argument("--plan-json", action="store_true", help="план одной встречи и отпечаток для подтверждения")
    ap.add_argument("--expected-plan", help="с --yes: отказ, если показанный план или файлы изменились")
    args = ap.parse_args()
    if (args.plan_json and args.yes) or (args.expected_plan is not None and not args.yes):
        ap.error("--plan-json несовместим с --yes; --expected-plan требует --yes")
    if args.expected_plan is not None and not re.fullmatch(r"[0-9a-f]{64}", args.expected_plan):
        ap.error("неверный отпечаток --expected-plan")

    graph = args.graph.expanduser() if args.graph else None
    found = resolve(args.target, _root(), graph)
    if not found:
        print(f"встреча «{args.target}» не найдена. Известные: "
              + (", ".join(stamps(_root(), graph)[-5:]) or "ни одной"))
        # Папки дня, которые по правилам конвейера ничьи, — не «встречи нет»:
        # человек должен их увидеть, иначе «Забыть» молча оставляет встречу (№398)
        day = args.target.strip()[:10]
        # с --keep-graph граф и его папки остаются как есть — остаток дня не называется ни
        # здесь, ни в плане (Minor DS, круг 2 по PR #635)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) and not args.keep_graph:
            left = day_remainder(day, _graph_roots(graph))
            if left:
                print(f"но за {day} в архиве лежат папки, чья встреча не доказана "
                      "(проверь сам, не тронуто):")
                print("\n".join(f"  {line}" for line in left))
        return 1
    if len(found) > 1 and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.target):
        print(f"неоднозначно: {', '.join(found)}")
        return 1

    if len(found) > 1 and (args.plan_json or args.expected_plan is not None):
        print("подтверждение плана требует точный штамп одной встречи")
        return 1
    if len(found) > 1:
        print(f"за {args.target} встреч несколько: {', '.join(found)}\n")
    brain = _brain_flags(_root())
    done = refused = False
    day_named: set[pathlib.Path] = set()      # папку дня называет план первой встречи дня
    for stamp in found:
        p = plan(stamp, _root(), graph, keep_graph=args.keep_graph,
                 import_folder=args.import_folder, day_named=day_named)
        p.confirmation_context = (
            str(_root().absolute()), str(graph.absolute()) if graph else "",
            str(args.import_folder.expanduser().absolute()) if args.import_folder else "",
            str(args.keep_graph), json.dumps(brain, sort_keys=True))
        p.expected_token = args.expected_plan
        if args.plan_json:
            try:
                token = confirmation_token(p, p.confirmation_context)
            except (OSError, ValueError) as e:
                print(f"план не подтверждён ({e}) — запустите снова")
                return 1
            print(json.dumps({"text": p.describe(), "token": token}, ensure_ascii=False))
            return 0
        done |= apply(p, yes=args.yes, **brain)
        refused |= p.refused     # отказ одной встречи дня не прячется за успехом другой (out3 Haiku I1)
        print()
    return 1 if refused else 0 if (done or not args.yes) else 1


if __name__ == "__main__":
    sys.exit(main())
