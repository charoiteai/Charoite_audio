"""Regression tests for Long-Term Memory P0 fixes (CM-01 .. CM-04).

Covers:
- CM-01: Projection SQLite cache purging in `forget_meeting.py` (`graph_projection` + `voice_cache`)
  and stale older-version `graph-*.sqlite` cleanup in `open_projection`.
- CM-02: Strictly structural supersession detection in `GraphProjection` (no prose false positives).
- CM-03: Metadata-clean `_stems()` and entity-bucketed conflict pair prioritization in
  `temporal_ledger.find_decision_conflicts`, plus `proactive_shadow.py` passing NLI conflicts.
- CM-04: Line-level `current_docs_fts` for `search_fts(require_current_primary=True)` and
  Russian morphology stem fallback in `GraphProjection.search_fts`.
"""
from __future__ import annotations

import pathlib
import sqlite3
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from charoite_schema import CHAROITE  # noqa: E402
from charoite_graph import (  # noqa: E402
    graph_projection as gp,
    owner_ledger,
    temporal_ledger,
)
import forget_meeting  # noqa: E402


def _write(path: pathlib.Path, content: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# CM-02: Structural-only supersession (no prose regex false positives)
# ---------------------------------------------------------------------------
def test_prose_superseded_words_keep_active_decisions_active(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    _write(
        g / "Встречи" / "2026-03-09_1100_Совместимость.md",
        "---\ndate: 2026-03-09\n---\n# Совместимость\n\n## Решено\n"
        "- [decision] Поддержка старого формата сохраняется: автоматическое удаление устаревших полей отменено до версии 2.0. (valid_from: 2026-03-09)\n"
        "- [decision] Устаревшее API v1 заменено на v2 с обратной совместимостью. (valid_from: 2026-03-09)\n"
        "- [decision] Автосписание отменено для бесплатных пользователей. (valid_from: 2026-03-09)\n"
        "- [decision] ~~Полностью зачёркнутое старое решение~~ (valid_from: 2026-01-10)\n"
        "- [decision] Прежний лимит (valid_from: 2026-01-10, superseded_by: [[Встречи/2026-03-09_1100_Совместимость]])\n"
        "- [decision] Прежний регламент (valid_from: 2026-01-10, invalid_at: 2026-02-01)\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)
    decs = proj.decisions(status="all", include_archive=False, limit=20)
    by_prefix = {d["text"][:25]: d["status"] for d in decs}

    assert by_prefix["Поддержка старого формата"] == "active"
    assert by_prefix["Устаревшее API v1 заменен"] == "active"
    assert by_prefix["Автосписание отменено для"] == "active"
    assert by_prefix["~~Полностью зачёркнутое с"] == "superseded"
    assert by_prefix["Прежний лимит (valid_from"] == "superseded"
    assert by_prefix["Прежний регламент (valid_"] == "superseded"


# ---------------------------------------------------------------------------
# CM-04: Line-level require_current_primary + Russian FTS5 stem fallback
# ---------------------------------------------------------------------------
def test_require_current_primary_keeps_active_facts_in_meetings_with_closed_tasks(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    _write(
        g / "Встречи" / "2026-01-06_1100_Индекс.md",
        "---\ndate: 2026-01-06\n---\n# Архитектура индекса\n\n"
        "## Факты и наблюдения\n"
        "- [fact] Участник А предложил гибрид BM25 и триграммы. (valid_from: 2026-01-06)\n\n"
        "## Решено\n"
        "- [decision] Выбран движок КварцДБ для хранения. (valid_from: 2026-01-06)\n\n"
        "## Поручения\n"
        "- [x] Подготовить эталонный корпус документов.\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)

    # Closed checkbox [x] must NOT hide active facts/decisions in the same meeting
    hits_active = proj.search_fts("гибрид триграммы", require_current_primary=True)
    assert len(hits_active) == 1
    assert "Индекс.md" in hits_active[0]["rel"]
    # Closed checkbox line itself is excluded from current_docs_fts
    assert proj.search_fts("эталонный корпус", require_current_primary=True) == []
    assert len(proj.search_fts("эталонный корпус", require_current_primary=False)) == 1

    # Owner rejecting one decision hides ONLY that decision, NOT the active fact in the same meeting
    dec = next(d for d in proj.decisions() if "КварцДБ" in d["text"])
    proj.apply_owner_act(owner_ledger.OwnerAct(
        acted_at="2026-01-08T10:00:00Z",
        action="reject",
        target_fact_id=dec["fact_id"],
        reason="Отклонено",
    ))
    assert proj.search_fts("КварцДБ", require_current_primary=True) == []
    assert len(proj.search_fts("КварцДБ", require_current_primary=False)) == 1
    assert len(proj.search_fts("гибрид триграммы", require_current_primary=True)) == 1


def test_search_fts_russian_morphology_stem_fallback_and_long_note_snippet(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    padding = " ".join(f"вводный абзац номер {i} с обычным описанием хода обсуждения." for i in range(1, 20))
    _write(
        g / "Встречи" / "2026-02-22_1400_Оценка.md",
        f"---\ndate: 2026-02-22\n---\n# Оценка архива\n\n{padding}\n\n"
        "- [fact] Отказ от переезда экономит 420 тысяч рублей.\n"
        "- [fact] На пилотной когорте конверсия триала достигла 7.8 процента.\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)

    # Inflected Russian queries fail under raw unicode61 exact match, must succeed via stem fallback
    # AND snippet must center on the matched tail fact (not the first 240 chars of padding!).
    hits_econ = proj.search_fts("экономию переезда")
    assert len(hits_econ) == 1
    assert "420 тысяч" in hits_econ[0]["snippet"]
    hits_conv = proj.search_fts("конверсию триала", require_current_primary=True)
    assert len(hits_conv) == 1
    assert "7.8" in hits_conv[0]["snippet"]


def test_record_nli_conflict_syncs_current_docs_fts_on_dispute_toggle(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    _write(
        g / "Встречи" / "2026-02-01_1000_Протокол1.md",
        "---\ndate: 2026-02-01\n---\n# Протокол 1\n\n"
        "## Решено\n- [decision] Используем протокол КварцREST для обмена.\n"
        "## Факты и наблюдения\n- [fact] Измеренная задержка составила 12 мс.\n",
    )
    _write(
        g / "Встречи" / "2026-02-10_1000_Протокол2.md",
        "---\ndate: 2026-02-10\n---\n# Протокол 2\n\n"
        "## Решено\n- [decision] Отказываемся от КварцREST в пользу gRPC.\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)
    decs = proj.decisions(status="active", include_archive=False, limit=10)
    old_dec = next(d for d in decs if "Используем протокол КварцREST" in d["text"])
    new_dec = next(d for d in decs if "Отказываемся от КварцREST" in d["text"])

    assert any("Протокол1.md" in r["rel"] for r in proj.search_fts("КварцREST", require_current_primary=True))

    # mark_disputed=True must immediately remove old_dec line from current_docs_fts while keeping active facts
    assert proj.record_nli_conflict(old_dec["fact_id"], new_dec["fact_id"], 0.92, mark_disputed=True) is True
    assert not any("Протокол1.md" in r["rel"] for r in proj.search_fts("КварцREST", require_current_primary=True))
    assert any("Протокол1.md" in r["rel"] for r in proj.search_fts("задержка 12 мс", require_current_primary=True))

    # mark_disputed=False must restore old_dec line back into current_docs_fts
    assert proj.record_nli_conflict(old_dec["fact_id"], new_dec["fact_id"], 0.92, mark_disputed=False) is True
    assert any("Протокол1.md" in r["rel"] for r in proj.search_fts("КварцREST", require_current_primary=True))


# ---------------------------------------------------------------------------
# CM-03: Metadata-clean _stems() and entity-bucketed conflict prioritization
# ---------------------------------------------------------------------------
def test_stems_strip_metadata_and_find_conflicts_without_max_pairs_starvation(tmp_path: pathlib.Path) -> None:
    stems = temporal_ledger._stems(
        "Используем Redis Streams. (valid_from: 2026-01-07, recorded_at: 2026-01-08) [[Системы/Очередь]]"
    )
    assert "2026" not in stems
    assert "valid" not in stems
    assert "from" not in stems
    assert "систем" not in stems
    assert "redi" in stems and "stream" in stems

    g = tmp_path / "vault"
    # Create 12 unrelated active decisions sharing (valid_from: 2026-01-..) and [[Системы/...]]
    # so naive O(N^2) with metadata overlap would burn max_pairs=10 before reaching the real conflict.
    for i in range(1, 13):
        _write(
            g / "Встречи" / f"2026-01-{i+10:02d}_1000_Тема{i}.md",
            f"---\ndate: 2026-01-{i+10:02d}\nсистема: \"[[Системы/Модуль{i}]]\"\n---\n# Тема {i}\n\n"
            f"## Решено\n- [decision] Утвердили параметр альфа{i} для модуля{i}. (valid_from: 2026-01-{i+10:02d}) [[Системы/Модуль{i}]]\n",
        )
    # Add a paraphrased conflict (0 shared content stems!) linked via shared system entity
    _write(
        g / "Встречи" / "2026-01-06_1100_Индекс1.md",
        "---\ndate: 2026-01-06\nсистема: \"[[Системы/Индекс Поиска]]\"\n---\n# Индекс 1\n\n"
        "## Решено\n- [decision] Выбираем SQLite FTS5 для хранения. (valid_from: 2026-01-06) [[Системы/Индекс Поиска]]\n",
    )
    _write(
        g / "Встречи" / "2026-01-25_1100_Индекс2.md",
        "---\ndate: 2026-01-25\nсистема: \"[[Системы/Индекс Поиска]]\"\n---\n# Индекс 2\n\n"
        "## Решено\n- [decision] Внедряем сегментированный Tantivy-движок вместо встроенной таблицы. (valid_from: 2026-01-25) [[Системы/Индекс Поиска]]\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE)

    def _scorer(a: str, b: str) -> float:
        lo = (a + " " + b).lower()
        return 0.92 if ("sqlite" in lo and "tantivy" in lo) else 0.05

    conflicts = temporal_ledger.find_decision_conflicts(
        proj, contradict_scorer=_scorer, max_pairs=5, scan_limit=30,
    )
    assert len(conflicts) == 1
    pair_txt = (conflicts[0].old_entry.text + " " + conflicts[0].new_entry.text).lower()
    assert "sqlite" in pair_txt and "tantivy" in pair_txt


# ---------------------------------------------------------------------------
# CM-01: Projection cache lifecycle and forget_meeting SQLite cleanup
# ---------------------------------------------------------------------------
def test_purge_graph_caches_and_open_projection_stale_version_cleanup(tmp_path: pathlib.Path) -> None:
    g = tmp_path / "vault"
    other = tmp_path / "other_vault"
    _write(g / "Встречи" / "2026-01-10_1000_Секрет.md", "# Секрет\n\nСекретный факт.\n")
    _write(other / "Встречи" / "2026-01-10_1000_Другое.md", "# Другое\n\nЧужой граф.\n")

    cache = tmp_path / "cache"
    cache.mkdir()
    # Create an unrelated foreign sqlite file that must NEVER be touched
    foreign = cache / "unrelated.sqlite"
    conn = sqlite3.connect(foreign)
    conn.execute("CREATE TABLE keep_me (x INT)")
    conn.commit()
    conn.close()

    # Simulate an orphaned legacy v2 projection cache for `g`
    old_sig = gp._schema_signature(g, CHAROITE, True, version=2)
    old_db = cache / f"graph-{old_sig}.sqlite"
    conn = sqlite3.connect(old_db)
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    conn.execute("INSERT INTO meta VALUES ('schema_sig', ?)", (old_sig,))
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()

    # Opening current-version projection automatically prunes older-version cache for the same graph
    proj_g = gp.open_projection(g, cache, schema=CHAROITE)
    proj_other = gp.open_projection(other, cache, schema=CHAROITE)
    assert not old_db.exists()
    assert proj_g.db_path.exists()
    assert proj_other.db_path.exists()
    assert foreign.exists()

    # Purging `g` removes ONLY `g`'s cache, preserving `other` and `foreign`
    removed = gp.purge_graph_caches(cache, g, schemas=(CHAROITE, gp.PLAIN))
    assert removed == 1
    assert not proj_g.db_path.exists()
    assert proj_other.db_path.exists()
    assert foreign.exists()


def test_forget_meeting_apply_purges_projection_and_voice_caches_without_dossier_dir(tmp_path: pathlib.Path) -> None:
    data_root = tmp_path / "charoite_data"
    graph = tmp_path / "vault_no_dossier"
    note = _write(graph / "Встречи" / "2026-07-15_1400_Секрет.md", "# Секрет\n\nОчень приватный текст.\n")
    lock_dir = tmp_path / "locks" / "g1"
    lock_dir.mkdir(parents=True)

    # Warm BOTH shared graph_projection cache AND voice_cache for this graph
    shared_cache = data_root / "data" / "graph_projection"
    voice_cache = data_root / "data" / "voice_cache"
    p_shared = gp.open_projection(graph, shared_cache, schema=CHAROITE)
    p_voice = gp.open_projection(graph, voice_cache, schema=CHAROITE)
    assert p_shared.search_fts("приватный")
    assert p_voice.search_fts("приватный")
    assert not (graph / CHAROITE.dossier_dir).exists()

    plan = forget_meeting.Plan(
        stamp="2026-07-15_1400",
        delete=[note],
        lock_dirs={lock_dir: graph},
        graph_scope={graph},
        data_root=data_root,
    )
    ok = forget_meeting.apply(plan, yes=True)
    assert ok is True
    assert not note.exists()
    assert not p_shared.db_path.exists()
    assert not p_voice.db_path.exists()


def test_forget_meeting_cache_purge_error_is_fail_visible(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data_root = tmp_path / "charoite_data"
    graph = tmp_path / "vault_err"
    note = _write(graph / "Встречи" / "2026-07-15_1400_Секрет.md", "# Секрет\n\nТекст.\n")
    lock_dir = tmp_path / "locks" / "g2"
    lock_dir.mkdir(parents=True)

    def _boom(*_a, **_kw):
        raise OSError("cache locked")

    monkeypatch.setattr(gp, "purge_graph_caches", _boom)
    plan = forget_meeting.Plan(
        stamp="2026-07-15_1400",
        delete=[note],
        lock_dirs={lock_dir: graph},
        graph_scope={graph},
        data_root=data_root,
    )
    ok = forget_meeting.apply(plan, yes=True)
    assert ok is True
    assert plan.refused is True
    assert any("кэш проекции не очищен" in line for line in plan.check)


def test_proactive_shadow_curiosity_forwards_nli_conflicts(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import proactive_shadow

    data_root = tmp_path / "data_root"
    graph = tmp_path / "vault"
    _write(
        graph / "Встречи" / "2026-01-06_1100_Индекс1.md",
        "---\ndate: 2026-01-06\nсистема: \"[[Системы/Индекс]]\"\n---\n# Индекс 1\n\n"
        "## Решено\n- [decision] Используем SQLite FTS5. (valid_from: 2026-01-06) [[Системы/Индекс]]\n",
    )
    _write(
        graph / "Встречи" / "2026-01-25_1100_Индекс2.md",
        "---\ndate: 2026-01-25\nсистема: \"[[Системы/Индекс]]\"\n---\n# Индекс 2\n\n"
        "## Решено\n- [decision] Переходим на Tantivy вместо встроенной таблицы. (valid_from: 2026-01-25) [[Системы/Индекс]]\n",
    )

    monkeypatch.setattr(proactive_shadow, "name_data_root_or_exit", lambda *_a, **_kw: data_root)
    monkeypatch.setattr(proactive_shadow.graphs, "data_root", lambda: data_root)
    monkeypatch.setattr(proactive_shadow.nli, "is_available", lambda: True)
    monkeypatch.setattr(proactive_shadow.nli, "contradict_prob", lambda a, b: 0.92)

    captured: dict[str, object] = {}
    orig_curiosity = proactive_shadow.proactive.curiosity_questions

    def _spy(*args, **kwargs):
        captured["conflicts"] = list(kwargs.get("conflicts", ()))
        return orig_curiosity(*args, **kwargs)

    monkeypatch.setattr(proactive_shadow.proactive, "curiosity_questions", _spy)
    rc = proactive_shadow.main(["curiosity", "--graph", str(graph), "--json"])
    assert rc == 0
    assert len(captured.get("conflicts", [])) == 1
