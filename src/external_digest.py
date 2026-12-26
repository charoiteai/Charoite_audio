"""Bounded, all-or-nothing generation for imported audio only."""
from __future__ import annotations

from collections.abc import Callable, Iterator

CHUNK_CHARS_PER_TOKEN = 2
CHUNK_CONTEXT_RESERVE_TOKENS = 512
CHUNK_MAP_OUTPUT_TOKENS = 1200
CHUNK_FINAL_OUTPUT_TOKENS = 2048
CHUNK_MAX_SPEECH_CHARS = 10_000
CHUNK_OVERLAP_CHARS = 800
CHUNK_MAX_REDUCE_ROUNDS = 6

_DEBRIEF_MAP_PROMPT = (
    "Извлеки из этого фрагмента стенограммы все важные факты для последующего итогового разбора:\n"
    "- прозвучавшие вопросы и ответы (или пометка «открыт»)\n"
    "- принятые решения и договорённости с точными именами, цифрами и сроками\n"
    "- задачи в формате «- **Кто** — что — срок»\n"
    "- открытые вопросы, варианты решений и конкретные рекомендации из этого фрагмента.\n"
    "Пиши сухо, телеграфно, по-русски, списками «- …». Не выдумывай фактов вне фрагмента."
)
_DEBRIEF_REDUCE_PROMPT = (
    "Объедини сводки соседних фрагментов одной встречи в единую компактную сводку без повторов:\n"
    "- сохрани все уникальные решения, задачи («- **Кто** — что — срок»), вопросы/ответы, цифры, имена и сроки;\n"
    "- убери дубли, возникшие на стыках фрагментов;\n"
    "- если поздний фрагмент отвечает на ранний вопрос или уточняет/отменяет раннее решение — оставь актуальный итог.\n"
    "Пиши сухо, по-русски, списками «- …». Не выдумывай новых фактов."
)
_DEBRIEF_FINAL_PREFIX = (
    "Ниже полные сводки всех частей встречи по порядку — от начала до конца без пропусков. "
    "Собери из них один связный итоговый разбор без повторов и без потери решений, задач и вопросов "
    "из начала, середины и конца встречи. Если поздний фрагмент уточняет или отвечает на ранний — отрази актуальный итог.\n\n"
)
_THESES_MAP_PROMPT = (
    "Выдели из этого фрагмента стенограммы всё по-настоящему ценное, каждое с новой строки со строгим префиксом:\n"
    "📌 — контрольная точка: решение, договорённость, срок, поручение (кто/что/когда)\n"
    "💎 — ценная информация: цифра, имя, обещание, условие, риск\n"
    "💭 — мысль: противоречие, упущенный вопрос, скрытый риск\n"
    "Телеграфно, по-русски, без вступлений. Сохраняй точные формулировки решений, задач и цифр из фрагмента."
)
_THESES_REDUCE_PROMPT = (
    "Объедини тезисы соседних фрагментов одной встречи в компактный список без повторов, "
    "сохраняя строгие префиксы (📌, 💎, 💭) и все уникальные решения, поручения, сроки, цифры и риски. "
    "Убери дубли со стыков фрагментов; при уточнении в позднем фрагменте оставь актуальную версию. "
    "Телеграфно, по-русски, без вступлений."
)
_THESES_FINAL_PREFIX = (
    "Ниже тезисы всех частей встречи по порядку — от начала до конца без пропусков. "
    "Собери один связный список без повторов и без потери решений, задач и фактов из середины встречи.\n\n"
)


class ChunkedGenerationError(RuntimeError):
    """Raised when a required fragment, reduction, or synthesis call fails."""


def split_speech_chunks(speech: str, *, max_chars: int,
                        overlap_chars: int = CHUNK_OVERLAP_CHARS) -> Iterator[str]:
    """Cover the entire input. Prefer speaker/word boundaries, even across a long turn."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    overlap = min(max(0, overlap_chars), max_chars // 4)
    snap = min(400, max_chars // 4)
    start = 0
    while start < len(speech):
        end = start + max_chars
        if end >= len(speech):
            yield speech[start:]
            break
        for sep in ("\n**", "\n\n", "\n", " "):
            pos = speech.rfind(sep, end - snap, end)
            if pos != -1:
                end = pos + 1
                break
        yield speech[start:end]
        start = end - overlap
        if overlap:
            # Start before the nominal overlap, so a cut never shortens it.
            header = speech.rfind("\n**", start - snap, start)
            if header != -1:
                start = header + 1


def _input_chars(num_ctx: int, output_tokens: int, overhead: int) -> int:
    """Estimate the Russian input budget after output, framing and prompt text."""
    reserve = min(CHUNK_CONTEXT_RESERVE_TOKENS, max(128, num_ctx // 8))
    limit = (num_ctx - output_tokens - reserve) * CHUNK_CHARS_PER_TOKEN - overhead
    if limit < 400:
        raise ChunkedGenerationError("insufficient context for the requested document")
    return limit


def fit_all(speech: str, *, limit: int, chunk_budget: int,
            summarize: Callable[[str, bool], str]) -> str:
    """Summarize every part in order. Never fall back to excerpts or a partial digest."""
    if not speech.strip():
        raise ChunkedGenerationError("empty speech")
    if len(speech) <= limit:
        return speech
    text = speech
    for level in range(CHUNK_MAX_REDUCE_ROUNDS + 1):
        # Overlap source speech, not the summaries already carrying the overlap.
        parts = list(split_speech_chunks(text, max_chars=chunk_budget,
                                         overlap_chars=0 if level else CHUNK_OVERLAP_CHARS))
        results = []
        for index, part in enumerate(parts, 1):
            summary = summarize(part, bool(level)).strip()
            if not summary:
                raise ChunkedGenerationError(f"empty reply for part {index}/{len(parts)}")
            results.append(f"[Часть {index} из {len(parts)}]\n{summary}")
        combined = "\n\n".join(results)
        if len(combined) <= limit:
            return combined
        if len(combined) >= len(text):
            break
        text = combined
    raise ChunkedGenerationError("summaries do not fit the final context")


def fit_minutes(client, speech: str, *, extra_chars: int, busy_wait: float) -> str:
    """Use the standard localized summary prompt and the configured small model."""
    limit = _input_chars(client.num_ctx, 512, 2000 + extra_chars)
    client._fell_back_local = False

    def summarize(part: str, reducing: bool) -> str:
        return "".join(client.summary(part, busy_wait=busy_wait, strict=True))

    return fit_all(speech, limit=limit, chunk_budget=min(limit, CHUNK_MAX_SPEECH_CHARS),
                   summarize=summarize)


def generate_chunked_artifact(
    client,
    cfg: dict,
    *,
    speech: str,
    system: str,
    task: str,
    kind: str = "debrief",
    recording_note: str | None = None,
    gctx: str = "",
    cothinking_block: str = "",
    minutes_block_text: str = "",
    default_num_ctx: int = 8192,
    temperature: float | None = None,
    think: bool | None = False,
    timeout: float = 300,
    revive: bool = False,
    busy_wait: float | None = None,
    before_request=None,
) -> str:
    """Keep source coverage independent of optional graph and meeting context."""
    settings = cfg["llm"]
    num_ctx = min(int(settings.get("num_ctx") or default_num_ctx), default_num_ctx)
    rec_block = client.recording_block(recording_note)
    final_tokens = min(CHUNK_FINAL_OUTPUT_TOKENS, max(256, num_ctx // 4))
    map_tokens = min(CHUNK_MAP_OUTPUT_TOKENS, max(256, num_ctx // 5))
    if kind == "theses":
        extract, reduce, prefix = _THESES_MAP_PROMPT, _THESES_REDUCE_PROMPT, _THESES_FINAL_PREFIX
    else:
        extract, reduce, prefix = _DEBRIEF_MAP_PROMPT, _DEBRIEF_REDUCE_PROMPT, _DEBRIEF_FINAL_PREFIX

    def call(prompt: str, tokens: int) -> str:
        if before_request:
            before_request()
        reply = client.complete(
            prompt, system=system, model=settings["model"], think=think,
            num_ctx=num_ctx, num_predict=tokens, temperature=temperature,
            timeout=timeout, revive=revive, busy_wait=busy_wait, strict=True,
        )
        if not reply or not reply.strip():
            raise ChunkedGenerationError(f"empty {kind} reply")
        return reply.strip()

    # Leave space for the system instruction, headers and the user's recording note.
    fixed = len(system) + len(rec_block) + 160
    available = _input_chars(num_ctx, final_tokens, fixed + len(task) + len(prefix))
    graph = ("Память прошлых встреч — только для узнавания имён и терминов, "
             f"не источник задач и рекомендаций:\n{gctx}\n\n" if gctx else "")
    # Keep whole optional blocks, without cutting a quoted instruction in half.
    context = ""
    for block in (cothinking_block, minutes_block_text, graph):
        if len(context) + len(block) <= available // 2:
            context += block
    limit = min(available - len(context), CHUNK_MAX_SPEECH_CHARS)
    if len(speech) <= limit:
        if not speech.strip():
            raise ChunkedGenerationError("empty speech")
        return call(f"Стенограмма ЭТОЙ встречи:\n{speech}\n\n{context}{rec_block}{task}", final_tokens)

    def summarize(part: str, reducing: bool) -> str:
        instruction = reduce if reducing else extract
        header = "Сводки соседних фрагментов" if reducing else "Фрагмент стенограммы"
        return call(f"{header}:\n\n{part}\n\n{rec_block}{instruction}", map_tokens)

    budget = _input_chars(num_ctx, map_tokens, fixed + max(len(extract), len(reduce)))
    summaries = fit_all(speech, limit=limit, chunk_budget=min(budget, CHUNK_MAX_SPEECH_CHARS),
                        summarize=summarize)
    return call(f"Сводки всех частей:\n{summaries}\n\n{context}{rec_block}{prefix}{task}", final_tokens)
