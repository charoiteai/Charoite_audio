"""Threshold-triggered dossier tail compaction with conservation invariants (Wave 4).

Instead of rebuilding long-lived dossiers from scratch every night (or letting
their chronology grow past the local model context budget), compaction folds
aged chronology entries inside the history section into a versioned archival
summary wrapped in explicit HTML start/end markers while mechanically enforcing
four invariants before any write:

1. Dossier envelope and all five body sections + protected sections remain valid
   under `dossier._parse_dossier(...)`.
2. Protected sections (`Источники` and `Правки автора`) match byte-for-byte.
3. Zero loss of active decisions, blockers, open loops, or disputed claims.
4. Zero loss of `[[wikilink]]` source citations inside the history section.

Any violation raises `CompactionRefused` and leaves the file on disk untouched.

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
import dataclasses
import datetime as dt
import os
import pathlib
import re
import stat
import uuid

from charoite_graph import dossier, graph_names, safe_write
from charoite_graph.text_norm import fold

DEFAULT_TRIGGER_RATIO = 0.75
DEFAULT_MIN_OLD_ENTRIES = 8
DEFAULT_AGE_DAYS = 90
DEFAULT_RECENT_WINDOW_DAYS = 30
MAX_DOSSIER_BYTES = 2 * 1024 * 1024

_DATE_IN_LINE_RE = re.compile(r"(?<![0-9])(20[0-9]{2}-[0-9]{2}-[0-9]{2})(?![0-9])")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(?P<body>.+?)\s*$")
_CHECKBOX_RE = re.compile(r"^\s*[-*+]\s*\[(?P<mark>[ xX])\]\s+(?P<body>.+?)\s*$")
_COMPACTION_START_RE = re.compile(
    r"^\s*<!--\s*compaction:start\s+v(\d+)\s+cutoff:(\d{4}-\d{2}-\d{2})\s*-->\s*$"
)
_COMPACTION_END_RE = re.compile(r"^\s*<!--\s*compaction:end\s*-->\s*$")
_ANY_COMPACTION_MARKER_RE = re.compile(r"<!--\s*compaction\b", re.IGNORECASE)
_ARCHIVE_HEADING_RE = re.compile(r"(?m)^[ \t]*#{1,6}[ \t]*Архивная сводка\b")
_FORBIDDEN_SUMMARY_HEADING_RE = re.compile(
    r"(?m)^[ \t]*#{1,6}[ \t]*(Сейчас|Как пришли|Решено|Открыто|Кто в теме|Источники|Правки автора)[ \t]*$"
)
_UNSUPPORTED_LINE_SEP_RE = re.compile(r"[\r\x85\u2028\u2029]")
_STRUCK_RE = re.compile(r"^~~.+~~$")
_SUPERSEDED_RE = re.compile(r"\b(?:superseded_by|invalid_at)\s*:", re.IGNORECASE)
_PHYSICAL_LINE_SPLIT_RE = re.compile(r"\r?\n")
_HISTORY_SECTION = "Как пришли"
_DECISIONS_SECTION = "Решено"
_OPEN_SECTION = "Открыто"


class CompactionRefused(ValueError):
    """Raised when compaction violates a structural, provenance, or conservation invariant."""


@dataclasses.dataclass(frozen=True)
class CompactionDecision:
    """Result of threshold evaluation for a dossier."""
    needed: bool
    reason: str
    cutoff_date: str
    old_entries: tuple[str, ...]
    recent_entries: tuple[str, ...]
    body_chars: int
    budget_chars: int


@dataclasses.dataclass(frozen=True)
class ProtectedState:
    """Active claims, links, and protected sections that compaction must conserve."""
    active_decisions: tuple[str, ...]
    active_open_items: tuple[str, ...]
    manual_text: str
    sources_text: str
    compacted_links: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class CompactionResult:
    """Validated compacted dossier document ready for atomic CAS write."""
    text: str
    version: int
    cutoff_date: str
    compacted_count: int
    preserved_links: tuple[str, ...]
    chars_before: int
    chars_after: int


def _norm_claim(text: str) -> str:
    return " ".join(fold(text or "").split())


def _is_inactive_claim(text: str) -> bool:
    s = (text or "").strip()
    if not s or s == "—":
        return True
    if _STRUCK_RE.match(s) and "~~" not in s[2:-2]:
        return True
    if _SUPERSEDED_RE.search(s):
        return True
    return False


def _section_slice(text: str, parsed: dossier.DossierParse, title: str) -> dossier.DossierSection | None:
    for sec in parsed.sections:
        if sec.title == title:
            return sec
    return None


def _extract_links(text: str) -> tuple[str, ...]:
    seen: dict[str, str] = {}
    for m in dossier.LINK_RE.finditer(text or ""):
        raw = m.group(1).strip()
        key = graph_names.link_target_stem(raw)
        if key and key not in seen:
            seen[key] = raw
    return tuple(seen.values())


def _extract_link_keys(text: str) -> set[str]:
    return {
        graph_names.link_target_stem(m.group(1))
        for m in dossier.LINK_RE.finditer(text or "")
        if m.group(1).strip()
    }


def _extract_active_bullets(section_text: str) -> tuple[str, ...]:
    items: list[str] = []
    for line in _PHYSICAL_LINE_SPLIT_RE.split(section_text or ""):
        cm = _CHECKBOX_RE.match(line)
        if cm:
            if cm.group("mark").lower() == "x":
                continue
            body = cm.group("body").strip()
            if not _is_inactive_claim(body):
                items.append(_norm_claim(body))
            continue
        bm = _BULLET_RE.match(line)
        if bm:
            body = bm.group("body").strip()
            if not _is_inactive_claim(body):
                items.append(_norm_claim(body))
    return tuple(items)


def _line_date(line: str) -> dt.date | None:
    m = _DATE_IN_LINE_RE.search(line or "")
    if not m:
        return None
    try:
        return dt.date.fromisoformat(m.group(1))
    except ValueError:
        return None


def _split_history_entries(
    history_body: str,
    *,
    cutoff: dt.date,
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Split history lines into `(archive_lines, non_archive_lines, old_bullets, recent_lines)`.

    Previous compacted blocks are delimited strictly by explicit HTML markers
    `<!-- compaction:start ... -->` and `<!-- compaction:end -->`, so dated bullets
    inside an archival summary never leak out into `recent_lines`.
    """
    archive_lines: list[str] = []
    non_archive_lines: list[str] = []
    old_entries: list[str] = []
    recent_lines: list[str] = []
    in_archive_block = False

    for line in _PHYSICAL_LINE_SPLIT_RE.split(history_body or ""):
        if _COMPACTION_START_RE.match(line):
            if in_archive_block:
                raise CompactionRefused("nested compaction start marker in history section")
            in_archive_block = True
            archive_lines.append(line)
            continue
        if _COMPACTION_END_RE.match(line):
            if not in_archive_block:
                raise CompactionRefused("unexpected compaction end marker in history section")
            archive_lines.append(line)
            in_archive_block = False
            continue
        if in_archive_block:
            archive_lines.append(line)
            continue
        if not line.strip():
            continue
        non_archive_lines.append(line)
        if _BULLET_RE.match(line):
            ld = _line_date(line)
            if ld is not None and ld < cutoff:
                old_entries.append(line)
            else:
                recent_lines.append(line)
        else:
            recent_lines.append(line)

    if in_archive_block:
        raise CompactionRefused("unclosed compaction start marker in history section")
    return archive_lines, non_archive_lines, old_entries, recent_lines


def should_compact(
    text: str,
    *,
    budget_chars: int = dossier.PROMPT_CHARS,
    trigger_ratio: float = DEFAULT_TRIGGER_RATIO,
    min_old_entries: int = DEFAULT_MIN_OLD_ENTRIES,
    age_days: int = DEFAULT_AGE_DAYS,
    recent_window_days: int = DEFAULT_RECENT_WINDOW_DAYS,
    today: dt.date | None = None,
) -> CompactionDecision:
    """Evaluate whether a dossier crosses compaction thresholds without modifying it."""
    ref_day = today or dt.date.today()
    parsed = dossier._parse_dossier(text)
    if not parsed.complete:
        return CompactionDecision(
            needed=False,
            reason=f"dossier structure incomplete: {parsed.reason or 'unknown'}",
            cutoff_date=ref_day.isoformat(),
            old_entries=(),
            recent_entries=(),
            body_chars=len(parsed.body),
            budget_chars=budget_chars,
        )
    hist_sec = _section_slice(text, parsed, _HISTORY_SECTION)
    if hist_sec is None:
        return CompactionDecision(
            needed=False,
            reason="missing history section",
            cutoff_date=ref_day.isoformat(),
            old_entries=(),
            recent_entries=(),
            body_chars=len(parsed.body),
            budget_chars=budget_chars,
        )
    hist_body = text[hist_sec.content:hist_sec.end].strip()
    age_cutoff = ref_day - dt.timedelta(days=max(1, age_days))
    recent_cutoff = ref_day - dt.timedelta(days=max(1, recent_window_days))

    try:
        _, _, aged_old, aged_recent = _split_history_entries(hist_body, cutoff=age_cutoff)
    except CompactionRefused as exc:
        return CompactionDecision(
            needed=False,
            reason=f"malformed archive markers: {exc}",
            cutoff_date=age_cutoff.isoformat(),
            old_entries=(),
            recent_entries=(),
            body_chars=len(parsed.body),
            budget_chars=budget_chars,
        )
    body_chars = len(parsed.body)
    over_budget = budget_chars > 0 and body_chars >= int(budget_chars * trigger_ratio)

    if len(aged_old) >= max(1, min_old_entries):
        return CompactionDecision(
            needed=True,
            reason=f"aged_entries:{len(aged_old)}>={min_old_entries}",
            cutoff_date=age_cutoff.isoformat(),
            old_entries=tuple(aged_old),
            recent_entries=tuple(aged_recent),
            body_chars=body_chars,
            budget_chars=budget_chars,
        )

    if over_budget:
        _, _, budget_old, budget_recent = _split_history_entries(hist_body, cutoff=recent_cutoff)
        if len(budget_old) >= 2:
            return CompactionDecision(
                needed=True,
                reason=f"budget_ratio:{body_chars}/{budget_chars}",
                cutoff_date=recent_cutoff.isoformat(),
                old_entries=tuple(budget_old),
                recent_entries=tuple(budget_recent),
                body_chars=body_chars,
                budget_chars=budget_chars,
            )

    return CompactionDecision(
        needed=False,
        reason="below_thresholds",
        cutoff_date=age_cutoff.isoformat(),
        old_entries=tuple(aged_old),
        recent_entries=tuple(aged_recent),
        body_chars=body_chars,
        budget_chars=budget_chars,
    )


def _require_lf_complete_dossier(text: str, *, context: str) -> dossier.DossierParse:
    """Validate strict LF line endings and complete dossier structure so byte offsets match text."""
    if _UNSUPPORTED_LINE_SEP_RE.search(text or ""):
        raise CompactionRefused(f"{context}: unsupported line endings (LF required)")
    load = dossier.DossierLoad("ok", text)
    refusal = load.refusal("review")
    if refusal:
        raise CompactionRefused(f"{context}: {refusal}")
    return load.parsed


def extract_protected_state(
    text: str,
    *,
    compacted_entries: Sequence[str] = (),
) -> ProtectedState:
    """Snapshot active claims, protected sections, and citations that compaction must preserve."""
    parsed = _require_lf_complete_dossier(text, context="cannot inspect incomplete dossier")
    dec_sec = _section_slice(text, parsed, _DECISIONS_SECTION)
    open_sec = _section_slice(text, parsed, _OPEN_SECTION)
    dec_text = text[dec_sec.content:dec_sec.end] if dec_sec else ""
    open_text = text[open_sec.content:open_sec.end] if open_sec else ""
    compacted_blob = "\n".join(compacted_entries)
    return ProtectedState(
        active_decisions=_extract_active_bullets(dec_text),
        active_open_items=_extract_active_bullets(open_text),
        manual_text=parsed.manual or "",
        sources_text=parsed.sources or "",
        compacted_links=_extract_links(compacted_blob),
    )


def verify_compaction_invariants(
    original_text: str,
    candidate_text: str,
    *,
    required_link_keys: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Mechanically verify structural, newline, protected-section, claim, and history-citation invariants."""
    before_state = extract_protected_state(original_text)
    parsed_after = _require_lf_complete_dossier(
        candidate_text, context="compacted dossier failed structure check",
    )
    after_state = extract_protected_state(candidate_text)
    if after_state.manual_text != before_state.manual_text:
        raise CompactionRefused("protected Author edits section changed during compaction")
    if after_state.sources_text != before_state.sources_text:
        raise CompactionRefused("protected Sources section changed during compaction")
    if Counter(before_state.active_decisions) - Counter(after_state.active_decisions):
        raise CompactionRefused("active decision lost during compaction")
    if Counter(before_state.active_open_items) - Counter(after_state.active_open_items):
        raise CompactionRefused("active open loop or blocker lost during compaction")
    if required_link_keys:
        hist_after = _section_slice(candidate_text, parsed_after, _HISTORY_SECTION)
        if hist_after is None:
            raise CompactionRefused("missing history section in compacted dossier")
        hist_links = _extract_link_keys(candidate_text[hist_after.content:hist_after.end])
        if set(required_link_keys) - hist_links:
            raise CompactionRefused("source citation link lost in compacted history section")


def apply_compaction(
    original_text: str,
    archived_summary: str,
    *,
    cutoff_date: str,
    version: int = 1,
    old_entries: Sequence[str] | None = None,
) -> CompactionResult:
    """Fold aged chronology lines into a versioned archive subsection and verify all invariants."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", (cutoff_date or "").strip()):
        raise CompactionRefused(f"invalid cutoff_date: {cutoff_date!r}")
    try:
        cutoff = dt.date.fromisoformat(cutoff_date.strip())
    except ValueError as exc:
        raise CompactionRefused(f"invalid cutoff_date: {cutoff_date!r}") from exc
    if version < 1:
        raise CompactionRefused(f"compaction version must be >= 1, got {version}")
    if _UNSUPPORTED_LINE_SEP_RE.search(archived_summary or ""):
        raise CompactionRefused("archived_summary contains unsupported line separators")
    summary_clean = (archived_summary or "").strip()
    if not summary_clean:
        raise CompactionRefused("archived_summary is empty")
    if _FORBIDDEN_SUMMARY_HEADING_RE.search(summary_clean):
        raise CompactionRefused("archived_summary contains a reserved dossier section heading")
    if _ARCHIVE_HEADING_RE.search(summary_clean) or _ANY_COMPACTION_MARKER_RE.search(summary_clean):
        raise CompactionRefused("archived_summary contains a reserved compaction heading or marker")

    parsed_before = _require_lf_complete_dossier(
        original_text, context="refusing to compact incomplete dossier",
    )
    hist_sec = _section_slice(original_text, parsed_before, _HISTORY_SECTION)
    if hist_sec is None:
        raise CompactionRefused("missing history section")

    hist_body = original_text[hist_sec.content:hist_sec.end].strip()
    prev_archive, non_archive_lines, detected_old, recent_lines = _split_history_entries(
        hist_body, cutoff=cutoff,
    )
    to_compact = list(old_entries) if old_entries is not None else detected_old
    if not to_compact:
        raise CompactionRefused("no aged chronology entries to compact")

    if old_entries is not None:
        for line in to_compact:
            if not _BULLET_RE.match(line):
                raise CompactionRefused("old_entries must contain dated chronology bullets")
            ld = _line_date(line)
            if ld is None or ld >= cutoff:
                raise CompactionRefused(
                    f"old_entries contains entry not older than cutoff {cutoff.isoformat()}"
                )
        available = Counter(non_archive_lines)
        requested = Counter(to_compact)
        for line, cnt in requested.items():
            if available[line] < cnt:
                raise CompactionRefused(
                    "old_entries contains line absent from non-archived history section"
                )
        remaining = Counter(requested)
        kept_recent: list[str] = []
        for line in non_archive_lines:
            if remaining[line] > 0:
                remaining[line] -= 1
            else:
                kept_recent.append(line)
    else:
        kept_recent = recent_lines

    # Collect required links from both compacted entries and any previous archive block
    required_link_keys = _extract_link_keys("\n".join(to_compact)) | _extract_link_keys("\n".join(prev_archive))
    summary_link_keys = _extract_link_keys(summary_clean)
    missing_links = sorted(required_link_keys - summary_link_keys)
    if missing_links:
        raise CompactionRefused(
            f"archived_summary dropped required source links: {', '.join(missing_links[:5])}"
        )

    all_preserved_links = _extract_links("\n".join(list(to_compact) + list(prev_archive)))
    archive_block_lines = [
        f"<!-- compaction:start v{version} cutoff:{cutoff.isoformat()} -->",
        f"### Архивная сводка (до {cutoff.isoformat()})",
        summary_clean,
        "<!-- compaction:end -->",
    ]
    new_history_parts = ["\n".join(archive_block_lines)]
    if kept_recent:
        new_history_parts.append("\n".join(kept_recent))
    new_history_body = "\n\n".join(new_history_parts).strip()

    # Splice ONLY the history section body; keep all other sections byte-identical
    prefix = original_text[:hist_sec.content]
    suffix = original_text[hist_sec.end:]
    sep_after = "\n\n" if suffix and not suffix.startswith("\n") else "\n"
    candidate = f"{prefix}{new_history_body}{sep_after}{suffix.lstrip(chr(10))}"

    verify_compaction_invariants(
        original_text, candidate, required_link_keys=required_link_keys,
    )

    return CompactionResult(
        text=candidate,
        version=version,
        cutoff_date=cutoff.isoformat(),
        compacted_count=len(to_compact),
        preserved_links=all_preserved_links,
        chars_before=len(original_text),
        chars_after=len(candidate),
    )


def _read_regular_utf8_dossier(path: pathlib.Path, *, max_bytes: int) -> tuple[str, safe_write.Snapshot]:
    """Read a regular UTF-8 dossier in full (looping to EOF) with O_NOFOLLOW and strict decoding."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError as exc:
        raise CompactionRefused(f"dossier file missing: {path}") from exc
    except OSError as exc:
        raise CompactionRefused(f"cannot open dossier safely: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CompactionRefused("dossier path is not a regular file")
        if st.st_size > max_bytes:
            raise CompactionRefused(f"dossier exceeds {max_bytes} bytes")
        chunks: list[bytes] = []
        total = 0
        while True:
            buf = os.read(fd, 65536)
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise CompactionRefused(f"dossier exceeds {max_bytes} bytes")
            chunks.append(buf)
        raw_bytes = b"".join(chunks)
        snap = safe_write.snapshot_of(st)
    finally:
        os.close(fd)
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CompactionRefused("dossier contains invalid UTF-8") from exc
    return text, snap


_SYSTEM_SYMLINK_PREFIXES: frozenset[str] = frozenset({"/var", "/tmp", "/etc"})


def _assert_no_non_system_symlinks(path: pathlib.Path, *, label: str) -> None:
    """Reject a symlink path or any non-system symlink ancestor."""
    for p in list(reversed(path.parents)) + [path]:
        if str(p) in _SYSTEM_SYMLINK_PREFIXES:
            continue
        if p.is_symlink():
            raise CompactionRefused(f"refusing symlink {label}: {p}")


def _ensure_safe_backup_dir(bdir: pathlib.Path) -> pathlib.Path:
    """Reject symlink backup_dir or any non-system symlink ancestor before writing a backup."""
    _assert_no_non_system_symlinks(bdir, label="backup_dir")
    bdir.mkdir(parents=True, exist_ok=True)
    _assert_no_non_system_symlinks(bdir, label="backup_dir")
    return bdir


def compact_dossier_file(
    path: pathlib.Path,
    archived_summary: str,
    *,
    cutoff_date: str,
    version: int = 1,
    old_entries: Sequence[str] | None = None,
    backup_dir: pathlib.Path | None = None,
) -> CompactionResult:
    """Validate and atomically write a compacted dossier with CAS and pre-replace backup."""
    target = pathlib.Path(path)
    _assert_no_non_system_symlinks(target, label="target")

    original, snap = _read_regular_utf8_dossier(target, max_bytes=MAX_DOSSIER_BYTES)

    result = apply_compaction(
        original,
        archived_summary,
        cutoff_date=cutoff_date,
        version=version,
        old_entries=old_entries,
    )

    safe_bdir = _ensure_safe_backup_dir(pathlib.Path(backup_dir)) if backup_dir is not None else None

    def _before_replace(_tmp_stat: os.stat_result) -> None:
        _assert_no_non_system_symlinks(target, label="target")
        if safe_bdir is not None:
            _assert_no_non_system_symlinks(safe_bdir, label="backup_dir")
            stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            bpath = safe_bdir / f"{target.stem}.pre-compact-v{version}-{stamp}-{uuid.uuid4().hex[:8]}.md"
            if bpath.is_symlink():
                raise CompactionRefused(f"refusing symlink backup target: {bpath}")
            if not safe_write.write_text(bpath, original, expect_absent=True):
                raise CompactionRefused(f"backup file already exists: {bpath}")

    if not safe_write.write_text(target, result.text, expect=snap, before_replace=_before_replace):
        raise CompactionRefused("dossier changed concurrently before compaction commit")
    return result
