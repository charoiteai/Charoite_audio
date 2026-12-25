"""Startup graph-read resilience tests for daemon.py (#1603).

Verifies that unreadable graph files or folders (e.g. macOS TCC PermissionError
on iCloud Drive) never crash recording startup in load_graph_context,
start_brief, or load_known_people, emit sticky info warnings without leaking
local paths, and preserve stem-sorted people names.
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import daemon  # noqa: E402
import stt_runtime  # noqa: E402


def _cfg(graph: pathlib.Path, *, daily_prep: bool = False) -> dict:
    return {
        "sufler": {
            "graph_dir": str(graph),
            "graph_context_chars": 2500,
            "daily_graph_prep": daily_prep,
        }
    }


def test_load_graph_context_survives_unreadable_moc_and_keeps_meetings(monkeypatch, tmp_path):
    graph = tmp_path / "vault_alpha"
    (graph / "Встречи").mkdir(parents=True)
    moc = graph / "_MOC.md"
    moc.write_text("# Index\n", encoding="utf-8")
    meeting = graph / "Встречи" / "2026-12-20.md"
    meeting.write_text("# Sync Alpha\n- [ ] Check gateway\n", encoding="utf-8")

    orig_read_text = pathlib.Path.read_text

    def guarded_read_text(self: pathlib.Path, *args, **kwargs) -> str:
        if self == moc:
            raise PermissionError(1, "Operation not permitted", str(self))
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", guarded_read_text)
    monkeypatch.setattr(daemon.graphs, "graph_dir", lambda _cfg: graph)

    errors: list[str] = []
    ctx = daemon.load_graph_context(_cfg(graph), errors=errors)
    assert "Sync Alpha" in ctx
    assert errors == ["context"]


def test_load_graph_context_survives_unreadable_root_meetings_dir_and_files(monkeypatch, tmp_path):
    graph = tmp_path / "vault_beta"
    meetings_dir = graph / "Встречи"
    meetings_dir.mkdir(parents=True)
    (graph / "_MOC.md").write_text("# MOC Beta\n", encoding="utf-8")
    meeting_a = meetings_dir / "2026-12-20.md"
    meeting_b = meetings_dir / "2026-12-21.md"
    meeting_a.write_text("# Meeting A\n", encoding="utf-8")
    meeting_b.write_text("# Meeting B\n", encoding="utf-8")
    monkeypatch.setattr(daemon.graphs, "graph_dir", lambda _cfg: graph)

    # 1. Graph root exists() raises PermissionError.
    orig_exists = pathlib.Path.exists
    monkeypatch.setattr(
        pathlib.Path,
        "exists",
        lambda self: (_ for _ in ()).throw(PermissionError(1, "denied", str(self)))
        if self == graph
        else orig_exists(self),
    )
    errors: list[str] = []
    assert daemon.load_graph_context(_cfg(graph), errors=errors) == ""
    assert errors == ["context"]

    # 2. Meetings directory exists() raises PermissionError -> _MOC.md still kept.
    monkeypatch.setattr(
        pathlib.Path,
        "exists",
        lambda self: (_ for _ in ()).throw(PermissionError(1, "denied", str(self)))
        if self == meetings_dir
        else orig_exists(self),
    )
    errors = []
    ctx = daemon.load_graph_context(_cfg(graph), errors=errors)
    assert "MOC Beta" in ctx
    assert errors == ["context"]

    # 3. Meetings directory glob() raises PermissionError -> _MOC.md still kept.
    monkeypatch.setattr(pathlib.Path, "exists", orig_exists)
    orig_glob = pathlib.Path.glob
    monkeypatch.setattr(
        pathlib.Path,
        "glob",
        lambda self, pattern: (_ for _ in ()).throw(PermissionError(1, "denied", str(self)))
        if self == meetings_dir
        else orig_glob(self, pattern),
    )
    errors = []
    ctx = daemon.load_graph_context(_cfg(graph), errors=errors)
    assert "MOC Beta" in ctx
    assert errors == ["context"]

    # 4. Reading one meeting note fails -> MOC and sibling note still kept.
    monkeypatch.setattr(pathlib.Path, "glob", orig_glob)
    orig_read_text = pathlib.Path.read_text
    monkeypatch.setattr(
        pathlib.Path,
        "read_text",
        lambda self, *a, **kw: (_ for _ in ()).throw(PermissionError(1, "denied", str(self)))
        if self == meeting_b
        else orig_read_text(self, *a, **kw),
    )
    errors = []
    ctx = daemon.load_graph_context(_cfg(graph), errors=errors)
    assert "MOC Beta" in ctx and "Meeting A" in ctx and "Meeting B" not in ctx
    assert errors == ["context"]


def test_load_graph_context_survives_graph_identity_hash_permission_error(monkeypatch, tmp_path):
    graph = tmp_path / "vault_gamma"
    graph.mkdir()
    (graph / "_MOC.md").write_text("# MOC Gamma\n", encoding="utf-8")

    from charoite_graph import temporal_ledger

    def fail_identity_hash(_graph_dir):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(temporal_ledger, "graph_identity_hash", fail_identity_hash)
    monkeypatch.setattr(daemon.graphs, "graph_dir", lambda _cfg: graph)
    monkeypatch.setattr(daemon, "_root", lambda: tmp_path)

    errors: list[str] = []
    ctx = daemon.load_graph_context(_cfg(graph, daily_prep=True), errors=errors)
    assert "MOC Gamma" in ctx
    assert errors == ["context"]


def test_start_brief_and_known_people_survive_exists_glob_and_read_errors(monkeypatch, tmp_path):
    graph = tmp_path / "vault_delta"
    meetings_dir = graph / "Встречи"
    people_dir = graph / "Люди"
    meetings_dir.mkdir(parents=True)
    people_dir.mkdir(parents=True)
    last_meeting = meetings_dir / "2026-12-21.md"
    last_meeting.write_text("# Weekly\n", encoding="utf-8")
    (people_dir / "Alex.md").write_text("# Alex\n", encoding="utf-8")
    monkeypatch.setattr(daemon.graphs, "graph_dir", lambda _cfg: graph)

    # 1. exists() raises PermissionError on meetings_dir and people_dir.
    orig_exists = pathlib.Path.exists
    monkeypatch.setattr(
        pathlib.Path,
        "exists",
        lambda self: (_ for _ in ()).throw(PermissionError(1, "denied", str(self)))
        if self in (meetings_dir, people_dir)
        else orig_exists(self),
    )
    errors: list[str] = []
    assert daemon.start_brief(_cfg(graph), errors=errors) == ""
    assert daemon.load_known_people(_cfg(graph), errors=errors) == []
    assert errors == ["brief", "people"]

    # 2. glob() raises PermissionError on meetings_dir and people_dir.
    monkeypatch.setattr(pathlib.Path, "exists", orig_exists)
    orig_glob = pathlib.Path.glob
    monkeypatch.setattr(
        pathlib.Path,
        "glob",
        lambda self, pattern: (_ for _ in ()).throw(PermissionError(1, "denied", str(self)))
        if self in (meetings_dir, people_dir)
        else orig_glob(self, pattern),
    )
    errors = []
    assert daemon.start_brief(_cfg(graph), errors=errors) == ""
    assert daemon.load_known_people(_cfg(graph), errors=errors) == []
    assert errors == ["brief", "people"]

    # 3. last.read_text() raises PermissionError in start_brief.
    monkeypatch.setattr(pathlib.Path, "glob", orig_glob)
    orig_read_text = pathlib.Path.read_text
    monkeypatch.setattr(
        pathlib.Path,
        "read_text",
        lambda self, *a, **kw: (_ for _ in ()).throw(PermissionError(1, "denied", str(self)))
        if self == last_meeting
        else orig_read_text(self, *a, **kw),
    )
    errors = []
    assert daemon.start_brief(_cfg(graph), errors=errors) == ""
    assert errors == ["brief"]


def test_load_known_people_preserves_stem_sorting_with_spaces_and_hyphens(monkeypatch, tmp_path):
    graph = tmp_path / "vault_ok"
    people_dir = graph / "Люди"
    people_dir.mkdir(parents=True)
    for name in ("Alpha B.md", "Alpha.md", "Ann-Marie.md", "Ann.md"):
        (people_dir / name).write_text(f"# {name}\n", encoding="utf-8")

    monkeypatch.setattr(daemon.graphs, "graph_dir", lambda _cfg: graph)

    errors: list[str] = []
    assert daemon.load_known_people(_cfg(graph), errors=errors) == [
        "Alpha",
        "Alpha B",
        "Ann",
        "Ann-Marie",
    ]
    assert errors == []
    monkeypatch.setattr(daemon.graphs, "graph_dir", lambda _cfg: None)
    assert daemon.load_known_people(_cfg(graph), errors=errors) == []
    assert errors == []


def test_startup_graph_warning_is_sticky_info_accurate_and_path_free():
    assert daemon.startup_graph_warning([], partial=False, lang="ru") is None

    full_ru = daemon.startup_graph_warning(["context", "brief", "people"], partial=False, lang="ru")
    assert full_ru is not None
    assert full_ru["type"] == "status"
    assert full_ru["sticky"] is True
    assert full_ru["topic"] == stt_runtime.TOPIC_GRAPH_READ
    assert "без стартовых подсказок" in full_ru["text"]
    assert "/" not in full_ru["text"] and "\\" not in full_ru["text"]

    partial_ru = daemon.startup_graph_warning(["context"], partial=True, lang="ru")
    assert partial_ru is not None
    assert partial_ru["sticky"] is True
    assert partial_ru["topic"] == stt_runtime.TOPIC_GRAPH_READ
    assert "неполными стартовыми подсказками" in partial_ru["text"]
    assert "/" not in partial_ru["text"]

    partial_en = daemon.startup_graph_warning(["context"], partial=True, lang="en")
    full_en = daemon.startup_graph_warning(["context"], partial=False, lang="en")
    assert partial_en is not None and "partial startup context" in partial_en["text"]
    assert full_en is not None and "without startup graph context" in full_en["text"]
