"""Tests for Wave 5b: Patterns & Lessons engine, CLI read-only patterns, and Pro hardening fixes."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import pathlib
import sys
from unittest import mock

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from charoite_graph import dossier_compaction as dc  # noqa: E402
from charoite_graph import graph_projection as gp  # noqa: E402
from charoite_graph import owner_ledger as ol  # noqa: E402
from charoite_graph import owner_profile as op  # noqa: E402
from charoite_graph import patterns as pt  # noqa: E402
from charoite_graph import proactive_ops as po  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
import morning_brief  # noqa: E402
import proactive_shadow  # noqa: E402


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _snapshot_tree(root: pathlib.Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _build_rich_graph(tmp_path: pathlib.Path) -> tuple[pathlib.Path, gp.GraphProjection]:
    g = tmp_path / "vault"
    # 3 independent meetings with recurring blocker + chronic open loop for [[Ядра/Шлюз]] (span 20 days)
    _write(
        g / "Встречи/2026-10-01_шлюз_старт.md",
        "# Шлюз — старт\n\n"
        "## Решения\n"
        "- [valid_from: 2026-10-01] [superseded_by: 2026-10-12] Внедряем [[Ядра/Компас]] по схеме REST\n"
        "- [valid_from: 2026-10-01] [superseded_by: 2026-10-12] Одинаковое старое решение по [[Ядра/Мост]]\n\n"
        "## Открыто\n"
        "- [ ] [valid_from: 2026-10-01] Закрыть стенд нагрузочного теста [[Ядра/Шлюз]] @Анна\n"
        "- [ ] [valid_from: 2026-10-01] Согласовать короткий вопрос [[Ядра/Фонарь]] @Коллега\n\n"
        "## Блокеры\n"
        "- [valid_from: 2026-10-01] Нет сертификатов TLS для [[Ядра/Шлюз]]\n"
        "- [valid_from: 2026-10-01] Релиз задача вопрос\n"
        "- [valid_from: 2026-10-01] Сбой балансировщика кедрового узла\n",
    )
    _write(
        g / "Встречи/2026-10-10_шлюз_обзор.md",
        "# Шлюз — обзор\n\n"
        "## Решения\n"
        "- [valid_from: 2026-10-10] [superseded_by: 2026-10-20] Переходим в [[Ядра/Компас]] на протокол gRPC\n"
        "- [valid_from: 2026-10-10] [superseded_by: 2026-10-20] Одинаковое старое решение по [[Ядра/Мост]]\n\n"
        "## Открыто\n"
        "- [ ] [valid_from: 2026-10-10] Стенд нагрузочного теста [[Ядра/Шлюз]] ещё ждёт квоты @Анна\n"
        "- [ ] [valid_from: 2026-10-02] Согласовать короткий вопрос [[Ядра/Фонарь]] @Коллега\n\n"
        "## Блокеры\n"
        "- [valid_from: 2026-10-10] Сертификаты TLS для [[Ядра/Шлюз]] всё ещё не выданы\n"
        "- [valid_from: 2026-10-10] Релиз план работа\n"
        "- [valid_from: 2026-10-10] Падение балансировщика кедрового узла\n",
    )
    _write(
        g / "Встречи/2026-10-21_шлюз_итог.md",
        "# Шлюз — итог\n\n"
        "## Решения\n"
        "- [valid_from: 2026-10-21] [superseded_by: 2026-10-25] В [[Ядра/Компас]] откатываемся на гибридную шину\n"
        "- [valid_from: 2026-10-21] [superseded_by: 2026-10-25] Одинаковое старое решение по [[Ядра/Мост]]\n\n"
        "## Открыто\n"
        "- [ ] [valid_from: 2026-10-21] Финализировать нагрузочный стенд [[Ядра/Шлюз]] @Анна\n"
        "- [ ] [valid_from: 2026-10-03] Согласовать короткий вопрос [[Ядра/Фонарь]] @Коллега\n\n"
        "## Блокеры\n"
        "- [valid_from: 2026-10-21] Повторная блокировка выдачи TLS для [[Ядра/Шлюз]]\n"
        "- [valid_from: 2026-10-21] Релиз статус команда\n"
        "- [valid_from: 2026-10-21] Ошибка балансировщика кедрового узла\n",
    )
    # Conflict copy of meeting 1 (same independence key!) + only 1 other meeting for [[Ядра/Дубликат]]:
    # must NOT reach min_sources=3!
    _write(
        g / "Встречи/2026-10-05_дубликат.md",
        "# Дубликат\n\n## Блокеры\n- [valid_from: 2026-10-05] Блокер по [[Ядра/Дубликат]] раз\n",
    )
    _write(
        g / "Встречи/2026-10-05_дубликат (conflicted copy 2026-10-06).md",
        "# Дубликат копия\n\n## Блокеры\n- [valid_from: 2026-10-06] Блокер по [[Ядра/Дубликат]] копия\n",
    )
    _write(
        g / "Встречи/2026-10-15_дубликат_два.md",
        "# Дубликат два\n\n## Блокеры\n- [valid_from: 2026-10-15] Блокер по [[Ядра/Дубликат]] два\n",
    )
    # Dossier-derived facts (must be excluded from primary pattern detection!)
    _write(
        g / "Ядра/Досье/Самозаражение.md",
        "---\ntype: досье\n---\n# Самозаражение\n\n"
        "## Открыто\n"
        "- [ ] [valid_from: 2026-09-01] Пункт из досье [[Ядра/Призрак]]\n"
        "- [ ] [valid_from: 2026-10-01] Второй пункт из досье [[Ядра/Призрак]]\n"
        "- [ ] [valid_from: 2026-11-01] Третий пункт из досье [[Ядра/Призрак]]\n",
    )
    # Service file (must be excluded even if indexed)
    _write(
        g / "_memory/_scratch_note.md",
        "# Служебная\n\n## Блокеры\n- [valid_from: 2026-10-01] Блокер [[Ядра/Призрак]]\n",
    )
    _write(g / "Ядра/Шлюз.md", "# Шлюз\n\n## Статус\nобновлено 2026-10-21 · активен\n")
    _write(g / "Ядра/Компас.md", "# Компас\n\n## Статус\nобновлено 2026-10-21 · активен\n")
    _write(g / "Ядра/Мост.md", "# Мост\n\n## Статус\nобновлено 2026-10-21 · активен\n")
    _write(g / "Ядра/Фонарь.md", "# Фонарь\n\n## Статус\nобновлено 2026-10-21 · активен\n")
    _write(g / "Ядра/Дубликат.md", "# Дубликат\n\n## Статус\nобновлено 2026-10-21 · активен\n")

    proj = gp.GraphProjection(g, tmp_path / "proj.sqlite", schema=CHAROITE)
    proj.sync()
    return g, proj


# ─────────────────────────── Patterns & Lessons Engine ───────────────────────────


def test_detect_patterns_kinds_thresholds_dedup_and_invariants(tmp_path: pathlib.Path):
    g, proj = _build_rich_graph(tmp_path)

    # Mandatory threshold floor: min_sources < 3 or min_span_days < 1 refused
    with pytest.raises(ValueError, match="min_sources"):
        pt.detect_patterns(proj, min_sources=2)
    with pytest.raises(ValueError, match="min_span_days"):
        pt.detect_patterns(proj, min_span_days=0)

    detected = pt.detect_patterns(proj, min_sources=3, min_span_days=7)
    by_key = {(p.kind, p.topic_key): p for p in detected}

    # 1. recurring_blocker on [[Ядра/Шлюз]] (wikilink priority) and token-pair fallback (кедра + балансировщика)
    shlyuz_blocker = by_key[("recurring_blocker", "node:шлюз")]
    assert shlyuz_blocker.origin == "model_inferred"
    assert shlyuz_blocker.status == "active"
    assert shlyuz_blocker.review_status == "pending"
    assert shlyuz_blocker.owner_note == "—"
    assert shlyuz_blocker.label == "Шлюз"
    assert len(shlyuz_blocker.sources) == 3
    assert len(shlyuz_blocker.evidence) == 3
    assert shlyuz_blocker.pattern_id == pt.make_pattern_id("recurring_blocker", "node:шлюз")
    assert shlyuz_blocker.pattern_id.startswith("pat_") and len(shlyuz_blocker.pattern_id) == 20

    # Token-pair fallback matches 3 independent meetings sharing >= 2 specific non-generic tokens
    assert ("recurring_blocker", "tokens:балансировщика+кедрового") in by_key
    assert by_key[("recurring_blocker", "tokens:балансировщика+кедрового")].label == "балансировщика + кедрового"

    # Generic-word-only blockers ("Релиз задача вопрос" etc.) MUST NOT form a pattern
    assert not any("релиз" in k for _, k in by_key)

    # Conflict-copy deduplication: 2 real meetings + 1 conflicted copy = 2 independent sources (< 3) -> excluded
    assert ("recurring_blocker", "node:дубликат") not in by_key

    # Anti-self-contamination: dossier-derived & _memory/ items never create patterns
    assert not any("призрак" in k for _, k in by_key)

    # 2. decision_churn on [[Ядра/Компас]] (3 distinct texts across 3 independent meetings)
    churn = by_key[("decision_churn", "node:компас")]
    assert churn.origin == "model_inferred"
    assert len(churn.sources) == 3

    # Repeated verbatim decision on [[Ядра/Мост]] (only 1 distinct normalized text) MUST NOT trigger churn
    assert ("decision_churn", "node:мост") not in by_key

    # 3. chronic_open_loop on [[Ядра/Шлюз]] (span = 20 days >= 7)
    chronic = by_key[("chronic_open_loop", "node:шлюз")]
    assert chronic.origin == "model_inferred"
    assert len(chronic.sources) == 3
    # [[Ядра/Фонарь]] has span = 2 days (< 7) -> NOT chronic at min_span_days=7, YES at min_span_days=2
    assert ("chronic_open_loop", "node:фонарь") not in by_key
    detected_short = pt.detect_patterns(proj, min_sources=3, min_span_days=2)
    assert ("chronic_open_loop", "node:фонарь") in {(p.kind, p.topic_key) for p in detected_short}

    # Stricter min_sources=4 excludes 3-source patterns; min_span_days=1 is the valid lower boundary
    assert pt.detect_patterns(proj, min_sources=4, min_span_days=7) == ()
    assert ("chronic_open_loop", "node:фонарь") in {
        (p.kind, p.topic_key) for p in pt.detect_patterns(proj, min_sources=3, min_span_days=1)
    }

    # Rejected facts via owner ledger are excluded from pattern evidence
    facts_shlyuz = [
        r for r in proj.open_loops(status="all", include_archive=False, include_rejected=False, exclude_derived=True)
        if r["kind"] == "blocker" and "шлюз" in r["text"].lower()
    ]
    assert len(facts_shlyuz) == 3
    proj.apply_owner_act(
        ol.OwnerAct(
            acted_at="2026-10-22T10:00:00Z",
            action="reject",
            target_fact_id=facts_shlyuz[0]["fact_id"],
            reason="ложный блокер",
        )
    )
    after_reject = pt.detect_patterns(proj, min_sources=3, min_span_days=7)
    assert ("recurring_blocker", "node:шлюз") not in {(p.kind, p.topic_key) for p in after_reject}


def test_detect_patterns_edge_helpers_and_belief_revisions(tmp_path: pathlib.Path):
    # Direct edge-case tests for pure helpers and belief_revisions path
    g = tmp_path / "vault_rev"
    # 3 non-meeting node files so Priority 2 (non-meeting node stem) is exercised,
    # plus meeting wikilink skipped in Priority 1!
    _write(
        g / "Встречи/2026-10-01_альфа.md",
        "# Альфа\n\n## Решения\n"
        "- [valid_from: 2026-10-01] Вариант первый со ссылкой на [[2026-09-01_встреча]] и [[Ядра/Омега]]\n",
    )
    _write(
        g / "Встречи/2026-10-05_бета.md",
        "# Бета\n\n## Решения\n"
        "- [valid_from: 2026-10-05] Вариант второй для [[Ядра/Омега]]\n",
    )
    _write(
        g / "Встречи/2026-10-12_гамма.md",
        "# Гамма\n\n## Решения\n"
        "- [valid_from: 2026-10-12] Вариант третий для [[Ядра/Омега]]\n",
    )
    # Non-meeting node files with blockers (Priority 2: stem = Орион / Сигнал / Контур -> different stems,
    # and same node stem across subfolder paths)
    _write(g / "Проекты/Орион.md", "# Орион\n\n## Блокеры\n- [valid_from: 2026-10-01] Нет стенда\n")
    _write(g / "Ядра/Орион.md", "# Орион\n\n## Блокеры\n- [valid_from: 2026-10-05] Нет доступов\n")
    proj = gp.GraphProjection(g, tmp_path / "rev.sqlite", schema=CHAROITE)
    proj.sync()

    # Insert belief_revisions via record_nli_conflict: 3 decisions linked by 2 contradictions -> churn!
    decs = proj.decisions(status="all", include_archive=False, include_rejected=False, exclude_derived=True)
    fids = [d["fact_id"] for d in decs if "омега" in d["text"].lower()]
    assert len(fids) == 3
    assert proj.record_nli_conflict(fids[0], fids[1], 0.9, mark_disputed=True) is True
    assert proj.record_nli_conflict(fids[1], fids[2], 0.85, mark_disputed=True) is True
    detected = pt.detect_patterns(proj, min_sources=3, min_span_days=7)
    assert ("decision_churn", "node:омега") in {(p.kind, p.topic_key) for p in detected}

    # Owner confirms fids[2] -> dismisses its NLI revision -> only 2 revised fact_ids remain (< 3) -> no churn!
    proj.apply_owner_act(
        ol.OwnerAct(
            acted_at="2026-10-22T10:00:00Z",
            action="confirm",
            target_fact_id=fids[2],
            reason="принято окончательно",
        )
    )
    detected_after = pt.detect_patterns(proj, min_sources=3, min_span_days=7)
    assert ("decision_churn", "node:омега") not in {(p.kind, p.topic_key) for p in detected_after}

    # Helper boundary checks: service paths, conflict copies, invalid dates, empty stems, generic tokens
    assert pt._is_service_rel("_memory/a.md") is True
    assert pt._is_service_rel("папка/Служебное_отчёт.md", CHAROITE) is True
    assert pt._is_service_rel("Встречи/2026-10-01_тест.md", CHAROITE) is False
    assert pt._source_independence_key("Встречи/2026-10-01_встреча копия 2.md") == pt._source_independence_key(
        "Встречи/2026-10-01_встреча.md"
    )
    assert pt._extract_fact_date("2026-99-99", "Встречи/2026-10-05_x.md") == dt.date(2026, 10, 5)
    assert pt._extract_fact_date("invalid", "no_date.md") is None
    assert pt._topic_for_fact("Встречи/2026-10-01_x.md", "[[.md]] [[2026-10-01_m]] релиз слово") is None
    assert pt._topic_for_fact("Встречи/2026-10-01_x.md", "балансировщика кедрового") == (
        "tokens:балансировщика+кедрового",
        "балансировщика + кедрового",
    )
    assert pt._topic_for_fact("Проекты/Орион.md", "Без ссылок") == ("node:орион", "Орион")
    assert pt._is_eligible_primary_row({"rel": "", "text": "x"}) is False
    assert pt._is_eligible_primary_row({"rel": "a.md", "text": ""}) is False
    assert pt._is_eligible_primary_row({"rel": "_memory/x.md", "text": "x"}) is False
    assert pt._is_eligible_primary_row({"rel": "a.md", "text": "x", "in_archive": True}) is False
    assert pt._is_eligible_primary_row({"rel": "a.md", "text": "x", "origin": "dossier_derived"}) is False
    assert pt._is_eligible_primary_row({"rel": "a.md", "text": "x", "effective_status": "rejected"}) is False
    assert pt._is_eligible_primary_row({"rel": "a.md", "text": "x", "effective_status": "active"}) is True


def test_detect_patterns_with_stub_projection_sorting_and_dedup():
    """Exercise exact tie-breaking, duplicate source selection, query flags, and dismissed filtering."""
    calls: dict[str, dict] = {}

    class _StubProj:
        def open_loops(self, **kw):
            calls["open_loops"] = kw
            return [
                # 3 independent sources + duplicate older entry + identical (date, rel) tie (first wins)
                {"fact_id": "f_1a", "rel": "Встречи/2026-10-01_a.md", "valid_from": "2026-10-01",
                 "kind": "risk", "effective_status": "disputed", "origin": "meeting_summary",
                 "in_archive": False, "text": "Риск старый [[Ядра/Кедр]]"},
                {"fact_id": "f_1b", "rel": "Встречи/2026-10-01_a.md", "valid_from": "2026-10-02",
                 "kind": "risk", "effective_status": "disputed", "origin": "meeting_summary",
                 "in_archive": False, "text": "Риск обновлённый [[Ядра/Кедр]]"},
                {"fact_id": "f_1c", "rel": "Встречи/2026-10-01_a.md", "valid_from": "2026-10-02",
                 "kind": "risk", "effective_status": "disputed", "origin": "meeting_summary",
                 "in_archive": False, "text": "Риск дубль той же даты [[Ядра/Кедр]]"},
                {"fact_id": "f_2", "rel": "Встречи/2026-10-05_b.md", "valid_from": "2026-10-05",
                 "kind": "risk", "effective_status": "active", "origin": "meeting_summary",
                 "in_archive": False, "text": "Риск второй [[Ядра/Кедр]]"},
                {"fact_id": "f_3", "rel": "Встречи/2026-10-10_c.md", "valid_from": "2026-10-10",
                 "kind": "risk", "effective_status": "open", "origin": "meeting_summary",
                 "in_archive": False, "text": "Риск третий [[Ядра/Кедр]]"},
                # 3 closed open_loops spanning 20 days MUST NOT trigger chronic_open_loop
                {"fact_id": "f_cl1", "rel": "Встречи/2026-10-01_a.md", "valid_from": "2026-10-01",
                 "kind": "open_loop", "effective_status": "closed", "origin": "meeting_summary",
                 "in_archive": False, "text": "Закрытая петля 1 [[Ядра/Тень]]"},
                {"fact_id": "f_cl2", "rel": "Встречи/2026-10-10_b.md", "valid_from": "2026-10-10",
                 "kind": "open_loop", "effective_status": "closed", "origin": "meeting_summary",
                 "in_archive": False, "text": "Закрытая петля 2 [[Ядра/Тень]]"},
                {"fact_id": "f_cl3", "rel": "Встречи/2026-10-21_c.md", "valid_from": "2026-10-21",
                 "kind": "open_loop", "effective_status": "closed", "origin": "meeting_summary",
                 "in_archive": False, "text": "Закрытая петля 3 [[Ядра/Тень]]"},
                # Open loop with undated entries + generic-only text
                {"fact_id": "f_u1", "rel": "Встречи/2026-10-01_a.md", "valid_from": "",
                 "kind": "open_loop", "effective_status": "open", "origin": "meeting_summary",
                 "in_archive": False, "text": "Релиз план"},
            ]

        def decisions(self, **kw):
            calls["decisions"] = kw
            return [
                # Non-revised active decision must be skipped
                {"fact_id": "d_ok", "rel": "Встречи/2026-10-01_a.md", "valid_from": "2026-10-01",
                 "effective_status": "active", "origin": "meeting_summary", "in_archive": False,
                 "text": "Стабильное решение [[Ядра/Кедр]]"},
                # Disputed generic-only decision must be skipped
                {"fact_id": "d_gen", "rel": "Встречи/2026-10-01_a.md", "valid_from": "2026-10-01",
                 "effective_status": "disputed", "origin": "meeting_summary", "in_archive": False,
                 "text": "Релиз план"},
                # Exact boundary: 3 independent sources with EXACTLY 2 distinct decision texts -> churn!
                {"fact_id": "d_c1", "rel": "Встречи/2026-10-01_a.md", "valid_from": "2026-10-01",
                 "effective_status": "superseded", "origin": "meeting_summary", "in_archive": False,
                 "text": "Вариант А для [[Ядра/Граница]]"},
                {"fact_id": "d_c2", "rel": "Встречи/2026-10-05_b.md", "valid_from": "2026-10-05",
                 "effective_status": "superseded", "origin": "meeting_summary", "in_archive": False,
                 "text": "Вариант Б для [[Ядра/Граница]]"},
                {"fact_id": "d_c3", "rel": "Встречи/2026-10-10_c.md", "valid_from": "2026-10-10",
                 "effective_status": "disputed", "origin": "meeting_summary", "in_archive": False,
                 "text": "Вариант А для [[Ядра/Граница]]"},
            ]

        def belief_revisions(self, **_kw):
            return [
                {"old_fact_id": "", "new_fact_id": "d_other", "relation": "related", "status": "proposed"},
            ]

    pid = pt.make_pattern_id("recurring_blocker", "node:кедр")
    existing = pt.PatternsDocument(
        present=True,
        patterns=(
            pt.PatternEntry(
                pattern_id=pid,
                kind="recurring_blocker",
                topic_key="node:кедр",
                label="Кедр",
                origin="model_inferred",
                status="active",
                review_status="dismissed",
                sources=(),
                evidence=(),
                owner_note="не актуально",
            ),
        ),
        manual_section="—\n",
    )
    # Default include_dismissed=False filters out dismissed 'кедр' while keeping 'граница' (2 distinct texts)
    default_out = pt.detect_patterns(_StubProj(), existing=existing)
    assert {(p.kind, p.topic_key) for p in default_out} == {("decision_churn", "node:граница")}
    # Verify defense-in-depth projection query flags
    for fn in ("open_loops", "decisions"):
        assert calls[fn]["include_archive"] is False
        assert calls[fn]["include_rejected"] is False
        assert calls[fn]["exclude_derived"] is True

    # Returned with preserved review_status & owner_note when include_dismissed=True
    shown = pt.detect_patterns(_StubProj(), existing=existing, include_dismissed=True)
    kedr = next(p for p in shown if p.pattern_id == pid)
    assert kedr.review_status == "dismissed"
    assert kedr.owner_note == "не актуально"
    # Representative evidence for 2026-10-01_a.md chose f_1b over older f_1a AND kept first on equal-date tie f_1c
    assert kedr.evidence[0].fact_id == "f_1b"
    assert kedr.sources == (
        "Встречи/2026-10-01_a.md",
        "Встречи/2026-10-05_b.md",
        "Встречи/2026-10-10_c.md",
    )


# ─────────────────────────── Patterns Store (Merge-safe Markdown SoT) ───────────────────────────


def test_patterns_store_write_merge_preserve_owner_decisions_and_manual_section(tmp_path: pathlib.Path):
    g, proj = _build_rich_graph(tmp_path)

    # Absent file -> read returns present=False without creating anything
    before_snap = _snapshot_tree(g)
    absent = pt.read_patterns_file(g)
    assert absent.present is False and absent.patterns == () and absent.manual_section == "—\n"
    assert _snapshot_tree(g) == before_snap

    # Write empty detected list -> valid file with "—" body
    target, empty_merged = pt.write_patterns_file(g, ())
    assert target == g / pt.DEFAULT_PATTERNS_REL
    assert empty_merged == ()
    assert pt.read_patterns_file(g).patterns == ()

    # First real write with detected patterns
    detected = pt.detect_patterns(proj, min_sources=3, min_span_days=7)
    assert len(detected) >= 3
    target, merged1 = pt.write_patterns_file(g, detected)
    assert len(merged1) == len(detected)
    raw1 = target.read_text(encoding="utf-8")
    assert "scope: graph" in raw1
    assert "origin: model_inferred" in raw1
    parsed1 = pt.read_patterns_file(g)
    assert parsed1.present is True
    assert len(parsed1.patterns) == len(detected)

    # Owner manually edits _patterns_lessons.md:
    # - marks shlyuz blocker as confirmed + custom owner_note
    # - marks compass churn as dismissed + custom owner_note
    # - writes custom multi-line notes (including arbitrary markdown) under ## Заметки владельца
    shlyuz_id = pt.make_pattern_id("recurring_blocker", "node:шлюз")
    kompas_id = pt.make_pattern_id("decision_churn", "node:компас")
    edited = raw1
    # Replace review_status and owner_note inside shlyuz block
    shlyuz_start = edited.index(f"<!-- pattern:start {shlyuz_id} -->")
    shlyuz_end = edited.index("<!-- pattern:end -->", shlyuz_start)
    shlyuz_block = edited[shlyuz_start:shlyuz_end]
    shlyuz_block = shlyuz_block.replace("- review_status: pending", "- review_status: confirmed")
    shlyuz_block = shlyuz_block.replace("- owner_note: —", "- owner_note: эскалировать в инфраструктуру")
    edited = edited[:shlyuz_start] + shlyuz_block + edited[shlyuz_end:]

    kompas_start = edited.index(f"<!-- pattern:start {kompas_id} -->")
    kompas_end = edited.index("<!-- pattern:end -->", kompas_start)
    kompas_block = edited[kompas_start:kompas_end]
    kompas_block = kompas_block.replace("- review_status: pending", "- review_status: dismissed")
    kompas_block = kompas_block.replace("- owner_note: —", "- owner_note: осознанная итерация")
    edited = edited[:kompas_start] + kompas_block + edited[kompas_end:]

    manual_body = "- Важная ручная заметка владельца\n- Вторая строка без искажений\n"
    edited = edited.rsplit("## Заметки владельца\n\n", 1)[0] + "## Заметки владельца\n\n" + manual_body
    target.write_text(edited, encoding="utf-8")

    # Re-write with:
    # - kompas STILL detected -> MUST keep review_status=dismissed and owner_note (NEVER reset to pending!)
    # - shlyuz NO LONGER detected -> MUST remain in file as status=inactive with confirmed + owner_note!
    # - an unreviewed pending pattern that disappeared -> dropped cleanly
    subset = tuple(p for p in detected if p.pattern_id == kompas_id)
    _, merged2 = pt.write_patterns_file(g, subset)
    by_id2 = {p.pattern_id: p for p in merged2}
    assert by_id2[kompas_id].status == "active"
    assert by_id2[kompas_id].review_status == "dismissed"
    assert by_id2[kompas_id].owner_note == "осознанная итерация"
    assert by_id2[shlyuz_id].status == "inactive"
    assert by_id2[shlyuz_id].review_status == "confirmed"
    assert by_id2[shlyuz_id].owner_note == "эскалировать в инфраструктуру"
    # Unreviewed chronic_open_loop disappeared and had no owner decision/note -> dropped
    chronic_id = pt.make_pattern_id("chronic_open_loop", "node:шлюз")
    assert chronic_id not in by_id2

    # Manual section preserved byte-for-byte across re-write
    parsed2 = pt.read_patterns_file(g)
    assert parsed2.manual_section == manual_body
    # Re-read preserves evidence & sources for inactive pattern
    p_shlyuz = next(p for p in parsed2.patterns if p.pattern_id == shlyuz_id)
    assert len(p_shlyuz.sources) == 3 and len(p_shlyuz.evidence) == 3

    # Owner note alone (even with review_status=pending) keeps a disappeared pattern as inactive
    note_only = pt.PatternEntry(
        pattern_id=chronic_id,
        kind="chronic_open_loop",
        topic_key="node:шлюз",
        label="Шлюз",
        origin="model_inferred",
        status="active",
        review_status="pending",
        sources=("a.md",),
        evidence=(),
        owner_note="посмотреть позже",
    )
    m_note = pt.merge_patterns(
        pt.PatternsDocument(present=True, patterns=(note_only,), manual_section="—\n"),
        (),
    )
    assert len(m_note) == 1 and m_note[0].status == "inactive" and m_note[0].owner_note == "посмотреть позже"


def test_patterns_store_refuses_corrupt_markers_scope_symlinks_cas_and_limits(tmp_path: pathlib.Path):
    g = tmp_path / "vault_sec"
    g.mkdir()
    pid = pt.make_pattern_id("recurring_blocker", "node:кедр")
    valid_block = (
        f"<!-- pattern:start {pid} -->\n"
        f"### [recurring_blocker] Кедр (`{pid}`)\n"
        "- origin: model_inferred\n"
        "- status: active\n"
        "- review_status: pending\n"
        "- topic_key: node:кедр\n"
        "- sources (1): [[a.md]]\n"
        "- evidence:\n"
        "  - [2026-10-01] [[a.md]] факт (`f_1`)\n"
        "- owner_note: —\n"
        "<!-- pattern:end -->\n"
    )
    valid_doc = f"---\nscope: graph\n---\n\n{valid_block}\n## Заметки владельца\n\n—\n"
    parsed_valid = pt.parse_patterns_document(valid_doc)
    assert len(parsed_valid.patterns) == 1
    p0 = parsed_valid.patterns[0]
    assert p0.label == "Кедр"
    assert p0.topic_key == "node:кедр"
    assert p0.sources == ("a.md",)
    assert p0.evidence == (pt.PatternEvidence(fact_id="f_1", rel="a.md", date="2026-10-01", text="факт"),)
    # BOM with valid LF & scope: graph works
    assert len(pt.parse_patterns_document("\ufeff" + valid_doc).patterns) == 1
    # Without manual heading defaults to "—\n"
    no_manual = pt.parse_patterns_document(f"---\nscope: graph\n---\n\n{valid_block}")
    assert no_manual.manual_section == "—\n"

    # Malformed documents must raise PatternStoreError
    bad_docs = [
        valid_doc.replace("\n", "\r\n"),                                  # CRLF
        valid_doc.replace("\n", "\u2028", 1),                             # Unicode line sep
        "# Без frontmatter\n",                                            # missing scope
        "---\nscope: global\n---\n\n",                                    # non-graph scope
        "---\nscope: graph\nscope: graph\n---\n\n",                       # duplicate scope
        f"---\nscope: graph\n---\n<!-- pattern:start {pid} -->\n<!-- pattern:start {pid} -->\n",
        "---\nscope: graph\n---\n<!-- pattern:end -->\n",
        f"---\nscope: graph\n---\n<!-- pattern:start {pid} -->\n### [recurring_blocker] X (`{pid}`)\n",
        f"---\nscope: graph\n---\n{valid_block}\n{valid_block}",          # duplicate ID
        valid_doc.replace(f"(`{pid}`)", "(`pat_0000000000000000`)"),      # heading ID mismatch
        valid_doc.replace("origin: model_inferred", "origin: primary"),   # tampered origin
        valid_doc.replace("- origin: model_inferred\n", ""),              # missing origin
        valid_doc.replace("[recurring_blocker]", "[unknown_kind]"),       # invalid kind
        valid_doc.replace("- status: active", "- status: archived"),      # invalid status
        valid_doc.replace("- review_status: pending", "- review_status: approved"),
        valid_doc.replace("- topic_key: node:кедр\n", ""),                # missing topic_key
    ]
    for bad in bad_docs:
        with pytest.raises(pt.PatternStoreError):
            pt.parse_patterns_document(bad)

    # Duplicate detected ID refused in merge_patterns
    e1 = pt.PatternEntry(
        pattern_id=pid, kind="recurring_blocker", topic_key="node:кедр", label="Кедр",
        origin="model_inferred", status="active", review_status="pending", sources=(), evidence=(),
    )
    with pytest.raises(pt.PatternStoreError, match="duplicate"):
        pt.merge_patterns(pt.PatternsDocument(present=False, patterns=(), manual_section="—\n"), (e1, e1))

    # Corrupt file on disk -> write_patterns_file refuses without overwriting file!
    target = _write(g / pt.DEFAULT_PATTERNS_REL, "---\nscope: global\n---\nприватная заметка\n")
    before = target.read_bytes()
    with pytest.raises(pt.PatternStoreError):
        pt.write_patterns_file(g, (e1,))
    assert target.read_bytes() == before

    # Invalid UTF-8 file refused
    target.write_bytes(b"\xff\xfe\x00invalid")
    with pytest.raises(pt.PatternStoreError, match="UTF-8"):
        pt.read_patterns_file(g)

    # Exact size boundary succeeds; max_bytes - 1 refused
    target.write_text(valid_doc, encoding="utf-8")
    exact_size = len(valid_doc.encode("utf-8"))
    assert len(pt.read_patterns_file(g, max_bytes=exact_size).patterns) == 1
    with pytest.raises(pt.PatternStoreError, match="size limit"):
        pt.read_patterns_file(g, max_bytes=exact_size - 1)

    # Hardlink refused
    target.write_text(valid_doc, encoding="utf-8")
    hard = g / "_memory/_hard.md"
    os.link(target, hard)
    try:
        with pytest.raises(pt.PatternStoreError, match="regular unique"):
            pt.read_patterns_file(g)
        with pytest.raises(pt.PatternStoreError, match="regular unique"):
            pt.write_patterns_file(g, (e1,))
    finally:
        hard.unlink()

    # Symlink & path escape refused
    outside = tmp_path / "outside.md"
    outside.write_text(valid_doc, encoding="utf-8")
    sym = g / "_memory/_sym.md"
    sym.symlink_to(outside)
    with pytest.raises(pt.PatternStoreError):
        pt.read_patterns_file(g, rel_path="_memory/_sym.md")
    with pytest.raises(pt.PatternStoreError):
        pt.write_patterns_file(g, (e1,), rel_path="_memory/_sym.md")
    with pytest.raises(pt.PatternStoreError):
        pt.read_patterns_file(g, rel_path="../outside.md")
    with pytest.raises(pt.PatternStoreError):
        pt.write_patterns_file(g, (e1,), rel_path="../outside.md")

    # Directory at target path -> OSError wrapped in PatternStoreError
    as_dir = g / "_memory/_is_dir.md"
    as_dir.mkdir()
    with pytest.raises(pt.PatternStoreError):
        pt.read_patterns_file(g, rel_path="_memory/_is_dir.md")
    with pytest.raises(pt.PatternStoreError):
        pt.write_patterns_file(g, (e1,), rel_path="_memory/_is_dir.md")

    # Empty owner_note renders as "—"; nested parent directories are created automatically
    e_empty_note = pt.PatternEntry(
        pattern_id=pid, kind="recurring_blocker", topic_key="node:кедр", label="Кедр",
        origin="model_inferred", status="active", review_status="pending",
        sources=(), evidence=(), owner_note="",
    )
    nested_path, _ = pt.write_patterns_file(g, (e_empty_note,), rel_path="_memory/deep/sub/_pat.md")
    assert "- owner_note: —" in nested_path.read_text(encoding="utf-8")

    # Concurrent file creation when target was absent (expect_absent=True CAS check)
    race_rel = "_memory/_absent_race.md"
    race_target = g / race_rel
    orig_write_text = safe_write.write_text

    def _create_concurrently(path, text, **kw):
        assert kw.get("expect_absent") is True
        path.write_text("concurrent writer\n", encoding="utf-8")
        return orig_write_text(path, text, **kw)

    with mock.patch.object(safe_write, "write_text", side_effect=_create_concurrently):
        with pytest.raises(pt.PatternStoreError, match="concurrently"):
            pt.write_patterns_file(g, (e1,), rel_path=race_rel)
    assert race_target.read_text(encoding="utf-8") == "concurrent writer\n"

    # CAS race (concurrent modification before commit) raises PatternStoreError
    with mock.patch.object(safe_write, "write_text", return_value=False):
        with pytest.raises(pt.PatternStoreError, match="concurrently"):
            pt.write_patterns_file(g, (e1,))

    # Symlink race during before_replace callback raises PatternStoreError
    def _race_before_replace(path, text, **kw):
        cb = kw.get("before_replace")
        assert cb is not None
        with mock.patch.object(op, "profile_path", side_effect=ValueError("symlink race")):
            cb(os.stat(path))
        return orig_write_text(path, text, **kw)

    with mock.patch.object(safe_write, "write_text", side_effect=_race_before_replace):
        with pytest.raises(pt.PatternStoreError, match="symlink race"):
            pt.write_patterns_file(g, (e1,))

    # Symlink race right after mkdir raises PatternStoreError
    calls = {"n": 0}
    real_profile_path = op.profile_path

    def _flaky_profile_path(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise ValueError("post-mkdir symlink")
        return real_profile_path(*args, **kwargs)

    with mock.patch.object(op, "profile_path", side_effect=_flaky_profile_path):
        with pytest.raises(pt.PatternStoreError, match="post-mkdir symlink"):
            pt.write_patterns_file(g, (e1,))

    # Manual section without trailing newline is normalized cleanly on write
    target.write_text(f"---\nscope: graph\n---\n\n{valid_block}\n## Заметки владельца\n\nбез переноса", encoding="utf-8")
    pt.write_patterns_file(g, (e1,))
    assert pt.read_patterns_file(g).manual_section == "без переноса\n"


# ─────────────────────────── CLI: proactive_shadow.py patterns ───────────────────────────


def test_proactive_shadow_patterns_cli_is_strictly_read_only(tmp_path: pathlib.Path, monkeypatch, capsys):
    root = tmp_path / "root"
    root.mkdir()
    g, proj = _build_rich_graph(tmp_path)
    monkeypatch.setenv("CHAROITE_ROOT", str(root))

    # Write _patterns_lessons.md with one dismissed pattern so CLI filtering is tested
    detected = pt.detect_patterns(proj, min_sources=3, min_span_days=7)
    kompas_id = pt.make_pattern_id("decision_churn", "node:компас")
    target, _ = pt.write_patterns_file(g, detected)
    txt = target.read_text(encoding="utf-8")
    ks = txt.index(f"<!-- pattern:start {kompas_id} -->")
    ke = txt.index("<!-- pattern:end -->", ks)
    txt = txt[:ks] + txt[ks:ke].replace("- review_status: pending", "- review_status: dismissed") + txt[ke:]
    target.write_text(txt, encoding="utf-8")

    vault_before = _snapshot_tree(g)
    ops_db = root / "data" / "proactive_ops.sqlite"
    assert not ops_db.exists()

    # JSON output excludes dismissed by default and never touches vault or proactive_ops.sqlite
    rc = proactive_shadow.main(["patterns", "--graph", str(g), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["read_only"] is True
    assert out["min_sources"] == 3
    assert out["include_dismissed"] is False
    ids_default = {p["pattern_id"] for p in out["patterns"]}
    assert kompas_id not in ids_default
    assert pt.make_pattern_id("recurring_blocker", "node:шлюз") in ids_default
    assert _snapshot_tree(g) == vault_before
    assert not ops_db.exists()

    # --include-dismissed shows dismissed pattern; human text mode works
    rc2 = proactive_shadow.main(["patterns", "--graph", str(g), "--include-dismissed"])
    assert rc2 == 0
    text_out = capsys.readouterr().out
    assert "[patterns · read-only]" in text_out
    assert kompas_id in text_out
    assert _snapshot_tree(g) == vault_before
    assert not ops_db.exists()

    # --min-sources 2 refused with exit code 2
    rc_bad = proactive_shadow.main(["patterns", "--graph", str(g), "--min-sources", "2"])
    assert rc_bad == 2
    assert "min_sources" in capsys.readouterr().err

    # Corrupt _patterns_lessons.md refused cleanly with exit code 2 without modifying file
    target.write_text("---\nscope: global\n---\n", encoding="utf-8")
    corrupt_before = target.read_bytes()
    rc_corrupt = proactive_shadow.main(["patterns", "--graph", str(g), "--json"])
    assert rc_corrupt == 2
    assert "scope" in capsys.readouterr().err
    assert target.read_bytes() == corrupt_before


# ─────────────────────────── Pro Minor Hardening Fixes ───────────────────────────


def test_proactive_ops_cooldown_and_days_validation(tmp_path: pathlib.Path, monkeypatch, capsys):
    store = po.open_ops_store(tmp_path / "data")
    gid = "a1b2c3d4e5f60708"
    t0 = dt.datetime(2026, 12, 19, 9, 0, tzinfo=dt.timezone.utc)

    # Zero cooldown is valid boundary (allows immediate repeat admission)
    d1 = store.evaluate_and_record(
        graph_id=gid, trigger_kind="morning_console", item_key="p_zero_cd_1",
        salience=0.8, now_utc=t0, cooldown_hours=0.0,
    )
    d2 = store.evaluate_and_record(
        graph_id=gid, trigger_kind="morning_console", item_key="p_zero_cd_1",
        salience=0.8, now_utc=t0 + dt.timedelta(seconds=1), cooldown_hours=0.0,
    )
    assert d1.outcome == "would_deliver" and d2.outcome == "would_deliver"

    # Negative, NaN, +inf, -inf, and huge overflow cooldown_hours must raise ValueError
    for bad_cd in (-0.1, -24.0, math.nan, math.inf, -math.inf, 1e12):
        with pytest.raises(ValueError, match="cooldown_hours"):
            store.evaluate_and_record(
                graph_id=gid, trigger_kind="morning_console", item_key="p_bad_cd",
                salience=0.8, now_utc=t0, cooldown_hours=bad_cd,
            )

    # Huge days overflow in metrics() raises ValueError (and CLI exits cleanly with code 2)
    with pytest.raises(ValueError, match="days out of range"):
        store.metrics(gid, now_utc=t0, days=10**12)
    assert store.metrics(gid, now_utc=t0, days=0)["days"] == 1

    root = tmp_path / "cli_root"
    g = tmp_path / "cli_graph"
    g.mkdir()
    monkeypatch.setenv("CHAROITE_ROOT", str(root))
    rc = proactive_shadow.main(["metrics", "--graph", str(g), "--days", "1000000000000"])
    assert rc == 2
    assert "days out of range" in capsys.readouterr().err


def test_profile_errors_emit_content_free_stderr_in_morning_brief_and_cli(
    tmp_path: pathlib.Path, monkeypatch, capsys,
):
    root = tmp_path / "root"
    g = tmp_path / "vault"
    _write(
        g / "Встречи-архив/2026-12-18 — Планирование/Саммари.md",
        "# Планирование\n\n## Суть\nКороткая встреча.\n",
    )
    secret_marker = "СЕКРЕТНОЕ_СОДЕРЖИМОЕ_ПРОФИЛЯ_991"
    _write(
        g / op.DEFAULT_PROFILE_REL,
        f"---\nscope: global\n---\n## Фокус\n- {secret_marker}\n",
    )
    monkeypatch.setenv("CHAROITE_ROOT", str(root))
    monkeypatch.setattr(morning_brief.nli, "is_available", lambda: False)
    monkeypatch.setattr(
        morning_brief.graphs,
        "load_config",
        lambda: {"sufler": {"proactive_shadow": True, "curiosity_in_brief": False}},
    )
    monkeypatch.setattr(morning_brief, "resolve_root", lambda _f: root)

    brief = morning_brief.build_brief(g)
    assert brief is not None
    err_brief = capsys.readouterr().err
    assert "morning_brief: owner profile ignored" in err_brief
    assert "unsupported profile scope" in err_brief
    assert secret_marker not in err_brief

    rc = proactive_shadow.main(["run", "--trigger", "morning", "--graph", str(g), "--json"])
    assert rc == 0
    captured = capsys.readouterr()
    assert "proactive_shadow: owner profile ignored" in captured.err
    assert "unsupported profile scope" in captured.err
    assert secret_marker not in captured.err


def test_dossier_compaction_case_insensitive_archive_heading_and_empty_link_stems():
    # Empty stems ([[#anchor]], [[.md]], [[   ]]) must be filtered out by _extract_link_keys
    assert dc._extract_link_keys("Текст [[#якорь]] [[.md]] [[Встречи/2026-01-01_x|Алиас]]") == {
        "2026-01-01_x",
    }
    assert dc._extract_link_keys("Только [[#якорь]] и [[.md]]") == set()

    # Lowercase / mixed-case "### архивная сводка" in summary_markdown must be refused just like capitalized
    old_lines = "\n".join(
        f"- 2026-01-{i:02d} — старое событие {i} [[Встречи/2026-01-{i:02d}_m]]"
        for i in range(1, 10)
    )
    doc = (
        "---\n"
        "type: досье\n"
        "тема: шлюз\n"
        "собрано: 2026-12-19\n"
        "источников: 10\n"
        "отпечаток: abc12345\n"
        "---\n\n"
        "# Досье: шлюз\n\n"
        "> Собрано автоматически ночным проходом. Правки руками сохранятся:\n"
        "> при пересборке раздел «Правки автора» не трогается.\n\n"
        "## Сейчас\n\n- Активен [[Встречи/2026-12-10_m]].\n\n"
        "## Как пришли\n\n"
        f"{old_lines}\n"
        "- 2026-12-10 — свежее событие [[Встречи/2026-12-10_m]]\n\n"
        "## Решено\n\n- Работаем по плану [[Встречи/2026-12-10_m]].\n\n"
        "## Открыто\n\n- [ ] Проверить нагрузку [[Встречи/2026-12-10_m]].\n\n"
        "## Кто в теме\n\n- Анна — координатор [[Встречи/2026-12-10_m]]\n\n"
        "## Источники\n"
        "- **Встречи:** [[Встречи/2026-12-10_m]]\n\n"
        "## Правки автора\n\n- Ручная заметка\n"
    )
    decision = dc.should_compact(
        doc, today=dt.date(2026, 12, 19), budget_chars=400, min_old_entries=8,
    )
    assert decision.needed is True
    for bad_heading in ("### архивная сводка", "### АРХИВНАЯ СВОДКА"):
        with pytest.raises(dc.CompactionRefused, match="reserved compaction heading"):
            dc.apply_compaction(
                doc,
                f"{bad_heading}\nСводка " + " ".join(f"[[{x}]]" for x in decision.required_links),
                cutoff_date=decision.cutoff_date,
            )
