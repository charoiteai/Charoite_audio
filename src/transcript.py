"""Dependency-light transcript state; runtime must not import legacy ``main.py``."""
from __future__ import annotations

import dataclasses
import datetime as dt
import difflib
import pathlib
import re
import threading

import meeting_stamp
import privacy

# Легаси эпохи whisper: он галлюцинировал на тишине готовыми фразами из
# субтитров («продолжение следует…»), и мы вырезали их списком. GigaAM (Сбер),
# наш STT с 16.07, на тишине выдаёт blank — замер 23.07: за 2174 реплики фильтр
# не сработал ни разу, похожего мусора в стенограммах нет. Список оставлен как
# дешёвая страховка на случай отката к whisper; расширять его хардкодом НЕ надо
# — если GigaAM когда-то начнёт лить мусор, это будет другой мусор, и ловить
# его нужно классификатором (gen_hint уже видит реплику целиком), а не
# дописыванием строк сюда.
# Оба варианта каждой фразы: читатели сравнивают после strip(" .!») "), то есть
# без хвостовых точек — вариант с многоточием сам по себе недостижим (аудит
# 13.09, GLM M2).
NOISE = {"продолжение следует...", "продолжение следует", "субтитры делал dimatorzok",
         "спасибо за просмотр!", "спасибо за просмотр"}
#: что срезают читатели перед сравнением: пробелы, точки, «!», «»)» и настоящее
#: многоточие U+2026 — им фраза и записана в описании выше, а в наборе strip его не
#: было, так что «продолжение следует…» не ловилась никогда (DS r1 M3 по #555)
NOISE_STRIP = " .!»)…"


def is_noise(text: str) -> bool:
    """Реплика — галлюцинация STT на тишине. Один предикат на четырёх читателей
    (демон, CLI, пересборка, офлайн-расшифровка): копии strip-набора разъезжались."""
    return text.lower().strip(NOISE_STRIP) in NOISE


BLOCK_RE = re.compile(
    r"^\*\*(?P<spk>.+?)\*\*\s*\[(?P<t0>\d{1,2}:\d{2}(?::\d{2})?)"
    r"(?:\s*[–—-]\s*(?P<t1>\d{1,2}:\d{2}(?::\d{2})?))?\]\s*:\s*$",
    re.M | re.UNICODE)

def parse_blocks(text: str) -> list[dict]:
    """Разобрать стенограмму обратно в блоки — рядом с тем, кто их пишет.

    Формат заголовка знает ровно одно место в проекте: `_render` его строит,
    `parse_blocks` разбирает. Потребителям (графу, провенансу) не нужно
    угадывать регулярками, где кончается чужая реплика: два обхода по PR #438
    подряд дали Critical именно на самодельных эвристиках — сначала заголовок
    не находился вовсе, потом находился ЧУЖОЙ, из предыдущей реплики.

    Возвращает список словарей: speaker, time (начало реплики), start и end —
    смещения текста реплики в исходной строке. Для внешних стенограмм, писанных
    не нами, список будет пустым: это честный сигнал «формат не наш».
    """
    # Хвост файла — не реплика: после последнего блока `_render` кладёт
    # «--- ## Ко-мышление», а это заметки МОДЕЛИ. Без границы последний
    # говорящий «произносил» бы всё, что дописал туда демон (круг-5 по
    # PR #438, GLM Critical 1) — тот же класс, что минутки в провенансе.
    tail = notes_start(text)
    out: list[dict] = []
    for m in BLOCK_RE.finditer(text):
        if m.start() >= tail:
            break
        out.append({"speaker": m.group("spk").strip(),
                    "time": m.group("t0"),
                    "start": m.end(),
                    "end": len(text)})
        if len(out) > 1:
            out[-2]["end"] = m.start()
    for b in out:
        b["end"] = min(b["end"], tail)
    return out


NOTES_TITLE = "Ко-мышление"
NOTES_HEAD = f"\n---\n## {NOTES_TITLE}"
NOTES_SUFFIX = " (📌 КТ · 💎 факты · 💭 мысли)"   # заголовок хвоста в файле = NOTES_HEAD + NOTES_SUFFIX


def append_note(text: str, line: str) -> str:
    """Дописать строку в хвост «Ко-мышления» файла; хвоста нет — создать его
    тем же заголовком, что `Transcript._render`. Один владелец формата хвоста:
    пересборка дописывала бы строку итога в конец тела, и без секции она
    уходила бы в речь и хеш источника (Critical DS входного круга по №316)."""
    body = text.rstrip("\n")
    if NOTES_HEAD in body:
        return body + f"\n> {line}\n"
    return body + f"\n{NOTES_HEAD}{NOTES_SUFFIX}\n> {line}\n"


def speech_of(text: str) -> str:
    """Речь встречи — то, из чего собираются производные (минутки, разбор,
    тезисы): без H1 и без хвоста «Ко-мышление» (мысли модели, не сказанное).

    Одно определение на всех писателей: хеш речи в паспорте производной
    (`live_sidecar`) считался от текста С заголовком, а ретитл переписывает
    H1 (`# Встреча <штамп>` → `# Встреча <штамп> — <тема>`) — и после
    первого же ретитла минутки считались собранными по другой речи, что уже
    стоило LLM-вызова на пути правленой стенограммы (Critical DS входного
    круга по №309). Заголовок — не речь; правило живёт здесь, рядом с
    NOTES_HEAD, а не приватными копиями у писателей."""
    body = text.split(NOTES_HEAD, 1)[0]
    if body.startswith("# "):
        body = body.split("\n", 1)[1] if "\n" in body else ""
    # хвостовые переводы строк — не речь: у файла без хвоста тело кончается
    # пустой строкой, у файла с хвостом — нет, и первая же заметка ко-мышления
    # (или след канала, №234) сдвигала бы хеш речи на один «\n»
    return body.rstrip("\n")
# Шапка живого черновика минуток. Пишет демон (авто-черновик), снимает
# пересборка (rebuild_transcript.restamp_minutes) — литерал обязан совпадать,
# поэтому живёт здесь, в общем модуле документов.
MINUTES_DRAFT_MARK = "<!-- черновик, встреча идёт -->"


def notes_of(text: str) -> list[str]:
    """Строки хвоста «Ко-мышления» файла (без «> »): живые 📌/💭 и след записи.
    Разбор получает их ОТДЕЛЬНЫМ блоком «мысли модели, не речь», а не концом
    файла, который `debrief_excerpt` принимал за конец речи (критика DS и
    Important GLM входного круга по №317)."""
    cut = text.find(NOTES_HEAD)
    if cut < 0:
        return []
    return [line[2:].strip() for line in text[cut:].splitlines() if line.startswith("> ")]


def notes_start(text: str) -> int:
    """Где кончается сказанное и начинаются заметки модели (или len(text))."""
    cut = text.find(NOTES_HEAD)
    return cut if cut != -1 else len(text)


# Строка в шапке стенограммы, когда имена не разобраны. Живёт в самом файле, а
# не только в логе: человек открывает стенограмму, а не logs/, и «Собеседник
# 1..5» без объяснения читается как «программа не умеет». Причин две, и у
# каждой свой текст (№499): одно начало, по нему читатель узнаёт обе плашки
# и стенограммы, записанные до разделения. Хвост после префикса — список
# меток, которые ещё безымянны (№501); старые файлы этого хвоста не имеют.
NAMES_PENDING_PREFIX = "> ⚠️ Имена участников не определены"
# Модель молчала (пустой ответ, не-JSON, исключение): повтор, когда модель
# свободна, — честный совет.
NAMES_PENDING_NOTE = (
    f"{NAMES_PENDING_PREFIX}: модель не ответила на разборе. "
    "Метки остались «Собеседник N» — пересоберите встречу, когда модель "
    "свободна (кнопка «Пересобрать» или src/rebuild_transcript.py)."
)
# Модель ответила, но гварды доверия отвергли каждое имя: не звучало в
# разговоре, обращение к другому, владелец. Пересборка на том же тексте
# упрётся в те же гварды, поэтому совета «пересобрать» здесь нет (29.09: оба
# отказа на боевой встрече были верными, а плашка звала пересобрать).
NAMES_REJECTED_NOTE = (
    f"{NAMES_PENDING_PREFIX}: модель ответила, но ни одно из предложенных "
    "имён ({proposed}) не прошло проверку — не звучало в разговоре, "
    "обращение к другому, имя владельца или не имя. Метки остались "
    "«Собеседник N» — впишите имена вручную."
)
#: Строка в шапке, когда разметка микрофона без звонка свела всех в одну метку,
#: а живая сессия слышала несколько голосов (№559). Своя строка, не плашка
#: имён: совет «пересобрать» тут не поможет. Читателю нужен устойчивый префикс
#: до числа голосов — «рядом» с плашкой без списка такую плашку не снимают.
MIC_COLLAPSED_NOTE = ("> ⚠️ Разметка микрофона дала одну метку, а живая стенограмма слышала "
                      "голосов: {live}. Имя метке не присвоено, чтобы не отдать одному человеку "
                      "речь всех — впишите имена вручную.")
MIC_COLLAPSED_MARK = MIC_COLLAPSED_NOTE.split("{live}", 1)[0]
# Фраза есть только в плашке отказа гвардов; по ней отличаем причину, не
# сравнивая весь текст (старая плашка молчания её не содержит).
_REJECTED_MARK = "не прошло проверку"
_UNNAMED_MARK = " | безымянные: "
_TAIL_RE = re.compile(r" \| безымянные:.*$")
# Одна плашка в шапке: строка с префикса, без её окончания. Необязательный
# хвост совпадения — окончание этой строки и не больше одной пустой строки
# за ней (пробелы и табуляции до её окончания). Срезы правки — по группе
# `line`, как `rename_participants` режет хвост «Участники».
_BANNER_RE = re.compile(
    r"^(?P<line>" + re.escape(NAMES_PENDING_PREFIX) + r"[^\r\n]*)"
    r"(?:\r?\n(?:[ \t]*\r?\n)?)?",
    re.M)


@dataclasses.dataclass(frozen=True)
class NamesPending:
    """Потеря имён по тексту стенограммы: есть ли она, причина и метки.

    `reason` — ``silent`` (модель молчала), ``rejected`` (гварды отвергли
    все имена) или None, когда потери нет. `labels` — метки, которые ещё
    стоят в заголовках речи; пустой кортеж при `pending` — плашка без списка
    рядом с заметкой о свёрнутом микрофоне, снимать её нечем.
    """

    pending: bool
    reason: str | None
    labels: tuple[str, ...]


def names_pending_line(note: str, unnamed) -> str:
    """Строка плашки: прежний текст и хвост безымянных меток.

    Хвост идёт после неизменного текста причины, поэтому старые проверки
    «плашка целиком входит в файл» продолжают видеть note. Пустой набор —
    строка без хвоста.
    """
    base = note.rstrip()
    labels = sorted({str(label).strip() for label in unnamed if str(label).strip()})
    if not labels:
        return base
    return f"{base}{_UNNAMED_MARK}{', '.join(labels)}"


def _banner_line(head: str) -> str | None:
    """Группа `line` первой плашки в шапке или None. В хвосте та же строка — цитата."""
    match = _BANNER_RE.search(head)
    if match is None:
        return None
    return match.group("line")


def _listed_labels(line: str) -> tuple[str, ...] | None:
    """Метки из хвоста плашки. None — плашка старого файла, списка нет."""
    mark = line.rfind(_UNNAMED_MARK)
    if mark == -1:
        return None
    body = line[mark + len(_UNNAMED_MARK):]
    return tuple(part.strip() for part in body.split(",") if part.strip())


def _speech_speakers(text: str) -> tuple[str, ...]:
    """Метки заголовков речи, в порядке появления, без повторов.

    `parse_blocks` сам останавливается на `notes_start`: заголовок в
    ко-мышлении — цитата модели, не говорящий.
    """
    seen: list[str] = []
    for block in parse_blocks(text):
        speaker = block["speaker"]
        if speaker not in seen:
            seen.append(speaker)
    return tuple(seen)


def _neutral_remaining(speakers: tuple[str, ...]) -> tuple[str, ...]:
    """Нейтральные метки тела, кроме голого «Собеседник».

    Предикат — единственный, в `channel_labels`. Импорт ленивый: этот модуль
    берёт демон при старте, а `channel_labels` тянет стек аудио.
    """
    import channel_labels
    bare = channel_labels.NEUTRAL_OTHER
    return tuple(
        speaker for speaker in speakers
        if speaker != bare and channel_labels.is_neutral_label(speaker)
    )


def read_names_pending(text: str) -> NamesPending:
    """Есть ли потеря имён в тексте стенограммы. Файл не читает.

    Плашки нет — потери нет: нейтральные метки без плашки законны (модель
    честно ответила «имён не звучало»). Плашка со списком — оставшиеся метки
    это пересечение списка с заголовками речи. Плашка без списка (файлы до
    хвоста) — все нейтральные метки речи, кроме голого «Собеседник»; если
    рядом, до ко-мышления, стоит заметка о свёрнутом микрофоне, такую плашку
    не снимаем даже когда нумерованных меток не осталось.
    """
    cut = notes_start(text)
    head = text[:cut]
    line = _banner_line(head)
    if line is None:
        return NamesPending(False, None, ())
    reason = "rejected" if _REJECTED_MARK in line else "silent"
    listed = _listed_labels(line)
    speakers = _speech_speakers(text)
    if listed is None:
        remaining = _neutral_remaining(speakers)
        if remaining:
            return NamesPending(True, reason, remaining)
        if MIC_COLLAPSED_MARK in head:
            return NamesPending(True, reason, ())
        return NamesPending(False, None, ())
    body = set(speakers)
    remaining = tuple(label for label in listed if label in body)
    if not remaining:
        return NamesPending(False, None, ())
    return NamesPending(True, reason, remaining)


def names_banner_for(text: str) -> str:
    """Текст после переименования заголовков: снять плашку, оставить или
    переписать список.

    Оставшихся меток нет — строки плашки нет (плашка без списка рядом с
    заметкой о свёрнутом микрофоне остаётся: читатель докладывает потерю).
    Часть списка названа — хвост короче, порядок прежний. Список совпал с
    заголовками — строка не переписывается. Плашка без списка не обрастает
    списком задним числом: исходный набор меток уже неизвестен.
    Перепись режет по границам группы `line`: окончание строки и всё после
    него не трогаются.
    """
    cut = notes_start(text)
    head, tail = text[:cut], text[cut:]
    match = _BANNER_RE.search(head)
    if match is None:
        return text
    line = match.group("line")
    info = read_names_pending(text)
    if not info.pending:
        # Снимается всё совпадение: строка плашки, её окончание и не больше
        # одной пустой строки за ней. Заголовок реплики сразу за плашкой остаётся.
        return head[:match.start()] + head[match.end():] + tail
    listed = _listed_labels(line)
    if listed is None or set(info.labels) == set(listed):
        return text
    base = _TAIL_RE.sub("", line).rstrip()
    rewritten = f"{base}{_UNNAMED_MARK}{', '.join(info.labels)}"
    return head[:match.start("line")] + rewritten + head[match.end("line"):] + tail


@dataclasses.dataclass(frozen=True, slots=True)
class AcceptedPortion:
    """One post-dedup speech body and its capture-time display metadata."""

    index: int
    stamp: str
    speaker: str
    body: str


class Transcript:
    """Стенограмма репликами по спикерам: соседние чанки одного голоса склеиваются.

    Файл перезаписывается целиком (реплики + заметки ко-мышления в конце).
    """

    # Пока говорит тот же спикер — клеим в ОДИН абзац; новый блок только после
    # смены спикера или совсем длинной паузы (иначе стенограмма рвётся на строчки).
    SPLIT_GAP = 180.0

    def __init__(self, out_dir: pathlib.Path):
        out_dir.mkdir(exist_ok=True)
        # Секунды в штампе и отказ писать поверх — не косметика. Авто-рестарт
        # после сбоя поднимает демон через 2 секунды, то есть в 58 случаях из 60
        # внутри той же минуты: со штампом до минут новый процесс открывал файл
        # прошлой встречи и затирал её первым же _save(), а .pcm обнулял open("wb").
        # Час разговора исчезал вместе со страховочной записью.
        # Формат — в meeting_stamp: этим же именем демон называет записи
        # каналов, а rebuild_transcript их ищет. Своя strftime здесь была бы
        # четвёртым независимым представлением одного и того же имени.
        stamp = meeting_stamp.now()
        self.path = out_dir / f"{stamp}.md"
        n = 1
        while self.path.exists():
            self.path = out_dir / f"{stamp}-{n}.md"
            n += 1
        self.stamp = self.path.stem
        self._title = f"# Встреча {stamp}"
        # блок: [t_start, t_last, speaker, text]
        self._blocks: list[list] = []
        # Accepted speech is immutable, unlike display labels and block markup.
        self._speech_portions: list[tuple[str, str, str]] = []
        self._notes: list[str] = []
        self._names: dict[str, str] = {}  # канальная метка → опознанное имя
        self._prev_chunk: dict[str, str] = {}  # спикер → последний чанк (дедуп швов)
        # спикер → номер последнего распознанного чанка метки: int или (канал, n);
        # текст в _prev_chunk — ИСТОЧНИК шва для следующего чанка (после чанка,
        # съеденного целиком, это текст соседа, а номер — съеденного: пара
        # «источник + последний номер», а не «текст чанка N» — DS по #453)
        self._prev_seq: dict[str, int | tuple[str, int] | None] = {}
        self._prev_no: dict[str, int] = {}   # спикер → порядковый номер его последнего add (свежесть)
        self._add_no = 0
        self._participants: list[str] = []  # групповая встреча: кто звучал
        self._lock = threading.Lock()
        self._save()

    # Соседние чанки перекрываются, и STT распознаёт общий кусок ПО-РАЗНОМУ:
    # «Вот тут, на самом деле…» / «Тут, на самом деле…», «в магине» / «в кабинете».
    # Точное сравнение слов такое не ловит — сверяем нечётко (замер 22.07: склейки
    # были в 41 реплике из 2556, в худшей встрече 28 из 212).
    _DUPLICATE_RATIO = 0.8  # ниже 0.75 начинает резать живую речь
    _MIN_DUP_WORDS = 3  # «Да. Да.» — нормальная речь, не склейка

    @staticmethod
    def _norm_words(text: str) -> list[str]:
        return re.findall(r"[\w-]+", text.lower())

    @classmethod
    def _norm_tokens(cls, text: str) -> list[tuple[int, str]]:
        """(номер токена text.split(), нормализованное слово) — одна система
        индексов для совпадений и для реза: параллельные списки без общего
        источника и были багом шва (критика DS r1 по #555)."""
        return [(i, w) for i, tok in enumerate(text.split()) for w in cls._norm_words(tok)]

    @classmethod
    def _similar(cls, a: list[str], b: list[str]) -> float:
        """Похожесть по словам, а не по буквам: одна кривая буква не рушит счёт."""
        if not a or not b:
            return 0.0
        return difflib.SequenceMatcher(None, a, b).ratio()

    @classmethod
    def _cut_overlap(cls, prev: str, new: str) -> str:
        """Режет повтор шва: хвост предыдущего чанка обычно повторяется в начале нового."""
        pw = cls._norm_words(prev)
        words = new.split()
        # Совпадения считаются по нормализованным словам, рез — по токенам
        # new.split(); _norm_tokens держит их в одной системе индексов. До 13.09
        # индексы блоков применялись к words напрямую: токен без букв («—»,
        # «...») сдвигал рез, и шовное слово дублировалось (аудит 13.09, DS M1).
        # Токен из двух слов («1.5», «т.е.») режется целиком — в хвост или в
        # огрызок: дубль полутокена дешевле потери речи (DS/GLM r1 по #555).
        tokens = cls._norm_tokens(new)
        nw = [w for _, w in tokens]
        owner = [i for i, _ in tokens]
        if not pw or not nw:
            return new

        def tail_from(k: int) -> list[str]:
            """Токены new, начиная с того, которому принадлежит nw[k]."""
            return words[owner[k]:] if k < len(nw) else []

        # Границу перекрытия не угадываем по длине, а вычисляем по совпадающим
        # кускам. Берём все блоки, а не самый длинный: одно расслышанное иначе
        # слово («будет, то очень хорошо» / «будет хорошо») рвёт совпадение
        # надвое, и по одному куску конец перекрытия не найти.
        blocks = [
            b
            for b in difflib.SequenceMatcher(None, pw, nw).get_matching_blocks()
            if b.size
        ]
        if blocks:
            first, last = blocks[0], blocks[-1]
            matched = sum(b.size for b in blocks)
            # Склейка выглядит так: общее начинается в НАЧАЛЕ нового чанка (STT
            # порой лепит спереди «а вот») и дотягивается до КОНЦА предыдущего.
            # Совпадение в середине — обычный повтор слова в живой речи.
            at_start = first.b <= 2
            at_end = last.a + last.size >= len(pw) - 1
            # 0.8, а не 0.6: «посмотреть на бюджет» / «посмотреть на сроки» —
            # разные мысли с общим началом, их совпадение как раз 0.75.
            enough = (
                matched >= cls._MIN_DUP_WORDS
                and matched >= 0.8 * min(len(pw), len(nw))
            )
            if enough and at_start and at_end:
                rest = tail_from(last.b + last.size)
                # Огрызок в одно слово — хвост неверно расслышанной концовки
                # («…нету адреса» / «…нету адреса»). Мусор, а не прирост.
                if len(rest) <= 1 and cls._similar(pw, nw) >= cls._DUPLICATE_RATIO:
                    return ""
                return " ".join(rest)

        # Короткий хвост совпал точно — прежнее поведение, для «на» и «что»
        for k in range(min(8, len(pw), len(nw)), 1, -1):
            if pw[-k:] == nw[:k]:
                return " ".join(tail_from(k))
        return new

    @staticmethod
    def _seq_key(seq):
        """Один домен номеров — (канал, n): голый int живёт в канале «_»
        (CLI, тесты), чтобы соседство не выбиралось по типу аргумента (GLM #453)."""
        if seq is None:
            return None
        return seq if isinstance(seq, tuple) else ("_", seq)

    def _adjacent(self, label: str, seq) -> bool:
        """Последний текст метки — из соседнего чанка того же канала? Без
        номеров — да (как раньше). Одна метка может звучать в двух каналах
        (владелец в микрофоне и в эхе): счётчики разных каналов не
        сравниваются как один (DS r2)."""
        if seq is None:
            return True
        prev_seq = self._prev_seq.get(label)
        if prev_seq is None:
            return False      # номер соседа неизвестен (текст без номера) — не сосед (luna r2)
        return prev_seq == (seq[0], seq[1] - 1)

    def add(self, text: str, speaker: str | None = None,
            seam_with: str | None = None, seq: int | tuple[str, int] | None = None,
            head: bool = True) -> str | None:
        """Добавляет чанк; возвращает реально добавленный текст (после дедупа) или None.

        Шов перекрытия (0,5 с звука) живёт между СОСЕДНИМИ чанками одного
        канала и только в голове чанка. `seq` — номер чанка в канале, лучше
        парой `(канал, n)`: сосед — ровно `n - 1` того же канала, часы и
        очередь STT ни при чём (без `seq` — как раньше, любой предыдущий
        текст метки). `head=False` — кусок не из
        головы чанка (второй голос того же чанка): шва у него нет вовсе.
        `seam_with` — метка, под которой этот канал писал предыдущий чанк,
        если она сменилась (лаг → здоровый: канал «Собеседник» → голос
        «Собеседник 3»); тогда шов сверяется с ней, а не со своей меткой —
        источник один (№69, DeepSeek по #362 и круг-1 по #452). Чужой канал
        так не сверяется: повтор слов другим человеком — речь, не шов.
        """
        now = dt.datetime.now()
        spk = speaker or "—"
        seq = self._seq_key(seq)
        with self._lock:
            spk = self._names.get(spk, spk)
            prev, source = "", ""
            if head:
                other = self._names.get(seam_with, seam_with) if seam_with else None
                if other and other != spk and self._adjacent(other, seq):
                    prev, source = self._prev_chunk.get(other, ""), other
                elif self._adjacent(spk, seq):
                    prev, source = self._prev_chunk.get(spk, ""), spk
            if prev:
                text = self._cut_overlap(prev, text)
                if not text:
                    # Чанк съеден целиком, но он БЫЛ распознан: следующий чанк
                    # перекрывается с его хвостом, то есть с текстом-источником,
                    # и цепочка соседей не рвётся (DS, круг-2 #452). Источник —
                    # прежняя метка канала? Её номер продвигается тоже: лаг может
                    # вернуться на один цикл, и её голова — сосед (GLM #453).
                    self._prev_chunk[spk] = prev
                    self._prev_seq[spk] = seq
                    if source and source != spk:
                        self._prev_seq[source] = seq
                    self._add_no += 1
                    self._prev_no[spk] = self._add_no
                    return None
            self._speech_portions.append((f"{now:%H:%M}", spk, text))
            self._prev_chunk[spk] = text
            self._prev_seq[spk] = seq
            self._add_no += 1
            self._prev_no[spk] = self._add_no
            if self._blocks:
                b = self._blocks[-1]
                same = b[2] == spk and (now - b[1]).total_seconds() < self.SPLIT_GAP
                if same:
                    b[3] = f"{b[3]} {text}"
                    b[1] = now
                else:
                    self._blocks.append([now, now, spk, text])
            else:
                self._blocks.append([now, now, spk, text])
        self._save()
        return text

    def note(self, line: str):
        """Заметка ко-мышления (📌/💎/💭) — в конец файла, отдельным разделом.

        Путь машины снимается до записи: пересборка может выйти раньше своего
        скраба, и тогда живой файл и есть стенограмма встречи.
        """
        with self._lock:
            line, _n = privacy.scrub_local_paths(line)
            self._notes.append(f"{dt.datetime.now():%H:%M} {line}")
        self._save()

    def display_name(self, speaker: str) -> str:
        with self._lock:
            return self._names.get(speaker, speaker)

    def rename_speaker(self, old: str, new: str):
        """Опознали имя из разговора: заменить метку задним числом во всех блоках."""
        with self._lock:
            self._names[old] = new
            for b in self._blocks:
                if b[2] == old:
                    b[2] = new
            # Шов живёт под новой меткой: без переноса следующий чанк того же
            # голоса сверялся с пустотой, и стык после переименования
            # дублировался (найдено тестом №69).
            if old in self._prev_chunk:
                # Новая метка уже писала (человек назван раньше, чем опознан
                # голос)? Остаётся более свежий текст, а не затирается чужим.
                # свежесть — по порядку add, не по номеру чанка: два голоса
                # одного чанка делят номер (luna r2)
                newer = self._prev_no.get(old, 0) >= self._prev_no.get(new, 0)
                if new not in self._prev_chunk or newer:
                    self._prev_chunk[new] = self._prev_chunk.pop(old)
                    self._prev_seq[new] = self._prev_seq.pop(old, None)
                    self._prev_no[new] = self._prev_no.pop(old, 0)
                else:
                    self._prev_chunk.pop(old)
                    self._prev_seq.pop(old, None)
                    self._prev_no.pop(old, None)
        self._save()

    def set_participants(self, names: list[str]):
        """Групповая встреча: список звучавших имён — в шапку стенограммы."""
        with self._lock:
            self._participants = list(names)
        self._save()

    def _render(self) -> str:
        parts = [self._title]
        if self._participants:
            parts.append(f"Участники (звучали в разговоре): {', '.join(self._participants)}")
        parts.append("")
        for t0, t1, spk, text in self._blocks:
            span = f"{t0:%H:%M}" if f"{t0:%H:%M}" == f"{t1:%H:%M}" else f"{t0:%H:%M}–{t1:%H:%M}"
            parts.append(f"**{spk}** [{span}]:")
            parts.append(text)
            parts.append("")
        if self._notes:
            parts.append("---")
            parts.append(f"## {NOTES_TITLE}{NOTES_SUFFIX}")
            parts.extend(f"> {n}" for n in self._notes)
        return "\n".join(parts) + "\n"

    def _save(self):
        # Под локом целиком: _save дёргают 4 треда (stt/think/deep/name), а tmp-путь
        # один — конкурентные write_text мешали байты, второй replace ловил
        # FileNotFoundError и убивал stt_loop (профиль инцидента «стенограмма молчит»)
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(self._render(), encoding="utf-8")
            tmp.replace(self.path)

    def tail(self, max_chars: int) -> str:
        with self._lock:
            out: list[str] = []
            total = 0
            for t0, _t1, spk, text in reversed(self._blocks):
                s = f"[{t0:%H:%M}] {spk}: {text}"
                total += len(s) + 1
                if total > max_chars:
                    if not out:  # монолог длиннее лимита: отдать усечённый хвост,
                        out.append(s[-max_chars:])  # иначе ⚡/☁️ молча глотали вопрос
                    break
                out.append(s)
        return "\n".join(reversed(out))

    def speech_tail(self, max_chars: int) -> str:
        """Хвост РЕЧИ: тексты блоков без метки времени и подписи говорящего,
        строка на блок, срез по длине текста — как у `tail` (блок длиннее
        лимита отдаётся своим хвостом, а не пустотой).

        Для сверки слов с узлами графа (авто-⏮, №776): в `tail` «[10:41]»
        давало узлу «Система 41» код «41», а подпись говорящего с номером — «1»;
        проигрыш 52 встреч 08–22.10: 70 показов из 152 сняты, выборка 10 из 10
        ложные. Участие в
        встрече — не упоминание: подпись говорящего в сверку не идёт."""
        with self._lock:
            out: list[str] = []
            total = 0
            for _t0, _t1, _spk, text in reversed(self._blocks):
                total += len(text) + 1
                if total > max_chars:
                    if not out:
                        out.append(text[-max_chars:])
                    break
                out.append(text)
        return "\n".join(reversed(out))

    def full(self) -> str:
        with self._lock:
            return "\n".join(
                f"[{t0:%H:%M}] {spk}: {text}"
                for t0, _t1, spk, text in self._blocks
            )

    def accepted_cursor(self):
        """Current immutable speech boundary, also used to position channel events."""
        from feed_contract import SpeechCursor
        with self._lock:
            return SpeechCursor(len(self._speech_portions))

    def accepted_portions(self, start: int = 0, stop: int | None = None) -> tuple[AcceptedPortion, ...]:
        """A locked snapshot of post-dedup speech, without mutable block markup.

        Absolute portion indices are stable within this Transcript instance. The
        body is the accepted Unicode text; callers translate character offsets
        to UTF-8 byte offsets before building source references.
        """
        with self._lock:
            end = len(self._speech_portions) if stop is None else stop
            if (type(start) is not int or type(end) is not int
                    or start < 0 or start > end or end > len(self._speech_portions)):
                raise ValueError("accepted portion range outside journal")
            return tuple(AcceptedPortion(i, *self._speech_portions[i]) for i in range(start, end))

    def participants(self) -> list[str]:
        """Кто звучал на встрече: шапка (set_participants) плюс метки говорящих
        из блоков, в порядке появления, без повторов. Заглушки («Собеседник 2»,
        «Я») здесь НЕ фильтруются — это делает потребитель
        (action_items.participants_set). Структурный источник вместо разбора
        текста: full() отдаёт «[чч:мм] Имя: …», а файл — «**Имя** [чч:мм]:»,
        и regex по одному формату слеп ко второму (Critical GLM/DS, круг 1 #510)."""
        with self._lock:
            names: list[str] = []
            for raw in self._participants:
                clean = str(raw or "").strip()
                if clean and clean not in names:
                    names.append(clean)
            for _t0, _t1, spk, _text in self._blocks:
                clean = str(spk or "").strip()
                if clean and clean not in names:
                    names.append(clean)
        return names

    def last(self) -> str:
        with self._lock:
            return self._blocks[-1][3] if self._blocks else ""

    def last_block(self) -> tuple[int, dt.datetime, str, str] | None:
        """(index, t_last, спикер, текст) последнего блока — для семантической разметки."""
        with self._lock:
            if not self._blocks:
                return None
            i = len(self._blocks) - 1
            _t0, t1, spk, text = self._blocks[i]
            return i, t1, spk, text

    def update_block_text(self, idx: int, old_text: str, new_text: str) -> bool:
        """Заменить текст блока, только если он не дописался с момента снапшота."""
        with self._lock:
            if 0 <= idx < len(self._blocks) and self._blocks[idx][3] == old_text:
                self._blocks[idx][3] = new_text
                ok = True
            else:
                ok = False
        if ok:
            self._save()
        return ok

    def notes(self) -> list[str]:
        with self._lock:
            return list(self._notes)

    def names(self) -> dict[str, str]:
        """Опознанные за встречу имена: «Собеседник N» → «Алексей».

        Нужны пересборке: без них rebuild диаризует заново и заново гадает
        имена, теряя всё, что демон выяснил за час разговора.
        """
        with self._lock:
            return dict(self._names)
