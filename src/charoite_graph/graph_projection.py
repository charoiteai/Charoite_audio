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

from collections.abc import Sequence
from contextlib import contextmanager
import dataclasses
import hashlib
import json
import os
import pathlib
import re
import sqlite3
import stat
import time

from charoite_graph import frontmatter
from charoite_graph.graph_schema import GraphSchema, PLAIN, name_date
from charoite_graph.text_norm import fold

SCHEMA_VERSION = 1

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
_SUPERSEDED_WORD_RE = re.compile(r"(?<!\w)(?:не\s+)?(заменено|отменено|устарело)(?!\w)", re.IGNORECASE)
_VALID_FROM_RE = re.compile(r"\bvalid_from\s*:\s*(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_OWNER_RE = re.compile(r"(?:^|[\s(])@([A-Za-zА-Яа-яЁё0-9_.-]+)")
_REDIRECT_RE = re.compile(r"^\s*#\s*.+?\s*(?:→|->)\s*\[\[([^\]|#]+)\]\]")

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
    stub_to TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_key ON files(key);
CREATE INDEX IF NOT EXISTS idx_files_stem ON files(stem);
CREATE INDEX IF NOT EXISTS idx_files_role ON files(role);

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
    rel TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    text TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    superseded_by TEXT NOT NULL,
    owner TEXT NOT NULL,
    section TEXT NOT NULL,
    in_archive INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_facts_rel ON facts(rel);
CREATE INDEX IF NOT EXISTS idx_facts_kind_status ON facts(kind, status);
CREATE INDEX IF NOT EXISTS idx_facts_date ON facts(valid_from);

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


def _detect_stub(body: str) -> str:
    for line in body.splitlines():
        if not line.strip():
            continue
        m = _REDIRECT_RE.match(line)
        return _norm_key(m.group(1)) if m else ""
    return ""


def _is_marked_superseded(text: str) -> bool:
    """True only for full-line strikethrough or an affirmative superseded marker (never «не отменено»)."""
    stripped = text.strip()
    if stripped.startswith("~~"):
        # format_entry appends its date metadata and optional source outside the strike.
        stripped = re.sub(r"\s*\[\[[^\]\r\n]+\]\]$", "", stripped)
        stripped = re.sub(r"\s*\((?:valid_from|recorded_at):[^()]*\)$", "", stripped)
    if stripped.startswith("~~") and stripped.endswith("~~") and len(stripped) > 4:
        # Ensure the strikethrough covers the whole fact, not a partial `~~old~~ new` edit.
        if "~~" not in stripped[2:-2]:
            return True
    for m in _SUPERSEDED_WORD_RE.finditer(stripped):
        if not m.group(0).lower().startswith("не"):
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
) -> tuple[str, str, str, list[tuple[str, str, str, str, str]], list[tuple[str, str, str, str, str, str, str]], list[tuple[int, str, str]]]:
    """Extract (title, doc_date, stub_to, edges, facts, sections) without LLM calls."""
    stem = pathlib.PurePosixPath(rel).stem
    fm_block, body = frontmatter.split(text)
    title = _extract_title(body, stem)
    doc_date = name_date(rel) or ""
    if not doc_date and fm_block:
        for key in ("дата", "date", "собрано", "created", "valid_from"):
            val = frontmatter.scalar_field(text, key)
            if val:
                found = name_date(val)
                if found:
                    doc_date = found
                    break
    stub_to = _detect_stub(body)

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

    if fm_block:
        for keys, rel_type in _FM_LIST_REL:
            for field in keys:
                vals = frontmatter.list_field(text, field)
                if not vals:
                    sc = frontmatter.scalar_field(text, field)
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
    facts: list[tuple[str, str, str, str, str, str, str]] = []
    fence_char = ""
    fence_len = 0

    def _flush_section() -> None:
        if cur_heading or cur_lines:
            sections.append((len(sections), cur_heading or title, "\n".join(cur_lines).strip()))

    for line in body.splitlines():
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
            superseded_by = ""
            sbm = _SUPERSEDED_BY_RE.search(fact_text)
            if sbm:
                fact_status = "superseded" if fact_kind == "decision" else "closed"
                superseded_by = sbm.group(1).strip()
            elif _is_marked_superseded(fact_text) or re.search(r"\binvalid_at\s*:\s*\d{4}-\d{2}-\d{2}\b", fact_text):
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
            facts.append((fact_kind, fact_status, fact_text, valid_from, superseded_by, owner, cur_heading))

    _flush_section()
    return title, doc_date, stub_to, edges, facts, sections


def _fts_query(raw: str) -> str:
    tokens = re.findall(r"[A-Za-zА-Яа-яЁё0-9]+", raw or "")
    if not tokens:
        return ""
    return " ".join(f'"{t}"' for t in tokens[:12])


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _schema_signature(graph: pathlib.Path, schema: GraphSchema, include_archive: bool) -> str:
    payload = json.dumps({
        "v": SCHEMA_VERSION,
        "root": str(graph.resolve()),
        "raw_markers": schema.raw_markers,
        "raw_suffixes": schema.raw_suffixes,
        "include_archive": bool(include_archive),
        "exclude_dirs": sorted(fold(d) for d in schema.exclude_dirs),
        "dossier_dir": fold(schema.dossier_dir) if schema.dossier_dir else None,
        "node_folders": sorted(fold(d) for d in schema.node_folders),
        "people_folders": sorted(fold(d) for d in schema.people_folders),
        "core_folders": sorted(fold(d) for d in schema.core_folders),
        "meeting_folders": sorted(fold(d) for d in schema.meeting_folders),
        "service_prefixes": sorted(fold(d) for d in schema.service_prefixes),
    }, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class GraphProjection:
    """Rebuildable local SQLite projection over a Markdown knowledge graph."""

    def __init__(self, graph_dir: pathlib.Path, db_path: pathlib.Path, *,
                 schema: GraphSchema = PLAIN, include_archive: bool = True) -> None:
        self.graph = pathlib.Path(graph_dir).resolve()
        self.db_path = pathlib.Path(db_path)
        self.schema = schema
        self.include_archive = include_archive
        self._schema_sig = _schema_signature(self.graph, schema, include_archive)
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            fd = os.open(self.db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        self._init_db()

    @contextmanager
    def _connect(self, *, write: bool = False, initialize: bool = False):
        st = self.db_path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or self.db_path.parent.is_symlink():
            raise ValueError("unsafe projection cache")
        mode = "rw" if write else "ro"
        conn = sqlite3.connect(self.db_path.absolute().as_uri() + "?mode=" + mode,
                               uri=True, timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=15000")
            if write:
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("BEGIN IMMEDIATE")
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
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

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

    def _walk_markdown(self) -> tuple[dict[str, tuple[pathlib.Path, int, int, bool]], int]:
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
                if not fname.lower().endswith(".md") or fname.startswith("."):
                    continue
                if self.schema.is_service_name(fname):
                    continue
                rel = f"{rel_dir}/{fname}" if rel_dir else fname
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

    def sync(self, *, min_interval_s: float = 0.0) -> SyncStats:
        """Incrementally synchronize the SQLite projection with Markdown files on disk.

        Runs the disk walk under `BEGIN IMMEDIATE` so concurrent writers never apply
        snapshots out of order. When any directory/file walk error occurs, skips `gone`
        deletions so transient filesystem/iCloud errors never wipe live index rows.
        """
        t0 = time.monotonic()
        if min_interval_s > 0.0:
            with self._connect(write=False) as conn:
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
        added = updated = removed = unchanged = 0
        with self._connect(write=True) as conn:
            disk, walk_errors = self._walk_markdown()
            root_resolved = self.graph.resolve() if self.graph.is_dir() else self.graph
            existing = {
                row["rel"]: (row["rowid"], row["mtime_ns"], row["size"])
                for row in conn.execute("SELECT rowid, rel, mtime_ns, size FROM files")
            }
            # Only delete missing entries when the directory walk completed cleanly
            if walk_errors == 0:
                gone = [rel for rel in existing if rel not in disk]
                for rel in gone:
                    old_rowid = existing[rel][0]
                    conn.execute("DELETE FROM files WHERE rel = ?", (rel,))
                    conn.execute("DELETE FROM edges WHERE src_rel = ?", (rel,))
                    conn.execute("DELETE FROM facts WHERE rel = ?", (rel,))
                    conn.execute("DELETE FROM sections WHERE rel = ?", (rel,))
                    conn.execute("DELETE FROM docs_fts WHERE rowid = ?", (old_rowid,))
                    removed += 1

            for rel, (full, mtime_ns, size, in_archive) in disk.items():
                prev = existing.get(rel)
                if prev is not None and (prev[1], prev[2]) == (mtime_ns, size):
                    unchanged += 1
                    continue
                try:
                    text = _read_no_follow(full, root_resolved)
                except OSError:
                    walk_errors += 1
                    continue
                if text is None:
                    walk_errors += 1
                    continue
                if prev is None:
                    added += 1
                else:
                    updated += 1
                # Always clear prior per-rel rows before re-inserting (safe under concurrency)
                conn.execute("DELETE FROM edges WHERE src_rel = ?", (rel,))
                conn.execute("DELETE FROM facts WHERE rel = ?", (rel,))
                conn.execute("DELETE FROM sections WHERE rel = ?", (rel,))
                if prev is not None:
                    conn.execute("DELETE FROM docs_fts WHERE rowid = ?", (prev[0],))

                title, doc_date, stub_to, edges, facts, sections = _parse_markdown(
                    rel, text, schema=self.schema,
                )
                key = _norm_key(rel)
                stem = fold(pathlib.PurePosixPath(rel).stem)
                kind = rel.split("/", 1)[0] if "/" in rel else ""
                role = self._role_for(rel, in_archive)
                _, body_only = frontmatter.split(text)

                cur = conn.execute(
                    "INSERT OR REPLACE INTO files "
                    "(rel, key, stem, title, kind, role, doc_date, mtime_ns, size, in_archive, stub_to) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (rel, key, stem, title, kind, role, doc_date, mtime_ns, size, int(in_archive), stub_to),
                )
                doc_rowid = cur.lastrowid
                if edges:
                    conn.executemany(
                        "INSERT INTO edges (src_rel, dst_raw, dst_key, rel_type, context_line, edge_date) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        [(rel, raw, dkey, rtype, ctx, edate) for raw, dkey, rtype, ctx, edate in edges],
                    )
                if facts:
                    conn.executemany(
                        "INSERT INTO facts (rel, kind, status, text, valid_from, superseded_by, owner, section, in_archive) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [(rel, fk, fst, ft, vf, sb, own, sec, int(in_archive))
                         for fk, fst, ft, vf, sb, own, sec in facts],
                    )
                if sections:
                    conn.executemany(
                        "INSERT INTO sections (rel, ord, heading, body) VALUES (?, ?, ?, ?)",
                        [(rel, ord_i, heading, sec_body) for ord_i, heading, sec_body in sections],
                    )
                conn.execute(
                    "INSERT INTO docs_fts (rowid, rel, title, body) VALUES (?, ?, ?, ?)",
                    (doc_rowid, rel, title, body_only),
                )
            if walk_errors == 0:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('last_sync_ts', ?)",
                             (f"{time.time():.6f}",))
        return SyncStats(added=added, updated=updated, removed=removed, unchanged=unchanged,
                         elapsed_ms=(time.monotonic() - t0) * 1000.0, walk_errors=walk_errors)

    def _resolve_file(self, conn: sqlite3.Connection, name_or_rel: str, *,
                      include_archive: bool = False) -> sqlite3.Row | None:
        q = _norm_key(name_or_rel)
        if not q:
            return None
        arch_clause = "" if include_archive else "AND in_archive = 0"
        row = conn.execute(
            f"SELECT * FROM files WHERE key = ? AND stub_to = '' {arch_clause} LIMIT 1", (q,)
        ).fetchone()
        if row is not None:
            return row
        row = conn.execute(
            f"SELECT * FROM files WHERE stem = ? AND stub_to = '' {arch_clause} "
            f"ORDER BY role = 'node' DESC, rel LIMIT 1", (q,)
        ).fetchone()
        if row is not None:
            return row
        esc = f"%{_escape_like(q)}%"
        return conn.execute(
            f"SELECT * FROM files WHERE (key LIKE ? ESCAPE '\\' OR stem LIKE ? ESCAPE '\\') "
            f"AND stub_to = '' {arch_clause} ORDER BY role = 'node' DESC, rel LIMIT 1",
            (esc, esc),
        ).fetchone()

    def search_fts(self, query: str, *, limit: int = 10, include_archive: bool = False) -> list[dict]:
        """Full-text BM25 search over the SQLite FTS5 index."""
        ftsq = _fts_query(query)
        if not ftsq or limit <= 0:
            return []
        with self._connect() as conn:
            arch_clause = "" if include_archive else "AND f.in_archive = 0"
            rows = conn.execute(
                f"SELECT f.rel, f.title, f.role, f.doc_date, f.in_archive, "
                f"snippet(docs_fts, 2, '[', ']', '...', 24) AS snippet, bm25(docs_fts) AS rank "
                f"FROM docs_fts JOIN files f ON f.rel = docs_fts.rel "
                f"WHERE docs_fts MATCH ? AND f.stub_to = '' {arch_clause} "
                f"ORDER BY rank ASC LIMIT ?",
                (ftsq, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    def node_card(self, name_or_rel: str, *, edge_limit: int = 30,
                  include_archive: bool = False) -> dict | None:
        """Return a structured card for any node: metadata, typed outgoing/incoming edges, facts."""
        with self._connect() as conn:
            row = self._resolve_file(conn, name_or_rel, include_archive=include_archive)
            if row is None:
                return None
            rel = row["rel"]
            key = row["key"]
            stem = row["stem"]
            arch_edge_join = "" if include_archive else "JOIN files sf ON sf.rel = e.src_rel AND sf.in_archive = 0"
            outgoing = [
                dict(r) for r in conn.execute(
                    "SELECT dst_raw, dst_key, rel_type, context_line, edge_date "
                    "FROM edges WHERE src_rel = ? ORDER BY edge_date DESC, rel_type, dst_raw LIMIT ?",
                    (rel, edge_limit),
                ).fetchall()
            ]
            incoming = [
                dict(r) for r in conn.execute(
                    f"SELECT e.src_rel, e.rel_type, e.context_line, e.edge_date "
                    f"FROM edges e {arch_edge_join} WHERE e.dst_key = ? OR e.dst_key = ? "
                    f"ORDER BY e.edge_date DESC, e.rel_type, e.src_rel LIMIT ?",
                    (key, stem, edge_limit),
                ).fetchall()
            ]
            facts = [
                dict(r) for r in conn.execute(
                    "SELECT kind, status, text, valid_from, superseded_by, owner, section "
                    "FROM facts WHERE rel = ? ORDER BY valid_from DESC, id DESC LIMIT ?",
                    (rel, edge_limit),
                ).fetchall()
            ]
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
                        include_archive: bool = False) -> list[dict]:
        """Typed 1-2 hop traversal over edges, optionally filtered by MAGMA rel_types and archive scope."""
        if limit <= 0 or hops <= 0:
            return []
        with self._connect() as conn:
            start = self._resolve_file(conn, name_or_rel, include_archive=include_archive)
            if start is None:
                return []
            arch_clause = "" if include_archive else "AND in_archive = 0"
            visited = {start["rel"]}
            frontier = [(start["rel"], start["key"], start["stem"])]
            results: list[dict] = []
            allowed = set(rel_types)
            for hop in range(1, max(1, min(hops, 3)) + 1):
                next_frontier: list[tuple[str, str, str]] = []
                for src_rel, src_key, src_stem in frontier:
                    # Outgoing
                    for e in conn.execute(
                        "SELECT dst_key, rel_type, context_line, edge_date FROM edges WHERE src_rel = ?",
                        (src_rel,),
                    ).fetchall():
                        if allowed and e["rel_type"] not in allowed:
                            continue
                        target = conn.execute(
                            f"SELECT rel, key, stem, title, role, doc_date FROM files "
                            f"WHERE (key = ? OR stem = ?) AND stub_to = '' {arch_clause} LIMIT 1",
                            (e["dst_key"], e["dst_key"]),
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
                        "WHERE dst_key = ? OR dst_key = ?",
                        (src_key, src_stem),
                    ).fetchall():
                        if allowed and e["rel_type"] not in allowed:
                            continue
                        if e["src_rel"] in visited:
                            continue
                        target = conn.execute(
                            f"SELECT rel, key, stem, title, role, doc_date FROM files "
                            f"WHERE rel = ? AND stub_to = '' {arch_clause} LIMIT 1",
                            (e["src_rel"],),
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
                   include_archive: bool = False, limit: int = 30) -> list[dict]:
        """List open questions, blockers, and pending action items filtered by person/topic."""
        if limit <= 0:
            return []
        with self._connect() as conn:
            clauses = ["kind IN ('open_loop', 'blocker')"]
            params: list[object] = []
            if status and status != "all":
                clauses.append("status IN ('open', 'active')" if status == "open" else "status = ?")
                if status != "open":
                    params.append(status)
            if not include_archive:
                clauses.append("in_archive = 0")
            p_fold = fold(person.strip())
            t_fold = fold(topic.strip())
            out: list[dict] = []
            cursor = conn.execute(
                f"SELECT rel, kind, status, text, valid_from, owner, section, in_archive "
                f"FROM facts WHERE {' AND '.join(clauses)} "
                f"ORDER BY valid_from DESC, id DESC",
                tuple(params),
            )
            for r in cursor:
                d = dict(r)
                if p_fold and p_fold not in fold(d["owner"]) and p_fold not in fold(d["text"]):
                    continue
                if t_fold and t_fold not in fold(d["rel"]) and t_fold not in fold(d["text"]):
                    continue
                out.append(d)
                if len(out) >= limit:
                    break
            return out

    def decisions(self, *, topic: str = "", status: str = "all", since: str = "",
                  include_archive: bool = True, limit: int = 30) -> list[dict]:
        """Chronological timeline of decisions (active and superseded), including archive."""
        if limit <= 0:
            return []
        with self._connect() as conn:
            clauses = ["kind = 'decision'"]
            params: list[object] = []
            if status and status != "all":
                clauses.append("status = ?")
                params.append(status)
            if since:
                clauses.append("valid_from >= ?")
                params.append(since)
            if not include_archive:
                clauses.append("in_archive = 0")
            t_fold = fold(topic.strip())
            out: list[dict] = []
            cursor = conn.execute(
                f"SELECT rel, status, text, valid_from, superseded_by, owner, section, in_archive "
                f"FROM facts WHERE {' AND '.join(clauses)} "
                f"ORDER BY valid_from DESC, id DESC",
                tuple(params),
            )
            for r in cursor:
                d = dict(r)
                if t_fold and t_fold not in fold(d["rel"]) and t_fold not in fold(d["text"]):
                    continue
                out.append(d)
                if len(out) >= limit:
                    break
            return out

    def dossier_sections(self, topic_or_rel: str, *, section: str = "",
                         include_archive: bool = False) -> dict | None:
        """Two-step dossier reader (qmd/PageIndex style): outline first, or exact section body."""
        with self._connect() as conn:
            q = _norm_key(topic_or_rel)
            if not q:
                return None
            arch_clause = "" if include_archive else "AND in_archive = 0"
            row = conn.execute(
                f"SELECT * FROM files WHERE role = 'dossier' AND stub_to = '' {arch_clause} "
                f"AND (key = ? OR stem = ?) LIMIT 1",
                (q, q),
            ).fetchone()
            if row is None:
                # Case-insensitive fold match in Python (SQLite LIKE is ASCII-only for case folding)
                for cand in conn.execute(
                    f"SELECT * FROM files WHERE role = 'dossier' AND stub_to = '' {arch_clause} ORDER BY stem"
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
                "facts": conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0],
                "decisions": conn.execute("SELECT COUNT(*) FROM facts WHERE kind = 'decision'").fetchone()[0],
                "open_loops": conn.execute("SELECT COUNT(*) FROM facts WHERE kind IN ('open_loop', 'blocker') AND status IN ('open', 'active')").fetchone()[0],
            }


def open_projection(graph_dir: pathlib.Path, cache_dir: pathlib.Path, *,
                    schema: GraphSchema = PLAIN, include_archive: bool = True,
                    sync: bool = True, min_sync_interval_s: float = 0.0) -> GraphProjection:
    """Open (and optionally incrementally sync) a GraphProjection under `cache_dir`."""
    proj = GraphProjection(
        graph_dir,
        pathlib.Path(cache_dir) / f"graph-{_schema_signature(graph_dir, schema, include_archive)}.sqlite",
        schema=schema,
        include_archive=include_archive,
    )
    if sync:
        result = proj.sync(min_interval_s=min_sync_interval_s)
        if result.walk_errors:
            raise OSError("graph scan incomplete")
    return proj
