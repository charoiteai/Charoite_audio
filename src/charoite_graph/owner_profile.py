"""Graph-scoped owner profile (Markdown SoT) for Wave 5 personalization.

Each Obsidian graph owns its own optional profile file (`_memory/_owner_profile.md`
by default) with explicit `scope: graph` isolation — there is no global fallback
across workspaces so work and personal graphs never leak priorities into each other.

A missing or malformed profile always degrades to a neutral boost (0.0) with
fail-visible diagnostics that never echo file contents.

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

import dataclasses
import os
import pathlib
import re
import stat

from charoite_graph import frontmatter
from charoite_graph.text_norm import fold

DEFAULT_PROFILE_REL = "_memory/_owner_profile.md"
MAX_PROFILE_BYTES = 128 * 1024

FOCUS_BOOST = 0.30
GOAL_BOOST = 0.20
MAX_PROFILE_BOOST = 0.45
MIN_TERM_LEN = 3

_HEADING_RE = re.compile(r"^#{1,6}\s+(.+?)\s*$")
_BULLET_RE = re.compile(r"^\s*[-*+]\s+(?P<body>.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")
_SCOPE_LINE_RE = re.compile(r"(?im)^\s*scope\s*:\s*(.*?)\s*$")
_PHYSICAL_LINE_SPLIT_RE = re.compile(r"\r?\n")

_SECTION_MAP = {
    "фокус": "focus",
    "focus": "focus",
    "цели": "goals",
    "goals": "goals",
    "правила": "rules",
    "rules": "rules",
    "игнорировать": "ignored",
    "ignore": "ignored",
    "mute": "ignored",
}


@dataclasses.dataclass(frozen=True)
class OwnerProfile:
    """Parsed graph-local owner profile (read-only value object)."""
    scope: str = "graph"
    focus: tuple[str, ...] = ()
    goals: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    ignored: tuple[str, ...] = ()
    present: bool = False
    errors: tuple[str, ...] = ()


def canonical_profile_rel(rel_path: str) -> str:
    """Validate and normalize a relative POSIX path for the owner profile file."""
    raw = (rel_path or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or raw.endswith("/"):
        raise ValueError(f"profile rel_path must be a relative file path: {rel_path!r}")
    p = pathlib.PurePosixPath(raw)
    if not p.parts or any(part in ("", ".", "..") for part in p.parts):
        raise ValueError(f"profile rel_path contains unsafe segment: {rel_path!r}")
    return p.as_posix()


def profile_path(graph_dir: pathlib.Path, *, rel_path: str = DEFAULT_PROFILE_REL) -> pathlib.Path:
    """Resolve and validate the profile path inside `graph_dir` without symlinks or escapes."""
    root = pathlib.Path(graph_dir)
    if not root.is_dir() or root.is_symlink():
        raise ValueError("graph directory unavailable or symlink")
    root_resolved = root.resolve()
    canon = canonical_profile_rel(rel_path)
    cur = root
    for part in pathlib.PurePosixPath(canon).parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("symlink disallowed in profile path")
    target = root / pathlib.Path(*pathlib.PurePosixPath(canon).parts)
    if not target.resolve().is_relative_to(root_resolved):
        raise ValueError("profile path escapes graph root")
    return target


def parse_owner_profile(text: str) -> OwnerProfile:
    """Parse an owner profile Markdown document with strict `scope: graph` validation."""
    clean_text = (text or "").removeprefix("\ufeff")
    head, body = frontmatter.split(clean_text)
    scope = "graph"
    if head:
        scope_matches = _SCOPE_LINE_RE.findall(head)
        if len(scope_matches) > 1:
            return OwnerProfile(present=True, errors=("duplicate scope in profile frontmatter",))
        if len(scope_matches) == 1:
            val = fold(scope_matches[0].strip().strip("\"'"))
            if val != "graph":
                return OwnerProfile(
                    present=True,
                    errors=("unsupported profile scope (only 'graph' is allowed)",),
                )
            scope = "graph"

    buckets: dict[str, list[str]] = {
        "focus": [],
        "goals": [],
        "rules": [],
        "ignored": [],
    }
    seen: dict[str, set[str]] = {k: set() for k in buckets}
    current: str | None = None
    in_fence = False
    fence_char = ""
    fence_len = 0

    for line in _PHYSICAL_LINE_SPLIT_RE.split(body):
        fm = _FENCE_RE.match(line)
        if fm:
            marker = fm.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
            elif marker[0] == fence_char and len(marker) >= fence_len:
                in_fence = False
            continue
        if in_fence:
            continue
        hm = _HEADING_RE.match(line)
        if hm:
            current = _SECTION_MAP.get(fold(hm.group(1).strip()))
            continue
        if current is None:
            continue
        bm = _BULLET_RE.match(line)
        if not bm:
            continue
        item = " ".join(bm.group("body").split())
        if not item or item == "—":
            continue
        key = fold(item)
        if key not in seen[current]:
            seen[current].add(key)
            buckets[current].append(item)

    return OwnerProfile(
        scope=scope,
        focus=tuple(buckets["focus"]),
        goals=tuple(buckets["goals"]),
        rules=tuple(buckets["rules"]),
        ignored=tuple(buckets["ignored"]),
        present=True,
        errors=(),
    )


def _read_regular_utf8_bounded(path: pathlib.Path, *, max_bytes: int) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("profile path is not a regular file")
        if st.st_size > max_bytes:
            raise ValueError("profile exceeds size limit")
        chunks: list[bytes] = []
        total = 0
        limit_plus_one = max_bytes + 1
        while total < limit_plus_one:
            buf = os.read(fd, min(65536, limit_plus_one - total))
            if not buf:
                break
            total += len(buf)
            if total > max_bytes:
                raise ValueError("profile exceeds size limit")
            chunks.append(buf)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("profile contains invalid UTF-8") from exc


def read_owner_profile(
    graph_dir: pathlib.Path,
    *,
    rel_path: str = DEFAULT_PROFILE_REL,
    max_bytes: int = MAX_PROFILE_BYTES,
) -> OwnerProfile:
    """Safely read and parse the graph-local owner profile without creating or mutating files."""
    try:
        target = profile_path(graph_dir, rel_path=rel_path)
    except ValueError as exc:
        return OwnerProfile(present=False, errors=(str(exc),))
    try:
        raw = _read_regular_utf8_bounded(target, max_bytes=max_bytes)
    except FileNotFoundError:
        return OwnerProfile(present=False, errors=())
    except (OSError, ValueError) as exc:
        return OwnerProfile(present=False, errors=(str(exc),))
    return parse_owner_profile(raw)


def _matches_any(haystack: str, terms: tuple[str, ...]) -> bool:
    for term in terms:
        needle = fold(term.strip())
        if len(needle) >= MIN_TERM_LEN and needle in haystack:
            return True
    return False


def profile_boost(text: str, rel: str, profile: OwnerProfile | None) -> tuple[float, bool]:
    """Return `(boost, is_ignored)` for a candidate fact against a graph-local OwnerProfile.

    Never modifies fact truth or status; ignored topics only suppress proactive surfacing.
    """
    if profile is None or not profile.present or profile.errors:
        return 0.0, False
    haystack = f"{fold(text or '')}\n{fold(rel or '')}"
    if _matches_any(haystack, profile.ignored):
        return 0.0, True
    boost = 0.0
    if _matches_any(haystack, profile.focus):
        boost += FOCUS_BOOST
    if _matches_any(haystack, profile.goals):
        boost += GOAL_BOOST
    return min(MAX_PROFILE_BOOST, boost), False
