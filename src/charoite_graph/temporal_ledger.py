"""Bi-temporal fact/decision ledger, NLI conflict reconciliation, and sleep-time meeting prep.

Combines three ideas without adding external databases or extra LLM calls:
1. Bi-temporal fact entries (Graphiti style): `valid_from`, `recorded_at`, `invalid_at`,
   `superseded_by`, preserving history instead of silently overwriting old decisions.
2. Local contradiction reconciliation (using the existing ONNX NLI scorer): detects when a
   new decision contradicts an active decision on the same topic, flagging candidate conflicts for the morning brief.
3. Sleep-time meeting subgraph pre-compilation (Letta style): compiles a compact, budget-capped
   context brief for today's calendar meetings from `GraphProjection` so the live daemon starts
   with the active decisions and open loops of today's attendees instead of a generic MOC.

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import dataclasses
import hashlib
import os
import pathlib
import re
import stat
import time

from charoite_graph import frontmatter
from charoite_graph.graph_nodes import stem as ru_stem
from charoite_graph.graph_projection import GraphProjection
from charoite_graph.text_norm import fold

DEFAULT_REVIEW_THRESHOLD = 0.72

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]{4,}")
_LEDGER_LINE_RE = re.compile(
    r"^\s*-\s*\[(decision|fact|blocker|open_loop)\]\s+(?P<body>.+?)\s*$",
    re.IGNORECASE,
)
_META_GROUP_RE = re.compile(r"\((?P<meta>(?:\[\[[^\]\r\n]+\]\]|[^()\[\]]|\[(?!\[)|\](?!\]))+)\)")
_META_KEY_RE = re.compile(r"\b(?:valid_from|recorded_at|invalid_at|superseded_by)\s*:")
_SOURCE_TAIL_RE = re.compile(r"\s*(\[\[[^\]|#\r\n]+\]\])\s*$")
_KV_RE = re.compile(r"(valid_from|recorded_at|invalid_at|superseded_by)\s*:\s*(\[\[[^\]]+\]\]|[^,)]+)")

_WIKILINK_ANY_RE = re.compile(r"(?<!\!)\[\[([^\]|#\r\n]+)(?:#[^\]|\r\n]*)?(?:\|[^\]\r\n]*)?\]\]")
_YEAR_RE = re.compile(r"^(?:19|20)\d{2}$")
_DATE_PREFIX_RE = re.compile(r"^20\d{2}-\d{2}-\d{2}")

_STOP_STEMS = frozenset({
    "решил", "решен", "нужн", "будет", "можно", "через", "после", "перед",
    "чтоб", "также", "если", "этом", "этог", "котор", "встреч", "вопрос",
    "project", "meeting", "should", "would", "about", "after", "before",
    "valid", "from", "record", "invalid", "supersed",
})


@dataclasses.dataclass(frozen=True)
class FactEntry:
    """One atomic bi-temporal fact/decision line."""
    kind: str                  # decision | fact | blocker | open_loop
    text: str
    valid_from: str            # ISO YYYY-MM-DD when true in the real world
    source: str                # wikilink stem or rel of source meeting
    recorded_at: str = ""      # ISO YYYY-MM-DD when recorded by the system
    invalid_at: str = ""       # ISO YYYY-MM-DD when superseded/closed
    superseded_by: str = ""    # wikilink stem/target that replaced this fact
    status: str = "active"     # active | disputed | superseded | closed
    fact_id: str = ""
    origin: str = "primary_quote"
    evidence: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class DecisionConflict:
    old_entry: FactEntry
    new_entry: FactEntry
    score: float
    action: str                # "supersede" | "review"


@dataclasses.dataclass(frozen=True)
class MeetingEvent:
    """Minimal read-only calendar event description for sleep-time context pre-compilation."""
    title: str
    start_time: str = ""
    attendees: tuple[str, ...] = ()


def _strip_fact_metadata(text: str) -> str:
    """Remove bi-temporal parenthetical metadata and [[wikilink]] syntax before lexical stemming."""
    cleaned = _META_GROUP_RE.sub(
        lambda m: " " if _META_KEY_RE.search(m.group("meta")) else m.group(0),
        text or "",
    )
    cleaned = _WIKILINK_ANY_RE.sub(" ", cleaned)
    return cleaned


def _stems(text: str) -> set[str]:
    out: set[str] = set()
    cleaned = _strip_fact_metadata(text)
    for w in _WORD_RE.findall(fold(cleaned)):
        if _YEAR_RE.match(w):
            continue
        st = ru_stem(w)
        if len(st) >= 3 and st not in _STOP_STEMS:
            out.add(st)
    return out


def _entity_keys_from_text(text: str, *, schema) -> set[str]:
    """Extract non-person, non-meeting [[wikilink]] target keys for entity-bucketed conflict matching."""
    keys: set[str] = set()
    for raw in _WIKILINK_ANY_RE.findall(text or ""):
        clean = raw.strip().replace("\\", "/")
        if clean.lower().endswith(".md"):
            clean = clean[:-3]
        if "/" in clean:
            folder, tail = clean.split("/", 1)
            if schema.is_person_folder(folder) or schema.is_meeting_folder(folder):
                continue
            if _DATE_PREFIX_RE.match(tail.strip()):
                continue
        elif _DATE_PREFIX_RE.match(clean):
            continue
        k = fold(clean)
        if k:
            keys.add(k)
    return keys


def _source_link(src: str) -> str:
    clean = (src or "").strip()
    if not clean:
        return ""
    return clean if clean.startswith("[[") and clean.endswith("]]") else f"[[{clean}]]"


def format_entry(entry: FactEntry) -> str:
    """Render a FactEntry as a human-readable Obsidian Markdown bullet compatible with GraphProjection."""
    body = f"~~{entry.text}~~" if entry.status in ("superseded", "closed") else entry.text
    meta_parts: list[str] = []
    if entry.valid_from:
        meta_parts.append(f"valid_from: {entry.valid_from}")
    if entry.recorded_at and entry.recorded_at != entry.valid_from:
        meta_parts.append(f"recorded_at: {entry.recorded_at}")
    if entry.invalid_at:
        meta_parts.append(f"invalid_at: {entry.invalid_at}")
    if entry.superseded_by:
        meta_parts.append(f"superseded_by: {_source_link(entry.superseded_by)}")
    meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
    src = f" {_source_link(entry.source)}" if entry.source else ""
    return f"- [{entry.kind}] {body}{meta}{src}"


def render_ledger(entries: Sequence[FactEntry]) -> str:
    """Render active entries first, then historical superseded/closed entries."""
    active = [e for e in entries if e.status == "active"]
    history = [e for e in entries if e.status != "active"]
    lines = [format_entry(e) for e in active + history]
    return "\n".join(lines)


def render_compact_summary(entries: Sequence[FactEntry], *, max_active: int = 8) -> str:
    """Build a short deterministic header summary directly from the ledger without raw meetings."""
    active_decisions = [e for e in entries if e.kind == "decision" and e.status == "active"]
    active_blockers = [e for e in entries if e.kind == "blocker" and e.status == "active"]
    active_loops = [e for e in entries if e.kind == "open_loop" and e.status == "active"]
    parts: list[str] = []
    if active_decisions:
        parts.append("### Актуальные решения")
        for e in active_decisions[:max_active]:
            dt = f"{e.valid_from}: " if e.valid_from else ""
            parts.append(f"- {dt}{e.text} {_source_link(e.source)}".rstrip())
    if active_blockers:
        parts.append("### Активные блокеры")
        for e in active_blockers[:max_active]:
            parts.append(f"- {e.text} {_source_link(e.source)}".rstrip())
    if active_loops:
        parts.append("### Открытые вопросы")
        for e in active_loops[:max_active]:
            parts.append(f"- {e.text} {_source_link(e.source)}".rstrip())
    return "\n".join(parts)


def parse_ledger(markdown_text: str) -> list[FactEntry]:
    """Parse bi-temporal ledger lines back into structured FactEntry values."""
    out: list[FactEntry] = []
    for line in (markdown_text or "").splitlines():
        m = _LEDGER_LINE_RE.match(line)
        if not m:
            continue
        kind = fold(m.group(1))
        rest = m.group("body").strip()
        source = ""
        sm = _SOURCE_TAIL_RE.search(rest)
        if sm:
            source = sm.group(1)[2:-2].strip()
            rest = rest[:sm.start()].strip()
        meta: dict[str, str] = {}
        meta_matches = [m for m in _META_GROUP_RE.finditer(rest) if _META_KEY_RE.search(m.group("meta"))]
        mm = meta_matches[-1] if meta_matches else None
        if mm:
            for k, v in _KV_RE.findall(mm.group("meta")):
                val = v.strip()
                if val.startswith("[[") and val.endswith("]]"):
                    val = val[2:-2].strip()
                meta[k] = val
            rest = (rest[:mm.start()] + rest[mm.end():]).strip()
        status = "active"
        if rest.startswith("~~") and rest.endswith("~~") and len(rest) > 4:
            rest = rest[2:-2].strip()
            status = "superseded" if (kind == "decision" or meta.get("superseded_by")) else "closed"
        elif meta.get("superseded_by") or meta.get("invalid_at"):
            status = "superseded" if kind == "decision" else "closed"
        out.append(FactEntry(
            kind=kind,
            text=rest,
            valid_from=meta.get("valid_from", ""),
            source=source,
            recorded_at=meta.get("recorded_at", ""),
            invalid_at=meta.get("invalid_at", ""),
            superseded_by=meta.get("superseded_by", ""),
            status=status,
        ))
    return out


def mark_superseded(
    entries: Sequence[FactEntry],
    *,
    old_source: str,
    new_source: str,
    invalid_at: str,
    old_text_match: str = "",
) -> list[FactEntry]:
    """Explicitly mark a confirmed decision as superseded (never invoked automatically from NLI)."""
    match_fold = fold(old_text_match.strip()) if old_text_match else ""
    out: list[FactEntry] = []
    for entry in entries:
        if (entry.kind == "decision" and entry.status == "active"
                and entry.source == old_source
                and (not match_fold or match_fold in fold(entry.text))):
            out.append(dataclasses.replace(
                entry,
                status="superseded",
                invalid_at=invalid_at or entry.invalid_at,
                superseded_by=new_source,
            ))
        else:
            out.append(entry)
    return out


def reconcile_decision(
    new_entry: FactEntry,
    existing: Sequence[FactEntry],
    *,
    contradict_scorer: Callable[[str, str], float],
    min_stem_overlap: int = 1,
    review_threshold: float = DEFAULT_REVIEW_THRESHOLD,
) -> tuple[list[FactEntry], list[DecisionConflict]]:
    """Flag potential contradictions between a new decision and active decisions using local NLI.

    NEVER auto-supersedes prior decisions from an NLI score alone: contradiction between two
    sentences can reflect different scopes, environments, or conditions. Every match at or
    above `review_threshold` emits `DecisionConflict(..., action="review")` for human review
    (e.g. the morning brief); explicit supersession requires `mark_superseded(...)` or an
    explicit Markdown marker.
    """
    new_stems = _stems(new_entry.text)
    updated: list[FactEntry] = []
    conflicts: list[DecisionConflict] = []
    if new_entry.kind != "decision":
        return list(existing) + [new_entry], conflicts
    already_present = False

    for old in existing:
        if (old.kind == new_entry.kind and fold(old.text) == fold(new_entry.text)
                and old.source == new_entry.source
                and (old.status == "active" or old.valid_from == new_entry.valid_from)):
            already_present = True
            updated.append(old)
            continue
        if old.kind != "decision" or old.status != "active":
            updated.append(old)
            continue
        overlap = len(new_stems & _stems(old.text))
        if overlap < min_stem_overlap:
            updated.append(old)
            continue
        score = max(
            float(contradict_scorer(old.text, new_entry.text)),
            float(contradict_scorer(new_entry.text, old.text)),
        )
        if score >= review_threshold:
            conflicts.append(DecisionConflict(old_entry=old, new_entry=new_entry, score=score, action="review"))
        updated.append(old)

    if not already_present:
        updated.append(new_entry)
    return updated, conflicts


def _independent_evidence(a: FactEntry, b: FactEntry) -> bool:
    """True only when two entries rest on disjoint primary evidence sources."""
    ev_a = {fold(x) for x in (a.evidence or (a.source,)) if x}
    ev_b = {fold(x) for x in (b.evidence or (b.source,)) if x}
    if not ev_a or not ev_b:
        return False
    return not (ev_a & ev_b)


def find_decision_conflicts(
    projection: GraphProjection,
    *,
    contradict_scorer: Callable[[str, str], float],
    review_threshold: float = DEFAULT_REVIEW_THRESHOLD,
    scan_limit: int = 30,
    max_conflicts: int = 6,
    max_pairs: int = 24,
    record_candidates: bool = False,
    mark_disputed: bool = False,
    decided_at: str = "",
) -> list[DecisionConflict]:
    """Scan recent active primary decisions in `GraphProjection` and return top NLI review candidates.

    Prevents self-contamination by excluding dossier-derived summaries (`exclude_derived=True`)
    and skipping pairs that share the same primary evidence or already have an owner verdict.
    Never auto-supersedes a decision from an NLI score alone.
    """
    rows = projection.decisions(
        status="active",
        include_archive=False,
        exclude_derived=True,
        limit=scan_limit,
    )
    entries = [
        FactEntry(
            kind="decision",
            text=r["text"],
            valid_from=r["valid_from"],
            source=r["rel"],
            status=r["status"],
            fact_id=r.get("fact_id", ""),
            origin=r.get("origin", "primary_quote"),
            evidence=tuple(r.get("evidence") or (r["rel"],)),
        )
        for r in rows
    ]
    effective_acts = projection.effective_owner_actions()
    resolved_by_owner: set[str] = {
        fid
        for fid, act in effective_acts.items()
        if act["action"] in ("confirm", "supersede", "reject")
    }
    stems_list = [_stems(e.text) for e in entries]
    # Collect non-person entity buckets per entry (from inline [[links]] + source meeting edges)
    source_entities: dict[str, set[str]] = {}
    unique_sources = {e.source for e in entries if e.source}
    if unique_sources:
        with projection._connect() as conn:
            for src in unique_sources:
                ent_set: set[str] = set()
                for row in conn.execute(
                    "SELECT dst_key FROM edges WHERE src_rel = ? "
                    "AND rel_type IN ('about_core', 'about_system')",
                    (src,),
                ).fetchall():
                    dk = (row["dst_key"] or "").strip()
                    if dk:
                        ent_set.add(dk)
                source_entities[src] = ent_set
    entities_list = [
        _entity_keys_from_text(e.text, schema=projection.schema) | source_entities.get(e.source, set())
        for e in entries
    ]

    # Build and prioritize all eligible pairs BEFORE applying the `max_pairs` NLI budget.
    # Pairs sharing a system/core entity are eligible even with 0 lexical stem overlap
    # (catches paraphrased contradictions) and rank ahead of weak lexical-only matches.
    candidate_pairs: list[tuple[int, int, str, int, int]] = []
    for i in range(len(entries)):
        for j in range(i + 1, len(entries)):
            if entries[i].source == entries[j].source:
                continue
            if not _independent_evidence(entries[i], entries[j]):
                continue
            if ((entries[j].fact_id and entries[j].fact_id in resolved_by_owner)
                    or (entries[i].fact_id and entries[i].fact_id in resolved_by_owner)):
                continue
            shared_entities = len(entities_list[i] & entities_list[j])
            shared_stems = len(stems_list[i] & stems_list[j])
            if shared_entities == 0 and shared_stems == 0:
                continue
            newest_date = max(entries[i].valid_from or "", entries[j].valid_from or "")
            candidate_pairs.append((
                1 if shared_entities > 0 else 0,
                shared_entities * 2 + shared_stems,
                newest_date,
                i,
                j,
            ))

    candidate_pairs.sort(key=lambda item: (item[0], item[1], item[2], -item[3], -item[4]), reverse=True)

    conflicts: list[DecisionConflict] = []
    for _, _, _, i, j in candidate_pairs[:max(0, int(max_pairs))]:
        score = max(
            float(contradict_scorer(entries[j].text, entries[i].text)),
            float(contradict_scorer(entries[i].text, entries[j].text)),
        )
        if score >= review_threshold:
            conflicts.append(DecisionConflict(
                old_entry=entries[j], new_entry=entries[i], score=score, action="review",
            ))
    conflicts.sort(key=lambda item: (-item.score, item.new_entry.valid_from, item.new_entry.source))
    top = conflicts[:max_conflicts]
    if record_candidates:
        for item in top:
            if item.old_entry.fact_id and item.new_entry.fact_id:
                projection.record_nli_conflict(
                    item.old_entry.fact_id,
                    item.new_entry.fact_id,
                    item.score,
                    decided_at=decided_at,
                    reason="nli_review_candidate",
                    mark_disputed=mark_disputed,
                )
    return top


def graph_identity_hash(graph_dir: pathlib.Path) -> str:
    """Stable short identifier of a graph directory for binding pre-compiled artifacts."""
    return hashlib.sha256(str(pathlib.Path(graph_dir).resolve()).encode("utf-8")).hexdigest()[:16]


def build_default_prep(projection: GraphProjection, *, budget_chars: int = 2500,
                       max_decisions: int = 6, max_loops: int = 6) -> str:
    """Fallback daily prep when no explicit calendar events are supplied: active decisions + open loops."""
    lines: list[str] = ["# Подготовка к встречам дня"]
    decs = projection.decisions(status="active", include_archive=False, limit=max_decisions)
    if decs:
        lines.append("## Актуальные решения")
        for d in decs:
            dt = f"{d['valid_from']}: " if d["valid_from"] else ""
            lines.append(f"- [решение] {dt}{d['text']}")
    loops = projection.open_loops(status="open", include_archive=False, limit=max_loops)
    if loops:
        lines.append("## Открытые вопросы и блокеры")
        for it in loops:
            own = f" (@{it['owner']})" if it["owner"] and f"@{it['owner']}" not in it["text"] else ""
            lines.append(f"- [{it['kind']}] {it['text']}{own}")
    if len(lines) == 1:
        return ""
    return "\n".join(lines)[:budget_chars]


def compile_meeting_prep_doc(
    projection: GraphProjection,
    events: Sequence[MeetingEvent] = (),
    *,
    graph_id: str,
    today: str,
    budget_chars: int = 2500,
) -> str:
    """Compile `meeting_prep_today.md` document with YAML `(date, graph_id)` header (pure, no disk I/O)."""
    body = (
        build_meeting_prep(projection, events, budget_chars=budget_chars)
        if events
        else build_default_prep(projection, budget_chars=budget_chars)
    )
    if not body.strip():
        return ""
    return (
        f"---\n"
        f"type: meeting_prep\n"
        f"date: {today}\n"
        f"graph_id: {graph_id}\n"
        f"events: {len(events)}\n"
        f"---\n\n"
        f"{body.strip()}\n"
    )


_MAX_PREP_BYTES = 64 * 1024


def read_valid_meeting_prep(
    prep_path: pathlib.Path,
    *,
    data_dir: pathlib.Path,
    expected_graph_id: str,
    today: str,
    max_age_s: float = 18 * 3600,
    now_ts: float | None = None,
) -> str:
    """Read pre-compiled meeting prep ONLY if non-symlink (O_NOFOLLOW), inside `data_dir`, bounded, fresh, and matching `(today, graph_id)`."""
    try:
        data_resolved = pathlib.Path(data_dir).resolve()
        p = pathlib.Path(prep_path)
        if data_dir.is_symlink() or p.is_symlink() or not p.resolve().is_relative_to(data_resolved):
            return ""
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(str(p), flags)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > _MAX_PREP_BYTES:
                return ""
            now = time.time() if now_ts is None else now_ts
            age = now - st.st_mtime
            if age < -3600 or age > max_age_s:
                return ""
            raw_bytes = os.read(fd, _MAX_PREP_BYTES + 1)
            if len(raw_bytes) > _MAX_PREP_BYTES:
                return ""
            raw = raw_bytes.decode("utf-8", errors="replace")
        finally:
            os.close(fd)
    except OSError:
        return ""
    if frontmatter.scalar_field(raw, "type") != "meeting_prep":
        return ""
    if frontmatter.scalar_field(raw, "date") != today:
        return ""
    if frontmatter.scalar_field(raw, "graph_id") != expected_graph_id:
        return ""
    _, body = frontmatter.split(raw)
    return body.strip()


def build_meeting_prep(
    projection: GraphProjection,
    events: Sequence[MeetingEvent],
    *,
    budget_chars: int = 2500,
    max_decisions_per_event: int = 4,
    max_loops_per_event: int = 4,
) -> str:
    """Pre-compile a compact sleep-time context brief for today's scheduled meetings.

    Uses only the local SQLite `GraphProjection` without LLM calls so
    the live daemon can load targeted active decisions and open loops on startup.
    """
    if not events or budget_chars <= 0:
        return ""
    blocks: list[str] = ["# Подготовка к встречам дня"]
    for ev in events:
        head = f"## {ev.start_time} {ev.title}".strip() if ev.start_time else f"## {ev.title}".strip()
        ev_lines: list[str] = [head]
        if ev.attendees:
            ev_lines.append("Участники: " + ", ".join(ev.attendees[:8]))

        # Collect active decisions by meeting title words and attendees
        seen_dec: set[str] = set()
        dec_lines: list[str] = []
        topic_terms: list[str] = []
        for w in _WORD_RE.findall(ev.title):
            st = ru_stem(fold(w))
            if len(st) >= 3 and st not in _STOP_STEMS and st not in topic_terms:
                topic_terms.append(st)
            if len(topic_terms) >= 3:
                break
        for term in topic_terms:
            for d in projection.decisions(topic=term, status="active", include_archive=False,
                                          limit=max_decisions_per_event):
                sig = fold(d["text"])
                if sig in seen_dec:
                    continue
                seen_dec.add(sig)
                dt = f"{d['valid_from']}: " if d["valid_from"] else ""
                dec_lines.append(f"- [решение] {dt}{d['text']}")
                if len(dec_lines) >= max_decisions_per_event:
                    break
            if len(dec_lines) >= max_decisions_per_event:
                break

        # Also pull FTS hits if title didn't directly match decision text
        if len(dec_lines) < max_decisions_per_event and ev.title.strip():
            for hit in projection.search_fts(ev.title, limit=3, include_archive=False):
                card = projection.node_card(hit["rel"], edge_limit=6)
                if not card:
                    continue
                for f in card["facts"]:
                    if f["kind"] == "decision" and f["status"] == "active":
                        sig = fold(f["text"])
                        if sig not in seen_dec:
                            seen_dec.add(sig)
                            dt = f"{f['valid_from']}: " if f["valid_from"] else ""
                            dec_lines.append(f"- [решение] {dt}{f['text']}")
                            if len(dec_lines) >= max_decisions_per_event:
                                break
                if len(dec_lines) >= max_decisions_per_event:
                    break

        # Collect open loops & blockers by attendees and topic terms
        seen_loops: set[str] = set()
        loop_lines: list[str] = []
        for person in ev.attendees[:6]:
            for it in projection.open_loops(person=person, status="open", limit=max_loops_per_event):
                sig = fold(it["text"])
                if sig in seen_loops:
                    continue
                seen_loops.add(sig)
                own = f" (@{it['owner']})" if it["owner"] and f"@{it['owner']}" not in it["text"] else ""
                loop_lines.append(f"- [{it['kind']}] {it['text']}{own}")
                if len(loop_lines) >= max_loops_per_event:
                    break
            if len(loop_lines) >= max_loops_per_event:
                break
        if len(loop_lines) < max_loops_per_event:
            for term in topic_terms:
                for it in projection.open_loops(topic=term, status="open", limit=max_loops_per_event):
                    sig = fold(it["text"])
                    if sig in seen_loops:
                        continue
                    seen_loops.add(sig)
                    loop_lines.append(f"- [{it['kind']}] {it['text']}")
                    if len(loop_lines) >= max_loops_per_event:
                        break
                if len(loop_lines) >= max_loops_per_event:
                    break

        if dec_lines:
            ev_lines.extend(dec_lines)
        if loop_lines:
            ev_lines.extend(loop_lines)
        if len(ev_lines) > (2 if ev.attendees else 1):
            blocks.append("\n".join(ev_lines))

    if len(blocks) == 1:
        return ""
    text = "\n\n".join(blocks)
    return text[:budget_chars]
