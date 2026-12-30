"""Append-only owner semantic decision ledger and stable fact IDs (Wave 4).

Markdown files in the Obsidian vault remain the single source of truth.
When the owner confirms, supersedes, disputes, rejects, or closes a fact/loop,
the act is appended as a human-readable Markdown bullet inside a dedicated
service ledger file (`_memory/_owner_decisions.md` by default) without mutating
raw meeting transcripts or primary notes.

Deleting and rebuilding `GraphProjection` SQLite replays this ledger to
reconstruct 100% of owner-confirmed semantic state.

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

from collections.abc import Sequence
import dataclasses
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import stat

from charoite_graph import safe_write
from charoite_graph.text_norm import fold

DEFAULT_LEDGER_REL = "_memory/_owner_decisions.md"
METHOD_VERSION = "wave4.v1"
MAX_LEDGER_BYTES = 4 * 1024 * 1024

VALID_ACTIONS: frozenset[str] = frozenset({
    "confirm",
    "supersede",
    "dispute",
    "reject",
    "close_loop",
    "reopen_loop",
    "merge_decision",
    "revoke",
})
FACT_STATUS_ACTIONS: frozenset[str] = VALID_ACTIONS - frozenset({"merge_decision"})

_LEDGER_HEADER = (
    "# Owner semantic decisions\n\n"
    "> Append-only ledger of owner confirmations, supersessions, and loop closures.\n"
    "> Replayed automatically into the local SQLite projection on every sync and rebuild.\n\n"
)

_ACT_PREFIX_RE = re.compile(r"^\s*-\s*\[owner_act\]\s+(?P<rest>.+?)\s*$")
_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?$"
)
_FACT_ID_RE = re.compile(r"^[A-Za-z0-9_.:/#-]{3,128}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f\u2028\u2029]")
_WIKILINK_WRAP_RE = re.compile(r"^\[\[([^\]|#\r\n]+)\]\]$")
_PHYSICAL_LINE_SPLIT_RE = re.compile(r"\r?\n")


@dataclasses.dataclass(frozen=True)
class OwnerAct:
    """One append-only semantic decision made by the vault owner."""
    acted_at: str
    action: str
    target_fact_id: str
    by_fact_id: str = ""
    by_source: str = ""
    reason: str = ""
    quote: str = ""
    line_no: int = 0


@dataclasses.dataclass(frozen=True)
class OwnerLedgerError:
    """Parse diagnostic for a malformed `[owner_act]` line (fail-visible, never silent)."""
    line_no: int
    reason: str


@dataclasses.dataclass(frozen=True)
class OwnerLedgerParse:
    """Structured parse output of the owner ledger."""
    acts: tuple[OwnerAct, ...]
    errors: tuple[OwnerLedgerError, ...]


def canonical_fact_text(text: str) -> str:
    """Normalize fact text for deterministic content-addressed `fact_id` hashing."""
    s = (text or "").strip()
    if s.startswith("~~") and s.endswith("~~") and len(s) > 4 and "~~" not in s[2:-2]:
        s = s[2:-2].strip()
    return " ".join(fold(s).split())


def make_fact_id(
    rel: str,
    kind: str,
    text: str,
    valid_from: str = "",
    occurrence: int = 1,
) -> str:
    """Deterministic stable identifier for a fact extracted from a vault file."""
    clean_rel = (rel or "").strip().replace("\\", "/")
    clean_kind = fold((kind or "").strip())
    norm_text = canonical_fact_text(text)
    clean_date = (valid_from or "").strip()
    payload = f"{clean_rel}\0{clean_kind}\0{norm_text}\0{clean_date}".encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:16]
    base = f"f_{digest}"
    return base if occurrence <= 1 else f"{base}#{int(occurrence)}"


def acted_at_sort_key(acted_at: str) -> str:
    """Validate an ISO-8601 date/datetime and return a fixed-width UTC sort key."""
    s = (acted_at or "").strip()
    if _DATE_ONLY_RE.match(s):
        try:
            d = dt.date.fromisoformat(s)
        except ValueError as exc:
            raise ValueError(f"invalid acted_at date: {acted_at!r}") from exc
        return f"{d.isoformat()}T00:00:00.000000Z"
    if _DATETIME_RE.match(s):
        iso = s[:-1] + "+00:00" if s.endswith("Z") else s
        try:
            parsed = dt.datetime.fromisoformat(iso)
            if parsed.tzinfo is None:
                utc_dt = parsed.replace(tzinfo=dt.timezone.utc)
            else:
                utc_dt = parsed.astimezone(dt.timezone.utc)
        except (ValueError, OverflowError) as exc:
            raise ValueError(f"invalid acted_at datetime: {acted_at!r}") from exc
        return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    raise ValueError(f"invalid acted_at timestamp: {acted_at!r}")


def _clean_source(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    m = _WIKILINK_WRAP_RE.match(val)
    if m:
        val = m.group(1).strip()
    if _CONTROL_RE.search(val) or "]]" in val or "[[" in val or "|" in val:
        raise ValueError(f"invalid source reference: {raw!r}")
    return val


def _format_source(src: str) -> str:
    clean = _clean_source(src)
    return f"[[{clean}]]" if clean else ""


def validate_owner_act(act: OwnerAct) -> OwnerAct:
    """Validate an OwnerAct before serialization or projection replay."""
    acted_at = (act.acted_at or "").strip()
    acted_at_sort_key(acted_at)
    action = fold((act.action or "").strip())
    if action not in VALID_ACTIONS:
        raise ValueError(f"unsupported owner action: {act.action!r}")
    target = (act.target_fact_id or "").strip()
    if not _FACT_ID_RE.match(target):
        raise ValueError(f"invalid target_fact_id: {act.target_fact_id!r}")
    by_fact_id = (act.by_fact_id or "").strip()
    if by_fact_id and not _FACT_ID_RE.match(by_fact_id):
        raise ValueError(f"invalid by_fact_id: {act.by_fact_id!r}")
    by_source = _clean_source(act.by_source)
    reason = _CONTROL_RE.sub(" ", (act.reason or "").strip())
    quote = _CONTROL_RE.sub(" ", (act.quote or "").strip())
    return OwnerAct(
        acted_at=acted_at,
        action=action,
        target_fact_id=target,
        by_fact_id=by_fact_id,
        by_source=by_source,
        reason=reason,
        quote=quote,
        line_no=act.line_no,
    )


def format_owner_act(act: OwnerAct) -> str:
    """Serialize one OwnerAct into an Obsidian-readable, round-trip-safe Markdown bullet."""
    v = validate_owner_act(act)
    parts = [
        v.acted_at,
        f"act: {v.action}",
        f"target: {v.target_fact_id}",
    ]
    if v.by_source:
        parts.append(f"by: {_format_source(v.by_source)}")
    if v.by_fact_id:
        parts.append(f"by_fact: {v.by_fact_id}")
    if v.reason:
        parts.append(f"reason: {json.dumps(v.reason, ensure_ascii=False)}")
    if v.quote:
        parts.append(f"quote: {json.dumps(v.quote, ensure_ascii=False)}")
    return "- [owner_act] " + " | ".join(parts)


def _split_pipe_fields(text: str) -> list[str]:
    """Split a ledger line on unquoted `|` separators (respecting JSON string escapes)."""
    fields: list[str] = []
    buf: list[str] = []
    in_quotes = False
    escaped = False
    for ch in text:
        if in_quotes:
            buf.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quotes = False
            continue
        if ch == '"':
            in_quotes = True
            buf.append(ch)
        elif ch == "|":
            fields.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    if in_quotes:
        raise ValueError("unterminated quoted string")
    fields.append("".join(buf).strip())
    return fields


def _decode_maybe_json(raw: str) -> str:
    val = raw.strip()
    if val.startswith('"'):
        decoded = json.loads(val)
        if not isinstance(decoded, str):
            raise ValueError("quoted field must decode to string")
        return decoded
    return val


def parse_owner_ledger(text: str) -> OwnerLedgerParse:
    """Parse an owner decision ledger using physical LF/CRLF line boundaries."""
    acts: list[OwnerAct] = []
    errors: list[OwnerLedgerError] = []
    lines = _PHYSICAL_LINE_SPLIT_RE.split(text.removeprefix("\ufeff")) if text else []
    for line_no, line in enumerate(lines, 1):
        m = _ACT_PREFIX_RE.match(line)
        if not m:
            continue
        try:
            parts = _split_pipe_fields(m.group("rest"))
            if len(parts) < 3:
                raise ValueError("expected timestamp, act, and target fields")
            acted_at = parts[0]
            kv: dict[str, str] = {}
            for seg in parts[1:]:
                if ":" not in seg:
                    raise ValueError(f"missing key:value separator in {seg!r}")
                k, v = seg.split(":", 1)
                key = fold(k.strip())
                if key in kv:
                    raise ValueError(f"duplicate field {key!r}")
                kv[key] = v.strip()
            action = kv.get("act", "")
            target = kv.get("target", "")
            by_fact = kv.get("by_fact", "")
            by_src = kv.get("by", "")
            reason = _decode_maybe_json(kv["reason"]) if "reason" in kv else ""
            quote = _decode_maybe_json(kv["quote"]) if "quote" in kv else ""
            act = validate_owner_act(OwnerAct(
                acted_at=acted_at,
                action=action,
                target_fact_id=target,
                by_fact_id=by_fact,
                by_source=by_src,
                reason=reason,
                quote=quote,
                line_no=line_no,
            ))
            acts.append(act)
        except (ValueError, json.JSONDecodeError) as exc:
            errors.append(OwnerLedgerError(line_no=line_no, reason=str(exc)))
    return OwnerLedgerParse(acts=tuple(acts), errors=tuple(errors))


def resolve_effective_acts(acts: Sequence[OwnerAct]) -> dict[str, OwnerAct]:
    """Resolve effective fact-status owner act per `target_fact_id` (deterministic UTC last-write-wins).

    Non-status actions such as `merge_decision` stay in the append-only ledger and
    `owner_actions` history without overwriting prior fact-status verdicts.
    """
    ordered = sorted(
        (a for a in acts if a.action in FACT_STATUS_ACTIONS),
        key=lambda a: (acted_at_sort_key(a.acted_at), a.line_no),
    )
    effective: dict[str, OwnerAct] = {}
    for act in ordered:
        effective[act.target_fact_id] = act
    return effective


def _normalize_rel_path(rel_path: str) -> pathlib.PurePosixPath:
    raw = (rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or raw.endswith("/"):
        raise ValueError(f"ledger rel_path must be a relative file path: {rel_path!r}")
    p = pathlib.PurePosixPath(raw)
    if not p.parts or any(part in ("", ".", "..") for part in p.parts):
        raise ValueError(f"ledger rel_path contains unsafe segment: {rel_path!r}")
    return p


def canonical_ledger_rel(rel_path: str) -> str:
    """Validate and return the canonical POSIX relative path for a ledger file."""
    return _normalize_rel_path(rel_path).as_posix()


def ledger_path(graph_dir: pathlib.Path, *, rel_path: str = DEFAULT_LEDGER_REL) -> pathlib.Path:
    """Resolve and validate the ledger file path inside `graph_dir` without symlinks or escapes."""
    root = pathlib.Path(graph_dir)
    root_resolved = root.resolve()
    rel = _normalize_rel_path(rel_path)
    cur = root
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"symlink disallowed in ledger path: {cur}")
    target = root / pathlib.Path(*rel.parts)
    if not target.resolve().is_relative_to(root_resolved):
        raise ValueError(f"ledger path escapes graph root: {rel_path!r}")
    return target


def _read_regular_utf8(
    path: pathlib.Path,
    *,
    max_bytes: int,
) -> tuple[str, safe_write.Snapshot]:
    """Read a regular UTF-8 file in full (looping to EOF) with O_NOFOLLOW and strict decoding."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("owner ledger is not a regular file")
        if st.st_size > max_bytes:
            raise ValueError(f"owner ledger exceeds {max_bytes} bytes")
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError(f"owner ledger exceeds {max_bytes} bytes")
            chunks.append(buf)
        raw_bytes = b"".join(chunks)
        snap = safe_write.snapshot_of(st)
    finally:
        os.close(fd)
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("owner ledger contains invalid UTF-8") from exc
    return text, snap


def read_owner_ledger(
    graph_dir: pathlib.Path,
    *,
    rel_path: str = DEFAULT_LEDGER_REL,
) -> OwnerLedgerParse:
    """Safely read and parse the owner decision ledger inside `graph_dir` (O_NOFOLLOW, strict UTF-8)."""
    root = pathlib.Path(graph_dir)
    if not root.is_dir() or root.is_symlink():
        return OwnerLedgerParse(acts=(), errors=())
    path = ledger_path(root, rel_path=rel_path)
    if not path.exists():
        return OwnerLedgerParse(acts=(), errors=())
    try:
        raw, _ = _read_regular_utf8(path, max_bytes=MAX_LEDGER_BYTES)
    except FileNotFoundError:
        return OwnerLedgerParse(acts=(), errors=())
    return parse_owner_ledger(raw)


def append_owner_act(
    graph_dir: pathlib.Path,
    act: OwnerAct,
    *,
    rel_path: str = DEFAULT_LEDGER_REL,
    max_cas_retries: int = 3,
) -> pathlib.Path:
    """Atomically append one validated OwnerAct to the vault ledger using CAS `safe_write`."""
    line = format_owner_act(act)
    root = pathlib.Path(graph_dir)
    if not root.is_dir() or root.is_symlink():
        raise ValueError(f"graph directory unavailable: {graph_dir}")
    path = ledger_path(root, rel_path=rel_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    def _guard_no_symlink(_tmp_stat: os.stat_result) -> None:
        ledger_path(root, rel_path=rel_path)

    for _ in range(max(1, max_cas_retries)):
        path = ledger_path(root, rel_path=rel_path)
        try:
            existing, snap = _read_regular_utf8(path, max_bytes=MAX_LEDGER_BYTES)
        except FileNotFoundError:
            new_text = _LEDGER_HEADER + line + "\n"
            if safe_write.write_text(
                path, new_text, expect_absent=True, before_replace=_guard_no_symlink,
            ):
                return path
            continue
        sep = "" if (not existing or existing.endswith("\n")) else "\n"
        new_text = f"{existing}{sep}{line}\n"
        if safe_write.write_text(
            path, new_text, expect=snap, before_replace=_guard_no_symlink,
        ):
            return path
    raise RuntimeError("concurrent update conflict while appending owner act")
