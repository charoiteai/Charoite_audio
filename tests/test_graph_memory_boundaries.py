"""Regression cases for graph selection, projection compatibility and empty search results."""

import json
import re
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_morning_prep_only_uses_primary_graph(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import morning_brief as brief

    primary, other = tmp_path / "primary", tmp_path / "other"
    for graph in primary, other:
        (graph / "Встречи").mkdir(parents=True)
        (graph / "Встречи/2026-12-01_demo.md").write_text(
            f"# Demo\n\n## Решения\n- Выбран канал {graph.name}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["morning_brief.py"])
    monkeypatch.setattr(brief, "harden_umask", lambda: None)
    monkeypatch.setattr(brief, "resolve_root", lambda _: tmp_path)
    monkeypatch.setattr(brief, "build_brief", lambda graph: graph.name)
    monkeypatch.setattr(brief.graphs, "load_config", lambda: {"sufler": {"daily_graph_prep": True}})
    monkeypatch.setattr(brief.graphs, "graph_dir", lambda _: primary)
    monkeypatch.setattr(brief.graphs, "search_cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr(brief.graphs, "all_graphs", lambda _: [primary, other])
    brief.main()

    for graph in primary, other:
        assert (graph / "_Сегодня.md").read_text(encoding="utf-8") == graph.name + "\n"
    prep = tmp_path / "data" / "meeting_prep_today.md"
    assert stat.S_IMODE(prep.stat().st_mode) == 0o600
    content = prep.read_text(encoding="utf-8")
    assert brief.temporal_ledger.graph_identity_hash(primary) in content
    assert brief.temporal_ledger.graph_identity_hash(other) not in content


def test_anchor_compares_topic_with_cleaned_query():
    import brain

    assert brain.anchor_query("this project", topic="project") == "this project"
    assert brain.anchor_query("this project", topic="this project") == "project this project"


def test_projection_reuses_unicode_cache(tmp_path, monkeypatch):
    from charoite_graph import graph_projection

    graph, cache = tmp_path / "Граф", tmp_path / "cache"
    graph.mkdir()
    (graph / "Index.md").write_text("# Index", encoding="utf-8")

    # Seed the cache with the persisted UTF-8 signature, even if the writer changes.
    def utf8_dumps(value, **options):
        return json.dumps(value, **{**options, "ensure_ascii": False})

    with monkeypatch.context() as seed:
        seed.setattr(graph_projection, "json", SimpleNamespace(dumps=utf8_dumps))
        original = graph_projection.open_projection(graph, cache)
    reopened = graph_projection.open_projection(graph, cache, sync=False)
    assert reopened.db_path == original.db_path
    assert reopened.sync(min_interval_s=60).skipped_ttl


@pytest.mark.parametrize("fused", [[], [("seed.md", 1.0)]])
def test_ppr_returns_empty_list_without_neighbors(tmp_path, fused):
    from charoite_graph import graph_search

    (tmp_path / "seed.md").write_text("# Seed", encoding="utf-8")
    embedder = graph_search.Embedder(run=lambda texts, timeout: [], model="test")
    index = graph_search.GraphSearch(tmp_path, embedder=embedder, data_dir=None)
    index.refresh(force=True)
    assert index._hops_ppr(index._gen, fused, ["seed.md"], {}, [], re.compile("seed"), 50, [], 0, 1) == []


def test_unresolved_link_preserves_isolated_node():
    from charoite_graph import ppr

    node = SimpleNamespace(rel="seed.md", text="[[missing]]")
    assert ppr.build_bipartite_graph([node], lambda _: None, lambda _: ["missing"]) == {"seed.md": []}


def test_zero_iterations_returns_no_ranks():
    from charoite_graph import ppr

    assert ppr.personalized_pagerank({"seed": []}, {"seed": 1.0}, iterations=0) == {}


def test_projection_rejects_symlinked_cache_parent(tmp_path, monkeypatch):
    import graphs

    target, link = tmp_path / "target", tmp_path / "cache"
    target.mkdir()
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(graphs, "search_cache_dir", lambda: link)
    with pytest.raises(ValueError, match="unsafe projection cache path"):
        graphs.open_projection(tmp_path)
    assert not list(target.iterdir())


def test_dossier_outline_throttles_sync(tmp_path, monkeypatch):
    import mcp_server

    monkeypatch.setattr(mcp_server, "_cfg", lambda: {})
    monkeypatch.setattr(mcp_server.graphs, "graph_dir", lambda _: tmp_path)
    projection = Mock(return_value=SimpleNamespace(dossier_sections=lambda *args, **kwargs: None))
    monkeypatch.setattr(mcp_server.graphs, "open_projection", projection)
    assert "не найдено" in mcp_server.sufler_dossier_sections("demo")
    projection.assert_called_once_with(tmp_path, sync=True, min_sync_interval_s=5.0)
