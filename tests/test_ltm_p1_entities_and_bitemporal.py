"""Regression tests for Long-Term Memory P1 fixes (CM-05 .. CM-08).

Covers:
- CM-05: `frontmatter.parse_once()`, unquoted YAML `[[wikilink]]` support in scalar/list
  fields, and parsing Markdown outside `BEGIN IMMEDIATE` in `GraphProjection.sync()`.
- CM-06: Unified `redirects.stub_info()` merged stub detection (`is_merged` + `stub_to`),
  `file_aliases`, cardinality-safe `_resolve_file()` (no silent homonym pick) + `search_nodes()`,
  exact canonical `person` matching in `open_loops()` (no role-qualifier leakage),
  separate `fact_limit` in `node_card()`, and unified parenthetical role disambiguator and
  full-name matching in `action_items.flag_outsiders()` and `Transcript.participants()`.
- CM-07: Bi-temporal columns (`recorded_at`, `invalid_at`, `due_date`) and native `as_of`
  cutoff across `GraphProjection`, `GraphSearch.search()`, and MCP read-only tools.
- CM-08: Architecture documentation and synthetic regression coverage.
"""
from __future__ import annotations

import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from action_items import OUTSIDER_MARK, flag_outsiders, participants_of, participants_set  # noqa: E402
from charoite_graph import frontmatter, graph_projection as gp, owner_ledger  # noqa: E402
from charoite_graph.graph_search import GraphSearch  # noqa: E402
from charoite_graph.model_seam import Embedder  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
import mcp_server  # noqa: E402
import transcript as tr_mod  # noqa: E402


def _write(path: pathlib.Path, content: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# CM-05: frontmatter.parse_once + unquoted YAML [[wikilinks]] + fast sync
# ---------------------------------------------------------------------------
def test_frontmatter_parse_once_and_unquoted_wikilinks(tmp_path: pathlib.Path) -> None:
    text = (
        "\ufeff---\n"
        "date: 2026-02-10\n"
        "ответственный: [[Люди/Мария]]\n"
        "участники:\n"
        "  - [[Люди/Мария]]\n"
        "  - [[Люди/Иван]]\n"
        "aliases:\n"
        "  - Главный шлюз\n"
        "---\n"
        "# Шлюз\n\nТекст заметки.\n"
    )
    pfm = frontmatter.parse_once(text, "test.md")
    assert pfm.scalar_field("date") == "2026-02-10"
    assert pfm.scalar_field("ответственный") == "[[Люди/Мария]]"
    assert pfm.list_field("участники") == ["[[Люди/Мария]]", "[[Люди/Иван]]"]
    assert pfm.list_field("aliases") == ["Главный шлюз"]
    assert frontmatter.list_field(text, "участники") == ["[[Люди/Мария]]", "[[Люди/Иван]]"]

    g = tmp_path / "vault"
    _write(g / "Системы" / "Шлюз.md", text)
    _write(g / "Люди" / "Мария.md", "# Мария\n")
    _write(g / "Люди" / "Иван.md", "# Иван\n")
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)
    card = proj.node_card("Главный шлюз")
    assert card is not None
    assert card["rel"] == "Системы/Шлюз.md"
    out_targets = {(e["rel_type"], e["dst_key"]) for e in card["outgoing"]}
    assert ("owns", "люди/мария") in out_targets
    assert ("participant", "люди/мария") in out_targets
    assert ("participant", "люди/иван") in out_targets


def test_sync_parses_100_files_quickly_and_preserves_consistency(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    for i in range(1, 101):
        _write(
            g / "Встречи" / f"2026-01-{(i % 28) + 1:02d}_{1000 + i:04d}_Тема{i}.md",
            f"---\ndate: 2026-01-{(i % 28) + 1:02d}\nучастники:\n  - [[Люди/Мария]]\n"
            f"система: [[Системы/Модуль{i % 5}]]\n---\n# Тема {i}\n\n"
            f"- [decision] Решение {i} (valid_from: 2026-01-{(i % 28) + 1:02d})\n",
        )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)
    assert proj.stats()["files"] == 100
    assert proj.stats()["decisions"] == 100


# ---------------------------------------------------------------------------
# CM-06: Unified stubs, aliases, cardinality-safe homonyms, person match, fact_limit
# ---------------------------------------------------------------------------
def test_unified_stubs_homonym_safety_person_qualifier_and_fact_limit(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    # Rich merged stub format recognized by redirects.stub_info (not just bare `# X -> [[Y]]`)
    _write(
        g / "Люди" / "Участник Старый.md",
        "# Участник Старый\n\n➡️ **Сведено в [[Люди/Участник Канон]]** — ревизией.\n",
    )
    _write(
        g / "Люди" / "Участник Канон.md",
        "---\naliases:\n  - Канонический Псевдоним\n---\n# Участник Канон\nАрхитектор.\n",
    )
    # Two homonym people: qualified and unqualified
    _write(g / "Люди" / "Участник Один.md", "# Участник Один\nБэкенд.\n")
    _write(g / "Люди" / "Участник Один (дизайн).md", "# Участник Один (дизайн)\nДизайн.\n")
    # Meeting with tasks for both homonyms + many facts for fact_limit test
    many_facts = "\n".join(f"- [fact] Наблюдение номер {i}. (valid_from: 2026-02-01)" for i in range(1, 15))
    _write(
        g / "Встречи" / "2026-02-01_1000_Разбор.md",
        "---\ndate: 2026-02-01\n---\n# Разбор\n\n"
        "## Поручения\n"
        "- [ ] Подготовить схему API — [[Люди/Участник Один]] (due: 2026-02-10)\n"
        "- [ ] Подготовить макеты экрана — [[Люди/Участник Один (дизайн)]] (due: 2026-02-12)\n\n"
        f"## Факты\n{many_facts}\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)

    # Merged stub is excluded from node_card and search_fts
    assert proj.node_card("Участник Старый") is None
    assert proj.search_fts("Участник Старый") == []
    # Alias lookup resolves unique canonical node
    card_canon = proj.node_card("Канонический Псевдоним")
    assert card_canon is not None and card_canon["rel"] == "Люди/Участник Канон.md"

    # Ambiguous partial query must NOT silently pick one of two homonyms; search_nodes lists both
    assert proj.node_card("Участник Од") is None
    found_nodes = proj.search_nodes("Участник Один")
    assert {n["rel"] for n in found_nodes} == {"Люди/Участник Один.md", "Люди/Участник Один (дизайн).md"}
    # Exact lookup still resolves each homonym unambiguously
    assert proj.node_card("Участник Один")["rel"] == "Люди/Участник Один.md"
    assert proj.node_card("Участник Один (дизайн)")["rel"] == "Люди/Участник Один (дизайн).md"

    # Canonical person matching in open_loops: unqualified person must NOT leak qualified namesake's tasks
    loops_plain = proj.open_loops(person="Участник Один")
    assert len(loops_plain) == 1
    assert "схему API" in loops_plain[0]["text"]
    assert loops_plain[0]["due_date"] == "2026-02-10"
    loops_design = proj.open_loops(person="Участник Один (дизайн)")
    assert len(loops_design) == 1
    assert "макеты экрана" in loops_design[0]["text"]

    # Separate fact_limit in node_card without inflating edge_limit
    card_small_edges = proj.node_card("Встречи/2026-02-01_1000_Разбор.md", edge_limit=2, fact_limit=20)
    assert card_small_edges is not None
    assert len(card_small_edges["outgoing"]) <= 2
    assert len(card_small_edges["facts"]) >= 16


# ---------------------------------------------------------------------------
# CM-07: Unified participant qualifier & surname matching in action_items + Transcript
# ---------------------------------------------------------------------------
def test_flag_outsiders_respects_parenthetical_role_and_surname_homonyms(tmp_path: pathlib.Path) -> None:
    speech = (
        "# Встреча 2026-02-05_1100 — Обсуждение\n"
        "Участники (звучали в разговоре): Иван Тест, Мария Тест\n\n"
        "**Иван Тест** [11:00]:\nНачинаем.\n"
    )
    parts = participants_of(speech, owner="Владелец Тестов")
    minutes = (
        "## Поручения\n"
        "- [ ] **Иван Тест** — настроить сервер\n"
        "- [ ] **Иван Тест (дизайн)** — прислать макеты\n"
        "- [ ] **Иван Другой** — проверить договор\n"
    )
    flagged = flag_outsiders(minutes, parts)
    assert "- [ ] **Иван Тест** — настроить сервер" in flagged
    assert f"{OUTSIDER_MARK} (Иван Тест (дизайн))" in flagged
    assert f"{OUTSIDER_MARK} (Иван Другой)" in flagged

    # Transcript.participants() matches participants_of() with role qualifiers preserved
    tpath = tmp_path / "meeting.md"
    tr = tr_mod.Transcript(tpath)
    tr.set_participants(["Иван Тест (бэкенд)", "Мария Тест"])
    tr.add("Иван Тест (бэкенд)", "Привет.")
    live_parts = participants_set(tr.participants(), owner="Владелец Тестов")
    out_live = flag_outsiders(
        "## Поручения\n"
        "- [ ] **Иван Тест (бэкенд)** — задача 1\n"
        "- [ ] **Иван Тест (дизайн)** — задача 2\n",
        live_parts,
    )
    assert "- [ ] **Иван Тест (бэкенд)** — задача 1" in out_live
    assert f"{OUTSIDER_MARK} (Иван Тест (дизайн))" in out_live


# ---------------------------------------------------------------------------
# CM-08: Native bi-temporal as_of across GraphProjection, GraphSearch, and MCP
# ---------------------------------------------------------------------------
def test_bitemporal_as_of_blocks_future_leaks_and_reconstructs_historical_status(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    g = tmp_path / "vault"
    _write(
        g / "Встречи" / "2026-01-10_1000_Выбор.md",
        "---\ndate: 2026-01-10\n---\n# Выбор\n\n## Решено\n"
        "- [decision] Используем БД Топаз для сервиса. (valid_from: 2026-01-10, superseded_by: [[Встречи/2026-02-20_1000_Смена]])\n"
        "- [decision] Лимит тарифа 100 запросов. (valid_from: 2026-01-10, invalid_at: 2026-02-15)\n\n"
        "## Поручения\n"
        "- [ ] Сделать аудит Топаз @Мария (valid_from: 2026-01-10, due_date: 2026-01-20)\n",
    )
    _write(
        g / "Встречи" / "2026-02-20_1000_Смена.md",
        "---\ndate: 2026-02-20\n---\n# Смена\n\n## Решено\n"
        "- [decision] Мигрируем с Топаз на движок Рубин. (valid_from: 2026-02-20)\n",
    )
    _write(
        g / "Досье" / "Топаз.md",
        "---\ntype: досье\nтема: Топаз\nсобрано: 2026-03-01\n---\n# Досье: Топаз\n\n"
        "## Сейчас\n- Перешли на Рубин 2026-02-20.\n",
    )

    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)
    # Close the open loop on 2026-02-05 via owner ledger (AFTER 2026-01-25!)
    loop = proj.open_loops(status="open")[0]
    proj.apply_owner_act(owner_ledger.OwnerAct(
        acted_at="2026-02-05T12:00:00Z",
        action="close_loop",
        target_fact_id=loop["fact_id"],
        reason="Выполнено в феврале",
    ))

    # Current state (no as_of): Топаз & Лимит are superseded, Рубин is active, loop is closed
    cur_active = proj.decisions(status="active", include_archive=False)
    assert any("Рубин" in d["text"] for d in cur_active)
    assert not any("БД Топаз" in d["text"] for d in cur_active)
    assert proj.open_loops(status="open") == []

    # Historical state as_of=2026-01-25: ZERO future leaks (no Рубин, no March dossier),
    # Топаз & Лимит are STILL active, and the loop closed on Feb 5 is STILL open!
    past_active = proj.decisions(status="active", include_archive=False, as_of="2026-01-25")
    assert len(past_active) == 2
    assert all("Рубин" not in d["text"] for d in past_active)
    assert any("БД Топаз" in d["text"] for d in past_active)
    assert any("Лимит тарифа" in d["text"] for d in past_active)
    past_loops = proj.open_loops(status="open", as_of="2026-01-25")
    assert len(past_loops) == 1 and "аудит Топаз" in past_loops[0]["text"]
    assert proj.search_fts("Рубин", as_of="2026-01-25") == []

    # GraphSearch.search(..., as_of="2026-01-25") also blocks future meetings & future dossiers
    gs = GraphSearch(g, schema=CHAROITE, embedder=Embedder(None, "test-model", refused="test"), data_dir=None)
    gs.refresh(force=True)
    res_past = gs.search("Рубин", semantic=False, as_of="2026-01-25")
    assert res_past.empty and not res_past.sources
    res_now = gs.search("Рубин", semantic=False)
    assert not res_now.empty and "Рубин" in res_now.fragments

    # MCP read-only tools forward `as_of` cleanly
    data_root = tmp_path / "mcp_root"
    (data_root / "data").mkdir(parents=True)
    monkeypatch.setattr(mcp_server, "_cfg", lambda: {})
    monkeypatch.setattr(mcp_server.graphs, "graph_dir", lambda _c: g)
    monkeypatch.setattr(mcp_server.graphs, "data_root", lambda: data_root)
    tl_past = mcp_server.sufler_timeline(as_of="2026-01-25")
    assert "Рубин" not in tl_past
    assert "БД Топаз" in tl_past
    loops_mcp = mcp_server.sufler_open_loops(as_of="2026-01-25")
    assert "аудит Топаз" in loops_mcp
    with pytest.raises(mcp_server.ToolError):
        mcp_server.sufler_timeline(as_of="not-a-date")
    with pytest.raises(mcp_server.ToolError):
        mcp_server.sufler_timeline(as_of="2026-02-30")
    with pytest.raises(mcp_server.ToolError):
        mcp_server.sufler_timeline(as_of="2026-01-25junk")
    with pytest.raises(ValueError, match="invalid as_of"):
        proj.decisions(as_of="2026-02-30")
    with pytest.raises(ValueError, match="invalid as_of"):
        gs.search("Топаз", semantic=False, as_of="2026-01-25junk")


def test_pro_review_regressions_owner_homonym_person_meta_undated_dossier_and_future_lines(
    tmp_path: pathlib.Path,
) -> None:
    # 1. Owner homonym: multi-word outsider sharing owner's first name must NOT bypass via owner forms
    pset = participants_set(["Участник Б"], owner="Участник Один")
    flagged = flag_outsiders("## Поручения\n- [ ] **Участник Другой** — выполнить задачу\n", pset)
    assert OUTSIDER_MARK in flagged
    kept_owner_full = flag_outsiders("## Поручения\n- [ ] **Участник Один** — выполнить задачу\n", pset)
    assert OUTSIDER_MARK not in kept_owner_full

    # 2. _person_matches: metadata parentheticals `(due: ...)` must match, while qualified wikilink
    # must NOT leak into a first-name-only query
    g = tmp_path / "vault"
    _write(
        g / "Встречи" / "2026-01-12_1000_Разбор.md",
        "# Разбор\n\n"
        "- [ ] Схема API — Сотрудник Первый (due: 2026-02-10)\n"
        "- [ ] Макеты — [[Люди/Сотрудник Первый (дизайн)]] @ОтделДизайна\n",
    )
    # 3. Undated dossier + undated person note containing a future-dated line
    _write(
        g / "Досье" / "Кварц.md",
        "# Досье Кварц\n\n## Сейчас\n- [fact] Будущая сводка по [[Люди/Сотрудник Первый]]\n",
    )
    _write(
        g / "Люди" / "Сотрудник Первый.md",
        "# Сотрудник Первый\n\n"
        "- 2026-01-10: Старое дело по Кварц.\n"
        "- 2026-03-20: Будущийсекрет по Кварц.\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)

    loops_full = proj.open_loops(person="Сотрудник Первый", status="open")
    assert len(loops_full) == 1 and "Схема API" in loops_full[0]["text"]
    loops_first = proj.open_loops(person="Сотрудник", status="open")
    assert len(loops_first) == 1 and "Схема API" in loops_first[0]["text"]

    # Undated dossier is excluded from node_card and typed_neighbors when as_of is set
    assert proj.node_card("Досье/Кварц.md", as_of="2026-02-01") is None
    card_person = proj.node_card("Люди/Сотрудник Первый.md", as_of="2026-02-01")
    assert card_person is not None
    assert all("Досье/Кварц.md" != e["src_rel"] for e in card_person["incoming"])
    neigh = proj.typed_neighbors("Люди/Сотрудник Первый.md", as_of="2026-02-01")
    assert all(n["rel"] != "Досье/Кварц.md" for n in neigh)
    assert proj.typed_neighbors("Досье/Кварц.md", as_of="2026-02-01") == []

    # Undated person note with future line must not leak rel into GraphSearch.sources
    gs = GraphSearch(g, schema=CHAROITE, embedder=Embedder(None, "test-model", refused="test"), data_dir=None)
    gs.refresh(force=True)
    res_future_term = gs.search("Будущийсекрет", semantic=False, as_of="2026-02-01")
    assert res_future_term.empty and not res_future_term.sources
    res_past_term = gs.search("Старое дело", semantic=False, as_of="2026-02-01")
    assert not res_past_term.empty and "Будущийсекрет" not in res_past_term.fragments
