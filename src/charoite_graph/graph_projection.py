"""Rebuildable SQLite projection over an Obsidian Markdown knowledge graph.

Markdown files on disk remain the single source of truth. Deleting the SQLite
cache is always safe: `sync()` rebuilds it incrementally by `(mtime_ns, size)`.

Provides:
- Incremental FTS5 full-text search (including archive decisions without cold-walk lag)
- Deterministically typed edges extracted from frontmatter, section headings, and
  Basic-Memory-style inline grammar (`- blocks [[Target]]`, `- [decision] ...`)
- Atomic facts / decisions / open loops with bi-temporal fields (`valid_from`, `superseded_by`)
- Section outline index for two-step dossier / node reading without tail truncation
- Lightweight intent router (MAGMA style) mapping a question to priority edge types

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import contextmanager
import dataclasses
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import stat
import threading
import time

from charoite_graph import frontmatter, graph_nodes, owner_ledger, redirects
from charoite_graph.graph_schema import GraphSchema, PLAIN, name_date
from charoite_graph.text_norm import fold

SCHEMA_VERSION = 4

_WIKILINK_RE = re.compile(r"(?<!\!)\[\[([^\]|#\r\n]+)(?:#[^\]|\r\n]*)?(?:\|[^\]\r\n]*)?\]\]")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_CHECKBOX_RE = re.compile(r"^\s*[-*+]\s*\[([ xX])\]\s+(.+)$")
_OBS_RE = re.compile(
    r"^\s*[-*+]\s*\[(decision|решение|risk|риск|blocker|блокер|question|вопрос|action|open_loop|поручение|fact|факт)\]\s+(.+)$",
    re.IGNORECASE,
)
_TYPED_REL_RE = re.compile(
    r"^\s*[-*+]?\s*(blocks|блокирует|owns|отвечает\s+за|владеет|depends_on|зависит\s+от|"
    r"decides|решает|supersedes|заменяет|отменяет|relates_to|связано\s+с)\s*:?\s*(\[\[.+)",
    re.IGNORECASE,
)
_SUPERSEDED_BY_RE = re.compile(r"superseded_by\s*:\s*(\[\[[^\]]+\]\]|\S+)", re.IGNORECASE)
_VALID_FROM_RE = re.compile(r"\bvalid_from\s*:\s*(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_RECORDED_AT_RE = re.compile(r"\brecorded_at\s*:\s*(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_INVALID_AT_RE = re.compile(r"\binvalid_at\s*:\s*(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_DUE_DATE_RE = re.compile(r"(?:\bdue(?:_date)?\s*:\s*|\bдо\s+)(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_AS_OF_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_AS_OF_DT_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?$"
)
_QUALIFIER_RE = re.compile(r"\s*[(（]([^()（）]+)[)）]\s*$")
_META_QUAL_RE = re.compile(
    r"^\s*[(（]\s*(?:(?:due(?:_date)?|valid_from|recorded_at|invalid_at|superseded_by)\s*:|до\s+\d{4}-\d{2}-\d{2}\b)",
    re.IGNORECASE,
)
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_OWNER_RE = re.compile(r"(?:^|[\s(])@([A-Za-zА-Яа-яЁё0-9_.-]+)")

_REL_ALIASES: dict[str, str] = {
    "blocks": "blocks",
    "блокирует": "blocks",
    "owns": "owns",
    "отвечает за": "owns",
    "владеет": "owns",
    "depends_on": "depends_on",
    "зависит от": "depends_on",
    "decides": "decision_in",
    "решает": "decision_in",
    "supersedes": "supersedes",
    "заменяет": "supersedes",
    "отменяет": "supersedes",
    "relates_to": "relates_to",
    "связано с": "relates_to",
}

_OBS_KIND: dict[str, str] = {
    "decision": "decision",
    "решение": "decision",
    "risk": "blocker",
    "риск": "blocker",
    "blocker": "blocker",
    "блокер": "blocker",
    "question": "open_loop",
    "вопрос": "open_loop",
    "action": "open_loop",
    "open_loop": "open_loop",
    "поручение": "open_loop",
    "fact": "fact",
    "факт": "fact",
}

_FM_LIST_REL: tuple[tuple[tuple[str, ...], str], ...] = (
    (("участники", "participants", "attendees"), "participant"),
    (("ответственный", "owner", "assignee"), "owns"),
    (("система", "system"), "about_system"),
    (("ядро", "тема", "темы", "core", "topic"), "about_core"),
    (("риски", "risks"), "blocks"),
)

_SECTION_REL_HINTS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("решено", "решени", "договорённост", "договоренност", "decision"), "decision_in"),
    (("открыто", "открытые вопрос", "open question", "open"), "open_question"),
    (("поручени", "задач", "action item", "action", "task"), "assigned_to"),
    (("блокер", "риск", "blocker", "risk"), "blocks"),
    (("участник", "кто в теме", "participant"), "participant"),
)

_INTENT_RULES: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (re.compile(r"\b(?:решил\w*|решени\w*|договорил\w*|утвердил\w*|почему|decid\w*|why)\b", re.I),
     ("decision_in", "supersedes", "about_core")),
    (re.compile(r"\b(?:кто|ответствен\w*|ведёт|ведет|владел\w*|участник\w*|who|owner|assign\w*)\b", re.I),
     ("owns", "assigned_to", "participant")),
    (re.compile(r"\b(?:блокер\w*|риск\w*|меша\w*|зависи\w*|проблем\w*|block\w*|risk\w*|depend\w*)\b", re.I),
     ("blocks", "depends_on", "open_question")),
    (re.compile(r"\b(?:открыт\w*|вися\w*|вопрос\w*|поручен\w*|задач\w*|open|pending|todo)\b", re.I),
     ("open_question", "assigned_to", "blocks")),
    (re.compile(r"\b(?:изменил\w*|раньше|истори\w*|хронологи\w*|когда|сменил\w*|timeline|history|changed|when)\b", re.I),
     ("supersedes", "decision_in", "about_core")),
)

_SET_USER_VERSION_SQL = "PRAGMA user_version = 4"

_DDL = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    rel TEXT PRIMARY KEY,
    key TEXT NOT NULL,
    stem TEXT NOT NULL,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    role TEXT NOT NULL,
    doc_date TEXT NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    in_archive INTEGER NOT NULL,
    is_merged INTEGER NOT NULL DEFAULT 0,
    stub_to TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_key ON files(key);
CREATE INDEX IF NOT EXISTS idx_files_stem ON files(stem);
CREATE INDEX IF NOT EXISTS idx_files_role ON files(role);

CREATE TABLE IF NOT EXISTS file_aliases (
    rel TEXT NOT NULL,
    alias TEXT NOT NULL,
    alias_fold TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_file_aliases_rel ON file_aliases(rel);
CREATE INDEX IF NOT EXISTS idx_file_aliases_fold ON file_aliases(alias_fold);

CREATE TABLE IF NOT EXISTS edges (
    src_rel TEXT NOT NULL,
    dst_raw TEXT NOT NULL,
    dst_key TEXT NOT NULL,
    rel_type TEXT NOT NULL,
    context_line TEXT NOT NULL,
    edge_date TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src_rel);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst_key);
CREATE INDEX IF NOT EXISTS idx_edges_type ON edges(rel_type);

CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fact_id TEXT NOT NULL,
    rel TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    effective_status TEXT NOT NULL,
    origin TEXT NOT NULL,
    text TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    recorded_at TEXT NOT NULL DEFAULT '',
    invalid_at TEXT NOT NULL DEFAULT '',
    due_date TEXT NOT NULL DEFAULT '',
    superseded_by TEXT NOT NULL,
    effective_superseded_by TEXT NOT NULL,
    owner TEXT NOT NULL,
    section TEXT NOT NULL,
    in_archive INTEGER NOT NULL,
    evidence_json TEXT NOT NULL,
    method_version TEXT NOT NULL,
    line_no INTEGER NOT NULL DEFAULT -1
);
CREATE INDEX IF NOT EXISTS idx_facts_fact_id ON facts(fact_id);
CREATE INDEX IF NOT EXISTS idx_facts_rel ON facts(rel);
CREATE INDEX IF NOT EXISTS idx_facts_kind_status ON facts(kind, effective_status);
CREATE INDEX IF NOT EXISTS idx_facts_origin ON facts(origin);
CREATE INDEX IF NOT EXISTS idx_facts_date ON facts(valid_from);

CREATE TABLE IF NOT EXISTS owner_actions (
    seq INTEGER PRIMARY KEY,
    acted_at TEXT NOT NULL,
    acted_at_utc TEXT NOT NULL,
    action TEXT NOT NULL,
    target_fact_id TEXT NOT NULL,
    by_fact_id TEXT NOT NULL,
    by_source TEXT NOT NULL,
    reason TEXT NOT NULL,
    quote TEXT NOT NULL,
    raw_line_no INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_owner_actions_target ON owner_actions(target_fact_id);
CREATE INDEX IF NOT EXISTS idx_owner_actions_utc ON owner_actions(target_fact_id, acted_at_utc, raw_line_no);

CREATE TABLE IF NOT EXISTS belief_revisions (
    id INTEGER PRIMARY KEY,
    old_fact_id TEXT NOT NULL,
    new_fact_id TEXT NOT NULL,
    relation TEXT NOT NULL,
    status TEXT NOT NULL,
    score REAL NOT NULL,
    decided_by TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    mark_disputed INTEGER NOT NULL DEFAULT 0,
    UNIQUE(old_fact_id, new_fact_id, relation, decided_by)
);
CREATE INDEX IF NOT EXISTS idx_belief_rev_old ON belief_revisions(old_fact_id);
CREATE INDEX IF NOT EXISTS idx_belief_rev_status ON belief_revisions(status);

CREATE TABLE IF NOT EXISTS sections (
    rel TEXT NOT NULL,
    ord INTEGER NOT NULL,
    heading TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (rel, ord)
);

CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(
    rel UNINDEXED,
    title,
    body,
    title_stems,
    body_stems,
    tokenize='unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS current_docs_fts USING fts5(
    rel UNINDEXED,
    title,
    body,
    title_stems,
    body_stems,
    tokenize='unicode61'
);
"""


@dataclasses.dataclass(frozen=True)
class SyncStats:
    added: int
    updated: int
    removed: int
    unchanged: int
    elapsed_ms: float
    walk_errors: int = 0
    skipped_ttl: bool = False
    ledger_errors: int = 0


def route_intent(query: str) -> tuple[str, ...]:
    """Return priority edge types for a user query (lightweight MAGMA router)."""
    q = (query or "").strip()
    if not q:
        return ()
    ordered: list[str] = []
    for pattern, rel_types in _INTENT_RULES:
        if pattern.search(q):
            for rt in rel_types:
                if rt not in ordered:
                    ordered.append(rt)
    return tuple(ordered)


def _norm_key(rel_or_target: str) -> str:
    clean = rel_or_target.strip().replace("\\", "/")
    if clean.lower().endswith(".md"):
        clean = clean[:-3]
    return fold(clean)


def _section_rel_type(heading: str) -> str | None:
    low = fold(heading)
    for hints, rel_type in _SECTION_REL_HINTS:
        if any(h in low for h in hints):
            return rel_type
    return None


def _extract_title(text: str, stem: str) -> str:
    for line in text.splitlines():
        m = _HEADING_RE.match(line)
        if m and len(m.group(1)) == 1:
            return m.group(2).strip()
    return stem


def norm_as_of(as_of: str | None) -> str | None:
    """Validate optional ISO-8601 date (`YYYY-MM-DD`) or datetime cutoff strictly."""
    if as_of is None:
        return None
    clean = str(as_of).strip()
    if not clean:
        return None
    if _AS_OF_RE.match(clean):
        try:
            return dt.date.fromisoformat(clean).isoformat()
        except ValueError as exc:
            raise ValueError(f"invalid as_of date: {as_of!r}") from exc
    if _AS_OF_DT_RE.match(clean):
        iso = clean[:-1] + "+00:00" if clean.endswith("Z") else clean
        try:
            return dt.datetime.fromisoformat(iso).date().isoformat()
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"invalid as_of date: {as_of!r}") from exc
    raise ValueError(f"invalid as_of date: {as_of!r}")


_norm_as_of = norm_as_of


def _split_person_qualifier(raw: str) -> tuple[str, str]:
    s = (raw or "").strip().lstrip("@").strip()
    m = _QUALIFIER_RE.search(s)
    if not m:
        return fold(s), ""
    return fold(s[:m.start()].strip()), fold(m.group(1).strip())


def _person_matches(wanted: str, owner: str, text: str) -> bool:
    """Canonical person match preserving parenthetical role disambiguators.

    Prevents `Алексей Соколов (дизайн)` from leaking into queries for `Алексей Соколов`,
    while supporting `@Owner`, `[[Люди/Name]]`, and exact boundary text mentions.
    """
    w_base, w_qual = _split_person_qualifier(wanted)
    if not w_base:
        return True
    w_full = f"{w_base} ({w_qual})" if w_qual else w_base
    if owner:
        o_base, o_qual = _split_person_qualifier(owner)
        if w_qual:
            if o_base == w_base and o_qual == w_qual:
                return True
        else:
            # Unqualified query matches exact unqualified owner (or single-token @handle),
            # never a differently-qualified namesake like "имя (дизайн)".
            if not o_qual and (o_base == w_base or (len(w_base.split()) == 1 and w_base in o_base.split())):
                return True
    # Inspect explicit [[People/Name]] wikilinks in fact text
    txt = text or ""
    for lk in _WIKILINK_RE.findall(txt):
        target = lk.split("/", 1)[1] if "/" in lk else lk
        t_base, t_qual = _split_person_qualifier(target)
        if w_qual:
            if t_base == w_base and t_qual == w_qual:
                return True
        else:
            if not t_qual and (t_base == w_base or (len(w_base.split()) == 1 and w_base in t_base.split())):
                return True
    # Inspect plain text mention outside [[wikilinks]] with boundary + qualifier guard
    plain_txt = _WIKILINK_RE.sub(" ", txt)
    low = fold(plain_txt)
    if w_qual:
        return w_full in low
    pos = 0
    wlen = len(w_base)
    while True:
        idx = low.find(w_base, pos)
        if idx == -1:
            return False
        before_ok = idx == 0 or not low[idx - 1].isalnum()
        end = idx + wlen
        after = low[end:]
        after_ok = not after or not after[0].isalnum()
        # Reject if immediately followed by a parenthetical role qualifier like " (дизайн)",
        # while allowing metadata parentheticals like "(due: 2026-02-10)" or "(valid_from: ...)".
        qual_follows = bool(re.match(r"^\s*[(（][^()（）]+[)）]", after)) and not bool(_META_QUAL_RE.match(after))
        if before_ok and after_ok and not qual_follows:
            return True
        pos = idx + 1


def _detect_stub(text: str) -> tuple[bool, str]:
    info = redirects.stub_info(text)
    if not info.merged:
        return False, ""
    return True, (_norm_key(info.target) if info.target else "")


def _is_marked_superseded(text: str) -> bool:
    """True only for full-line strikethrough (never free prose words like «отменено»)."""
    stripped = text.strip()
    if stripped.startswith("~~"):
        # format_entry appends its date metadata and optional source outside the strike.
        stripped = re.sub(r"\s*\[\[[^\]\r\n]+\]\]$", "", stripped)
        stripped = re.sub(r"\s*\((?:valid_from|recorded_at):[^()]*\)$", "", stripped)
    if stripped.startswith("~~") and stripped.endswith("~~") and len(stripped) > 4:
        # Ensure the strikethrough covers the whole fact, not a partial `~~old~~ new` edit.
        if "~~" not in stripped[2:-2]:
            return True
    return False


def _read_no_follow(path: pathlib.Path, root_resolved: pathlib.Path) -> str | None:
    """Read a regular UTF-8 file inside `root_resolved` without following symlinks (O_NOFOLLOW)."""
    if path.is_symlink() or not path.resolve().is_relative_to(root_resolved):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None
        chunks: list[bytes] = []
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            chunks.append(buf)
        return b"".join(chunks).decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def _parse_markdown(
    rel: str, text: str, *, schema: GraphSchema,
) -> tuple[str, str, bool, str, list[str], str, list[tuple[str, str, str, str, str]], list[tuple[object, ...]], list[tuple[int, str, str]]]:
    """Extract metadata, aliases, edges, facts, and sections in a single frontmatter pass."""
    stem = pathlib.PurePosixPath(rel).stem
    pfm = frontmatter.parse_once(text, rel)
    body = pfm.body
    title = _extract_title(body, stem)
    doc_date = name_date(rel) or ""
    if not doc_date and pfm.raw_fm is not None:
        for key in ("дата", "date", "собрано", "created", "valid_from"):
            val = pfm.scalar_field(key)
            if val:
                found = name_date(val)
                if found:
                    doc_date = found
                    break
    is_merged, stub_to = _detect_stub(text)
    aliases = pfm.list_field("aliases") if pfm.raw_fm is not None else []

    edges: list[tuple[str, str, str, str, str]] = []
    seen_edges: set[tuple[str, str, str]] = set()

    def _add_edge(target: str, rel_type: str, ctx: str) -> None:
        raw = target.strip()
        if not raw:
            return
        dkey = _norm_key(raw)
        sig = (dkey, rel_type, ctx[:80])
        if sig in seen_edges:
            return
        seen_edges.add(sig)
        edges.append((raw, dkey, rel_type, ctx[:240], doc_date))

    if pfm.raw_fm is not None:
        for keys, rel_type in _FM_LIST_REL:
            for field in keys:
                vals = pfm.list_field(field)
                if not vals:
                    sc = pfm.scalar_field(field)
                    if sc:
                        vals = [sc]
                for v in vals:
                    links = _WIKILINK_RE.findall(v)
                    if links:
                        for lk in links:
                            _add_edge(lk, rel_type, f"{field}: {v}")
                    elif v.strip():
                        _add_edge(v.strip(), rel_type, f"{field}: {v}")

    sections: list[tuple[int, str, str]] = []
    cur_heading = ""
    cur_lines: list[str] = []
    facts: list[tuple[str, str, str, str, str, str, str, int]] = []
    fence_char = ""
    fence_len = 0

    def _flush_section() -> None:
        if cur_heading or cur_lines:
            sections.append((len(sections), cur_heading or title, "\n".join(cur_lines).strip()))

    for line_idx, line in enumerate(body.splitlines()):
        stripped = line.strip()
        fm_match = _FENCE_RE.match(line)
        if fm_match:
            marker = fm_match.group(1)
            if not fence_char:
                fence_char = marker[0]
                fence_len = len(marker)
                cur_lines.append(line)
                continue
            if marker[0] == fence_char and len(marker) >= fence_len and stripped == marker:
                fence_char = ""
                fence_len = 0
                cur_lines.append(line)
                continue
        if fence_char:
            cur_lines.append(line)
            continue
        hm = _HEADING_RE.match(line)
        if hm:
            _flush_section()
            cur_heading = hm.group(2).strip()
            cur_lines = []
            continue
        cur_lines.append(line)
        if not stripped or stripped in ("—", "- —", "* —"):
            continue

        sec_rel = _section_rel_type(cur_heading)

        # 1. Explicit Basic-Memory-style typed relation line: `- blocks [[Target]]`
        tm = _TYPED_REL_RE.match(line)
        if tm:
            raw_verb = " ".join(fold(tm.group(1)).split())
            rel_type = _REL_ALIASES.get(raw_verb, "relates_to")
            for lk in _WIKILINK_RE.findall(tm.group(2)):
                _add_edge(lk, rel_type, stripped)
        else:
            # 2. All wikilinks on the line inherit section semantics or fallback to `mentions`
            line_rel = sec_rel or "mentions"
            for lk in _WIKILINK_RE.findall(line):
                _add_edge(lk, line_rel, stripped)

        # 3. Extract atomic facts / decisions / open loops / blockers
        fact_kind = ""
        fact_status = "active"
        fact_text = stripped
        owner = ""

        om = _OBS_RE.match(line)
        cm = _CHECKBOX_RE.match(line)
        if om:
            fact_kind = _OBS_KIND.get(fold(om.group(1)), "fact")
            fact_text = om.group(2).strip()
            fact_status = "open" if fact_kind == "open_loop" else "active"
        elif cm:
            fact_kind = "open_loop"
            fact_status = "closed" if cm.group(1).lower() == "x" else "open"
            fact_text = cm.group(2).strip()
        elif stripped.startswith(("-", "*", "+")) and sec_rel in ("decision_in", "open_question", "blocks"):
            fact_text = stripped[1:].strip()
            if sec_rel == "decision_in":
                fact_kind = "decision"
                fact_status = "active"
            elif sec_rel == "open_question":
                fact_kind = "open_loop"
                fact_status = "open"
            elif sec_rel == "blocks":
                fact_kind = "blocker"
                fact_status = "active"

        if fact_kind and fact_text and fact_text != "—":
            valid_from = doc_date
            vm = _VALID_FROM_RE.search(fact_text)
            if vm:
                valid_from = vm.group(1)
            rm = _RECORDED_AT_RE.search(fact_text)
            recorded_at = rm.group(1) if rm else doc_date
            im = _INVALID_AT_RE.search(fact_text)
            invalid_at = im.group(1) if im else ""
            dm = _DUE_DATE_RE.search(fact_text)
            due_date = dm.group(1) if dm else ""
            superseded_by = ""
            sbm = _SUPERSEDED_BY_RE.search(fact_text)
            if sbm:
                fact_status = "superseded" if fact_kind == "decision" else "closed"
                superseded_by = sbm.group(1).strip()
            elif _is_marked_superseded(fact_text) or bool(invalid_at):
                fact_status = "superseded" if fact_kind == "decision" else "closed"
                superseded_by = "superseded"
            own_m = _OWNER_RE.search(fact_text)
            if own_m:
                owner = own_m.group(1)
            else:
                # Try first wikilink that points into a people folder (if present)
                for lk in _WIKILINK_RE.findall(fact_text):
                    if "/" in lk and schema.is_person_folder(lk.split("/", 1)[0]):
                        owner = lk.split("/", 1)[1]
                        break
            facts.append((
                fact_kind, fact_status, fact_text, valid_from, recorded_at, invalid_at,
                due_date, superseded_by, owner, cur_heading, line_idx,
            ))

    _flush_section()
    return title, doc_date, is_merged, stub_to, aliases, body, edges, facts, sections


_FTS_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+")


def _stemmed_text(text: str) -> str:
    """Space-joined Russian/English stems for morphology-aware FTS5 matching."""
    stems: list[str] = []
    for tok in _FTS_TOKEN_RE.findall(text or ""):
        st = graph_nodes.stem(fold(tok))
        if st:
            stems.append(st)
    return " ".join(stems)


def _fts_query(raw: str) -> str:
    tokens = _FTS_TOKEN_RE.findall(raw or "")
    if not tokens:
        return ""
    return " ".join(f'"{t}"' for t in tokens[:12])


def _fts_stem_tokens(raw: str) -> list[str]:
    stems: list[str] = []
    seen: set[str] = set()
    for tok in _FTS_TOKEN_RE.findall(raw or "")[:12]:
        st = graph_nodes.stem(fold(tok))
        if st and st not in seen:
            seen.add(st)
            stems.append(st)
    return stems


def _fts_stem_query(raw: str) -> str:
    return " ".join(f'"{st}"' for st in _fts_stem_tokens(raw))


def _stem_snippet(body: str, query_stems: set[str], max_chars: int = 240) -> str:
    """Extract a snippet window centered around the first body token matching `query_stems`."""
    text = body or ""
    if not text:
        return ""
    if query_stems:
        for m in _FTS_TOKEN_RE.finditer(text):
            if graph_nodes.stem(fold(m.group(0))) in query_stems:
                pos = m.start()
                start = max(0, pos - max_chars // 3)
                end = min(len(text), start + max_chars)
                if end - start < max_chars and start > 0:
                    start = max(0, end - max_chars)
                chunk = text[start:end].strip()
                prefix = "..." if start > 0 else ""
                suffix = "..." if end < len(text) else ""
                return f"{prefix}{chunk}{suffix}"
    return text[:max_chars].strip()


def _build_current_body(body_only: str, inactive_lines: set[int]) -> str:
    """Strip only lines belonging to superseded/rejected/closed facts, preserving active lines."""
    if not inactive_lines:
        return body_only
    return "\n".join(
        line for idx, line in enumerate(body_only.splitlines()) if idx not in inactive_lines
    )


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _schema_signature(
    graph: pathlib.Path,
    schema: GraphSchema,
    include_archive: bool,
    ledger_rel: str = owner_ledger.DEFAULT_LEDGER_REL,
    *,
    version: int = SCHEMA_VERSION,
) -> str:
    canon_ledger = owner_ledger.canonical_ledger_rel(ledger_rel)
    payload = json.dumps({
        "v": int(version),
        "root": str(graph.resolve()),
        "raw_markers": schema.raw_markers,
        "raw_suffixes": schema.raw_suffixes,
        "include_archive": bool(include_archive),
        "ledger_rel": canon_ledger,
        "exclude_dirs": sorted(fold(d) for d in schema.exclude_dirs),
        "dossier_dir": fold(schema.dossier_dir) if schema.dossier_dir else None,
        "node_folders": sorted(fold(d) for d in schema.node_folders),
        "people_folders": sorted(fold(d) for d in schema.people_folders),
        "core_folders": sorted(fold(d) for d in schema.core_folders),
        "meeting_folders": sorted(fold(d) for d in schema.meeting_folders),
        "service_prefixes": sorted(fold(d) for d in schema.service_prefixes),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _extract_evidence_for_fact(rel: str, role: str, fact_text: str) -> tuple[str, list[str]]:
    """Return `(origin, independent_primary_evidence)` to prevent dossier self-contamination."""
    if role == "dossier":
        cited: list[str] = []
        seen: set[str] = set()
        for lk in _WIKILINK_RE.findall(fact_text or ""):
            key = _norm_key(lk)
            if key and key not in seen:
                seen.add(key)
                cited.append(lk.strip())
        return "dossier_derived", cited
    return "primary_quote", [rel]


class GraphProjection:
    """Rebuildable local SQLite projection over a Markdown knowledge graph."""

    def __init__(self, graph_dir: pathlib.Path, db_path: pathlib.Path, *,
                 schema: GraphSchema = PLAIN, include_archive: bool = True,
                 ledger_rel: str = owner_ledger.DEFAULT_LEDGER_REL,
                 busy_timeout_s: float = 15.0) -> None:
        self.graph = pathlib.Path(graph_dir).resolve()
        self.db_path = pathlib.Path(db_path)
        self.schema = schema
        self.include_archive = include_archive
        self.ledger_rel = owner_ledger.canonical_ledger_rel(ledger_rel)
        self._ledger_rel_folded = fold(self.ledger_rel)
        self._busy_timeout_s = max(0.05, float(busy_timeout_s))
        self._schema_sig = _schema_signature(self.graph, schema, include_archive, self.ledger_rel)
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        self._init_db()

    @contextmanager
    def _connect(self, *, write: bool = False, initialize: bool = False,
                 cancel_event: threading.Event | None = None):
        st = self.db_path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or self.db_path.parent.is_symlink():
            raise ValueError("unsafe projection cache")
        mode = "rw" if write else "ro"
        conn = sqlite3.connect(self.db_path.absolute().as_uri() + "?mode=" + mode,
                               uri=True, timeout=self._busy_timeout_s, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            if write:
                conn.execute("PRAGMA synchronous=NORMAL")
                self._begin_write(conn, cancel_event)
            else:
                conn.execute("BEGIN")
            if not initialize and not self._schema_matches(conn):
                raise ValueError("projection cache belongs to another graph or schema")
            yield conn
            if conn.in_transaction:
                conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def _begin_write(self, conn: sqlite3.Connection, cancel_event: threading.Event | None) -> None:
        if cancel_event is None:
            conn.execute("BEGIN IMMEDIATE")
            return
        # Avoid occupying a voice worker for the full busy timeout after cancellation.
        deadline = time.monotonic() + self._busy_timeout_s
        conn.execute("PRAGMA busy_timeout=75")
        while True:
            self._check_cancelled(cancel_event)
            try:
                conn.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_BUSY or time.monotonic() >= deadline:
                    raise
        if self._busy_timeout_s >= 15.0:
            conn.execute("PRAGMA busy_timeout=15000")

    def _schema_matches(self, conn: sqlite3.Connection) -> bool:
        ver = conn.execute("PRAGMA user_version").fetchone()[0]
        if ver != SCHEMA_VERSION:
            return False
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        if has_meta is None:
            return False
        row = conn.execute("SELECT value FROM meta WHERE key = 'schema_sig'").fetchone()
        return row is not None and row["value"] == self._schema_sig

    def _init_db(self) -> None:
        # A caller-supplied path may be an unrelated database. Only initialize
        # an empty file, under the writer lock, never migrate or erase tables.
        with self._connect(initialize=True) as conn:
            if self._schema_matches(conn):
                return
        with self._connect(write=True, initialize=True) as conn:
            if self._schema_matches(conn):
                return
            if conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                raise ValueError("projection cache belongs to another graph or schema")
            for stmt in _DDL.split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_sig', ?)",
                         (self._schema_sig,))
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('graph_root', ?)",
                         (str(self.graph),))
            # SQLite PRAGMAs do not support bound parameters; use an inline constant SQL literal.
            conn.execute("PRAGMA user_version = 4")
            if not self._schema_matches(conn):
                raise ValueError("projection schema version mismatch")

    def _role_for(self, rel: str, in_archive: bool) -> str:
        if self.schema.is_dossier(rel):
            return "dossier"
        if self.schema.is_node_path(rel):
            return "node"
        if in_archive:
            return "archive"
        if self.schema.is_meeting_folder(pathlib.PurePosixPath(rel).parts[0] if "/" in rel else ""):
            return "meeting"
        return "note"

    def _is_excluded_dir(self, rel_dir: str, exclude_folded: set[str]) -> bool:
        if not rel_dir:
            return False
        folded_dir = fold(rel_dir)
        return any(folded_dir == ex or folded_dir.startswith(ex + "/") for ex in exclude_folded)

    @staticmethod
    def _check_cancelled(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            # Unwind the transaction. A partial walk must never be treated as a complete inventory.
            raise InterruptedError("projection sync cancelled")

    def _walk_markdown(self, cancel_event: threading.Event | None = None) -> tuple[dict[str, tuple[pathlib.Path, int, int, bool]], int]:
        found: dict[str, tuple[pathlib.Path, int, int, bool]] = {}
        walk_errors = 0
        if not self.graph.is_dir():
            # Unavailable/unmounted root must never trigger deletion of existing index rows.
            return found, 1
        root_resolved = self.graph.resolve()
        root_str = str(self.graph)
        exclude_folded = {fold(d.strip("/")) for d in self.schema.exclude_dirs if d.strip("/")}

        def _on_walk_error(_exc: OSError) -> None:
            nonlocal walk_errors
            walk_errors += 1

        for dirpath, dirnames, filenames in os.walk(root_str, onerror=_on_walk_error):
            self._check_cancelled(cancel_event)
            rel_dir = os.path.relpath(dirpath, root_str).replace("\\", "/")
            if rel_dir == ".":
                rel_dir = ""
            # Always skip hidden folders and symlinks; nested exclude_dirs checked by full relative path
            kept_dirs: list[str] = []
            for d in sorted(dirnames):
                if d.startswith("."):
                    continue
                child_rel = f"{rel_dir}/{d}" if rel_dir else d
                child_path = pathlib.Path(dirpath) / d
                if child_path.is_symlink():
                    continue
                if not self.include_archive and self._is_excluded_dir(child_rel, exclude_folded):
                    continue
                kept_dirs.append(d)
            dirnames[:] = kept_dirs
            in_archive = self._is_excluded_dir(rel_dir, exclude_folded)
            for fname in sorted(filenames):
                self._check_cancelled(cancel_event)
                if not fname.lower().endswith(".md") or fname.startswith("."):
                    continue
                if self.schema.is_service_name(fname):
                    continue
                rel = f"{rel_dir}/{fname}" if rel_dir else fname
                if fold(rel) == self._ledger_rel_folded:
                    continue
                full = pathlib.Path(dirpath) / fname
                # Never follow file symlinks outside graph_dir
                if full.is_symlink() or self.schema.is_raw(rel):
                    continue
                try:
                    if not full.resolve().is_relative_to(root_resolved):
                        continue
                    st = full.stat()
                    if not stat.S_ISREG(st.st_mode):
                        continue
                except OSError:
                    walk_errors += 1
                    continue
                found[rel] = (full, st.st_mtime_ns, st.st_size, in_archive)
        return found, walk_errors

    def sync(self, *, min_interval_s: float = 0.0, cancel_event: threading.Event | None = None) -> SyncStats:
        """Incrementally synchronize the SQLite projection with Markdown files on disk.

        Reads and parses changed Markdown files outside `BEGIN IMMEDIATE` (with a single
        `frontmatter.parse_once` pass per file) so write-lock hold time stays minimal,
        then re-verifies stat snapshots under `BEGIN IMMEDIATE` before applying writes.
        When any directory/file walk error occurs, skips `gone` deletions so transient
        filesystem/iCloud errors never wipe live index rows.
        """
        t0 = time.monotonic()
        self._check_cancelled(cancel_event)
        with self._connect(write=False) as conn:
            if min_interval_s > 0.0:
                row = conn.execute("SELECT value FROM meta WHERE key = 'last_sync_ts'").fetchone()
                if row is not None:
                    try:
                        age = time.time() - float(row["value"])
                    except ValueError:
                        age = float("inf")
                    if 0.0 <= age < min_interval_s:
                        cnt = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
                        return SyncStats(0, 0, 0, cnt, (time.monotonic() - t0) * 1000.0,
                                         walk_errors=0, skipped_ttl=True)
            snap_existing = {
                row["rel"]: (row["mtime_ns"], row["size"])
                for row in conn.execute("SELECT rel, mtime_ns, size FROM files")
            }

        # Phase 1: walk, read, and parse changed files OUTSIDE the SQLite write lock.
        pre_disk, _ = self._walk_markdown() if cancel_event is None else self._walk_markdown(cancel_event)
        self._check_cancelled(cancel_event)
        root_resolved = self.graph.resolve() if self.graph.is_dir() else self.graph
        parsed_cache: dict[str, tuple[int, int, tuple]] = {}
        for rel, (full, mtime_ns, size, _in_arch) in pre_disk.items():
            self._check_cancelled(cancel_event)
            if snap_existing.get(rel) == (mtime_ns, size):
                continue
            try:
                text = _read_no_follow(full, root_resolved)
            except OSError:
                continue
            if text is None:
                continue
            parsed = _parse_markdown(rel, text, schema=self.schema)
            title_stems = _stemmed_text(parsed[0])
            body_stems = _stemmed_text(parsed[5])
            parsed_cache[rel] = (mtime_ns, size, (*parsed, title_stems, body_stems))

        added = updated = removed = unchanged = 0
        with self._connect(write=True, cancel_event=cancel_event) as conn:
            disk, walk_errors = self._walk_markdown() if cancel_event is None else self._walk_markdown(cancel_event)
            self._check_cancelled(cancel_event)
            root_resolved = self.graph.resolve() if self.graph.is_dir() else self.graph
            existing = {
                row["rel"]: (row["rowid"], row["mtime_ns"], row["size"])
                for row in conn.execute("SELECT rowid, rel, mtime_ns, size FROM files")
            }
            # Only delete missing entries when the directory walk completed cleanly
            if walk_errors == 0:
                gone = [rel for rel in existing if rel not in disk]
                for rel in gone:
                    self._check_cancelled(cancel_event)
                    old_rowid = existing[rel][0]
                    conn.execute("DELETE FROM files WHERE rel = ?", (rel,))
                    conn.execute("DELETE FROM file_aliases WHERE rel = ?", (rel,))
                    conn.execute("DELETE FROM edges WHERE src_rel = ?", (rel,))
                    conn.execute("DELETE FROM facts WHERE rel = ?", (rel,))
                    conn.execute("DELETE FROM sections WHERE rel = ?", (rel,))
                    conn.execute("DELETE FROM docs_fts WHERE rowid = ?", (old_rowid,))
                    conn.execute("DELETE FROM current_docs_fts WHERE rowid = ?", (old_rowid,))
                    removed += 1

            dirty_current_rels: set[str] = set()
            for rel, (full, mtime_ns, size, in_archive) in disk.items():
                self._check_cancelled(cancel_event)
                prev = existing.get(rel)
                if prev is not None and (prev[1], prev[2]) == (mtime_ns, size):
                    unchanged += 1
                    continue
                cached = parsed_cache.get(rel)
                if cached is not None and (cached[0], cached[1]) == (mtime_ns, size):
                    title, doc_date, is_merged, stub_to, aliases, body_only, edges, facts, sections, title_stems, body_stems = cached[2]
                else:
                    try:
                        text = _read_no_follow(full, root_resolved)
                    except OSError:
                        walk_errors += 1
                        continue
                    if text is None:
                        walk_errors += 1
                        continue
                    title, doc_date, is_merged, stub_to, aliases, body_only, edges, facts, sections = _parse_markdown(
                        rel, text, schema=self.schema,
                    )
                    title_stems = _stemmed_text(title)
                    body_stems = _stemmed_text(body_only)
                if prev is None:
                    added += 1
                else:
                    updated += 1
                # Always clear prior per-rel rows before re-inserting (safe under concurrency)
                conn.execute("DELETE FROM file_aliases WHERE rel = ?", (rel,))
                conn.execute("DELETE FROM edges WHERE src_rel = ?", (rel,))
                conn.execute("DELETE FROM facts WHERE rel = ?", (rel,))
                conn.execute("DELETE FROM sections WHERE rel = ?", (rel,))
                if prev is not None:
                    conn.execute("DELETE FROM docs_fts WHERE rowid = ?", (prev[0],))
                    conn.execute("DELETE FROM current_docs_fts WHERE rowid = ?", (prev[0],))

                key = _norm_key(rel)
                stem = fold(pathlib.PurePosixPath(rel).stem)
                kind = rel.split("/", 1)[0] if "/" in rel else ""
                role = self._role_for(rel, in_archive)

                cur = conn.execute(
                    "INSERT OR REPLACE INTO files "
                    "(rel, key, stem, title, kind, role, doc_date, mtime_ns, size, in_archive, is_merged, stub_to) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rel, key, stem, title, kind, role, doc_date, mtime_ns, size, int(in_archive), int(is_merged), stub_to),
                )
                doc_rowid = cur.lastrowid
                if aliases:
                    conn.executemany(
                        "INSERT INTO file_aliases (rel, alias, alias_fold) VALUES (?, ?, ?)",
                        [(rel, a, fold(a)) for a in aliases if a.strip()],
                    )
                if edges:
                    conn.executemany(
                        "INSERT INTO edges (src_rel, dst_raw, dst_key, rel_type, context_line, edge_date) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        [(rel, raw, dkey, rtype, ctx, edate) for raw, dkey, rtype, ctx, edate in edges],
                    )
                if facts:
                    occ_counts: dict[str, int] = {}
                    fact_rows: list[tuple[object, ...]] = []
                    for fk, fst, ft, vf, rec_at, inv_at, due_dt, sb, own, sec, lno in facts:
                        base_id = owner_ledger.make_fact_id(rel, fk, ft, vf, occurrence=1)
                        occ = occ_counts.get(base_id, 0) + 1
                        occ_counts[base_id] = occ
                        fid = base_id if occ == 1 else f"{base_id}#{occ}"
                        origin, ev_list = _extract_evidence_for_fact(rel, role, ft)
                        fact_rows.append((
                            fid, rel, fk, fst, fst, origin, ft, vf, rec_at, inv_at, due_dt,
                            sb, sb, own, sec,
                            int(in_archive), json.dumps(ev_list, ensure_ascii=False),
                            owner_ledger.METHOD_VERSION, lno,
                        ))
                    conn.executemany(
                        "INSERT INTO facts "
                        "(fact_id, rel, kind, status, effective_status, origin, text, valid_from, "
                        "recorded_at, invalid_at, due_date, "
                        "superseded_by, effective_superseded_by, owner, section, in_archive, "
                        "evidence_json, method_version, line_no) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        fact_rows,
                    )
                if sections:
                    conn.executemany(
                        "INSERT INTO sections (rel, ord, heading, body) VALUES (?, ?, ?, ?)",
                        [(rel, ord_i, heading, sec_body) for ord_i, heading, sec_body in sections],
                    )
                conn.execute(
                    "INSERT INTO docs_fts (rowid, rel, title, body, title_stems, body_stems) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (doc_rowid, rel, title, body_only, title_stems, body_stems),
                )
                dirty_current_rels.add(rel)
            self._check_cancelled(cancel_event)
            ledger_errors, ledger_changed_rels = self._sync_owner_ledger(
                conn, facts_changed=(added > 0 or updated > 0 or removed > 0),
            )
            self._check_cancelled(cancel_event)
            self._refresh_current_fts(conn, dirty_current_rels | ledger_changed_rels)
            self._check_cancelled(cancel_event)
            if walk_errors == 0:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('last_sync_ts', ?)",
                             (f"{time.time():.6f}",))
        return SyncStats(added=added, updated=updated, removed=removed, unchanged=unchanged,
                         elapsed_ms=(time.monotonic() - t0) * 1000.0, walk_errors=walk_errors,
                         ledger_errors=ledger_errors)

    def _ledger_stat_sig(self) -> str:
        try:
            lp = owner_ledger.ledger_path(self.graph, rel_path=self.ledger_rel)
            try:
                st = lp.lstat()
            except FileNotFoundError:
                return "absent"
            if not stat.S_ISREG(st.st_mode):
                return "invalid"
            return f"{st.st_mtime_ns}:{st.st_size}:{st.st_ino}"
        except (OSError, ValueError):
            return "error"

    def _refresh_current_fts(self, conn: sqlite3.Connection, rels: Sequence[str] | set[str]) -> None:
        """Rebuild line-filtered `current_docs_fts` entries for affected primary files."""
        if not rels:
            return
        for rel in sorted(set(rels)):
            row = conn.execute(
                "SELECT f.rowid, f.role, f.is_merged, f.stub_to, d.title, d.body, d.title_stems "
                "FROM files f JOIN docs_fts d ON d.rowid = f.rowid WHERE f.rel = ?",
                (rel,),
            ).fetchone()
            if row is None:
                continue
            rowid = row["rowid"]
            conn.execute("DELETE FROM current_docs_fts WHERE rowid = ?", (rowid,))
            if row["role"] == "dossier" or row["is_merged"] or row["stub_to"]:
                continue
            inactive_lines = {
                r["line_no"]
                for r in conn.execute(
                    "SELECT line_no FROM facts WHERE rel = ? "
                    "AND effective_status NOT IN ('open', 'active') AND line_no >= 0",
                    (rel,),
                ).fetchall()
            }
            cur_body = _build_current_body(row["body"], inactive_lines)
            cur_body_stems = _stemmed_text(cur_body)
            conn.execute(
                "INSERT INTO current_docs_fts (rowid, rel, title, body, title_stems, body_stems) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (rowid, rel, row["title"], cur_body, row["title_stems"], cur_body_stems),
            )

    def _sync_owner_ledger(self, conn: sqlite3.Connection, *, facts_changed: bool) -> tuple[int, set[str]]:
        """Replay the append-only Markdown owner ledger onto `facts` and `belief_revisions`."""
        sig = self._ledger_stat_sig()
        prev_row = conn.execute("SELECT value FROM meta WHERE key = 'ledger_stat'").fetchone()
        prev_err_row = conn.execute("SELECT value FROM meta WHERE key = 'ledger_errors'").fetchone()
        if (not facts_changed and prev_row is not None and prev_row["value"] == sig
                and prev_err_row is not None and prev_err_row["value"] == "0"):
            return 0, set()
        # A permission or I/O error can clear without changing the file signature.
        try:
            parsed = owner_ledger.read_owner_ledger(self.graph, rel_path=self.ledger_rel)
        except (OSError, ValueError):
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('ledger_stat', ?)", (sig,))
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('ledger_errors', '1')")
            return 1, set()

        prev_statuses = {
            r["fact_id"]: (r["rel"], r["effective_status"])
            for r in conn.execute("SELECT fact_id, rel, effective_status FROM facts").fetchall()
        }

        conn.execute("DELETE FROM owner_actions")
        if parsed.acts:
            conn.executemany(
                "INSERT INTO owner_actions "
                "(seq, acted_at, acted_at_utc, action, target_fact_id, by_fact_id, by_source, reason, quote, raw_line_no) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (idx, a.acted_at, owner_ledger.acted_at_sort_key(a.acted_at), a.action,
                     a.target_fact_id, a.by_fact_id, a.by_source, a.reason, a.quote, a.line_no)
                    for idx, a in enumerate(parsed.acts, 1)
                ],
            )

        # Reset derived fact status/origin to primary Markdown state before replaying owner acts.
        conn.execute(
            "UPDATE facts SET effective_status = status, effective_superseded_by = superseded_by, "
            "origin = CASE WHEN EXISTS ("
            "  SELECT 1 FROM files f WHERE f.rel = facts.rel AND f.role = 'dossier'"
            ") THEN 'dossier_derived' ELSE 'primary_quote' END"
        )
        conn.execute("DELETE FROM belief_revisions WHERE decided_by = 'owner'")
        conn.execute(
            "UPDATE belief_revisions SET status = 'candidate' "
            "WHERE decided_by = 'nli_candidate' AND status = 'dismissed'"
        )

        effective_acts = owner_ledger.resolve_effective_acts(parsed.acts)
        for target_id, act in sorted(effective_acts.items()):
            if act.action == "confirm":
                conn.execute(
                    "UPDATE facts SET origin = 'owner_confirmed', "
                    "effective_status = CASE WHEN kind = 'open_loop' THEN 'open' ELSE 'active' END, "
                    "effective_superseded_by = '' WHERE fact_id = ?",
                    (target_id,),
                )
                conn.execute(
                    "UPDATE belief_revisions SET status = 'dismissed' "
                    "WHERE decided_by = 'nli_candidate' AND (old_fact_id = ? OR new_fact_id = ?)",
                    (target_id, target_id),
                )
                if act.by_fact_id or act.by_source:
                    conn.execute(
                        "INSERT OR REPLACE INTO belief_revisions "
                        "(old_fact_id, new_fact_id, relation, status, score, decided_by, decided_at, reason) "
                        "VALUES (?, ?, 'refines', 'confirmed', 1.0, 'owner', ?, ?)",
                        (target_id, act.by_fact_id or act.by_source, act.acted_at, act.reason),
                    )
            elif act.action == "supersede":
                sup_ref = act.by_source or act.by_fact_id or "owner"
                conn.execute(
                    "UPDATE facts SET effective_status = 'superseded', "
                    "effective_superseded_by = ? WHERE fact_id = ?",
                    (sup_ref, target_id),
                )
                conn.execute(
                    "UPDATE belief_revisions SET status = 'dismissed' "
                    "WHERE decided_by = 'nli_candidate' AND (old_fact_id = ? OR new_fact_id = ?)",
                    (target_id, target_id),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO belief_revisions "
                    "(old_fact_id, new_fact_id, relation, status, score, decided_by, decided_at, reason) "
                    "VALUES (?, ?, 'supersedes', 'confirmed', 1.0, 'owner', ?, ?)",
                    (target_id, act.by_fact_id or act.by_source, act.acted_at, act.reason),
                )
            elif act.action == "dispute":
                conn.execute(
                    "UPDATE facts SET effective_status = 'disputed' WHERE fact_id = ?",
                    (target_id,),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO belief_revisions "
                    "(old_fact_id, new_fact_id, relation, status, score, decided_by, decided_at, reason) "
                    "VALUES (?, ?, 'contradicts', 'candidate', 1.0, 'owner', ?, ?)",
                    (target_id, act.by_fact_id or act.by_source, act.acted_at, act.reason),
                )
            elif act.action == "reject":
                conn.execute(
                    "UPDATE facts SET effective_status = 'rejected' WHERE fact_id = ?",
                    (target_id,),
                )
                conn.execute(
                    "UPDATE belief_revisions SET status = 'dismissed' "
                    "WHERE decided_by = 'nli_candidate' AND (old_fact_id = ? OR new_fact_id = ?)",
                    (target_id, target_id),
                )
            elif act.action == "close_loop":
                conn.execute(
                    "UPDATE facts SET effective_status = 'closed', "
                    "effective_superseded_by = ? WHERE fact_id = ?",
                    (act.by_source or act.by_fact_id or "", target_id),
                )
            elif act.action == "reopen_loop":
                conn.execute(
                    "UPDATE facts SET effective_status = "
                    "CASE WHEN kind = 'open_loop' THEN 'open' ELSE 'active' END, "
                    "effective_superseded_by = '' WHERE fact_id = ?",
                    (target_id,),
                )
            elif act.action == "revoke":
                # Revoking returns the fact to its raw Markdown status/origin
                # (already reset above) while preserving the append-only ledger history.
                continue

        # Re-apply active NLI candidate disputed marks ONLY when explicitly marked (`mark_disputed = 1`)
        # and no active owner decision overrides them.
        for row in conn.execute(
            "SELECT old_fact_id FROM belief_revisions "
            "WHERE decided_by = 'nli_candidate' AND status = 'candidate' AND mark_disputed = 1"
        ).fetchall():
            oid = row["old_fact_id"]
            eff = effective_acts.get(oid)
            if eff is None or eff.action == "revoke":
                conn.execute(
                    "UPDATE facts SET effective_status = 'disputed' "
                    "WHERE fact_id = ? AND effective_status = 'active' AND origin != 'owner_confirmed'",
                    (oid,),
                )

        changed_rels: set[str] = set()
        for r in conn.execute("SELECT fact_id, rel, effective_status FROM facts").fetchall():
            prev = prev_statuses.get(r["fact_id"])
            if prev is None or prev[1] != r["effective_status"]:
                changed_rels.add(r["rel"])

        err_count = len(parsed.errors)
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('ledger_stat', ?)", (sig,))
        conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('ledger_errors', ?)",
                     (str(err_count),))
        return err_count, changed_rels

    def apply_owner_act(self, act: owner_ledger.OwnerAct) -> pathlib.Path:
        """Append an owner semantic decision to Markdown SoT and replay immediately into SQLite."""
        path = owner_ledger.append_owner_act(self.graph, act, rel_path=self.ledger_rel)
        with self._connect(write=True) as conn:
            _, changed_rels = self._sync_owner_ledger(conn, facts_changed=False)
            self._refresh_current_fts(conn, changed_rels)
        return path

    def record_nli_conflict(
        self,
        old_fact_id: str,
        new_fact_id: str,
        score: float,
        *,
        decided_at: str = "",
        reason: str = "",
        mark_disputed: bool = False,
    ) -> bool:
        """Record an NLI contradiction candidate without ever auto-superseding a decision."""
        if not old_fact_id or not new_fact_id or old_fact_id == new_fact_id:
            return False
        with self._connect(write=True) as conn:
            for endpoint in (old_fact_id, new_fact_id):
                owner_row = conn.execute(
                    "SELECT action FROM owner_actions "
                    "WHERE target_fact_id = ? AND action != 'merge_decision' "
                    "ORDER BY acted_at_utc DESC, raw_line_no DESC LIMIT 1",
                    (endpoint,),
                ).fetchone()
                if owner_row is not None and owner_row["action"] in ("confirm", "supersede", "reject"):
                    return False
            conn.execute(
                "INSERT OR REPLACE INTO belief_revisions "
                "(old_fact_id, new_fact_id, relation, status, score, decided_by, decided_at, reason, mark_disputed) "
                "VALUES (?, ?, 'contradicts', 'candidate', ?, 'nli_candidate', ?, ?, ?)",
                (old_fact_id, new_fact_id, float(score), decided_at, reason, int(bool(mark_disputed))),
            )
            if mark_disputed:
                cur = conn.execute(
                    "UPDATE facts SET effective_status = 'disputed' "
                    "WHERE fact_id = ? AND effective_status = 'active' AND origin != 'owner_confirmed'",
                    (old_fact_id,),
                )
            else:
                still_disputed = conn.execute(
                    "SELECT 1 FROM belief_revisions "
                    "WHERE old_fact_id = ? AND status = 'candidate' "
                    "AND ((decided_by = 'nli_candidate' AND mark_disputed = 1) OR decided_by = 'owner') "
                    "LIMIT 1",
                    (old_fact_id,),
                ).fetchone()
                if still_disputed is None:
                    cur = conn.execute(
                        "UPDATE facts SET effective_status = status "
                        "WHERE fact_id = ? AND effective_status = 'disputed'",
                        (old_fact_id,),
                    )
                else:
                    cur = None
            if cur is not None and cur.rowcount > 0:
                rel_row = conn.execute(
                    "SELECT rel FROM facts WHERE fact_id = ? LIMIT 1",
                    (old_fact_id,),
                ).fetchone()
                if rel_row is not None:
                    self._refresh_current_fts(conn, {rel_row["rel"]})
        return True

    def _resolve_file(self, conn: sqlite3.Connection, name_or_rel: str, *,
                      include_archive: bool = False) -> sqlite3.Row | None:
        """Cardinality-safe node lookup: never silently picks one among ambiguous homonyms."""
        q = _norm_key(name_or_rel)
        if not q:
            return None
        row = conn.execute(
            "SELECT * FROM files WHERE key = ? AND is_merged = 0 AND stub_to = '' "
            "AND (? OR in_archive = 0) LIMIT 1",
            (q, include_archive),
        ).fetchone()
        if row is not None:
            return row
        stems = conn.execute(
            "SELECT * FROM files WHERE stem = ? AND is_merged = 0 AND stub_to = '' "
            "AND (? OR in_archive = 0) ORDER BY role = 'node' DESC, rel",
            (q, include_archive),
        ).fetchall()
        if len(stems) == 1:
            return stems[0]
        if len(stems) > 1:
            node_stems = [r for r in stems if r["role"] == "node"]
            if len(node_stems) == 1:
                return node_stems[0]
            return None
        alias_rows = conn.execute(
            "SELECT DISTINCT f.* FROM file_aliases a JOIN files f ON f.rel = a.rel "
            "WHERE a.alias_fold = ? AND f.is_merged = 0 AND f.stub_to = '' "
            "AND (? OR f.in_archive = 0) ORDER BY f.role = 'node' DESC, f.rel",
            (q, include_archive),
        ).fetchall()
        if len(alias_rows) == 1:
            return alias_rows[0]
        if len(alias_rows) > 1:
            return None
        esc = f"%{_escape_like(q)}%"
        partial = conn.execute(
            "SELECT * FROM files WHERE (key LIKE ? ESCAPE '\\' OR stem LIKE ? ESCAPE '\\') "
            "AND is_merged = 0 AND stub_to = '' AND (? OR in_archive = 0) "
            "ORDER BY role = 'node' DESC, rel LIMIT 2",
            (esc, esc, include_archive),
        ).fetchall()
        return partial[0] if len(partial) == 1 else None

    def search_nodes(self, query: str, *, include_archive: bool = False, limit: int = 10) -> list[dict]:
        """Explicit disambiguation search returning all matching non-merged nodes and aliases."""
        q = _norm_key(query)
        if not q or limit <= 0:
            return []
        esc = f"%{_escape_like(q)}%"
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT f.rel, f.key, f.stem, f.title, f.kind, f.role, f.doc_date, f.in_archive "
                "FROM files f LEFT JOIN file_aliases a ON a.rel = f.rel "
                "WHERE f.is_merged = 0 AND f.stub_to = '' AND (? OR f.in_archive = 0) "
                "AND (f.key = ? OR f.stem = ? OR a.alias_fold = ? "
                "     OR f.key LIKE ? ESCAPE '\\' OR f.stem LIKE ? ESCAPE '\\' OR a.alias_fold LIKE ? ESCAPE '\\') "
                "GROUP BY f.rel "
                "ORDER BY MAX(CASE WHEN f.key = ? OR f.stem = ? OR a.alias_fold = ? THEN 1 ELSE 0 END) DESC, "
                "         f.role = 'node' DESC, f.rel "
                "LIMIT ?",
                (include_archive, q, q, q, esc, esc, esc, q, q, q, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def _owner_acts_as_of(conn: sqlite3.Connection, cutoff: str) -> dict[str, dict]:
        cutoff_utc = f"{cutoff}T23:59:59.999999Z"
        rows = conn.execute(
            "SELECT seq, acted_at, acted_at_utc, action, target_fact_id, by_fact_id, by_source "
            "FROM owner_actions "
            "WHERE action != 'merge_decision' AND acted_at_utc <= ? "
            "ORDER BY acted_at_utc ASC, raw_line_no ASC",
            (cutoff_utc,),
        ).fetchall()
        out: dict[str, dict] = {}
        for r in rows:
            out[r["target_fact_id"]] = dict(r)
        return out

    @staticmethod
    def _reconstruct_fact_as_of(row: sqlite3.Row, cutoff: str, acts_as_of: dict[str, dict]) -> tuple[str, str, str]:
        """Reconstruct `(status, origin, superseded_by)` of a fact as of historical date `cutoff`."""
        kind = row["kind"]
        base_status = row["status"]
        base_sup = row["superseded_by"] or ""
        inv_at = row["invalid_at"] or ""
        if base_status in ("superseded", "closed"):
            if inv_at and inv_at > cutoff:
                base_status = "open" if kind == "open_loop" else "active"
                base_sup = ""
            elif base_sup and base_sup != "superseded":
                sup_date = name_date(base_sup)
                if sup_date and sup_date > cutoff:
                    base_status = "open" if kind == "open_loop" else "active"
                    base_sup = ""
        base_origin = "dossier_derived" if row["file_role"] == "dossier" else "primary_quote"
        act = acts_as_of.get(row["fact_id"])
        if act is None or act["action"] == "revoke":
            return base_status, base_origin, base_sup
        a = act["action"]
        if a == "confirm":
            return ("open" if kind == "open_loop" else "active"), "owner_confirmed", ""
        if a == "supersede":
            return "superseded", base_origin, (act["by_source"] or act["by_fact_id"] or "owner")
        if a == "dispute":
            return "disputed", base_origin, base_sup
        if a == "reject":
            return "rejected", base_origin, base_sup
        if a == "close_loop":
            return "closed", base_origin, (act["by_source"] or act["by_fact_id"] or base_sup)
        if a == "reopen_loop":
            return ("open" if kind == "open_loop" else "active"), base_origin, ""
        return base_status, base_origin, base_sup

    def search_fts(self, query: str, *, limit: int = 10, include_archive: bool = False,
                   require_current_primary: bool = False, as_of: str | None = None) -> list[dict]:
        """BM25 search with line-level current-primary filtering, Russian stem fallback, and `as_of` cutoff.

        When `require_current_primary=True`, queries `current_docs_fts` (which omits derived
        dossiers and strips lines of retired/closed/rejected/disputed facts while keeping
        active facts from the same meeting searchable). When `as_of` (`YYYY-MM-DD`) is provided,
        documents dated after `as_of` (and dossiers without a date `<= as_of`) are strictly excluded.
        """
        cutoff = _norm_as_of(as_of)
        ftsq = _fts_query(query)
        if not ftsq or limit <= 0:
            return []
        exact_match = f"{{title body}} : ({ftsq})"
        with self._connect() as conn:
            if require_current_primary:
                rows = conn.execute(
                    "SELECT f.rel, f.title, f.role, f.doc_date, f.in_archive, "
                    "snippet(current_docs_fts, 2, '[', ']', '...', 24) AS snippet, "
                    "bm25(current_docs_fts) AS rank "
                    "FROM current_docs_fts JOIN files f ON f.rel = current_docs_fts.rel "
                    "WHERE current_docs_fts MATCH ? AND f.is_merged = 0 AND f.stub_to = '' "
                    "AND (? OR f.in_archive = 0) AND f.role != 'dossier' "
                    "AND (? IS NULL OR f.doc_date = '' OR f.doc_date <= ?) "
                    "ORDER BY rank ASC LIMIT ?",
                    (exact_match, include_archive, cutoff, cutoff, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT f.rel, f.title, f.role, f.doc_date, f.in_archive, "
                    "snippet(docs_fts, 2, '[', ']', '...', 24) AS snippet, "
                    "bm25(docs_fts) AS rank "
                    "FROM docs_fts JOIN files f ON f.rel = docs_fts.rel "
                    "WHERE docs_fts MATCH ? AND f.is_merged = 0 AND f.stub_to = '' "
                    "AND (? OR f.in_archive = 0) "
                    "AND (? IS NULL OR ((f.doc_date = '' OR f.doc_date <= ?) "
                    "     AND (f.role != 'dossier' OR (f.doc_date != '' AND f.doc_date <= ?)))) "
                    "ORDER BY rank ASC LIMIT ?",
                    (exact_match, include_archive, cutoff, cutoff, cutoff, limit),
                ).fetchall()
            out = [dict(r) for r in rows]
            if len(out) >= limit:
                return out
            stem_tokens = _fts_stem_tokens(query)
            if not stem_tokens:
                return out
            stem_set = set(stem_tokens)
            stem_q = " ".join(f'"{st}"' for st in stem_tokens)
            seen_rels = {r["rel"] for r in out}
            stem_match = f"{{title_stems body_stems}} : ({stem_q})"
            if require_current_primary:
                stem_rows = conn.execute(
                    "SELECT f.rel, f.title, f.role, f.doc_date, f.in_archive, "
                    "current_docs_fts.body AS raw_body, "
                    "bm25(current_docs_fts) AS rank "
                    "FROM current_docs_fts JOIN files f ON f.rel = current_docs_fts.rel "
                    "WHERE current_docs_fts MATCH ? AND f.is_merged = 0 AND f.stub_to = '' "
                    "AND (? OR f.in_archive = 0) AND f.role != 'dossier' "
                    "AND (? IS NULL OR f.doc_date = '' OR f.doc_date <= ?) "
                    "ORDER BY rank ASC LIMIT ?",
                    (stem_match, include_archive, cutoff, cutoff, limit * 2),
                ).fetchall()
            else:
                stem_rows = conn.execute(
                    "SELECT f.rel, f.title, f.role, f.doc_date, f.in_archive, "
                    "docs_fts.body AS raw_body, "
                    "bm25(docs_fts) AS rank "
                    "FROM docs_fts JOIN files f ON f.rel = docs_fts.rel "
                    "WHERE docs_fts MATCH ? AND f.is_merged = 0 AND f.stub_to = '' "
                    "AND (? OR f.in_archive = 0) "
                    "AND (? IS NULL OR ((f.doc_date = '' OR f.doc_date <= ?) "
                    "     AND (f.role != 'dossier' OR (f.doc_date != '' AND f.doc_date <= ?)))) "
                    "ORDER BY rank ASC LIMIT ?",
                    (stem_match, include_archive, cutoff, cutoff, cutoff, limit * 2),
                ).fetchall()
            for r in stem_rows:
                if r["rel"] in seen_rels:
                    continue
                seen_rels.add(r["rel"])
                item = dict(r)
                raw_body = item.pop("raw_body", "")
                item["snippet"] = _stem_snippet(raw_body, stem_set, max_chars=240)
                out.append(item)
                if len(out) >= limit:
                    break
            return out

    def node_card(self, name_or_rel: str, *, edge_limit: int = 30,
                  fact_limit: int | None = None, include_archive: bool = False,
                  as_of: str | None = None) -> dict | None:
        """Return a structured card for any node: metadata, typed edges, facts (with optional `as_of`)."""
        cutoff = _norm_as_of(as_of)
        f_limit = edge_limit if fact_limit is None else max(0, int(fact_limit))
        with self._connect() as conn:
            row = self._resolve_file(conn, name_or_rel, include_archive=include_archive)
            if row is None:
                return None
            if cutoff is not None:
                if row["doc_date"] and row["doc_date"] > cutoff:
                    return None
                if row["role"] == "dossier" and (not row["doc_date"] or row["doc_date"] > cutoff):
                    return None
            rel = row["rel"]
            key = row["key"]
            stem = row["stem"]
            outgoing = [
                dict(r) for r in conn.execute(
                    "SELECT dst_raw, dst_key, rel_type, context_line, edge_date "
                    "FROM edges WHERE src_rel = ? "
                    "AND (? IS NULL OR edge_date = '' OR edge_date <= ?) "
                    "ORDER BY edge_date DESC, rel_type, dst_raw LIMIT ?",
                    (rel, cutoff, cutoff, edge_limit),
                ).fetchall()
            ]
            incoming = [
                dict(r) for r in conn.execute(
                    "SELECT e.src_rel, e.rel_type, e.context_line, e.edge_date "
                    "FROM edges e JOIN files sf ON sf.rel = e.src_rel "
                    "WHERE (e.dst_key = ? OR e.dst_key = ?) AND (? OR sf.in_archive = 0) "
                    "AND sf.is_merged = 0 AND sf.stub_to = '' "
                    "AND (? IS NULL OR ((e.edge_date = '' OR e.edge_date <= ?) "
                    "     AND (sf.doc_date = '' OR sf.doc_date <= ?) "
                    "     AND (sf.role != 'dossier' OR (sf.doc_date != '' AND sf.doc_date <= ?)))) "
                    "ORDER BY e.edge_date DESC, e.rel_type, e.src_rel LIMIT ?",
                    (key, stem, include_archive, cutoff, cutoff, cutoff, cutoff, edge_limit),
                ).fetchall()
            ]
            if cutoff is None:
                facts = [
                    dict(r) for r in conn.execute(
                        "SELECT fact_id, kind, effective_status AS status, status AS raw_status, origin, "
                        "text, valid_from, recorded_at, invalid_at, due_date, "
                        "effective_superseded_by AS superseded_by, owner, section "
                        "FROM facts WHERE rel = ? AND effective_status != 'rejected' "
                        "ORDER BY valid_from DESC, id DESC LIMIT ?",
                        (rel, f_limit),
                    ).fetchall()
                ]
            else:
                acts_as_of = self._owner_acts_as_of(conn, cutoff)
                facts = []
                for r in conn.execute(
                    "SELECT fa.fact_id, fa.kind, fa.status, fa.text, fa.valid_from, "
                    "fa.recorded_at, fa.invalid_at, fa.due_date, fa.superseded_by, "
                    "fa.owner, fa.section, f.role AS file_role "
                    "FROM facts fa JOIN files f ON f.rel = fa.rel "
                    "WHERE fa.rel = ? "
                    "AND (fa.valid_from = '' OR fa.valid_from <= ?) "
                    "AND (fa.recorded_at = '' OR fa.recorded_at <= ?) "
                    "ORDER BY fa.valid_from DESC, fa.id DESC",
                    (rel, cutoff, cutoff),
                ).fetchall():
                    st, org, sup = self._reconstruct_fact_as_of(r, cutoff, acts_as_of)
                    if st == "rejected":
                        continue
                    facts.append({
                        "fact_id": r["fact_id"],
                        "kind": r["kind"],
                        "status": st,
                        "raw_status": r["status"],
                        "origin": org,
                        "text": r["text"],
                        "valid_from": r["valid_from"],
                        "recorded_at": r["recorded_at"],
                        "invalid_at": r["invalid_at"],
                        "due_date": r["due_date"],
                        "superseded_by": sup,
                        "owner": r["owner"],
                        "section": r["section"],
                    })
                    if len(facts) >= f_limit:
                        break
            sections = [
                {"heading": r["heading"], "chars": len(r["body"])}
                for r in conn.execute(
                    "SELECT heading, body FROM sections WHERE rel = ? ORDER BY ord", (rel,)
                ).fetchall()
            ]
            return {
                "rel": rel,
                "title": row["title"],
                "kind": row["kind"],
                "role": row["role"],
                "doc_date": row["doc_date"],
                "in_archive": bool(row["in_archive"]),
                "sections": sections,
                "outgoing": outgoing,
                "incoming": incoming,
                "facts": facts,
            }

    def typed_neighbors(self, name_or_rel: str, *, rel_types: Sequence[str] = (),
                        hops: int = 1, limit: int = 20,
                        include_archive: bool = False,
                        as_of: str | None = None) -> list[dict]:
        """Typed 1-2 hop traversal over edges, optionally filtered by MAGMA rel_types, archive scope, and `as_of`."""
        cutoff = _norm_as_of(as_of)
        if limit <= 0 or hops <= 0:
            return []
        with self._connect() as conn:
            start = self._resolve_file(conn, name_or_rel, include_archive=include_archive)
            if start is None:
                return []
            if cutoff is not None:
                if start["doc_date"] and start["doc_date"] > cutoff:
                    return []
                if start["role"] == "dossier" and (not start["doc_date"] or start["doc_date"] > cutoff):
                    return []
            visited = {start["rel"]}
            frontier = [(start["rel"], start["key"], start["stem"])]
            results: list[dict] = []
            allowed = set(rel_types)
            for hop in range(1, max(1, min(hops, 3)) + 1):
                next_frontier: list[tuple[str, str, str]] = []
                for src_rel, src_key, src_stem in frontier:
                    # Outgoing
                    for e in conn.execute(
                        "SELECT dst_key, rel_type, context_line, edge_date FROM edges "
                        "WHERE src_rel = ? AND (? IS NULL OR edge_date = '' OR edge_date <= ?)",
                        (src_rel, cutoff, cutoff),
                    ).fetchall():
                        if allowed and e["rel_type"] not in allowed:
                            continue
                        target = conn.execute(
                            "SELECT rel, key, stem, title, role, doc_date FROM files "
                            "WHERE (key = ? OR stem = ?) AND is_merged = 0 AND stub_to = '' "
                            "AND (? OR in_archive = 0) "
                            "AND (? IS NULL OR ((doc_date = '' OR doc_date <= ?) "
                            "     AND (role != 'dossier' OR (doc_date != '' AND doc_date <= ?)))) LIMIT 1",
                            (e["dst_key"], e["dst_key"], include_archive, cutoff, cutoff, cutoff),
                        ).fetchone()
                        if target and target["rel"] not in visited:
                            visited.add(target["rel"])
                            results.append({
                                "rel": target["rel"],
                                "title": target["title"],
                                "role": target["role"],
                                "rel_type": e["rel_type"],
                                "direction": "out",
                                "hop": hop,
                                "edge_date": e["edge_date"],
                                "context_line": e["context_line"],
                            })
                            next_frontier.append((target["rel"], target["key"], target["stem"]))
                            if len(results) >= limit:
                                return results
                    # Incoming
                    for e in conn.execute(
                        "SELECT src_rel, rel_type, context_line, edge_date FROM edges "
                        "WHERE (dst_key = ? OR dst_key = ?) "
                        "AND (? IS NULL OR edge_date = '' OR edge_date <= ?)",
                        (src_key, src_stem, cutoff, cutoff),
                    ).fetchall():
                        if allowed and e["rel_type"] not in allowed:
                            continue
                        if e["src_rel"] in visited:
                            continue
                        target = conn.execute(
                            "SELECT rel, key, stem, title, role, doc_date FROM files "
                            "WHERE rel = ? AND is_merged = 0 AND stub_to = '' "
                            "AND (? OR in_archive = 0) "
                            "AND (? IS NULL OR ((doc_date = '' OR doc_date <= ?) "
                            "     AND (role != 'dossier' OR (doc_date != '' AND doc_date <= ?)))) LIMIT 1",
                            (e["src_rel"], include_archive, cutoff, cutoff, cutoff),
                        ).fetchone()
                        if target:
                            visited.add(target["rel"])
                            results.append({
                                "rel": target["rel"],
                                "title": target["title"],
                                "role": target["role"],
                                "rel_type": e["rel_type"],
                                "direction": "in",
                                "hop": hop,
                                "edge_date": e["edge_date"],
                                "context_line": e["context_line"],
                            })
                            next_frontier.append((target["rel"], target["key"], target["stem"]))
                            if len(results) >= limit:
                                return results
                frontier = next_frontier
                if not frontier:
                    break
            return results

    def open_loops(self, *, person: str = "", topic: str = "", status: str = "open",
                   include_archive: bool = False, include_rejected: bool = False,
                   exclude_derived: bool = False, limit: int = 30,
                   as_of: str | None = None) -> list[dict]:
        """List open questions, blockers, and pending action items filtered by person/topic/as_of."""
        cutoff = _norm_as_of(as_of)
        if limit <= 0:
            return []
        with self._connect() as conn:
            selected = status if status and status != "all" else None
            show_rejected = bool(include_rejected or selected == "rejected")
            wanted_person = (person or "").strip()
            t_fold = fold(topic.strip())
            out: list[dict] = []
            if cutoff is None:
                cursor = conn.execute(
                    "SELECT fact_id, rel, kind, effective_status AS status, status AS raw_status, "
                    "origin, text, valid_from, recorded_at, invalid_at, due_date, "
                    "owner, section, in_archive, evidence_json "
                    "FROM facts WHERE kind IN ('open_loop', 'blocker') AND (:archive OR in_archive = 0) "
                    "AND (:show_rejected OR effective_status != 'rejected') "
                    "AND (:allow_derived OR origin != 'dossier_derived') "
                    "AND (:status IS NULL OR effective_status = :status "
                    "     OR (:status = 'open' AND effective_status = 'active')) "
                    "ORDER BY valid_from DESC, id DESC",
                    {
                        "archive": include_archive,
                        "show_rejected": show_rejected,
                        "allow_derived": not exclude_derived,
                        "status": selected,
                    },
                )
                for r in cursor:
                    d = dict(r)
                    d["evidence"] = json.loads(d.pop("evidence_json") or "[]")
                    if wanted_person and not _person_matches(wanted_person, d["owner"], d["text"]):
                        continue
                    if t_fold and t_fold not in fold(d["rel"]) and t_fold not in fold(d["text"]):
                        continue
                    out.append(d)
                    if len(out) >= limit:
                        break
                return out

            acts_as_of = self._owner_acts_as_of(conn, cutoff)
            cursor = conn.execute(
                "SELECT fa.fact_id, fa.rel, fa.kind, fa.status, fa.text, fa.valid_from, "
                "fa.recorded_at, fa.invalid_at, fa.due_date, fa.superseded_by, "
                "fa.owner, fa.section, fa.in_archive, fa.evidence_json, "
                "f.doc_date AS file_doc_date, f.role AS file_role "
                "FROM facts fa JOIN files f ON f.rel = fa.rel "
                "WHERE fa.kind IN ('open_loop', 'blocker') AND (:archive OR fa.in_archive = 0) "
                "AND (fa.valid_from = '' OR fa.valid_from <= :cutoff) "
                "AND (fa.recorded_at = '' OR fa.recorded_at <= :cutoff) "
                "AND (f.doc_date = '' OR f.doc_date <= :cutoff) "
                "AND (f.role != 'dossier' OR (f.doc_date != '' AND f.doc_date <= :cutoff)) "
                "ORDER BY fa.valid_from DESC, fa.id DESC",
                {"archive": include_archive, "cutoff": cutoff},
            )
            for r in cursor:
                eff_st, eff_org, _ = self._reconstruct_fact_as_of(r, cutoff, acts_as_of)
                if not show_rejected and eff_st == "rejected":
                    continue
                if exclude_derived and eff_org == "dossier_derived":
                    continue
                if selected is not None:
                    if not (eff_st == selected or (selected == "open" and eff_st == "active")):
                        continue
                if wanted_person and not _person_matches(wanted_person, r["owner"], r["text"]):
                    continue
                if t_fold and t_fold not in fold(r["rel"]) and t_fold not in fold(r["text"]):
                    continue
                out.append({
                    "fact_id": r["fact_id"],
                    "rel": r["rel"],
                    "kind": r["kind"],
                    "status": eff_st,
                    "raw_status": r["status"],
                    "origin": eff_org,
                    "text": r["text"],
                    "valid_from": r["valid_from"],
                    "recorded_at": r["recorded_at"],
                    "invalid_at": r["invalid_at"],
                    "due_date": r["due_date"],
                    "owner": r["owner"],
                    "section": r["section"],
                    "in_archive": r["in_archive"],
                    "evidence": json.loads(r["evidence_json"] or "[]"),
                })
                if len(out) >= limit:
                    break
            return out

    def decisions(self, *, topic: str = "", status: str = "all", since: str = "",
                  include_archive: bool = True, include_rejected: bool = False,
                  exclude_derived: bool = False, limit: int = 30,
                  matches: Callable[[dict], bool] | None = None, include_earliest: bool = False,
                  cancel_event: threading.Event | None = None,
                  as_of: str | None = None) -> list[dict]:
        """Newest decisions first, with optional filtering before the result limit and `as_of` cutoff.

        With include_earliest, reserve the last slot for the first matching
        decision in the timeline. Keep memory bounded even on long histories.
        Return no partial results when the caller cancels the scan.
        """
        cutoff = _norm_as_of(as_of)
        if limit <= 0 or (cancel_event is not None and cancel_event.is_set()):
            return []
        with self._connect() as conn:
            selected = status if status and status != "all" else None
            show_rejected = bool(include_rejected or selected == "rejected")
            t_fold = fold(topic.strip())
            out: list[dict] = []
            if cutoff is None:
                cursor = conn.execute(
                    "SELECT fact_id, rel, effective_status AS status, status AS raw_status, origin, "
                    "text, valid_from, recorded_at, invalid_at, due_date, "
                    "effective_superseded_by AS superseded_by, owner, section, "
                    "in_archive, evidence_json "
                    "FROM facts WHERE kind = 'decision' AND (:archive OR in_archive = 0) "
                    "AND (:show_rejected OR effective_status != 'rejected') "
                    "AND (:allow_derived OR origin != 'dossier_derived') "
                    "AND (:status IS NULL OR effective_status = :status) "
                    "AND (:since IS NULL OR valid_from >= :since) "
                    "ORDER BY valid_from DESC, id DESC",
                    {
                        "archive": include_archive,
                        "show_rejected": show_rejected,
                        "allow_derived": not exclude_derived,
                        "status": selected,
                        "since": since or None,
                    },
                )
                for r in cursor:
                    if cancel_event is not None and cancel_event.is_set():
                        return []
                    if t_fold and t_fold not in fold(r["rel"]) and t_fold not in fold(r["text"]):
                        continue
                    d = dict(r)
                    d["evidence"] = json.loads(d.pop("evidence_json") or "[]")
                    if matches is not None and not matches(d):
                        continue
                    if len(out) < limit:
                        out.append(d)
                    else:
                        out[-1] = d
                    if len(out) == limit and not include_earliest:
                        break
                return [] if cancel_event is not None and cancel_event.is_set() else out

            acts_as_of = self._owner_acts_as_of(conn, cutoff)
            cursor = conn.execute(
                "SELECT fa.fact_id, fa.rel, fa.kind, fa.status, fa.text, fa.valid_from, "
                "fa.recorded_at, fa.invalid_at, fa.due_date, fa.superseded_by, "
                "fa.owner, fa.section, fa.in_archive, fa.evidence_json, "
                "f.doc_date AS file_doc_date, f.role AS file_role "
                "FROM facts fa JOIN files f ON f.rel = fa.rel "
                "WHERE fa.kind = 'decision' AND (:archive OR fa.in_archive = 0) "
                "AND (:since IS NULL OR fa.valid_from >= :since) "
                "AND (fa.valid_from = '' OR fa.valid_from <= :cutoff) "
                "AND (fa.recorded_at = '' OR fa.recorded_at <= :cutoff) "
                "AND (f.doc_date = '' OR f.doc_date <= :cutoff) "
                "AND (f.role != 'dossier' OR (f.doc_date != '' AND f.doc_date <= :cutoff)) "
                "ORDER BY fa.valid_from DESC, fa.id DESC",
                {"archive": include_archive, "since": since or None, "cutoff": cutoff},
            )
            for r in cursor:
                if cancel_event is not None and cancel_event.is_set():
                    return []
                eff_st, eff_org, eff_sup = self._reconstruct_fact_as_of(r, cutoff, acts_as_of)
                if not show_rejected and eff_st == "rejected":
                    continue
                if exclude_derived and eff_org == "dossier_derived":
                    continue
                if selected is not None and eff_st != selected:
                    continue
                if t_fold and t_fold not in fold(r["rel"]) and t_fold not in fold(r["text"]):
                    continue
                d = {
                    "fact_id": r["fact_id"],
                    "rel": r["rel"],
                    "status": eff_st,
                    "raw_status": r["status"],
                    "origin": eff_org,
                    "text": r["text"],
                    "valid_from": r["valid_from"],
                    "recorded_at": r["recorded_at"],
                    "invalid_at": r["invalid_at"],
                    "due_date": r["due_date"],
                    "superseded_by": eff_sup,
                    "owner": r["owner"],
                    "section": r["section"],
                    "in_archive": r["in_archive"],
                    "evidence": json.loads(r["evidence_json"] or "[]"),
                }
                if matches is not None and not matches(d):
                    continue
                if len(out) < limit:
                    out.append(d)
                else:
                    out[-1] = d
                if len(out) == limit and not include_earliest:
                    break
            return [] if cancel_event is not None and cancel_event.is_set() else out

    def fact_by_id(self, fact_id: str) -> dict | None:
        """Fetch one projected fact row by stable `fact_id`."""
        if not fact_id:
            return None
        with self._connect() as conn:
            r = conn.execute(
                "SELECT fact_id, rel, kind, effective_status AS status, status AS raw_status, "
                "origin, text, valid_from, effective_superseded_by AS superseded_by, "
                "owner, section, in_archive, evidence_json, method_version "
                "FROM facts WHERE fact_id = ? LIMIT 1",
                (fact_id,),
            ).fetchone()
            if r is None:
                return None
            d = dict(r)
            d["evidence"] = json.loads(d.pop("evidence_json") or "[]")
            return d

    def owner_actions(self, *, target_fact_id: str = "", action: str = "",
                      limit: int = 50) -> list[dict]:
        """List replayed owner semantic decisions from the Markdown ledger (UTC-ordered)."""
        if limit <= 0:
            return []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT seq, acted_at, action, target_fact_id, by_fact_id, by_source, "
                "reason, quote, raw_line_no "
                "FROM owner_actions "
                "WHERE (:target IS NULL OR target_fact_id = :target) "
                "AND (:action IS NULL OR action = :action) "
                "ORDER BY acted_at_utc DESC, raw_line_no DESC LIMIT :limit",
                {
                    "target": target_fact_id or None,
                    "action": fold(action.strip()) if action else None,
                    "limit": limit,
                },
            ).fetchall()
            return [dict(r) for r in rows]

    def effective_owner_actions(self) -> dict[str, dict]:
        """Return the effective last-write-wins fact-status owner act per `target_fact_id` (UTC-ordered)."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT seq, acted_at, acted_at_utc, action, target_fact_id, by_fact_id, "
                "by_source, reason, quote, raw_line_no "
                "FROM owner_actions "
                "WHERE action != 'merge_decision' "
                "ORDER BY acted_at_utc ASC, raw_line_no ASC",
            ).fetchall()
            effective: dict[str, dict] = {}
            for r in rows:
                effective[r["target_fact_id"]] = dict(r)
            return effective

    def belief_revisions(self, *, fact_id: str = "", status: str = "all",
                         decided_by: str = "", limit: int = 50) -> list[dict]:
        """List belief revision records (owner confirmations/supersessions and NLI candidates)."""
        if limit <= 0:
            return []
        with self._connect() as conn:
            selected_status = status if status and status != "all" else None
            rows = conn.execute(
                "SELECT old_fact_id, new_fact_id, relation, status, score, "
                "decided_by, decided_at, reason, mark_disputed "
                "FROM belief_revisions "
                "WHERE (:fid IS NULL OR old_fact_id = :fid OR new_fact_id = :fid) "
                "AND (:status IS NULL OR status = :status) "
                "AND (:by IS NULL OR decided_by = :by) "
                "ORDER BY decided_at DESC, old_fact_id ASC, new_fact_id ASC, relation ASC LIMIT :limit",
                {
                    "fid": fact_id or None,
                    "status": selected_status,
                    "by": decided_by or None,
                    "limit": limit,
                },
            ).fetchall()
            return [dict(r) for r in rows]

    def dossier_sections(self, topic_or_rel: str, *, section: str = "",
                         include_archive: bool = False) -> dict | None:
        """Two-step dossier reader (qmd/PageIndex style): outline first, or exact section body."""
        with self._connect() as conn:
            q = _norm_key(topic_or_rel)
            if not q:
                return None
            row = conn.execute(
                "SELECT * FROM files WHERE role = 'dossier' AND is_merged = 0 AND stub_to = '' AND (? OR in_archive = 0) "
                "AND (key = ? OR stem = ?) LIMIT 1",
                (include_archive, q, q),
            ).fetchone()
            if row is None:
                # Case-insensitive fold match in Python (SQLite LIKE is ASCII-only for case folding)
                for cand in conn.execute(
                    "SELECT * FROM files WHERE role = 'dossier' AND is_merged = 0 AND stub_to = '' AND (? OR in_archive = 0) ORDER BY stem",
                    (include_archive,),
                ).fetchall():
                    if q in cand["stem"] or q in fold(cand["title"]):
                        row = cand
                        break
            if row is None:
                return None
            sec_rows = conn.execute(
                "SELECT ord, heading, body FROM sections WHERE rel = ? ORDER BY ord",
                (row["rel"],),
            ).fetchall()
            outline = [{"ord": r["ord"], "heading": r["heading"], "chars": len(r["body"])} for r in sec_rows]
            wanted = fold(section.strip())
            matched_section = None
            if wanted:
                for r in sec_rows:
                    if fold(r["heading"]) == wanted or wanted in fold(r["heading"]):
                        matched_section = {"heading": r["heading"], "body": r["body"]}
                        break
            return {
                "rel": row["rel"],
                "title": row["title"],
                "doc_date": row["doc_date"],
                "outline": outline,
                "section": matched_section,
            }

    def stats(self) -> dict[str, int]:
        with self._connect() as conn:
            return {
                "files": conn.execute("SELECT COUNT(*) FROM files").fetchone()[0],
                "archive_files": conn.execute("SELECT COUNT(*) FROM files WHERE in_archive = 1").fetchone()[0],
                "edges": conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
                "facts": conn.execute("SELECT COUNT(*) FROM facts WHERE effective_status != 'rejected'").fetchone()[0],
                "decisions": conn.execute("SELECT COUNT(*) FROM facts WHERE kind = 'decision' AND effective_status != 'rejected'").fetchone()[0],
                "open_loops": conn.execute(
                    "SELECT COUNT(*) FROM facts WHERE kind IN ('open_loop', 'blocker') "
                    "AND effective_status IN ('open', 'active')"
                ).fetchone()[0],
                "owner_actions": conn.execute("SELECT COUNT(*) FROM owner_actions").fetchone()[0],
                "owner_confirmed": conn.execute(
                    "SELECT COUNT(*) FROM facts WHERE origin = 'owner_confirmed' AND effective_status != 'rejected'"
                ).fetchone()[0],
                "owner_revoked": conn.execute(
                    "SELECT COUNT(*) FROM owner_actions WHERE action = 'revoke'"
                ).fetchone()[0],
                "belief_revisions": conn.execute("SELECT COUNT(*) FROM belief_revisions").fetchone()[0],
                "rejected_facts": conn.execute("SELECT COUNT(*) FROM facts WHERE effective_status = 'rejected'").fetchone()[0],
            }


def _checkpoint_passive(db_path: pathlib.Path, *, busy_timeout_s: float) -> None:
    """Best-effort non-blocking WAL checkpoint without disturbing active readers."""
    try:
        conn = sqlite3.connect(
            db_path.absolute().as_uri() + "?mode=rw",
            uri=True,
            timeout=busy_timeout_s,
            isolation_level=None,
        )
        try:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def _clear_legacy_projection_cache(
    entry: pathlib.Path,
    *,
    target_root: str,
    legacy_sigs: set[str],
    busy_timeout_s: float,
) -> None:
    """Clear rows of an older/custom-schema projection cache under BEGIN IMMEDIATE without unlinking files."""
    conn = sqlite3.connect(
        entry.absolute().as_uri() + "?mode=rw",
        uri=True,
        timeout=busy_timeout_s,
        isolation_level=None,
    )
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("BEGIN IMMEDIATE")
        has_meta = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        if has_meta is None:
            raise OSError(f"projection cache {entry.name} has no meta table")
        meta_rows = {
            r["key"]: r["value"]
            for r in conn.execute(
                "SELECT key, value FROM meta WHERE key IN ('graph_root', 'schema_sig')"
            ).fetchall()
        }
        if meta_rows.get("graph_root") != target_root and meta_rows.get("schema_sig") not in legacy_sigs:
            conn.execute("ROLLBACK")
            return
        existing_tables = {
            r["name"]
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "current_docs_fts" in existing_tables:
            conn.execute("DELETE FROM current_docs_fts")
        if "docs_fts" in existing_tables:
            conn.execute("DELETE FROM docs_fts")
        if "facts" in existing_tables:
            conn.execute("DELETE FROM facts")
        if "sections" in existing_tables:
            conn.execute("DELETE FROM sections")
        if "edges" in existing_tables:
            conn.execute("DELETE FROM edges")
        if "file_aliases" in existing_tables:
            conn.execute("DELETE FROM file_aliases")
        if "files" in existing_tables:
            conn.execute("DELETE FROM files")
        if "owner_actions" in existing_tables:
            conn.execute("DELETE FROM owner_actions")
        if "belief_revisions" in existing_tables:
            conn.execute("DELETE FROM belief_revisions")
        conn.execute("DELETE FROM meta WHERE key IN ('last_sync_ts', 'ledger_stat')")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()
    _checkpoint_passive(entry, busy_timeout_s=busy_timeout_s)


def sync_graph_caches(
    cache_dir: pathlib.Path,
    graph_dir: pathlib.Path,
    *,
    schemas: Sequence[GraphSchema] = (PLAIN,),
    ledger_rels: Sequence[str] = (owner_ledger.DEFAULT_LEDGER_REL,),
    busy_timeout_s: float = 15.0,
) -> int:
    """Safely synchronize all SQLite projection caches belonging to `graph_dir` under SQLite write locks.

    Never unlinks live `.sqlite`, `-wal`, `-shm`, or `-journal` files, so active concurrent
    readers and writers remain coordinated through SQLite transactions. Current-version
    matching caches run `GraphProjection.sync(min_interval_s=0.0)` under `BEGIN IMMEDIATE`;
    older-version or custom-schema caches belonging to `graph_dir` are cleared in place under
    `BEGIN IMMEDIATE` (preserving `meta` so retries still recognize them). Foreign graph caches
    and unrelated SQLite files are never touched. On any failure for a matching cache, continues
    processing remaining caches and raises the first `OSError` (fail-visible).
    """
    cdir = pathlib.Path(cache_dir)
    if cdir.is_symlink():
        raise OSError(f"unsafe projection cache directory (symlink): {cdir}")
    if not cdir.exists():
        return 0
    if not cdir.is_dir():
        raise OSError(f"projection cache path is not a directory: {cdir}")

    timeout_s = max(0.05, float(busy_timeout_s))
    resolved_graph = pathlib.Path(graph_dir).resolve()
    target_root = str(resolved_graph)
    current_sig_params: dict[str, tuple[GraphSchema, bool, str]] = {}
    legacy_sigs: set[str] = set()
    for sc in schemas:
        for inc in (True, False):
            for lrel in ledger_rels:
                try:
                    sig = _schema_signature(resolved_graph, sc, inc, lrel, version=SCHEMA_VERSION)
                    current_sig_params[sig] = (sc, inc, lrel)
                except ValueError:
                    continue
                for ver in range(1, SCHEMA_VERSION):
                    try:
                        legacy_sigs.add(_schema_signature(resolved_graph, sc, inc, lrel, version=ver))
                    except ValueError:
                        continue

    synced = 0
    first_error: OSError | None = None
    for entry in sorted(cdir.iterdir()):
        name = entry.name
        if not (name.startswith("graph-") and name.endswith(".sqlite")):
            continue
        stem_sig = name[len("graph-"):-len(".sqlite")]
        known_stem = stem_sig in current_sig_params or stem_sig in legacy_sigs
        try:
            st = entry.lstat()
        except OSError as exc:
            if known_stem and first_error is None:
                first_error = exc
            continue
        if entry.is_symlink() or not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            if known_stem and first_error is None:
                first_error = OSError(f"unsafe projection cache file: {entry.name}")
            continue

        user_ver = 0
        meta_root = ""
        meta_sig = ""
        inspect_err: sqlite3.Error | None = None
        try:
            conn = sqlite3.connect(
                entry.absolute().as_uri() + "?mode=ro",
                uri=True,
                timeout=timeout_s,
            )
            conn.row_factory = sqlite3.Row
            try:
                user_ver = int(conn.execute("PRAGMA user_version").fetchone()[0])
                has_meta = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
                ).fetchone()
                if has_meta is not None:
                    meta_rows = {
                        r["key"]: r["value"]
                        for r in conn.execute(
                            "SELECT key, value FROM meta WHERE key IN ('graph_root', 'schema_sig')"
                        ).fetchall()
                    }
                    meta_root = meta_rows.get("graph_root", "")
                    meta_sig = meta_rows.get("schema_sig", "")
            finally:
                conn.close()
        except sqlite3.Error as exc:
            inspect_err = exc

        if inspect_err is not None:
            if known_stem and first_error is None:
                first_error = OSError(f"projection cache {entry.name} unreadable: {inspect_err}")
            continue

        belongs = (
            meta_root == target_root
            or meta_sig in current_sig_params
            or meta_sig in legacy_sigs
        )
        if not belongs:
            continue

        try:
            if user_ver == SCHEMA_VERSION and meta_sig in current_sig_params:
                sc, inc, lrel = current_sig_params[meta_sig]
                proj = GraphProjection(
                    resolved_graph,
                    entry,
                    schema=sc,
                    include_archive=inc,
                    ledger_rel=lrel,
                    busy_timeout_s=timeout_s,
                )
                result = proj.sync(min_interval_s=0.0)
                if result.walk_errors:
                    raise OSError(
                        f"projection sync incomplete for {entry.name} ({result.walk_errors} walk errors)"
                    )
                _checkpoint_passive(entry, busy_timeout_s=timeout_s)
            else:
                _clear_legacy_projection_cache(
                    entry,
                    target_root=target_root,
                    legacy_sigs=legacy_sigs | set(current_sig_params),
                    busy_timeout_s=timeout_s,
                )
            synced += 1
        except (OSError, sqlite3.Error, ValueError) as exc:
            err = exc if isinstance(exc, OSError) else OSError(f"projection cache sync failed for {entry.name}: {exc}")
            if first_error is None:
                first_error = err

    if first_error is not None:
        raise first_error
    return synced


def open_projection(graph_dir: pathlib.Path, cache_dir: pathlib.Path, *,
                    schema: GraphSchema = PLAIN, include_archive: bool = True,
                    ledger_rel: str = owner_ledger.DEFAULT_LEDGER_REL,
                    sync: bool = True, min_sync_interval_s: float = 0.0) -> GraphProjection:
    """Open (and optionally incrementally sync) a GraphProjection under `cache_dir`."""
    cdir = pathlib.Path(cache_dir)
    proj = GraphProjection(
        graph_dir,
        cdir / f"graph-{_schema_signature(graph_dir, schema, include_archive, ledger_rel)}.sqlite",
        schema=schema,
        include_archive=include_archive,
        ledger_rel=ledger_rel,
    )
    if sync:
        result = proj.sync(min_interval_s=min_sync_interval_s)
        if result.walk_errors:
            raise OSError("graph scan incomplete")
    return proj
