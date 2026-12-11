"""Источник производной встречи: речь плюс факты о записи (№316/№317).

До этого у производной (минутки, разбор, тезисы) был ровно один вход — строка
текста, и каждый потребитель сам решал, что в неё подмешать: `_fit`
сворачивал, черновик демона резал окно, `debrief_excerpt` брал голову и
хвост, `speech_of` отрезал секцию, `fact_check` сверял «речь», паспорт
хешировал «речь». Факт о записи (канал собеседников пропадал на 40 минут)
доходил до моделей либо как речь (MCP-минутки читали весь файл с хвостом),
либо никак (все остальные), и протокол выходил внешне полным.

Здесь один объект `MeetingSource(speech, recording_note)`:
- `speech` — только сказанное (`transcript.speech_of`): его режут свёртки и
  окна, по нему сверяет цитаты `fact_check`;
- `recording_note` — оговорка о неполной записи по сайдкару
  (`channel_trace.recording_note`): в промпт идёт отдельным блоком снаружи
  стенограммы (`LLM.recording_block`), после всех обрезок; в документ —
  механической строкой (`with_note`), не поручением модели;
- `canon()`/`sha()` — то, что хеширует паспорт производной: минутки без
  оговорки при появившейся оговорке становятся STALE ровно один раз.

Входной круг DS и GLM (19.09) сошёлся на этом объекте: «файл как вход не
существует, есть то, что владелец отдал как речь, и то, что он же пометил как
факт о записи».
"""
from __future__ import annotations

import dataclasses
import datetime
import pathlib
import re
from collections.abc import Iterable
from typing import NamedTuple

import action_items
import channel_trace
import fact_check
import live_sidecar
import meeting_stamp
import privacy
import transcript


BOOKMARK_MARK = "🔖"
BOOKMARK_MAX_CHARS = 240
BOOKMARK_CONTEXT_CHARS = 120
BOOKMARK_MAX_BYTES = 480
_BOOKMARK_LINE_RE = re.compile(r"^(?:>\s*)?(?:\d{1,2}:\d{2}\s+)?" + re.escape(BOOKMARK_MARK))


def is_bookmark_line(line: str) -> bool:
    """Строка — ручная метка момента владельца (маркер 🔖 в начале после опционального времени)."""
    return bool(_BOOKMARK_LINE_RE.match(str(line or "").strip()))


def _clamp_utf8(text: str, max_bytes: int) -> str:
    """Усечь строку по целым символам так, чтобы её UTF-8 не превышал `max_bytes`."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip()


def format_bookmark(note: str = "", *, context: str = "") -> str:
    """Собрать строку ручной метки момента для `Transcript.note` (№1244).

    Скраб локальных путей выполняется ДО усечения (чтобы обрезка не оставила
    разорванный фрагмент пути), а итоговая строка ограничивается по UTF-8 байтам
    под потолок `ChannelEvent` (512 байт)."""
    raw_note = " ".join(str(note or "").replace("\0", "").split())
    if raw_note:
        scrubbed_note, _n = privacy.scrub_local_paths(raw_note)
        clean = scrubbed_note[:BOOKMARK_MAX_CHARS].strip()
        raw = f"{BOOKMARK_MARK} {clean}" if clean else f"{BOOKMARK_MARK} Отмеченный момент"
    else:
        raw_ctx = " ".join(str(context or "").replace("\0", "").split())
        if raw_ctx:
            scrubbed_ctx, _n = privacy.scrub_local_paths(raw_ctx)
            ctx = scrubbed_ctx
            if len(ctx) > BOOKMARK_CONTEXT_CHARS:
                ctx = "…" + ctx[-(BOOKMARK_CONTEXT_CHARS - 1):].lstrip()
            raw = f"{BOOKMARK_MARK} Отмеченный момент: «{ctx}»"
        else:
            raw = f"{BOOKMARK_MARK} Отмеченный момент"
    clamped = _clamp_utf8(raw, BOOKMARK_MAX_BYTES)
    if raw_note == "" and raw.endswith("»") and not clamped.endswith("»"):
        clamped = _clamp_utf8(clamped, BOOKMARK_MAX_BYTES - len("»".encode("utf-8"))) + "»"
    return clamped


def bookmarks_of_notes(notes: Iterable[str]) -> tuple[str, ...]:
    """Отобрать ручные метки владельца (`🔖`) из списка строк «Ко-мышления»."""
    out: list[str] = []
    for line in notes:
        if is_bookmark_line(line):
            cleaned = line.strip()
            if cleaned:
                out.append(cleaned)
    return tuple(out)


def bookmarks_of(text: str) -> tuple[str, ...]:
    """Ручные метки владельца из текста файла стенограммы."""
    return bookmarks_of_notes(transcript.notes_of(text))


def select_cothinking(notes: Iterable[str], *, regular_limit: int = 40) -> list[str]:
    """Отобрать заметки для Разбора: без следа записи, все 🔖-метки и последние обычные тезисы."""
    clean = [ln for ln in notes if not channel_trace.is_trace_line(ln)]
    marks = [ln for ln in clean if is_bookmark_line(ln)]
    regular = [ln for ln in clean if not is_bookmark_line(ln)][-regular_limit:]
    return marks + regular


@dataclasses.dataclass(frozen=True)
class MeetingSource:
    speech: str
    recording_note: str | None = None
    # В финале строка среза записи после конца звонка (№733): в хеш не входит —
    # это свойство источника для паспорта минуток, не его тело
    cut: bool = False
    # День встречи (№805) — опора дат без месяца в сроках поручений («к 28-му»):
    # из имени главного файла (`meeting_stamp.day_of`). В хеш не входит, как и
    # `cut`; None — день неизвестен, такие даты речью не подтверждены
    day: datetime.date | None = None
    # Ручные метки момента владельца (№1244): передаются отдельным блоком в промпт
    # минуток и Разбора, не меняя хеш речи для паспорта производной.
    bookmarks: tuple[str, ...] = ()

    def canon(self) -> str:
        """Каноническое тело источника для хеша паспорта."""
        return self.speech + (("\n\n" + self.recording_note) if self.recording_note else "")

    def sha(self) -> str:
        return live_sidecar.sha(self.canon())

    def matches(self, stored) -> bool:
        """Собрана ли производная по ЭТОМУ источнику: сравнение хеша из паспорта
        — только здесь. Второй читатель `minutes_source_sha256` в пересборке
        сравнивал с голой речью и после появления оговорки не совпадал никогда
        (Critical GLM / Important DS выходного круга по №317)."""
        stored = live_sidecar.valid_sha(stored)
        return stored is not None and stored == self.sha()

    def bookmarks_sha(self) -> str | None:
        """Отпечаток ручных меток владельца (None без меток — совместимо со старыми сайдкарами)."""
        if not self.bookmarks:
            return None
        return live_sidecar.sha("\n".join(self.bookmarks))

    def bookmarks_match(self, stored) -> bool:
        """Совпадает ли набор ручных меток с `minutes_bookmarks_sha256` в сайдкаре."""
        cur = self.bookmarks_sha()
        stored_sha = live_sidecar.valid_sha(stored)
        if cur is None:
            return stored_sha is None
        return stored_sha == cur


def of(live: pathlib.Path, text: str) -> MeetingSource:
    """Источник по файлу стенограммы и его сайдкару — единственный способ
    получить и речь, и оговорку; прямое чтение файла у потребителя производных
    источником не считается. Сайдкар — только прямой (`live_sidecar.sidecar_for`
    без штампа): ретро-обход передавал сюда посекундный штамп `bare`, а после
    наката темы сайдкар под ним не существует — оговорка терялась, и два
    писателя одной производной считали разные хеши (Critical DS и GLM
    выходного круга по №317). Штамп нужен только писателю до переезда пары
    (`ChannelTrace`) — у читателей его нет."""
    notes = transcript.notes_of(text)
    return MeetingSource(transcript.speech_of(text), channel_trace.recording_note(live),
                         cut=any(channel_trace.is_after_call_cut(n) for n in notes),
                         day=meeting_stamp.day_of(live),
                         bookmarks=bookmarks_of_notes(notes))

def live(speech: str, note: str | None, *, day: datetime.date | None = None,
         bookmarks: tuple[str, ...] = ()) -> MeetingSource:
    """Источник живого пути: речь из `Transcript.full()`, оговорка из
    `ChannelTrace.summary()` того же процесса, день — `meeting_stamp.day_of`
    пути стенограммы."""
    return MeetingSource(speech, note, day=day, bookmarks=tuple(bookmarks))


def with_note(doc: str, note: str | None) -> str:
    """Механически дописать оговорку в конец документа: поручение модели
    «отметь пропуск в Рисках» непроверяемо, а протокол без строки внешне
    неотличим от полного (критика GLM входного круга). Уже есть — не дублировать."""
    # дедуп — по каноническому тексту, не по маркеру: модель, пересказавшая
    # оговорку своими словами с тем же значком, не должна отменять машинную
    # строку с интервалами и суммой (критика DS выходного круга)
    if not note or note in doc:
        return doc
    return doc.rstrip() + "\n\n" + note + "\n"


def without_note(doc: str, note: str | None) -> str:
    """Снять машинную строку оговорки (ровно её текст, не пересказ модели).
    Вход минуток снимает её до шагов, чтобы повторный проход по готовому
    документу ставил сноску и оговорку в тот же порядок и давал те же байты."""
    if not note or note not in doc:
        return doc
    return "\n".join(x for x in doc.split("\n") if x != note)


def finish_minutes(doc: str, source: MeetingSource, *, owner: str,
                   participants: set[str], lang: str = "ru") -> str:
    """Механические шаги минуток после модели — один вход для всех путей
    записи (черновик и «Протокол» демона, MCP, пересборка). Каждый путь
    держал свою цепочку: черновик и MCP шли без сверки фактов, пересборка
    без скраба пути машины, порядок шагов расходился (№732).

    Порядок — контракт: сверка со стенограммой по тому множеству, что видела
    модель (речь + оговорка), затем чекбоксы окна «Задачи», затем срок
    поручения против речи (`check_deadlines`, №805: после чекбоксов — гейт
    читает строку задачи; до «не участник» — та снимает чекбокс, и срок
    поручения чужому без проверки остался бы в тексте), затем владелец
    одним написанием и пометка «не участник» (`finalize_assignees`), затем
    строка оговорки, последней — скраб пути машины: хеш паспорта и отметка
    автотекста снимаются с этих байтов. Все шаги идемпотентны: повторный
    вызов по готовому документу его не меняет: прежняя оговорка снимается
    до шагов, прежнюю сноску снимает `annotate`."""
    doc = without_note(doc, source.recording_note)
    doc = fact_check.annotate(doc, source.canon(), day=source.day)
    doc = action_items.normalize(doc)
    # срок — по тому же тексту, что и сноска: одно решение «дата подтверждена»
    # на один вход, иначе сноска молчала о дате, которую гейт стёр (Haiku I4 out1)
    doc = action_items.check_deadlines(doc, source.canon(), source.day, lang=lang)
    doc = action_items.finalize_assignees(doc, participants, owner, lang=lang)
    doc = with_note(doc, source.recording_note)
    doc, _n = privacy.scrub_local_paths(doc)
    return doc


def finish_debrief(doc: str, source: MeetingSource) -> str:
    """Механические шаги разбора после модели — один вход для двух писателей
    (живой путь `graph_updater` и ретро-обход `retro_fill`), как
    `finish_minutes` у минуток: гейт срока на разделе «Задачи»
    (`action_items.check_debrief_deadlines`, №829) по тому же тексту, что
    видела модель (речь + оговорка, `canon`), затем строка оговорки. Сноски
    и «не участник» разбору не нужны: сноску саммари взяло бы содержанием
    промпта, а «не участник» — свойство канона задач (in1 №829).
    Пустой или пробельный ответ модели — пустая строка: `with_note` на нём
    дал бы файл из одной оговорки, и писатель записал бы его с паспортом
    (DS I2 in1); отказ «модель не ответила» писатели решают по пустой
    строке (Haiku C1 out1)."""
    if not doc.strip():
        return ""
    doc = action_items.check_debrief_deadlines(doc, source.canon(), source.day)
    return with_note(doc, source.recording_note)


def content_of(text: str) -> str:
    """Содержание встречи для ИЗВЛЕЧЕНИЯ (узлы графа, факты памяти): речь и
    живые тезисы контура, без следа записи в хвосте — строк события канала и
    итога «запись неполная». Факт о записи не тема встречи и не факт памяти
    (Important DS выходного круга по №317). Фильтр — только по хвосту
    «Ко-мышления»: границу речь/хвост владеет `transcript`, строка речи с
    похожим началом (правка руками) не трогается (Important DS круга 2)."""
    cut = text.find(transcript.NOTES_HEAD)
    if cut < 0:
        return text
    return text[:cut] + without_trace(text[cut:])


def without_trace(text: str) -> str:
    """Текст без строк следа записи — для документов, где речи нет (минутки в
    промпт): строка итога дописана в них механически и в извлечении читалась
    бы как тема встречи."""
    text = fact_check.without_footnote(text)
    kept = "\n".join(line for line in text.splitlines() if not channel_trace.is_trace_line(line))
    return kept + ("\n" if text.endswith("\n") else "")


def capped(text: str, limit: int, what: str = "документа") -> str:
    """Документ в промпт с потолком: голова и хвост с честной пометкой, как у
    `debrief_excerpt`. Потолок — свойство «документ в промпте», не места вызова
    (Minor GLM круга 2)."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n\n[… середина {what} опущена …]\n\n" + text[-half:]


def minutes_block(mpath: pathlib.Path, limit: int) -> str:
    """Минутки для промпта (извлечение графа, разбор): один хелпер ставит метку
    `[МИНУТКИ]`, снимает след записи (строка итога дописана в документ
    механически и в извлечении читалась бы как тема — Critical DS круга 2) и
    держит потолок. Файла нет — пусто."""
    if not mpath.exists():
        return ""
    body = capped(without_trace(mpath.read_text(encoding="utf-8")), limit, "минуток")
    return "[МИНУТКИ]\n" + body + "\n\n"


def note_in_tail(text: str) -> str | None:
    """Оговорка из уже записанного хвоста стенограммы (копия в архиве без
    сайдкара): последняя строка итога в хвосте «Ко-мышления», тем же правилом,
    каким её узнаёт `is_trace_line`. Последняя, не первая: пересборка
    дописывает свежий итог ниже строки демона (Minor DS и GLM круга 3)."""
    cut = text.find(transcript.NOTES_HEAD)
    if cut < 0:
        return None
    for line in reversed(text[cut:].splitlines()):
        body = channel_trace._bare_line(line)
        if body.startswith(channel_trace.SUMMARY_MARK):
            return body
    return None


class DebriefParts(NamedTuple):
    speech_limit: int
    cothinking_block: str
    minutes_block: str


def debrief_parts(mpath: pathlib.Path, cothinking: list[str], *, total: int, speech_min: int,
                  minutes_cap: int, cothinking_cap: int) -> DebriefParts:
    """Распределить один бюджет тела промпта разбора: речь не меньше
    `speech_min`, потом живые тезисы (до `cothinking_cap`), потом минутки —
    из остатка. Сумма блоков не превышает `total` по построению: пол у речи
    больше не четвёртый потолок поверх бюджета (Important DS и GLM круга 3)."""
    def _safe_note(line: str) -> str:
        return " ".join(str(line or "").split()).replace("<", "‹").replace(">", "›")[:280]

    marks = [_safe_note(line) for line in cothinking if is_bookmark_line(line)]
    regular = [_safe_note(line) for line in cothinking if not is_bookmark_line(line)]
    if marks and regular:
        marks_part = capped("\n".join(marks), min(cothinking_cap, max(200, cothinking_cap // 2)), "меток")
        rem = max(0, cothinking_cap - len(marks_part) - 1)
        body = (marks_part + "\n" + capped("\n".join(regular), rem, "тезисов")) if rem >= 80 else marks_part
    elif marks:
        body = capped("\n".join(marks), cothinking_cap, "меток")
    elif regular:
        body = capped("\n".join(regular), cothinking_cap, "тезисов")
    else:
        body = ""
    bookmark_hint = (
        " Строки с 🔖 — ручные метки владельца: обязательно отрази их суть в итогах, решениях или рисках."
        if marks else ""
    )
    cothinking_block = (("<ко_мышление>\n" + body
                         + f"\n</ко_мышление>\nЭто заметки модели по ходу встречи, не речь участников.{bookmark_hint}\n\n")
                        if body else "")
    minutes_limit = min(minutes_cap, max(0, total - speech_min - len(cothinking_block) - 80))
    block = minutes_block(mpath, minutes_limit) if minutes_limit >= 200 else ""
    speech_limit = max(speech_min, total - len(cothinking_block) - len(block))
    return DebriefParts(speech_limit, cothinking_block, block)
