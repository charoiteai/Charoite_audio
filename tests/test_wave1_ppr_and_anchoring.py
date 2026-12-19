"""Tests for Wave 1: HippoRAG-2 Personalized PageRank, synonym edges, and live query anchoring."""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import brain  # noqa: E402
from charoite_graph import graph_search as gs  # noqa: E402
from charoite_graph import ppr  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _null_embedder() -> gs.Embedder:
    return gs.Embedder(run=lambda texts, timeout: [], model="test-bge")


def test_ppr_reaches_multihop_meeting_beyond_1hop(tmp_path: pathlib.Path):
    # 2-3 hop chain: Meeting1 -> [[SystemX]] -> Meeting2 (no direct query words in Meeting2)
    _write(tmp_path / "Люди/Иван.md", "# Иван\nВедёт [[Встречи/2026-10-01_старт]].\n")
    _write(tmp_path / "Системы/ПлатёжныйШлюз.md", "# ПлатёжныйШлюз\nЯдро оплаты.\n")
    _write(
        tmp_path / "Встречи/2026-10-01_старт.md",
        "# Встреча старт\n[[Люди/Иван]] запустил миграцию [[Системы/ПлатёжныйШлюз]].\n",
    )
    _write(
        tmp_path / "Встречи/2026-10-15_лимиты.md",
        "# Лимиты транзакций\nДля [[Системы/ПлатёжныйШлюз]] утвердили лимит 50000.\n",
    )

    idx = gs.GraphSearch(tmp_path, embedder=_null_embedder(), data_dir=None, schema=CHAROITE)
    idx.refresh(force=True)

    ranks = dict(idx.ppr_rank({"Люди/Иван.md": 1.0}, limit=10))
    assert "Встречи/2026-10-15_лимиты.md" in ranks
    assert ranks["Встречи/2026-10-15_лимиты.md"] > 0.0


def test_ppr_naturally_dampens_high_degree_hub():
    adj: dict[str, list[tuple[str, float]]] = {
        "seed": [("specific", 1.0), ("hub", 1.0)],
        "specific": [("seed", 1.0), ("target_specific", 1.0)],
        "target_specific": [("specific", 1.0)],
        "hub": [("seed", 1.0)] + [(f"noise_{i}", 1.0) for i in range(25)] + [("target_hub", 1.0)],
        "target_hub": [("hub", 1.0)],
    }
    for i in range(25):
        adj[f"noise_{i}"] = [("hub", 1.0)]

    ranks = ppr.personalized_pagerank(adj, {"seed": 1.0})
    assert ranks["target_specific"] > ranks["target_hub"] * 5.0


def test_ppr_synonym_edges_bridge_unlinked_nodes():
    class _FakeDoc:
        def __init__(self, path: str, rel: str, text: str, mtime: float = 1.0):
            self.path = path
            self.rel = rel
            self.text = text
            self.mtime = mtime
            self.stub_to = ""

    docs = [
        _FakeDoc("/g/Системы/Аутентификация.md", "Системы/Аутентификация.md", "# Аутентификация"),
        _FakeDoc("/g/Системы/Авторизация.md", "Системы/Авторизация.md", "# Авторизация [[Встречи/m2]]"),
        _FakeDoc("/g/Встречи/m2.md", "Встречи/m2.md", "Решили включить OAuth2 [[Системы/Авторизация]]"),
    ]
    by_name = {"системы/авторизация": docs[1], "встречи/m2": docs[2]}
    vectors = {
        "/g/Системы/Аутентификация.md": (1.0, [[0.99, 0.14, 0.0]]),
        "/g/Системы/Авторизация.md": (1.0, [[0.98, 0.19, 0.0]]),
    }

    adj = ppr.build_bipartite_graph(
        docs,
        resolve_live=lambda target: by_name.get(target),
        extract_targets=gs.wiki_targets,
        is_node=lambda rel: rel.startswith("Системы/"),
        vectors=vectors,
        synonym_threshold=0.82,
    )
    ranks = ppr.personalized_pagerank(adj, {"Системы/Аутентификация.md": 1.0})
    assert "Системы/Авторизация.md" in ranks
    assert "Встречи/m2.md" in ranks
    assert ranks["Встречи/m2.md"] > 0.0


def test_graph_search_with_ppr_discovers_two_hop_context(tmp_path: pathlib.Path):
    _write(tmp_path / "Ядра/КешПоиск.md", "# КешПоиск\nОбсуждали [[Встречи/2026-10-01_a]].\n")
    _write(tmp_path / "Встречи/2026-10-01_a.md", "# Встреча А\nКешПоиск связан с [[Системы/Индексатор]].\n")
    _write(tmp_path / "Системы/Индексатор.md", "# Индексатор\nОбслуживает индекс.\n")
    _write(tmp_path / "Встречи/2026-10-20_b.md", "# Итоги октября\nДля [[Системы/Индексатор]] выбран SQLite FTS5.\n")

    idx = gs.GraphSearch(tmp_path, embedder=_null_embedder(), data_dir=None, schema=CHAROITE)
    idx.refresh(force=True)

    res = idx.search("КешПоиск", limit=2, semantic=False, ppr=True)
    assert res.ready
    assert any("2026-10-20_b.md" in s for s in res.sources) or any("2026-10-01_a.md" in s for s in res.sources)
    assert len(res.sources) >= 2


def test_anchor_query_resolves_anaphora_and_ignores_neutral_speakers():
    anchored = brain.anchor_query(
        "Что мы решали по этому?",
        topic="Миграция платёжного шлюза",
        speakers=("Собеседник 1", "Мария", "Speaker 2", "Игорь"),
    )
    assert "Миграция платёжного шлюза" in anchored
    assert "этому" not in anchored
    # Short exact query without deictics must NOT be polluted by meeting topic
    assert brain.anchor_query("PostgreSQL", topic="Миграция платёжного шлюза", speakers=("Мария",)) == "PostgreSQL"
    assert brain.anchor_query("ЮPay комиссия", topic="Другая тема", speakers=("Игорь",)) == "ЮPay комиссия"
    # Deictic question without topic falls back to named speakers (excluding neutral labels)
    anchored_sp = brain.anchor_query(
        "Что мы решили по этому?",
        topic="",
        speakers=("Собеседник 1", "Мария", "Speaker 2", "Игорь"),
    )
    assert "Мария" in anchored_sp
    assert "Игорь" in anchored_sp
    assert "Собеседник" not in anchored_sp
    assert "Speaker" not in anchored_sp

    specific = "Какая комиссия утверждена у провайдера ЮPay по договору?"
    assert brain.anchor_query(specific, topic="Другая тема", speakers=("Мария",)) == specific
    # Uppercase acronym `IT` and verbs like «прошли» must NEVER trigger deictic anchoring
    assert brain.anchor_query("IT", topic="Миграция шлюза", speakers=("Мария",)) == "IT"
    assert brain.anchor_query("IT департамент бюджет", topic="Миграция шлюза", speakers=("Мария",)) == "IT департамент бюджет"
    assert brain.anchor_query("Как прошли тесты шлюза?", topic="Другая тема", speakers=("Мария",)) == "Как прошли тесты шлюза?"


def test_ppr_ignores_targets_outside_live_docs():
    from types import SimpleNamespace

    live = SimpleNamespace(rel="Встречи/2026-10-01.md", text="См. [[Архив/старое]] и [[Узел/A]]", stub_to="")
    node_a = SimpleNamespace(rel="Узел/A.md", text="Актуальный узел", stub_to="")
    archived = SimpleNamespace(rel="Архив/старое.md", text="Секрет архива", stub_to="")
    by_name = {"Архив/старое": archived, "Узел/A": node_a}
    adj = ppr.build_bipartite_graph(
        [live, node_a],
        lambda target: by_name.get(target),
        lambda text: [m.strip() for m in ("Архив/старое", "Узел/A") if m in text],
    )
    assert "Архив/старое.md" not in adj
    assert all(nbr != "Архив/старое.md" for nbrs in adj.values() for nbr, _ in nbrs)


def test_answer_search_uses_configured_ppr(tmp_path, monkeypatch):
    _write(tmp_path / "Meetings/2026-10-01.md", "# Indexer\nIndexer runs locally.\n")
    emb = _null_embedder()
    idx = gs.GraphSearch(tmp_path, embedder=emb, data_dir=None, schema=CHAROITE)
    idx.refresh(force=True)
    calls = []
    original = idx.search

    def search(query, **kw):
        calls.append(kw.get("ppr", False))
        return original(query, **kw)

    monkeypatch.setattr(idx, "search", search)
    monkeypatch.setattr(brain, "shared", lambda *a, **kw: idx)
    for enabled in (False, True):
        brain.search(brain.ANSWER, "Indexer", cfg={"sufler": {"graph_ppr": enabled}}, embedder=emb)
    assert calls == [False, True]


def test_anchor_reads_speakers_only_for_unresolved_references():
    reads = []

    def speakers():
        reads.append(True)
        return ("Alex",)

    assert brain.anchor_query("PostgreSQL", speakers=speakers) == "PostgreSQL"
    assert "Storage" in brain.anchor_query("What about this?", topic="Storage", speakers=speakers)
    assert not reads
    assert "Alex" in brain.anchor_query("What about this?", speakers=speakers)
    assert reads == [True]
