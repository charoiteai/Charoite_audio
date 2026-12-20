"""Wave 5b Layer 5: deterministic Patterns & Lessons engine with graph-scoped Markdown SoT.

Detects recurring blockers, decision churn, and chronic open loops strictly from
independent primary evidence (`origin != 'dossier_derived'`, non-archive, non-service)
with a mandatory floor of `min_sources >= 3` independent sources per pattern.

Key invariants:
- Every inferred pattern carries immutable `origin = "model_inferred"` and NEVER
  masquerades as a primary fact or auto-confirms itself.
- `_memory/_patterns_lessons.md` is strictly `scope: graph`, stored in a `_`-prefixed
  service folder excluded from primary fact indexing (zero self-contamination).
- Merging on write preserves owner `review_status` (`pending | confirmed | dismissed`),
  per-pattern `owner_note`, disappeared owner-reviewed patterns (marked `inactive`),
  and the manual `## Заметки владельца` section byte-for-byte.

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

from collections.abc import Sequence
import dataclasses
import datetime as dt
import hashlib
import os
import pathlib
import re
import stat

from charoite_graph import frontmatter, graph_names, graph_projection, graph_schema, owner_profile, safe_write
from charoite_graph.text_norm import fold

DEFAULT_PATTERNS_REL = "_memory/_patterns_lessons.md"
MAX_PATTERNS_BYTES = 512 * 1024
MIN_INDEPENDENT_SOURCES = 3
DEFAULT_MIN_SPAN_DAYS = 7

VALID_PATTERN_KINDS: frozenset[str] = frozenset({
    "recurring_blocker",
    "decision_churn",
    "chronic_open_loop",
})
VALID_REVIEW_STATUSES: frozenset[str] = frozenset({
    "pending",
    "confirmed",
    "dismissed",
})
VALID_PATTERN_STATES: frozenset[str] = frozenset({
    "active",
    "inactive",
})

_WIKILINK_RE = re.compile(r"(?<!\!)\[\[([^\]|#\r\n]+)(?:#[^\]|\r\n]*)?(?:\|[^\]\r\n]*)?\]\]")
_DATE_PREFIX_RE = re.compile(r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}(?![0-9])")
_DATE_ANY_RE = re.compile(r"(?<![0-9])20[0-9]{2}-[0-9]{2}-[0-9]{2}(?![0-9])")
_CONFLICT_COPY_RE = re.compile(r"\s*(?:\([^)]*conflict[^)]*\)|conflicted copy.*|\bкопия\s*\d*)$", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё0-9_-]{3,}")
_META_TAG_RE = re.compile(r"\[[A-Za-z_]+\s*:[^\]]*\]")
_SCOPE_LINE_RE = re.compile(r"(?im)^\s*scope\s*:\s*(.*?)\s*$")
_UNSUPPORTED_LINE_SEP_RE = re.compile(r"[\r\x85\u2028\u2029]")
_PATTERN_START_RE = re.compile(r"^<!--\s*pattern:start\s+(pat_[0-9a-f]{16})\s*-->$")
_PATTERN_END_RE = re.compile(r"^<!--\s*pattern:end\s*-->$")
_MANUAL_HEADING = "## Заметки владельца"

# Stop-words and generic meeting words excluded from fallback token clustering so
# unrelated facts sharing generic terms ("релиз", "задача", "план") never merge.
_GENERIC_WORDS: frozenset[str] = frozenset({
    "релиз", "релиза", "задача", "задачи", "задачу", "вопрос", "вопросы", "встреча",
    "план", "планы", "статус", "проект", "проекта", "работа", "работы", "команда",
    "срок", "сроки", "обсудили", "решили", "проверить", "сделать", "нужно", "надо", "после",
    "перед", "через", "также", "будет", "было", "если", "чтобы", "когда", "этого", "этом",
    "release", "task", "tasks", "meeting", "plan", "status", "project", "work", "team",
    "issue", "issues", "check", "update", "review", "need", "should", "after", "before",
    "with", "from", "that", "this", "have", "will", "about", "there", "their",
})


class PatternStoreError(ValueError):
    """Raised when `_patterns_lessons.md` has invalid structure, duplicate IDs, or unsafe paths."""


@dataclasses.dataclass(frozen=True)
class PatternEvidence:
    """One verifiable primary-source evidence item backing an inferred pattern."""
    fact_id: str
    rel: str
    date: str
    text: str


@dataclasses.dataclass(frozen=True)
class PatternEntry:
    """One inferred pattern with immutable `origin='model_inferred'` and owner review metadata."""
    pattern_id: str
    kind: str
    topic_key: str
    label: str
    origin: str
    status: str
    review_status: str
    sources: tuple[str, ...]
    evidence: tuple[PatternEvidence, ...]
    owner_note: str = "—"


@dataclasses.dataclass(frozen=True)
class PatternsDocument:
    """Parsed graph-local `_memory/_patterns_lessons.md` document."""
    present: bool
    patterns: tuple[PatternEntry, ...]
    manual_section: str


_EMPTY_DOC = PatternsDocument(present=False, patterns=(), manual_section="—\n")


def make_pattern_id(kind: str, topic_key: str) -> str:
    """Deterministic content-addressed pattern ID stable across rebuilds."""
    payload = f"{fold(kind.strip())}\0{fold(topic_key.strip())}".encode("utf-8")
    return "pat_" + hashlib.sha256(payload).hexdigest()[:16]


def _is_service_rel(rel: str, schema: graph_schema.GraphSchema | None = None) -> bool:
    parts = pathlib.PurePosixPath((rel or "").replace("\\", "/")).parts
    for part in parts:
        if fold(part).startswith("_"):
            return True
        if schema is not None and schema.is_service_name(part):
            return True
    return False


def _source_independence_key(rel: str) -> str:
    """Canonical key for deduplicating copies/aliases of the same meeting or note file."""
    clean = (rel or "").strip().replace("\\", "/")
    stem = pathlib.PurePosixPath(clean).stem
    stem = _CONFLICT_COPY_RE.sub("", stem).strip()
    return fold(stem or clean)


def _extract_fact_date(valid_from: str, rel: str) -> dt.date | None:
    for candidate in (valid_from or "", rel or ""):
        m = _DATE_ANY_RE.search(candidate)
        if m:
            try:
                return dt.date.fromisoformat(m.group(0))
            except ValueError:
                continue
    return None


def _norm_fact_text(text: str) -> str:
    cleaned = _META_TAG_RE.sub(" ", text or "")
    return " ".join(fold(cleaned).split())


def _topic_for_fact(rel: str, text: str) -> tuple[str, str] | None:
    """Derive a stable `(topic_key, display_label)` without generic-word collisions or chaining."""
    # Priority 1: explicit non-meeting [[wikilink]] inside fact text
    for m in _WIKILINK_RE.finditer(text or ""):
        raw = m.group(1).strip()
        stem = graph_names.link_target_stem(raw)
        if not stem or _DATE_PREFIX_RE.match(stem):
            continue
        display = pathlib.PurePosixPath(raw.replace("\\", "/")).stem
        return f"node:{fold(stem)}", display

    # Priority 2: canonical node stem when fact resides inside a non-meeting node file
    clean_rel = (rel or "").strip().replace("\\", "/")
    stem = pathlib.PurePosixPath(clean_rel).stem
    if stem and not _DATE_PREFIX_RE.match(stem):
        return f"node:{fold(stem)}", stem

    # Priority 3: >= 2 specific non-generic tokens from the fact text (never 1 generic word)
    stripped = _META_TAG_RE.sub(" ", text or "")
    specific: list[str] = []
    seen: set[str] = set()
    for m in _TOKEN_RE.finditer(stripped):
        tok = fold(m.group(0))
        if tok in _GENERIC_WORDS or tok in seen:
            continue
        seen.add(tok)
        specific.append(tok)
    if len(specific) < 2:
        return None
    top = sorted(sorted(specific, key=lambda s: (-len(s), s))[:2])
    return "tokens:" + "+".join(top), " + ".join(top)


def _is_eligible_primary_row(row: dict, schema: graph_schema.GraphSchema | None = None) -> bool:
    rel = str(row.get("rel") or "").strip()
    text = str(row.get("text") or "").strip()
    if not rel or not text or _is_service_rel(rel, schema):
        return False
    if bool(row.get("in_archive", False)):
        return False
    origin = fold(str(row.get("origin") or ""))
    if origin == "dossier_derived":
        return False
    eff = fold(str(row.get("effective_status") or row.get("status") or ""))
    return eff != "rejected"


def _row_to_evidence(row: dict) -> PatternEvidence:
    rel = str(row.get("rel") or "").strip()
    valid_from = str(row.get("valid_from") or "").strip()
    d = _extract_fact_date(valid_from, rel)
    date_s = d.isoformat() if d is not None else ""
    fid = str(row.get("fact_id") or "").strip()
    text = " ".join(str(row.get("text") or "").split())
    return PatternEvidence(fact_id=fid, rel=rel, date=date_s, text=text)


def _build_entry(
    *,
    kind: str,
    topic_key: str,
    label: str,
    rows: list[dict],
    existing_by_id: dict[str, PatternEntry],
) -> PatternEntry:
    pid = make_pattern_id(kind, topic_key)
    # One representative evidence item per independent source, ordered chronologically
    by_src: dict[str, PatternEvidence] = {}
    for row in rows:
        ev = _row_to_evidence(row)
        skey = _source_independence_key(ev.rel)
        prev = by_src.get(skey)
        if prev is None or (ev.date, ev.rel) > (prev.date, prev.rel):
            by_src[skey] = ev
    ordered = sorted(by_src.values(), key=lambda e: (e.date, e.rel, e.fact_id))
    sources = tuple(e.rel for e in ordered)
    prior = existing_by_id.get(pid)
    review_status = prior.review_status if prior is not None else "pending"
    owner_note = prior.owner_note if prior is not None else "—"
    return PatternEntry(
        pattern_id=pid,
        kind=kind,
        topic_key=topic_key,
        label=label,
        origin="model_inferred",
        status="active",
        review_status=review_status,
        sources=sources,
        evidence=tuple(ordered),
        owner_note=owner_note,
    )


def detect_patterns(
    proj: graph_projection.GraphProjection,
    *,
    min_sources: int = MIN_INDEPENDENT_SOURCES,
    min_span_days: int = DEFAULT_MIN_SPAN_DAYS,
    existing: PatternsDocument | None = None,
    include_dismissed: bool = False,
) -> tuple[PatternEntry, ...]:
    """Detect recurring blockers, decision churn, and chronic open loops strictly from primary facts."""
    if min_sources < MIN_INDEPENDENT_SOURCES:
        raise ValueError(f"min_sources must be >= {MIN_INDEPENDENT_SOURCES}")
    if min_span_days < 1:
        raise ValueError("min_span_days must be >= 1")

    existing_by_id = {p.pattern_id: p for p in existing.patterns} if existing is not None else {}
    schema = getattr(proj, "schema", None)

    loop_rows = [
        r for r in proj.open_loops(
            status="all", include_archive=False, include_rejected=False, exclude_derived=True, limit=1000,
        )
        if _is_eligible_primary_row(r, schema)
    ]
    decision_rows = [
        r for r in proj.decisions(
            status="all", include_archive=False, include_rejected=False, exclude_derived=True, limit=1000,
        )
        if _is_eligible_primary_row(r, schema)
    ]
    revisions = proj.belief_revisions(status="all", limit=1000)
    revised_fact_ids: set[str] = set()
    for rev in revisions:
        if fold(str(rev.get("status") or "")) == "dismissed":
            continue
        if fold(str(rev.get("relation") or "")) in ("supersedes", "contradicts"):
            for key in ("old_fact_id", "new_fact_id"):
                val = str(rev.get(key) or "").strip()
                if val:
                    revised_fact_ids.add(val)

    results: list[PatternEntry] = []

    # 1. recurring_blocker: blockers/risks appearing across >= min_sources independent sources
    blocker_buckets: dict[str, tuple[str, list[dict]]] = {}
    for row in loop_rows:
        kind = fold(str(row.get("kind") or ""))
        eff = fold(str(row.get("effective_status") or row.get("status") or ""))
        if kind not in ("blocker", "risk") or eff not in ("open", "active", "disputed"):
            continue
        topic = _topic_for_fact(row["rel"], row["text"])
        if topic is None:
            continue
        tkey, label = topic
        blocker_buckets.setdefault(tkey, (label, []))[1].append(row)

    for tkey, (label, rows) in sorted(blocker_buckets.items()):
        indep = {_source_independence_key(str(r.get("rel") or "")) for r in rows}
        if len(indep) >= min_sources:
            results.append(_build_entry(
                kind="recurring_blocker", topic_key=tkey, label=label,
                rows=rows, existing_by_id=existing_by_id,
            ))

    # 2. decision_churn: superseded/disputed/revised decisions across >= min_sources independent sources
    #    with >= 2 distinct normalized fact texts (separates real churn from restating one old decision)
    churn_buckets: dict[str, tuple[str, list[dict]]] = {}
    for row in decision_rows:
        eff = fold(str(row.get("effective_status") or row.get("status") or ""))
        fid = str(row.get("fact_id") or "").strip()
        if eff not in ("superseded", "disputed") and fid not in revised_fact_ids:
            continue
        topic = _topic_for_fact(row["rel"], row["text"])
        if topic is None:
            continue
        tkey, label = topic
        churn_buckets.setdefault(tkey, (label, []))[1].append(row)

    for tkey, (label, rows) in sorted(churn_buckets.items()):
        indep = {_source_independence_key(str(r.get("rel") or "")) for r in rows}
        distinct_texts = {_norm_fact_text(str(r.get("text") or "")) for r in rows}
        if len(indep) >= min_sources and len(distinct_texts) >= 2:
            results.append(_build_entry(
                kind="decision_churn", topic_key=tkey, label=label,
                rows=rows, existing_by_id=existing_by_id,
            ))

    # 3. chronic_open_loop: active/open loops across >= min_sources independent sources spanning >= min_span_days
    chronic_buckets: dict[str, tuple[str, list[dict]]] = {}
    for row in loop_rows:
        kind = fold(str(row.get("kind") or ""))
        eff = fold(str(row.get("effective_status") or row.get("status") or ""))
        if kind not in ("open_loop", "blocker") or eff not in ("open", "active"):
            continue
        topic = _topic_for_fact(row["rel"], row["text"])
        if topic is None:
            continue
        tkey, label = topic
        chronic_buckets.setdefault(tkey, (label, []))[1].append(row)

    for tkey, (label, rows) in sorted(chronic_buckets.items()):
        indep = {_source_independence_key(str(r.get("rel") or "")) for r in rows}
        dates = [d for r in rows if (d := _extract_fact_date(r.get("valid_from", ""), r["rel"])) is not None]
        if len(indep) >= min_sources and dates and (max(dates) - min(dates)).days >= min_span_days:
            results.append(_build_entry(
                kind="chronic_open_loop", topic_key=tkey, label=label,
                rows=rows, existing_by_id=existing_by_id,
            ))

    if not include_dismissed:
        results = [p for p in results if p.review_status != "dismissed"]

    results.sort(key=lambda p: (-len(p.sources), p.kind, p.topic_key))
    return tuple(results)


def _read_regular_utf8_with_snap(path: pathlib.Path, *, max_bytes: int) -> tuple[str, safe_write.Snapshot]:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            raise PatternStoreError("patterns path is not a regular unique file")
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise PatternStoreError("patterns file exceeds size limit")
            chunks.append(buf)
        raw = b"".join(chunks)
        snap = safe_write.snapshot_of(st)
    finally:
        os.close(fd)
    try:
        return raw.decode("utf-8"), snap
    except UnicodeDecodeError as exc:
        raise PatternStoreError("patterns file contains invalid UTF-8") from exc


def parse_patterns_document(text: str) -> PatternsDocument:
    """Parse `_memory/_patterns_lessons.md` strictly, refusing ambiguous markers or duplicate IDs."""
    clean = (text or "").removeprefix("\ufeff")
    if _UNSUPPORTED_LINE_SEP_RE.search(clean):
        raise PatternStoreError("patterns file must use LF line endings")
    head, body = frontmatter.split(clean)
    scope_matches = _SCOPE_LINE_RE.findall(head or "")
    if len(scope_matches) != 1:
        raise PatternStoreError("patterns frontmatter must declare exactly one scope")
    val = fold(scope_matches[0].strip().strip("\"'"))
    if val != "graph":
        raise PatternStoreError("unsupported patterns scope (only 'graph' is allowed)")

    # Split optional manual section at the end byte-for-byte
    lines = body.split("\n")
    manual_idx = next((i for i, ln in enumerate(lines) if ln.strip() == _MANUAL_HEADING), None)
    if manual_idx is not None:
        machine_lines = lines[:manual_idx]
        manual_section = "\n".join(lines[manual_idx + 1:]).lstrip("\n")
    else:
        machine_lines = lines
        manual_section = "—\n"

    entries: list[PatternEntry] = []
    seen_ids: set[str] = set()
    cur_id: str | None = None
    cur_block: list[str] = []

    for line in machine_lines:
        ms = _PATTERN_START_RE.match(line.strip())
        if ms:
            if cur_id is not None:
                raise PatternStoreError("nested pattern:start marker")
            cur_id = ms.group(1)
            cur_block = []
            continue
        if _PATTERN_END_RE.match(line.strip()):
            if cur_id is None:
                raise PatternStoreError("unexpected pattern:end marker")
            if cur_id in seen_ids:
                raise PatternStoreError(f"duplicate pattern_id: {cur_id}")
            seen_ids.add(cur_id)
            entries.append(_parse_pattern_block(cur_id, cur_block))
            cur_id = None
            cur_block = []
            continue
        if cur_id is not None:
            cur_block.append(line)

    if cur_id is not None:
        raise PatternStoreError("unclosed pattern:start marker")

    return PatternsDocument(present=True, patterns=tuple(entries), manual_section=manual_section)


def _parse_pattern_block(pattern_id: str, block_lines: Sequence[str]) -> PatternEntry:
    kind = ""
    label = ""
    topic_key = ""
    origin = ""
    status = "active"
    review_status = "pending"
    owner_note = "—"
    sources: list[str] = []
    evidence: list[PatternEvidence] = []

    for ln in block_lines:
        s = ln.strip()
        if s.startswith("### ["):
            m = re.match(r"^###\s+\[([a-z_]+)\]\s+(.+?)\s+\(`(pat_[0-9a-f]{16})`\)$", s)
            if not m or m.group(3) != pattern_id:
                raise PatternStoreError(f"malformed pattern heading for {pattern_id}")
            kind = m.group(1)
            label = m.group(2).strip()
        elif s.startswith("- origin:"):
            origin = fold(s.split(":", 1)[1].strip())
        elif s.startswith("- status:"):
            status = fold(s.split(":", 1)[1].strip())
        elif s.startswith("- review_status:"):
            review_status = fold(s.split(":", 1)[1].strip())
        elif s.startswith("- topic_key:"):
            topic_key = s.split(":", 1)[1].strip()
        elif s.startswith("- sources"):
            sources = [m.group(1).strip() for m in _WIKILINK_RE.finditer(s)]
        elif s.startswith("- owner_note:"):
            owner_note = s.split(":", 1)[1].strip() or "—"
        elif ln.startswith("  - ["):
            em = re.match(r"^\s+-\s+\[([0-9-]*)\]\s+\[\[([^\]]+)\]\]\s+(.+?)\s+\(`([^`]*)`\)$", ln)
            if em:
                evidence.append(PatternEvidence(
                    fact_id=em.group(4), rel=em.group(2), date=em.group(1), text=em.group(3),
                ))

    if origin != "model_inferred":
        raise PatternStoreError(f"pattern origin must be model_inferred for {pattern_id}")
    if kind not in VALID_PATTERN_KINDS:
        raise PatternStoreError(f"invalid pattern kind for {pattern_id}: {kind!r}")
    if status not in VALID_PATTERN_STATES:
        raise PatternStoreError(f"invalid pattern status for {pattern_id}: {status!r}")
    if review_status not in VALID_REVIEW_STATUSES:
        raise PatternStoreError(f"invalid review_status for {pattern_id}: {review_status!r}")
    if not topic_key or not label:
        raise PatternStoreError(f"missing topic_key or label for {pattern_id}")

    return PatternEntry(
        pattern_id=pattern_id,
        kind=kind,
        topic_key=topic_key,
        label=label,
        origin="model_inferred",
        status=status,
        review_status=review_status,
        sources=tuple(sources),
        evidence=tuple(evidence),
        owner_note=owner_note,
    )


def read_patterns_file(
    graph_dir: pathlib.Path,
    *,
    rel_path: str = DEFAULT_PATTERNS_REL,
    max_bytes: int = MAX_PATTERNS_BYTES,
) -> PatternsDocument:
    """Safely read `_memory/_patterns_lessons.md` without creating or mutating files."""
    try:
        target = owner_profile.profile_path(graph_dir, rel_path=rel_path)
    except ValueError as exc:
        raise PatternStoreError(str(exc)) from exc
    try:
        raw, _ = _read_regular_utf8_with_snap(target, max_bytes=max_bytes)
    except FileNotFoundError:
        return _EMPTY_DOC
    except OSError as exc:
        raise PatternStoreError(f"cannot read patterns file: {exc}") from exc
    return parse_patterns_document(raw)


def _render_pattern_block(entry: PatternEntry) -> str:
    src_line = " · ".join(f"[[{s}]]" for s in entry.sources) if entry.sources else "—"
    lines = [
        f"<!-- pattern:start {entry.pattern_id} -->",
        f"### [{entry.kind}] {entry.label} (`{entry.pattern_id}`)",
        "- origin: model_inferred",
        f"- status: {entry.status}",
        f"- review_status: {entry.review_status}",
        f"- topic_key: {entry.topic_key}",
        f"- sources ({len(entry.sources)}): {src_line}",
        "- evidence:",
    ]
    for ev in entry.evidence:
        lines.append(f"  - [{ev.date}] [[{ev.rel}]] {ev.text} (`{ev.fact_id}`)")
    lines.append(f"- owner_note: {entry.owner_note or '—'}")
    lines.append("<!-- pattern:end -->")
    return "\n".join(lines)


def merge_patterns(
    existing: PatternsDocument,
    detected: Sequence[PatternEntry],
) -> tuple[PatternEntry, ...]:
    """Merge newly detected patterns with existing owner review state without losing decisions."""
    by_id: dict[str, PatternEntry] = {p.pattern_id: p for p in existing.patterns}
    merged: list[PatternEntry] = []
    active_ids: set[str] = set()

    for det in detected:
        if det.pattern_id in active_ids:
            raise PatternStoreError(f"duplicate detected pattern_id: {det.pattern_id}")
        active_ids.add(det.pattern_id)
        prior = by_id.get(det.pattern_id)
        review_status = prior.review_status if prior is not None else det.review_status
        owner_note = prior.owner_note if prior is not None else det.owner_note
        merged.append(PatternEntry(
            pattern_id=det.pattern_id,
            kind=det.kind,
            topic_key=det.topic_key,
            label=det.label,
            origin="model_inferred",
            status="active",
            review_status=review_status,
            sources=det.sources,
            evidence=det.evidence,
            owner_note=owner_note,
        ))

    # Retain disappeared patterns that carry an owner decision or note as `inactive`
    for prior in existing.patterns:
        if prior.pattern_id in active_ids:
            continue
        has_note = bool(prior.owner_note.strip()) and prior.owner_note.strip() != "—"
        if prior.review_status != "pending" or has_note:
            merged.append(PatternEntry(
                pattern_id=prior.pattern_id,
                kind=prior.kind,
                topic_key=prior.topic_key,
                label=prior.label,
                origin="model_inferred",
                status="inactive",
                review_status=prior.review_status,
                sources=prior.sources,
                evidence=prior.evidence,
                owner_note=prior.owner_note,
            ))

    return tuple(merged)


def write_patterns_file(
    graph_dir: pathlib.Path,
    detected: Sequence[PatternEntry],
    *,
    rel_path: str = DEFAULT_PATTERNS_REL,
) -> tuple[pathlib.Path, tuple[PatternEntry, ...]]:
    """Merge and atomically write `_memory/_patterns_lessons.md` with CAS and manual-section conservation."""
    try:
        target = owner_profile.profile_path(graph_dir, rel_path=rel_path)
    except ValueError as exc:
        raise PatternStoreError(str(exc)) from exc

    snap: safe_write.Snapshot | None = None
    try:
        raw, snap = _read_regular_utf8_with_snap(target, max_bytes=MAX_PATTERNS_BYTES)
        existing = parse_patterns_document(raw)
    except FileNotFoundError:
        existing = _EMPTY_DOC
    except OSError as exc:
        raise PatternStoreError(f"cannot read patterns file: {exc}") from exc

    merged = merge_patterns(existing, detected)
    parts = [
        "---",
        "scope: graph",
        "type: patterns_lessons",
        "---",
        "",
        "# Паттерны и уроки графа",
        "",
        "> Автоматически выявленные наблюдения (`origin: model_inferred`). "
        "Меняйте `review_status` (`pending` / `confirmed` / `dismissed`) и `owner_note` вручную — "
        "они сохраняются при обновлении.",
        "",
    ]
    if merged:
        parts.append("\n\n".join(_render_pattern_block(p) for p in merged))
    else:
        parts.append("—")
    manual_tail = existing.manual_section if existing.manual_section.endswith("\n") else existing.manual_section + "\n"
    rendered = "\n".join(parts) + f"\n\n{_MANUAL_HEADING}\n\n{manual_tail}"

    # Verify our own rendered document parses cleanly before touching disk
    parse_patterns_document(rendered)

    target.parent.mkdir(parents=True, exist_ok=True)
    # Re-validate path after mkdir to reject symlink races
    try:
        owner_profile.profile_path(graph_dir, rel_path=rel_path)
    except ValueError as exc:
        raise PatternStoreError(str(exc)) from exc

    def _before_replace(_st: os.stat_result) -> None:
        try:
            owner_profile.profile_path(graph_dir, rel_path=rel_path)
        except ValueError as exc:
            raise PatternStoreError(str(exc)) from exc

    if snap is None:
        ok = safe_write.write_text(target, rendered, expect_absent=True, before_replace=_before_replace)
    else:
        ok = safe_write.write_text(target, rendered, expect=snap, before_replace=_before_replace)
    if not ok:
        raise PatternStoreError("patterns file changed concurrently before commit")
    return target, merged
