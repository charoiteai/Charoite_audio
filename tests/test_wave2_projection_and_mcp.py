"""Tests for Wave 2: rebuildable SQLite projection, typed edges, archive decisions, and MCP tools."""
from __future__ import annotations

import pathlib
import sqlite3
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from charoite_graph import graph_projection as gp  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
import mcp_server  # noqa: E402


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _sample_graph(root: pathlib.Path) -> pathlib.Path:
    g = root / "graph"
    _write(
        g / "Системы/Шлюз.md",
        "---\nответственный: [[Люди/Мария]]\n---\n# Шлюз\n"
        "- owns [[Люди/Мария]]\n"
        "- depends_on [[Системы/База]]\n",
    )
    _write(g / "Системы/База.md", "# База\nХранилище транзакций.\n")
    _write(g / "Люди/Мария.md", "# Мария\nАрхитектор платёжного контура.\n")
    _write(
        g / "Встречи/2026-10-12_релиз.md",
        "---\nучастники:\n  - [[Люди/Мария]]\n---\n# Релиз шлюза\n\n"
        "## Решения\n"
        "- Переходим на протокол v2 для [[Системы/Шлюз]]\n"
        "- [decision] Старый тариф отменено superseded_by: [[Встречи/2026-10-20_тариф]]\n\n"
        "## Блокеры\n"
        "- blocks [[Системы/База]]: ждём миграцию индексов\n\n"
        "## Открыто\n"
        "- [ ] Проверить нагрузку на [[Системы/Шлюз]] @Мария\n",
    )
    _write(
        g / "Встречи-архив/2026-06-05_старое/Минутки.md",
        "# Июньский разбор\n\n## Решения\n"
        "- Зафиксировали лимит SLA 200 мс для [[Системы/Шлюз]]\n",
    )
    _write(
        g / "Досье/Шлюз.md",
        "---\ntype: досье\nтема: Шлюз\n---\n# Досье: Шлюз\n\n"
        "## Сейчас\n- Работает протокол v2.\n\n"
        "## Решено\n- Утвердили v2 и SLA 200 мс.\n\n"
        "## Открыто\n- Нагрузочный тест.\n",
    )
    return g


def test_sqlite_projection_is_incremental_and_safely_rebuildable(tmp_path: pathlib.Path):
    g = _sample_graph(tmp_path)
    db = tmp_path / "cache" / "graph_cache.sqlite"
    proj = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)

    s1 = proj.sync()
    assert s1.added == 6
    assert s1.updated == 0
    assert s1.removed == 0
    stats1 = proj.stats()
    assert stats1["files"] == 6
    assert stats1["archive_files"] == 1
    assert stats1["decisions"] >= 3

    # Second sync with no changes touches zero files
    s2 = proj.sync()
    assert s2.added == 0 and s2.updated == 0 and s2.removed == 0 and s2.unchanged == 6

    # Deleting SQLite cache and rebuilding produces identical counts
    db.unlink()
    proj2 = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)
    s3 = proj2.sync()
    assert s3.added == 6
    assert proj2.stats() == stats1


def test_typed_edges_intent_routing_and_archive_decisions(tmp_path: pathlib.Path):
    g = _sample_graph(tmp_path)
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE, include_archive=True)

    card = proj.node_card("Шлюз")
    assert card is not None
    out_types = {e["rel_type"] for e in card["outgoing"]}
    in_types = {e["rel_type"] for e in card["incoming"]}
    assert "owns" in out_types
    assert "depends_on" in out_types
    assert "decision_in" in in_types

    # Archive decisions are searchable and queryable via timeline
    all_dec = proj.decisions(topic="Шлюз", include_archive=True)
    assert any(d["in_archive"] == 1 and "200 мс" in d["text"] for d in all_dec)
    no_arch = proj.decisions(topic="Шлюз", include_archive=False)
    assert all(d["in_archive"] == 0 for d in no_arch)

    assert proj.node_card("Минутки") is None
    assert proj.node_card("Минутки", include_archive=True) is not None
    assert proj.dossier_sections("люз")["rel"] == "Досье/Шлюз.md"
    assert not proj.decisions(since="2099-01-01")
    for status in ("unknown", "' OR 1=1 --"):
        assert not proj.decisions(status=status)
        assert not proj.open_loops(status=status)

    # Bi-temporal status parsed cleanly
    sup = [d for d in proj.decisions(include_archive=True) if d["status"] == "superseded"]
    assert len(sup) == 1
    assert "2026-10-20_тариф" in sup[0]["superseded_by"]

    # MAGMA intent router selects priority edge types
    assert "owns" in gp.route_intent("Кто отвечает за Шлюз?")
    assert "blocks" in gp.route_intent("Какие блокеры у Базы?")
    nbrs = proj.typed_neighbors("Шлюз", rel_types=("depends_on",), hops=1)
    assert [n["title"] for n in nbrs] == ["База"]

    # Two-step dossier outline & section read
    outline = proj.dossier_sections("Шлюз")
    assert outline is not None
    headings = [s["heading"] for s in outline["outline"]]
    assert "Решено" in headings
    sec = proj.dossier_sections("Шлюз", section="Решено")
    assert sec is not None and sec["section"] is not None
    assert "SLA 200 мс" in sec["section"]["body"]


def test_mcp_wave2_readonly_tools(tmp_path: pathlib.Path, monkeypatch):
    g = _sample_graph(tmp_path)
    data_root = tmp_path / "root"
    (data_root / "data").mkdir(parents=True)
    monkeypatch.setenv("CHAROITE_ROOT", str(data_root))
    monkeypatch.setattr(mcp_server, "_cfg", lambda: {})
    monkeypatch.setattr(mcp_server.graphs, "graph_dir", lambda c: g)
    monkeypatch.setattr(mcp_server.graphs, "data_root", lambda: data_root)

    node_out = mcp_server.sufler_node("Шлюз")
    assert "Шлюз" in node_out
    assert "[owns]" in node_out
    assert "[depends_on]" in node_out

    loops_out = mcp_server.sufler_open_loops(person="Мария")
    assert "Проверить нагрузку" in loops_out

    tl_out = mcp_server.sufler_timeline(topic="Шлюз", include_archive=True)
    assert "200 мс" in tl_out
    assert "[архив]" in tl_out

    sec_map = mcp_server.sufler_dossier_sections(topic="Шлюз")
    assert "Решено" in sec_map
    sec_body = mcp_server.sufler_dossier_sections(topic="Шлюз", section="Решено")
    assert "SLA 200 мс" in sec_body


def test_projection_blocks_symlinks_handles_nested_excludes_and_concurrent_sync(tmp_path: pathlib.Path):
    import concurrent.futures

    g = _sample_graph(tmp_path)
    # Symlink to outside secret file must never be indexed
    outside = _write(tmp_path / "outside_secret.md", "# Secret\nPRIVATE_PAYLOAD_123\n")
    (g / "Системы/leak.md").symlink_to(outside)
    # Nested exclude_dirs path from CHAROITE ("Документация/Стенограммы встреч") must never enter the cache
    _write(
        g / "Документация/Стенограммы встреч/2026-09-01_raw.md",
        "# Сырая стенограмма\n## Решения\n- Архивный черновик\n",
    )

    db = tmp_path / "cache" / "graph_cache.sqlite"

    def _run_sync():
        p = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)
        return p.sync()

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_sync)
        f2 = pool.submit(_run_sync)
        f1.result()
        f2.result()

    proj = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)
    assert proj.node_card("leak") is None
    assert proj.search_fts("PRIVATE_PAYLOAD_123", include_archive=True) == []
    # Raw documents stay out of both query scopes
    no_arch = proj.decisions(include_archive=False)
    assert all("Архивный черновик" not in d["text"] for d in no_arch)
    with_arch = proj.decisions(include_archive=True)
    assert all("Архивный черновик" not in d["text"] for d in with_arch)
    assert proj.search_fts("черновик", include_archive=True) == []
    # Archive isolation holds across typed_neighbors and node_card too
    card_no_arch = proj.node_card("Шлюз", include_archive=False)
    assert card_no_arch is not None
    assert all("Встречи-архив" not in e["src_rel"] for e in card_no_arch["incoming"])
    nbrs_no_arch = proj.typed_neighbors("Шлюз", hops=1, include_archive=False)
    assert all("Встречи-архив" not in n["rel"] for n in nbrs_no_arch)


def test_projection_incomplete_walk_preserves_existing_and_schema_sig_rebuilds(tmp_path: pathlib.Path, monkeypatch):
    import dataclasses

    g = _sample_graph(tmp_path)
    db = tmp_path / "cache" / "graph_cache.sqlite"
    proj = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)
    s1 = proj.sync()
    assert s1.added == 6 and s1.walk_errors == 0

    # TTL skips re-walk within min_interval_s
    s_ttl = proj.sync(min_interval_s=60.0)
    assert s_ttl.skipped_ttl is True
    assert s_ttl.unchanged == 6

    # Simulated transient PermissionError / incomplete walk MUST NOT delete existing rows
    monkeypatch.setattr(proj, "_walk_markdown", lambda: ({}, 1))
    s_err = proj.sync(min_interval_s=0.0)
    assert s_err.walk_errors == 1
    assert s_err.removed == 0
    assert proj.stats()["files"] == 6

    # Changing exclude_dirs updates schema_sig and forces a clean rebuild
    alt_schema = dataclasses.replace(CHAROITE, exclude_dirs=CHAROITE.exclude_dirs + ("Встречи",))
    with pytest.raises(ValueError, match="another graph or schema"):
        gp.GraphProjection(g, db, schema=alt_schema)
    proj_alt = gp.open_projection(g, db.parent, schema=alt_schema, sync=False)
    assert proj_alt.db_path != db
    s_alt = proj_alt.sync()
    assert s_alt.added == 6
    assert proj_alt.stats()["archive_files"] == 2  # 1 original archive + 1 file under Встречи


def test_projection_astra_regressions_archive_dossier_limit_fences_and_missing_root(tmp_path: pathlib.Path):
    g = tmp_path / "graph"
    # 1. Archive dossier must be hidden when include_archive=False
    _write(g / "Архив/Досье/секрет.md", "# Секретное досье\n\n## Сейчас\nАрхивный текст.\n")
    # 2. Negated superseded phrase, partial strikethrough, and fenced blocks must not corrupt facts
    _write(
        g / "Встречи/2026-10-12_разбор.md",
        "# Разбор\n\n## Решения\n"
        "- Решение по кэшу не отменено и продолжает действовать\n"
        "- Используем ~~старый~~ новый протокол v2\n"
        "- ~~Полностью зачёркнутое старое решение~~\n"
        "~~~\n- [decision] Фейковое решение внутри tilde-fence\n~~~\n"
        "````markdown\n```\n- [decision] Фейковое решение внутри 4-backtick fence\n````\n",
    )
    # 3. Old matching decision beyond 160 newer unrelated decisions must still be found
    bulk_lines = ["# Массовые решения\n\n## Решения\n"]
    for i in range(165):
        bulk_lines.append(f"- Нерелевантное решение номер {i} (valid_from: 2026-10-15)\n")
    bulk_lines.append("- Уникальный таргет квантовый шлюз (valid_from: 2025-01-10)\n")
    _write(g / "Встречи/2026-10-15_bulk.md", "".join(bulk_lines))

    db = tmp_path / "cache" / "proj.sqlite"
    proj = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)
    proj.sync()

    # Archive dossier isolated by default
    assert proj.dossier_sections("секрет", include_archive=False) is None
    # limit=0 returns []
    assert proj.decisions(limit=0) == []
    assert proj.open_loops(limit=0) == []
    # Old decision beyond 160 newer rows is found
    found_old = proj.decisions(topic="квантовый", limit=5)
    assert len(found_old) == 1
    assert found_old[0]["valid_from"] == "2025-01-10"
    # Negated / partial strikethrough stayed active; full strikethrough is superseded; fenced examples ignored
    razbor = [d for d in proj.decisions(topic="2026-10-12_разбор", limit=20)]
    by_text = {d["text"]: d["status"] for d in razbor}
    assert any("не отменено" in t and st == "active" for t, st in by_text.items())
    assert any("новый протокол v2" in t and st == "active" for t, st in by_text.items())
    assert any("Полностью зачёркнутое" in t and st == "superseded" for t, st in by_text.items())
    assert not any("Фейковое решение" in t for t in by_text)

    # Disappeared root directory must NOT wipe indexed rows
    with pytest.raises(ValueError, match="another graph or schema"):
        gp.GraphProjection(tmp_path / "other_graph", db, schema=CHAROITE)
    g.rename(tmp_path / "unmounted_graph")
    missing_proj = gp.GraphProjection(g, db, schema=CHAROITE)
    st_missing = missing_proj.sync()
    assert st_missing.walk_errors == 1
    assert st_missing.removed == 0
    assert missing_proj.stats()["files"] >= 2


def test_projection_refuses_foreign_database_and_symlink(tmp_path):
    graph = _sample_graph(tmp_path)
    db = tmp_path / "other.sqlite"
    conn = sqlite3.connect(db)
    try:
        conn.execute("CREATE TABLE files (name TEXT)")
        conn.execute("INSERT INTO files VALUES ('original')")
        conn.commit()
    finally:
        conn.close()
    original = db.read_bytes()
    with pytest.raises(ValueError, match="another graph or schema"):
        gp.GraphProjection(graph, db)
    link = tmp_path / "cache.sqlite"
    link.symlink_to(db)
    with pytest.raises(ValueError, match="unsafe"):
        gp.GraphProjection(graph, link)
    assert db.read_bytes() == original


def test_projection_separates_graphs_even_with_warm_cache(tmp_path):
    graph = _sample_graph(tmp_path)
    other = tmp_path / "other"
    other.mkdir()
    first = gp.open_projection(graph, tmp_path / "cache", schema=CHAROITE)
    second = gp.open_projection(other, tmp_path / "cache", schema=CHAROITE, min_sync_interval_s=60)
    assert first.decisions()
    assert not second.decisions()
    assert first.db_path != second.db_path
    assert first.db_path.stat().st_mode & 0o077 == 0
