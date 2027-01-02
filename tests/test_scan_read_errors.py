"""Read failures in the strict snapshot, nightly graph report and brief."""
from __future__ import annotations

import errno
import json
import os
import pathlib
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

from charoite_graph import dossier  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
import graph_doctor  # noqa: E402
import graph_links  # noqa: E402
import morning_brief  # noqa: E402


def _make_graph(root):
    (root / "Ядра").mkdir(parents=True)
    (root / "Ядра" / "Тема.md").write_text("# Тема", encoding="utf-8")
    (root / "_MOC.md").write_text("[[Ядра/Тема]]", encoding="utf-8")
    for i in range(4):
        (root / f"source{i}.md").write_text("[[Ядра/Тема]]", encoding="utf-8")
    return root


def _fail_io(monkeypatch, method, target, error, occurrence=1):
    original = getattr(pathlib.Path, method)

    def fail(path, *args, **kwargs):
        nonlocal occurrence
        if path == target:
            occurrence -= 1
            if occurrence <= 0:
                raise error
        return original(path, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, method, fail)


@pytest.mark.parametrize("error", [
    OSError(errno.EDEADLK, "Resource deadlock avoided"),
    TimeoutError("read timed out"),
    PermissionError(errno.EACCES, "Permission denied", "original.md"),
])
def test_snapshot_read_error(tmp_path, monkeypatch, error):
    graph = _make_graph(tmp_path)
    target = graph / "Ядра" / "Тема.md"
    original = error.filename
    expected = original or "Ядра/Тема.md"
    number, reason = error.errno, error.strerror or str(error)
    _fail_io(monkeypatch, "read_bytes", target, error)
    snap = dossier.scan_snapshot(graph, schema=CHAROITE, strict=False)
    assert "source0" in snap.files and "Тема" not in snap.files
    assert error.filename == original
    with pytest.raises(type(error)) as caught:
        dossier.scan_snapshot(graph, schema=CHAROITE, strict=True)
    assert caught.value is error and error.errno == number
    assert error.filename == expected and error.strerror == reason
    assert reason in str(error) and expected in str(error) and str(graph) not in str(error)


@pytest.mark.parametrize("method", ["stat", "resolve"])
@pytest.mark.parametrize("occurrence", [1, 2])
def test_source_identity_error(tmp_path, monkeypatch, method, occurrence):
    graph = _make_graph(tmp_path)
    error = OSError(errno.EDEADLK, "read failed")
    _fail_io(monkeypatch, method, graph / "Ядра" / "Тема.md", error, occurrence)
    with pytest.raises(OSError) as caught:
        dossier.scan_snapshot(graph, schema=CHAROITE, strict=True)
    assert caught.value is error and error.filename == "Ядра/Тема.md"


def test_walk_error_and_hidden_paths(tmp_path, monkeypatch, capsys):
    graph = _make_graph(tmp_path / "graph")
    (graph / ".hidden").mkdir()
    (graph / ".draft.md").touch()
    (graph / "other.txt").touch()
    scandir = os.scandir

    def guarded(path):
        assert pathlib.Path(path) != graph / ".hidden"
        if pathlib.Path(path) == graph / "Ядра":
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", guarded)
    out = tmp_path / "logs" / "graph_doctor.json"
    monkeypatch.setattr(sys, "argv", ["doctor", "--graph", str(graph), "--json", str(out),
                                     "--advance-base", "--strict"])
    assert graph_doctor.main() == 1
    assert not graph_doctor.base_path(out).exists()
    rep = json.loads(out.read_text(encoding="utf-8"))["graphs"][str(graph)]
    assert rep["incomplete"] and rep["walk_errors"] == 1 and rep["unreadable_files"] == 0
    assert rep["notes"] == 5 and "broken" not in rep
    assert "ошибок обхода каталогов: 1" in capsys.readouterr().out
    monkeypatch.setattr(morning_brief, "resolve_root", lambda _: tmp_path)
    report = json.loads(out.read_text(encoding="utf-8"))
    del report["graphs"][str(graph)]["warnings"]
    out.write_text(json.dumps(report), encoding="utf-8")
    assert "чтение графа неполное" in morning_brief._graph_health(graph)[0]


def test_moc_read_once(tmp_path, monkeypatch):
    graph = _make_graph(tmp_path)
    read = pathlib.Path.read_text
    reads = []

    def count(path, *args, **kwargs):
        if path.name == "_MOC.md":
            reads.append(path)
        return read(path, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "read_text", count)
    rep = graph_doctor.inspect(graph)
    assert reads == [graph / "_MOC.md"]
    assert rep["moc"] and rep["moc_linked"] == 1 and rep["broken"] == 0


@pytest.mark.parametrize("name", ["Ядра/Тема.md", "_MOC.md"])
def test_partial_graph_and_recovery(tmp_path, monkeypatch, name):
    graph = _make_graph(tmp_path / "first")
    other = _make_graph(tmp_path / "second")
    out = tmp_path / "logs" / "graph_doctor.json"
    base = graph_doctor.base_path(out)
    monkeypatch.setattr(morning_brief, "resolve_root", lambda _: tmp_path)
    monkeypatch.setattr(graph_doctor.graphs, "all_graphs", lambda *_: [graph, other])
    monkeypatch.setattr(sys, "argv", ["doctor", "--all-graphs", "--json", str(out), "--advance-base"])

    def entries(path):
        return json.loads(path.read_text(encoding="utf-8"))["graphs"]

    assert graph_doctor.main() == 0
    previous = entries(base)[str(graph)]
    assert previous["notes"] == 6
    (other / "new.md").touch()
    with monkeypatch.context() as patch:
        _fail_io(patch, "read_text", graph / name, OSError(errno.EDEADLK, "read failed"))
        assert graph / name not in graph_links.read_notes(graph)
        assert graph_doctor.main() == 0
    rep = entries(out)[str(graph)]
    assert rep["incomplete"] and rep["notes"] == 5
    assert rep["unreadable_files"] == 1 and rep["walk_errors"] == 0
    assert not {"nodes", "broken", "broken_active", "collective", "orphans", "moc_missing"} & rep.keys()
    assert entries(graph_doctor.feed_path(out))[str(graph)]["incomplete"]
    assert entries(base)[str(graph)] == previous  # >80% read, still incomplete
    assert entries(base)[str(other)]["notes"] == 7
    brief = morning_brief._graph_health(graph)
    assert len(brief) == 1 and "битых 0" in morning_brief._graph_health(other)[0]
    for text in (graph_doctor.summary(rep), brief[0], json.dumps(rep, ensure_ascii=False)):
        assert "чтение графа неполное" in text and "файлов .md: 1" in text
        assert "битых" not in text and "сирот" not in text and name not in text
    (graph / "restored.md").touch()
    assert graph_doctor.main() == 0
    assert entries(out)[str(graph)]["broken"] == 0
    assert entries(base)[str(graph)]["notes"] == 7
    assert "битых 0" in morning_brief._graph_health(graph)[0]
