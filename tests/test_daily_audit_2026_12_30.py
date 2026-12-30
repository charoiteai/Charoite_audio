"""Regression tests for daily engineering audit (2026-12-30).

Covers three audit areas on synthetic data:
1. Knowledge graph & entity links:
   - GraphProjection: markdown horizontal rules / bold lines parsed as facts;
     canonical redirect stub detection; UTF-8 BOM handling.
   - LinkResolver: explicit folder qualification respected for stem lookup.
   - Protocol script: analogous non-bullet filtering in sections.
2. Action items, decisions & obligations extraction:
   - participants_set: owner variants must not bypass the single-participant gate.
   - _same_person / flag_outsiders: instrumental case of diminutives ("с Машей", "с Димой").
3. Storage integrity:
   - temporal_ledger: round-trip with parentheses inside wikilink superseded_by.
   - UTF-8 BOM handling in owner_ledger, redirects, graph_nodes; horizontal rule
     "----" not misparsed as YAML frontmatter in frontmatter.split.
"""
from __future__ import annotations

import pathlib
import re
import sqlite3
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import action_items  # noqa: E402
import graph_links  # noqa: E402
import protocol  # noqa: E402
from charoite_graph import frontmatter  # noqa: E402
from charoite_graph import graph_nodes  # noqa: E402
from charoite_graph import graph_projection as gp  # noqa: E402
from charoite_graph import owner_ledger as ol  # noqa: E402
from charoite_graph import redirects  # noqa: E402
from charoite_graph import temporal_ledger as tl  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402

BOM = "\ufeff"


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# --- Area 1: Knowledge graph & links ----------------------------------------


def test_projection_ignores_horizontal_rules_and_bold_lines_in_fact_sections(tmp_path: pathlib.Path):
    """--- / *** / **Примечание:** inside ## Решения must not become active decisions."""
    g = tmp_path / "graph"
    _write(
        g / "Встречи/2026-10-12_синк.md",
        "# Синк\n\n"
        "## Решения\n"
        "- Переходим на новую очередь задач\n"
        "**Примечание:** финальное подтверждение ждём в пятницу\n"
        "*Курсивная ремарка*\n"
        "---\n"
        "***\n\n"
        "## Открытые вопросы\n"
        "- Уточнить квоту\n"
        "---\n\n"
        "## Блокеры\n"
        "- Нет доступа к тестовому стенду\n"
        "**Важно:** стенд нужен до среды\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE, include_archive=False)

    dec_texts = [d["text"] for d in proj.decisions(include_archive=False)]
    assert dec_texts == ["Переходим на новую очередь задач"], dec_texts

    loop_texts = [it["text"] for it in proj.open_loops(status="all", include_archive=False)]
    assert sorted(loop_texts) == sorted([
        "Уточнить квоту",
        "Нет доступа к тестовому стенду",
    ]), loop_texts


def test_protocol_ignores_horizontal_rules_and_bold_lines_in_sections(tmp_path: pathlib.Path):
    """Analogous non-bullet bug in scripts/protocol.py: --- and **Note:** must not leak into protocol."""
    folder = tmp_path / "2026-10-12 10-00 — Релиз"
    folder.mkdir(parents=True)
    _write(
        folder / "Саммари.md",
        "**Суть одной строкой:** согласовали план.\n\n"
        "## Решили\n"
        "- Выходим в пилот в понедельник\n"
        "**Примечание:** при зелёных тестах\n"
        "---\n\n"
        "## Поручения\n"
        "- [ ] **Мария** — проверить релизные заметки\n"
        "***\n",
    )
    out_md = protocol.build(folder, style="md")
    assert "- --" not in out_md, out_md
    assert "\n- **\n" not in out_md and not out_md.rstrip().endswith("- **"), out_md
    assert "Примечание" not in out_md, out_md
    assert "Выходим в пилот в понедельник" in out_md
    assert "- **Мария** — проверить релизные заметки" in out_md

    out_plain = protocol.build(folder, style="plain")
    assert "— --" not in out_plain and "Примечание" not in out_plain, out_plain
    assert "— **" not in out_plain, out_plain


def test_projection_uses_canonical_redirect_detection_and_handles_bom(tmp_path: pathlib.Path):
    """GraphProjection must recognize canonical redirect stubs, spare live nodes, and strip UTF-8 BOM."""
    g = tmp_path / "graph"
    _write(g / "Ядра/Отчётность.md", "# Отчётность\nОсновной живой узел.\n")
    # Canonical redirect forms missed by old _REDIRECT_RE
    _write(g / "Ядра/Сведённый узел.md", "# Сведённый узел\n\n➡️ **Сведено в [[Ядра/Отчётность]]** — ревизией\n")
    _write(g / "Ядра/Устаревший ярлык.md", "# Устаревший ярлык → см. [[Ядра/Отчётность]]\n")
    _write(g / "Ядра/Смердженный дубль.md", "# Смердженный дубль\n\nДубль. Смерджен в [[Ядра/Отчётность]]\n")
    # Live long node with arrow in H1 (> STUB_MAX, no stub marker) must stay live
    long_body = "# Интеграция → [[Ядра/Отчётность]]\n\n## Хроника\n" + (
        "- 2026-10-01 Подробная запись про этап интеграции и согласование схемы\n" * 80
    )
    _write(g / "Ядра/Интеграция.md", long_body)
    # File with UTF-8 BOM + YAML frontmatter must parse metadata and edges cleanly
    _write(
        g / "Системы/Шлюз.md",
        BOM + "---\nответственный: [[Люди/Мария]]\nдата: 2026-10-15\n---\n# Шлюз\nПлатёжный компонент.\n",
    )
    _write(g / "Люди/Мария.md", "# Мария\nИнженер.\n")

    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE, include_archive=False)

    assert proj.node_card("Ядра/Отчётность") is not None
    assert proj.node_card("Сведённый узел") is None
    assert proj.node_card("Устаревший ярлык") is None
    assert proj.node_card("Смердженный дубль") is None
    assert proj.search_fts("Устаревший ярлык", include_archive=False) == []
    assert proj.node_card("Ядра/Интеграция") is not None

    gw_card = proj.node_card("Шлюз")
    assert gw_card is not None
    assert gw_card["doc_date"] == "2026-10-15"
    assert any(e["rel_type"] == "owns" and "мария" in e["dst_key"] for e in gw_card["outgoing"])
    assert not any(s["heading"].startswith("---") for s in gw_card["sections"])


def test_link_resolver_respects_explicit_folder_for_stems(tmp_path: pathlib.Path):
    """[[Люди/Витрина]] must NOT resolve to Системы/Витрина.md when folder disagrees."""
    for d in ("Люди", "Системы", "Архив/Подпапка"):
        (tmp_path / d).mkdir(parents=True)
    _write(tmp_path / "Системы/Витрина.md", "# Витрина\n")
    _write(tmp_path / "Архив/Подпапка/Отчёт.md", "# Отчёт\n")

    r = graph_links.LinkResolver(tmp_path)
    assert r.resolve("Системы/Витрина") == tmp_path / "Системы/Витрина.md"
    assert r.resolve("Витрина") == tmp_path / "Системы/Витрина.md"
    assert r.resolve("Люди/Витрина") is None, "чужая папка не должна резолвиться по стему"
    assert r.resolve("Несуществующая/Витрина") is None
    # Partial suffix path (Obsidian style) still resolves when suffix matches
    assert r.resolve("Подпапка/Отчёт") == tmp_path / "Архив/Подпапка/Отчёт.md"
    assert r.resolve("Другая/Отчёт") is None


# --- Area 2: Action items & obligations -------------------------------------


def test_participants_set_keeps_single_participant_gate_when_only_owner_in_names():
    """1:1 meeting with unidentified interlocutor: owner listed under short name or e/yo variant."""
    # Owner is "Иван Петров", transcript only identified speaker "Иван" + placeholder
    parts = action_items.participants_set(["Иван", "Собеседник 1"], owner="Иван Петров")
    assert parts == {"Иван Петров"}, parts

    # Owner is "Пётр", transcript has "Петр" (without yo) or lowercase
    parts_yo = action_items.participants_set(["Петр", "петр"], owner="Пётр")
    assert parts_yo == {"Пётр"}, parts_yo

    # Therefore flag_outsiders must NOT strip checkboxes on interlocutor tasks
    minutes = "## Поручения\n- [ ] **Ольга** — прислать обновлённый макет\n"
    assert action_items.flag_outsiders(minutes, parts) == minutes
    assert action_items.flag_outsiders(minutes, parts_yo) == minutes

    # As soon as a real second participant is present, owner forms and outsider flagging activate
    two = action_items.participants_set(["Иван", "Дмитрий"], owner="Иван Петров")
    assert {"Иван Петров", "Дмитрий", "ивану"} <= two
    flagged = action_items.flag_outsiders(minutes, two)
    assert action_items.OUTSIDER_MARK in flagged


def test_flag_outsiders_recognizes_diminutives_in_instrumental_case():
    """Compound assignees like 'Иван с Машей' / 'Иван с Димой' must match Maria / Dmitry."""
    parts = {"Иван", "Мария", "Дмитрий", "Ольга", "Михаил", "Николай", "Александр", "Евгений", "Максим"}
    minutes = (
        "## Поручения\n"
        "- [ ] **Иван с Машей** — согласовать макет\n"
        "- [ ] **Иван с Димой** — проверить релиз\n"
        "- [ ] **Иван с Олей** — уточнить сроки\n"
        "- [ ] **Иван с Мишей** — настроить мониторинг\n"
        "- [ ] **Иван с Колей** — обновить документацию\n"
        "- [ ] **Иван с Сашей** — провести демо\n"
        "- [ ] **Иван с Женей** — разобрать логи\n"
        "- [ ] **Иван с Максом** — проверить тесты\n"
    )
    out = action_items.flag_outsiders(minutes, parts)
    assert "⚠" not in out, out

    # Non-diminutive lookalikes must STILL be flagged (preserve #553 precision)
    stranger = action_items.flag_outsiders(
        "## Поручения\n- [ ] **Иван с Вероникой** — смета\n- [ ] **Иван с Мариной** — смета\n",
        {"Иван", "Вера", "Мария"},
    )
    assert stranger.count("⚠") == 2, stranger
    # same_case_form must remain strictly case-only without diminutives
    assert not action_items.same_case_form("Машей", "Мария")
    assert not action_items.same_case_form("Димой", "Дмитрий")


# --- Area 3: Storage integrity ----------------------------------------------


def test_temporal_ledger_roundtrip_with_parentheses_in_superseded_by_and_text():
    """Parentheses inside wikilink target of superseded_by must not corrupt metadata on parse."""
    entry = tl.FactEntry(
        kind="decision",
        text="Используем схему v1 (временную)",
        valid_from="2026-08-01",
        recorded_at="2026-08-02",
        invalid_at="2026-10-12",
        superseded_by="Встречи/2026-10-12_Релиз (финал)",
        source="Встречи/2026-08-01_Старт (пилот)",
        status="superseded",
    )
    rendered = tl.format_entry(entry)
    parsed = tl.parse_ledger(rendered)
    assert len(parsed) == 1
    got = parsed[0]
    assert got.kind == "decision"
    assert got.status == "superseded"
    assert got.text == "Используем схему v1 (временную)"
    assert got.valid_from == "2026-08-01"
    assert got.recorded_at == "2026-08-02"
    assert got.invalid_at == "2026-10-12"
    assert got.superseded_by == "Встречи/2026-10-12_Релиз (финал)"
    assert got.source == "Встречи/2026-08-01_Старт (пилот)"


def test_bom_and_horizontal_rule_integrity_across_graph_parsers(tmp_path: pathlib.Path):
    """UTF-8 BOM must not blind owner_ledger, redirects, or graph_nodes; '----' is not frontmatter."""
    # 1. owner_ledger with leading BOM on first act line
    act = ol.OwnerAct("2026-12-20T10:00:00Z", "confirm", "f_0123456789abcdef", reason="ok")
    parsed = ol.parse_owner_ledger(BOM + ol.format_owner_act(act) + "\n")
    assert len(parsed.acts) == 1 and not parsed.errors
    assert parsed.acts[0].target_fact_id == "f_0123456789abcdef"

    # 2. redirects with leading BOM before frontmatter
    stub_with_bom = BOM + "---\ntags: [дубль-слит]\n---\n# Старое → [[Ядра/Новое]]\n"
    assert redirects.is_merged(stub_with_bom)
    assert redirects.is_redirect_stub(stub_with_bom)
    assert redirects.stub_target(stub_with_bom) == "Ядра/Новое.md"

    # 3. graph_nodes digest must not leak YAML status: when file has UTF-8 BOM
    g = tmp_path / "graph"
    _write(
        g / "Системы/Платформа.md",
        BOM + "---\nstatus: yaml_internal_flag\n---\n# Платформа\nСтатус: работает в проде\n",
    )
    idx = graph_nodes.NodeIndex(g, schema=CHAROITE)
    idx.refresh()
    hits = idx.lookup("Платформа", strict=False)
    assert len(hits) == 1
    digest = idx.digest(hits[0])
    assert any("работает в проде" in line for line in digest), digest
    assert all("yaml_internal_flag" not in line for line in digest), digest

    # 4. frontmatter.split must not treat Markdown horizontal rule '----' as YAML frontmatter
    hr_doc = "----\nkey: value\n---\nОбычный текст\n"
    fm, body = frontmatter.split(hr_doc)
    assert fm is None and body == hr_doc
    # And with_field on a '----' doc must prepend a real frontmatter block instead of skipping
    updated = frontmatter.with_field(hr_doc, "тема", "Тест")
    assert frontmatter.scalar_field(updated, "тема") == "Тест"
    assert "----\nkey: value" in updated


def test_parser_revision_rebuilds_without_modifying_old_cache(tmp_path, monkeypatch):
    graph = tmp_path / "graph"
    cache = tmp_path / "cache"
    note = _write(graph / "Встречи/2026-10-12_sync.md", "# Sync\n## Решения\n- Ship\n---\n")
    original = note.stat().st_mtime_ns
    with monkeypatch.context() as old:
        old.setattr(gp, "PARSER_VERSION", 0)
        old.setattr(gp, "_BULLET_ITEM_RE", re.compile(r"^[-*+](.+)$"))
        previous = gp.open_projection(graph, cache, schema=CHAROITE)
        assert len(previous.decisions()) == 2
    expected_legacy_sig = gp._schema_signature(graph, CHAROITE, True, include_parser=False)
    assert previous.db_path == cache / f"graph-{expected_legacy_sig}.sqlite"
    prior_bytes = previous.db_path.read_bytes()
    old_inode = (previous.db_path.lstat().st_dev, previous.db_path.lstat().st_ino)
    current = gp.open_projection(graph, cache, schema=CHAROITE)
    assert current.db_path != previous.db_path
    assert [d["text"] for d in current.decisions()] == ["Ship"]
    assert current.search_fts("Ship")
    assert previous.db_path.read_bytes() == prior_bytes
    assert note.stat().st_mtime_ns == original
    assert current.sync().unchanged == 1

    # Deleting the synthetic note and running sync_graph_caches clears the old cache safely in place
    note.unlink()
    synced = gp.sync_graph_caches(cache, graph, schemas=(CHAROITE,))
    assert synced == 2
    assert previous.db_path.exists()
    assert (previous.db_path.lstat().st_dev, previous.db_path.lstat().st_ino) == old_inode
    rel = note.relative_to(graph).as_posix()
    conn = sqlite3.connect(previous.db_path)
    try:
        for sql in (
            "SELECT COUNT(*) FROM files WHERE rel = ?",
            "SELECT COUNT(*) FROM facts WHERE rel = ?",
            "SELECT COUNT(*) FROM docs_fts WHERE rel = ?",
            "SELECT COUNT(*) FROM current_docs_fts WHERE rel = ?",
        ):
            assert conn.execute(sql, (rel,)).fetchone()[0] == 0
        assert conn.execute("SELECT value FROM meta WHERE key = 'schema_sig'").fetchone()[0] == expected_legacy_sig
    finally:
        conn.close()
    assert current.decisions() == []
    assert current.search_fts("Ship") == []


def test_alias_and_stem_require_all_qualified_directories(tmp_path):
    note = _write(tmp_path / "A/Common/Note.md", "---\naliases: [Alias]\n---\n# Note\n")
    resolver = graph_links.LinkResolver(tmp_path)
    for name in ("Note", "Alias"):
        assert resolver.resolve(f"B/Common/{name}") is None
        assert resolver.resolve(f"Common/{name}") == note
        assert resolver.resolve(f"a/common/{name}") == note
        assert resolver.resolve(name) == note


def test_commented_and_empty_frontmatter_preserve_redirects():
    for head in ("--- # metadata\r\naliases: [Alias]\r\n---\r\n", "---\n---\n"):
        text = head + "# Old → [[New]]\n"
        assert redirects.stub_target(BOM + text) == "New.md"
        updated = frontmatter.with_field(text, "kind", "node")
        assert frontmatter.scalar_field(updated, "kind") == "node"
        assert updated.endswith("# Old → [[New]]\n")
    assert frontmatter.aliases("--- # metadata\naliases: [Alias]\n---\n") == ["Alias"]
    assert frontmatter.with_field("---", "kind", "node") == "---"
