"""Tests for Wave 3: bi-temporal ledger, NLI conflict reconciliation, and sleep-time calendar prep."""
from __future__ import annotations

import json
import os
import pathlib
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from charoite_graph import graph_projection as gp  # noqa: E402
from charoite_graph import temporal_ledger as tl  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
import daemon  # noqa: E402
import nli  # noqa: E402


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_bitemporal_ledger_roundtrip_and_compact_summary():
    entries = [
        tl.FactEntry(
            kind="decision",
            text="Переходим на протокол v2 для платёжного шлюза",
            valid_from="2026-10-12",
            recorded_at="2026-10-13",
            source="Встречи/2026-10-12_релиз",
        ),
        tl.FactEntry(
            kind="decision",
            text="Остаёмся на протоколе v1",
            valid_from="2026-08-01",
            invalid_at="2026-10-12",
            superseded_by="Встречи/2026-10-12_релиз",
            source="Встречи/2026-08-01_старт",
            status="superseded",
        ),
        tl.FactEntry(
            kind="blocker",
            text="Ждём индекс на реплике",
            valid_from="2026-10-12",
            source="Встречи/2026-10-12_релиз",
        ),
    ]
    md = tl.render_ledger(entries)
    parsed = tl.parse_ledger(md)
    assert len(parsed) == 3
    assert parsed[0].status == "active"
    assert parsed[0].recorded_at == "2026-10-13"
    assert parsed[2].status == "superseded"
    assert parsed[2].invalid_at == "2026-10-12"
    assert parsed[2].superseded_by == "Встречи/2026-10-12_релиз"

    summary = tl.render_compact_summary(parsed)
    assert "Переходим на протокол v2" in summary
    assert "Остаёмся на протоколе v1" not in summary
    assert "Ждём индекс на реплике" in summary


def test_reconcile_decision_flags_review_only_never_auto_supersedes():
    old_v1 = tl.FactEntry(
        kind="decision",
        text="Платёжный шлюз работает на протоколе v1",
        valid_from="2026-08-01",
        source="Встречи/2026-08-01_старт",
    )
    old_ambig = tl.FactEntry(
        kind="decision",
        text="Лимит шлюза составляет 100 запросов в секунду",
        valid_from="2026-09-01",
        source="Встречи/2026-09-01_лимит",
    )
    unrelated = tl.FactEntry(
        kind="decision",
        text="Перекрашиваем иконку мобильного виджета",
        valid_from="2026-09-05",
        source="Встречи/2026-09-05_дизайн",
    )
    new_v2 = tl.FactEntry(
        kind="decision",
        text="Платёжный шлюз переводится на протокол v2, от v1 отказываемся",
        valid_from="2026-10-12",
        source="Встречи/2026-10-12_релиз",
    )

    scored_pairs: list[tuple[str, str]] = []

    def fake_nli(a: str, b: str) -> float:
        scored_pairs.append((a, b))
        if "v1" in a and "v2" in b:
            return 0.99
        if "100 запросов" in a and "v2" in b:
            return 0.78
        return 0.05

    updated, conflicts = tl.reconcile_decision(
        new_v2, [old_v1, old_ambig, unrelated], contradict_scorer=fake_nli,
    )

    # Unrelated decision skipped before calling NLI scorer
    assert all("иконку" not in p[0] and "иконку" not in p[1] for p in scored_pairs)
    by_src = {e.source: e for e in updated}
    # Even at score=0.99, NLI MUST NOT auto-supersede; both conflicts go to human review
    assert by_src["Встречи/2026-08-01_старт"].status == "active"
    assert by_src["Встречи/2026-09-01_лимит"].status == "active"
    assert len(conflicts) == 2
    assert all(c.action == "review" for c in conflicts)

    # Explicit supersession works only via mark_superseded
    explicit = tl.mark_superseded(
        updated,
        old_source="Встречи/2026-08-01_старт",
        new_source="Встречи/2026-10-12_релиз",
        invalid_at="2026-10-12",
    )
    by_src_after = {e.source: e for e in explicit}
    assert by_src_after["Встречи/2026-08-01_старт"].status == "superseded"
    assert by_src_after["Встречи/2026-08-01_старт"].superseded_by == "Встречи/2026-10-12_релиз"
    assert by_src_after["Встречи/2026-08-01_старт"].invalid_at == "2026-10-12"


def test_nli_label_indices_and_contradict_prob(tmp_path: pathlib.Path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"id2label": {"0": "CONTRADICTION", "1": "NEUTRAL", "2": "ENTAILMENT"}}),
        encoding="utf-8",
    )
    assert nli._label_indices(cfg) == (2, 0)

    monkeypatch.setattr(nli, "_contradict_index", 0)
    monkeypatch.setattr(nli, "_entail_index", 2)
    monkeypatch.setattr(nli, "_softmax_probs", lambda p, h: [0.91, 0.06, 0.03])
    assert nli.contradict_prob("a", "b") == 0.91
    assert nli.entail_prob("a", "b") == 0.03


def test_sleep_time_meeting_prep_contract_and_daemon_context(tmp_path: pathlib.Path, monkeypatch):
    import datetime as dt

    g = tmp_path / "graph"
    other_g = tmp_path / "other_graph"
    other_g.mkdir()
    _write(g / "_MOC.md", "# Общий MOC\nОбщая карта графа.\n")
    _write(
        g / "Встречи/2026-10-12_шлюз.md",
        "# Встреча по шлюзу\n\n## Решения\n"
        "- Утвердили SLA 200 мс для шлюза\n\n## Открыто\n"
        "- [ ] Проверить резервный канал @Мария\n",
    )
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE, include_archive=True)
    today = dt.date.today().isoformat()
    gid = tl.graph_identity_hash(g)

    data_root = tmp_path / "root"
    prep_file = data_root / "data/meeting_prep_today.md"
    doc = tl.compile_meeting_prep_doc(
        proj,
        [tl.MeetingEvent(title="Синк по шлюзу", start_time="11:00", attendees=("Мария",))],
        graph_id=gid,
        today=today,
        budget_chars=1200,
    )
    assert doc
    _write(prep_file, doc)

    monkeypatch.setattr(daemon, "_root", lambda: data_root)
    monkeypatch.setattr(daemon.graphs, "graph_dir", lambda cfg: g)

    # Matching (today, graph_id) augments _MOC.md instead of blindly wiping it
    cfg = {"sufler": {"graph_context_chars": 2500, "daily_graph_prep": True}}
    assert "Подготовка к встречам дня" not in daemon.load_graph_context({"sufler": {}})
    cloud = {**cfg, "llm": {"engine": "cloud"}}
    assert "Подготовка к встречам дня" not in daemon.load_graph_context(cloud)
    ctx_fresh = daemon.load_graph_context(cfg)
    assert ctx_fresh.startswith("# Общий MOC")
    assert "Подготовка к встречам дня" in ctx_fresh
    assert "SLA 200 мс" in ctx_fresh
    assert "Общий MOC" in ctx_fresh

    # A full map and two recent meetings still leave room for an opted-in brief.
    _write(g / "_MOC.md", "# Общий MOC\n" + "x" * 1500)
    for day in ("13", "14"):
        _write(g / f"Встречи/2026-10-{day}.md", f"Meeting {day}\n" + "y" * 1000)
    full = daemon.load_graph_context(cfg)
    assert len(full) <= 2500
    assert full.startswith("# Общий MOC")
    assert "Meeting 13" in full and "Meeting 14" in full
    assert "Подготовка к встречам дня" in full
    assert "SLA 200 мс" in full

    # Wrong graph_id is strictly rejected
    assert tl.read_valid_meeting_prep(
        prep_file, data_dir=data_root / "data",
        expected_graph_id=tl.graph_identity_hash(other_g), today=today,
    ) == ""

    # Yesterday's date is strictly rejected even if file mtime is fresh
    assert tl.read_valid_meeting_prep(
        prep_file, data_dir=data_root / "data",
        expected_graph_id=gid, today="2099-01-01",
    ) == ""

    # Stale prep (> 18h) is rejected and daemon falls back cleanly to _MOC.md only
    old_ts = time.time() - 24 * 3600
    os.utime(prep_file, (old_ts, old_ts))
    ctx_stale = daemon.load_graph_context(cfg)
    assert "Общий MOC" in ctx_stale
    assert "Подготовка к встречам дня" not in ctx_stale

    # Oversized prep (> 64 KiB) is strictly rejected
    big_doc = doc + ("x" * (70 * 1024))
    _write(prep_file, big_doc)
    assert tl.read_valid_meeting_prep(
        prep_file, data_dir=data_root / "data", expected_graph_id=gid, today=today,
    ) == ""


def test_reconcile_allows_re_adoption_after_superseded():
    old_superseded = tl.FactEntry(
        kind="decision",
        text="Используем PostgreSQL для проекции",
        valid_from="2026-08-01",
        source="Встречи/2026-08-01",
        status="superseded",
        superseded_by="Встречи/2026-09-01",
    )
    re_adopted = tl.FactEntry(
        kind="decision",
        text="Используем PostgreSQL для проекции",
        valid_from="2026-10-15",
        source="Встречи/2026-08-01",
        status="active",
    )
    updated, conflicts = tl.reconcile_decision(
        re_adopted, [old_superseded], contradict_scorer=lambda a, b: 0.0,
    )
    assert conflicts == []
    assert len(updated) == 2
    assert any(e.status == "active" and e.valid_from == "2026-10-15" for e in updated)


def test_source_and_dates_do_not_reactivate_superseded_decision(tmp_path):
    old = tl.FactEntry("decision", "Use v1", "2026-10-11", "Meetings/start", status="superseded")
    graph = tmp_path / "graph"
    _write(graph / "Meetings/start.md", tl.format_entry(old))
    proj = gp.open_projection(graph, tmp_path / "cache", schema=CHAROITE)
    assert not proj.decisions(status="active")
    assert len(proj.decisions(status="superseded")) == 1
    assert not tl.build_default_prep(proj)
