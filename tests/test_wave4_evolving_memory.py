"""Tests for Wave 4: owner semantic ledger, GraphProjection v2, belief revision, and dossier compaction."""
from __future__ import annotations

import datetime as dt
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from charoite_graph import dossier  # noqa: E402
from charoite_graph import dossier_compaction as dc  # noqa: E402
from charoite_graph import graph_projection as gp  # noqa: E402
from charoite_graph import owner_ledger as ol  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
from charoite_graph import temporal_ledger as tl  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _sample_vault(root: pathlib.Path) -> pathlib.Path:
    g = root / "graph"
    _write(
        g / "Встречи/2026-09-10_архитектура.md",
        "# Архитектура сервиса\n\n"
        "## Решения\n"
        "- Используем протокол REST для шлюза\n"
        "- Включаем кэширование токенов на 10 минут\n\n"
        "## Открыто\n"
        "- [ ] Подготовить стенд нагрузки @Анна\n",
    )
    _write(
        g / "Встречи/2026-11-15_пересмотр.md",
        "# Пересмотр шлюза\n\n"
        "## Решения\n"
        "- Отказываемся от протокола REST и переходим на gRPC для шлюза\n\n"
        "## Блокеры\n"
        "- Нет сертификатов для gRPC стенда\n",
    )
    _write(
        g / "Досье/Шлюз.md",
        "---\ntype: досье\nтема: Шлюз\nотпечаток: abc123\n---\n\n"
        "# Досье: Шлюз\n\n"
        "> Собрано автоматически ночным проходом. Правки руками сохранятся:\n"
        "> при пересборке раздел «Правки автора» не трогается.\n\n"
        "## Сейчас\n- Шлюз в работе.\n\n"
        "## Как пришли\n"
        "- 2026-09-10: Обсудили REST [[Встречи/2026-09-10_архитектура]]\n\n"
        "## Решено\n"
        "- Используем протокол REST для шлюза [[Встречи/2026-09-10_архитектура]]\n\n"
        "## Открыто\n"
        "- Проверить нагрузку\n\n"
        "## Кто в теме\n- Анна\n\n"
        "## Источники\n- [[Встречи/2026-09-10_архитектура]]\n\n"
        "## Правки автора\n- Важная ручная заметка владельца\n",
    )
    return g


def _build_valid_dossier(
    history_lines: list[str],
    *,
    decisions: list[str] | None = None,
    open_items: list[str] | None = None,
    sources: list[str] | None = None,
    manual: str = "- Ручная заметка владельца: не трогать!",
) -> str:
    dec_block = "\n".join(decisions or ["- Утвердили новый протокол [[Встречи/2026-11-15_пересмотр]]"])
    open_block = "\n".join(open_items or ["- [ ] Проверить нагрузку на шлюз [[Встречи/2026-11-15_пересмотр]]"])
    src_block = "\n".join(sources or ["- [[Встречи/2026-01-10_старт]]", "- [[Встречи/2026-11-15_пересмотр]]"])
    hist_block = "\n".join(history_lines)
    return (
        "---\n"
        "type: досье\n"
        "тема: Шлюз\n"
        "отпечаток: deadbeef1234\n"
        "---\n\n"
        "# Досье: Шлюз\n\n"
        "> Собрано автоматически ночным проходом. Правки руками сохранятся:\n"
        "> при пересборке раздел «Правки автора» не трогается.\n\n"
        "## Сейчас\n"
        "- Сервис в эксплуатации.\n\n"
        "## Как пришли\n"
        f"{hist_block}\n\n"
        "## Решено\n"
        f"{dec_block}\n\n"
        "## Открыто\n"
        f"{open_block}\n\n"
        "## Кто в теме\n"
        "- Команда платформы\n\n"
        "## Источники\n"
        f"{src_block}\n\n"
        "## Правки автора\n"
        f"{manual}\n"
    )


# ─────────────────────────── Owner Ledger ───────────────────────────


def test_make_fact_id_is_deterministic_and_normalizes_text():
    id1 = ol.make_fact_id("Встречи/2026-10-01.md", "decision", "Ёлка  зелёная", "2026-10-01")
    id2 = ol.make_fact_id("Встречи/2026-10-01.md", "DECISION", "~~елка зеленая~~", "2026-10-01")
    assert id1 == id2
    assert id1.startswith("f_") and len(id1) == 18

    id_dup = ol.make_fact_id("Встречи/2026-10-01.md", "decision", "Ёлка зелёная", "2026-10-01", occurrence=2)
    assert id_dup == f"{id1}#2"

    id_other = ol.make_fact_id("Встречи/2026-10-02.md", "decision", "Ёлка зелёная", "2026-10-01")
    assert id_other != id1


def test_owner_ledger_roundtrip_escaping_and_malformed_diagnostics():
    act = ol.OwnerAct(
        acted_at="2026-12-19T10:15:00+03:00",
        action="supersede",
        target_fact_id="f_0123456789abcdef",
        by_fact_id="f_fedcba9876543210",
        by_source="[[Встречи/2026-11-15_пересмотр]]",
        reason='перешли на gRPC | причина: "производительность"',
        quote='Старый вариант: "REST" | отменён',
    )
    line = ol.format_owner_act(act)
    raw = (
        "# Header\n\n"
        f"{line}\n"
        "- [owner_act] 2026-12-19 | act: unknown_action | target: f_0123456789abcdef\n"
        "- [owner_act] 2026-12-19 | act: confirm\n"
        "- [owner_act] 2026-12-19 | act: confirm | target: f_1111111111111111 | reason: \"unterminated\n"
        "- [owner_act] 2026-12-19 | act: confirm | act: confirm | target: f_1111111111111111\n"
        "- [owner_act] 2026-12-19 | bad_segment | target: f_1111111111111111\n"
        "- [owner_act] 2026-12-20T09:00:00Z | act: confirm | target: f_1111111111111111\n"
    )
    parsed = ol.parse_owner_ledger(raw)
    assert len(parsed.acts) == 2
    assert len(parsed.errors) == 5
    assert [e.line_no for e in parsed.errors] == [4, 5, 6, 7, 8]
    a0 = parsed.acts[0]
    assert a0.action == "supersede"
    assert a0.by_source == "Встречи/2026-11-15_пересмотр"
    assert a0.reason == 'перешли на gRPC | причина: "производительность"'
    assert a0.quote == 'Старый вариант: "REST" | отменён'
    assert a0.line_no == 3


def test_owner_act_validation_rejects_bad_inputs():
    with pytest.raises(ValueError, match="acted_at"):
        ol.validate_owner_act(ol.OwnerAct("not-a-date", "confirm", "f_1234567890abcdef"))
    with pytest.raises(ValueError, match="acted_at"):
        ol.validate_owner_act(ol.OwnerAct("2026-02-30", "confirm", "f_1234567890abcdef"))
    with pytest.raises(ValueError, match="acted_at"):
        ol.validate_owner_act(ol.OwnerAct("2026-99-99T25:00:00Z", "confirm", "f_1234567890abcdef"))
    with pytest.raises(ValueError, match="acted_at"):
        ol.validate_owner_act(ol.OwnerAct("0001-01-01T00:00:00+03:00", "confirm", "f_1234567890abcdef"))
    with pytest.raises(ValueError, match="acted_at"):
        ol.validate_owner_act(ol.OwnerAct("9999-12-31T23:59:59-03:00", "confirm", "f_1234567890abcdef"))
    # Overflow timestamps in ledger go to errors without crashing parse_owner_ledger
    overflow_raw = (
        "- [owner_act] 0001-01-01T00:00:00+03:00 | act: confirm | target: f_1111111111111111\n"
        "- [owner_act] 2026-12-19 | act: confirm | target: f_2222222222222222\n"
    )
    overflow_parsed = ol.parse_owner_ledger(overflow_raw)
    assert len(overflow_parsed.errors) == 1 and overflow_parsed.errors[0].line_no == 1
    assert len(overflow_parsed.acts) == 1 and overflow_parsed.acts[0].target_fact_id == "f_2222222222222222"
    with pytest.raises(ValueError, match="unsupported"):
        ol.validate_owner_act(ol.OwnerAct("2026-12-19", "delete_all", "f_1234567890abcdef"))
    with pytest.raises(ValueError, match="target_fact_id"):
        ol.validate_owner_act(ol.OwnerAct("2026-12-19", "confirm", "bad id with space"))
    with pytest.raises(ValueError, match="by_fact_id"):
        ol.validate_owner_act(ol.OwnerAct("2026-12-19", "supersede", "f_1234567890abcdef", by_fact_id="a|b"))
    with pytest.raises(ValueError, match="source"):
        ol.validate_owner_act(ol.OwnerAct("2026-12-19", "supersede", "f_1234567890abcdef", by_source="a|b"))


def test_resolve_effective_acts_uses_normalized_utc_and_precision():
    # 14:00+03:00 == 11:00Z < 12:00Z even though "14" > "12" lexicographically
    acts_tz = [
        ol.OwnerAct("2026-12-19T14:00:00+03:00", "confirm", "f_aaaaaaaaaaaaaaaa", line_no=2),
        ol.OwnerAct("2026-12-19T12:00:00Z", "reject", "f_aaaaaaaaaaaaaaaa", line_no=1),
    ]
    eff_tz = ol.resolve_effective_acts(acts_tz)
    assert eff_tz["f_aaaaaaaaaaaaaaaa"].action == "reject"

    # 09:00Z == 09:00:00Z < 09:00:59Z even though ord('Z') > ord(':')
    acts_prec = [
        ol.OwnerAct("2026-12-19T09:00Z", "confirm", "f_bbbbbbbbbbbbbbbb", line_no=2),
        ol.OwnerAct("2026-12-19T09:00:59Z", "supersede", "f_bbbbbbbbbbbbbbbb", line_no=1),
    ]
    eff_prec = ol.resolve_effective_acts(acts_prec)
    assert eff_prec["f_bbbbbbbbbbbbbbbb"].action == "supersede"

    # Unicode line separator inside text does not shift physical line numbers
    raw = (
        "# Header\n"
        "- [owner_act] 2026-12-19 | act: confirm | target: f_1111111111111111 | reason: \"a\u2028b\"\n"
        "- [owner_act] 2026-12-19 | act: reject | target: f_2222222222222222\n"
    )
    parsed = ol.parse_owner_ledger(raw)
    assert not parsed.errors
    assert [a.line_no for a in parsed.acts] == [2, 3]


def test_append_owner_act_safety_cas_and_symlink_guards(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch):
    g = tmp_path / "vault"
    g.mkdir()
    act1 = ol.OwnerAct("2026-12-19T10:00:00Z", "confirm", "f_aaaaaaaaaaaaaaaa", reason="ok")
    act2 = ol.OwnerAct("2026-12-19T11:00:00Z", "close_loop", "f_bbbbbbbbbbbbbbbb", reason="done")

    p1 = ol.append_owner_act(g, act1)
    assert p1.exists()
    # Append without trailing newline in existing file still separates cleanly
    p1.write_text(p1.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    p2 = ol.append_owner_act(g, act2)
    assert p2 == p1
    parsed = ol.read_owner_ledger(g)
    assert len(parsed.acts) == 2
    assert not parsed.errors

    # Unsafe rel_path rejected
    with pytest.raises(ValueError, match="unsafe|relative"):
        ol.append_owner_act(g, act1, rel_path="../escape.md")
    with pytest.raises(ValueError, match="relative"):
        ol.append_owner_act(g, act1, rel_path="/tmp/escape.md")

    # Missing or symlink graph dir rejected
    with pytest.raises(ValueError, match="unavailable"):
        ol.append_owner_act(tmp_path / "missing", act1)
    sym_root = tmp_path / "sym_vault"
    sym_root.symlink_to(g)
    with pytest.raises(ValueError, match="unavailable"):
        ol.append_owner_act(sym_root, act1)

    # Empty existing ledger file appends cleanly without leading blank line
    empty_rel = "_memory/_empty.md"
    empty_file = g / empty_rel
    empty_file.write_text("", encoding="utf-8")
    ol.append_owner_act(g, act1, rel_path=empty_rel)
    assert empty_file.read_text(encoding="utf-8").startswith("- [owner_act] ")

    # Boundary: exact MAX_LEDGER_BYTES allowed, +1 byte rejected
    exact_size = len(empty_file.read_bytes())
    monkeypatch.setattr(ol, "MAX_LEDGER_BYTES", exact_size)
    ol.append_owner_act(g, act2, rel_path=empty_rel)
    with pytest.raises(ValueError, match="exceeds"):
        ol.append_owner_act(g, act2, rel_path=empty_rel)
    monkeypatch.undo()

    # Symlink parent and symlink target rejected
    outside = tmp_path / "outside.md"
    outside.write_text("secret\n", encoding="utf-8")
    sym_dir = g / "_symdir"
    sym_dir.symlink_to(tmp_path)
    with pytest.raises(ValueError, match="symlink"):
        ol.append_owner_act(g, act1, rel_path="_symdir/outside.md")
    sym_file = g / "_memory" / "_link.md"
    sym_file.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        ol.append_owner_act(g, act1, rel_path="_memory/_link.md")

    # Oversized ledger rejected
    monkeypatch.setattr(ol, "MAX_LEDGER_BYTES", 64)
    with pytest.raises(ValueError, match="exceeds"):
        ol.append_owner_act(g, act2)
    monkeypatch.undo()

    # Invalid UTF-8 bytes in existing ledger fail strictly without corrupting file
    bad_rel = "_memory/_bad_utf8.md"
    bad_file = g / bad_rel
    bad_bytes = b"# ledger\n\xff\xfe\n"
    bad_file.write_bytes(bad_bytes)
    with pytest.raises(ValueError, match="invalid UTF-8"):
        ol.append_owner_act(g, act1, rel_path=bad_rel)
    assert bad_file.read_bytes() == bad_bytes

    # Short os.read loops to EOF without silent truncation
    import os as _os
    real_os_read = _os.read
    monkeypatch.setattr(_os, "read", lambda fd, n: real_os_read(fd, min(n, 16)))
    p_short = ol.append_owner_act(g, ol.OwnerAct("2026-12-19T12:00:00Z", "reject", "f_cccccccccccccccc"))
    monkeypatch.undo()
    assert len(ol.read_owner_ledger(g).acts) == 3
    assert p_short == p1

    # CAS retry recovers on transient conflict and raises when retries are exhausted
    real_write = safe_write.write_text
    calls = {"n": 0}

    def flaky_write(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return False
        return real_write(*args, **kwargs)

    monkeypatch.setattr(safe_write, "write_text", flaky_write)
    ol.append_owner_act(g, ol.OwnerAct("2026-12-19T13:00:00Z", "confirm", "f_dddddddddddddddd"))
    assert calls["n"] == 2
    assert len(ol.read_owner_ledger(g).acts) == 4

    monkeypatch.setattr(safe_write, "write_text", lambda *a, **k: False)
    with pytest.raises(RuntimeError, match="conflict"):
        ol.append_owner_act(g, act1, max_cas_retries=2)


# ──────────────────── GraphProjection v2 + Rebuild Determinism ────────────────────


def test_projection_v2_owner_acts_survive_full_sqlite_rebuild(tmp_path: pathlib.Path):
    g = _sample_vault(tmp_path)
    db = tmp_path / "cache" / "proj.sqlite"
    proj = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)
    st = proj.sync()
    assert st.added == 3
    assert st.ledger_errors == 0

    decs = proj.decisions(include_archive=False, exclude_derived=True)
    rest_dec = next(d for d in decs if "протокол REST" in d["text"])
    cache_dec = next(d for d in decs if "кэширование токенов" in d["text"])
    grpc_dec = next(d for d in decs if "переходим на gRPC" in d["text"])

    loops = proj.open_loops(status="open", exclude_derived=True)
    stand_loop = next(it for it in loops if "стенд нагрузки" in it["text"])
    cert_blocker = next(it for it in loops if "сертификатов" in it["text"])

    # Apply a full set of semantic owner decisions immediately
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T09:00:00+03:00",
        action="supersede",
        target_fact_id=rest_dec["fact_id"],
        by_fact_id=grpc_dec["fact_id"],
        by_source="Встречи/2026-11-15_пересмотр",
        reason="перешли на gRPC",
    ))
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T09:05:00+03:00",
        action="confirm",
        target_fact_id=grpc_dec["fact_id"],
        reason="подтверждено на ревью",
    ))
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T09:10:00+03:00",
        action="reject",
        target_fact_id=cache_dec["fact_id"],
        reason="ошибочная трактовка фразы",
    ))
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T09:15:00+03:00",
        action="close_loop",
        target_fact_id=stand_loop["fact_id"],
        by_source="Встречи/2026-11-15_пересмотр",
        reason="стенд готов",
    ))
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T09:20:00+03:00",
        action="close_loop",
        target_fact_id=cert_blocker["fact_id"],
        reason="выдали сертификат",
    ))
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T09:25:00+03:00",
        action="reopen_loop",
        target_fact_id=cert_blocker["fact_id"],
        reason="сертификат просрочен",
    ))

    # Verify immediate projection state (without walking the whole vault)
    assert proj.fact_by_id(rest_dec["fact_id"])["status"] == "superseded"
    assert proj.fact_by_id(rest_dec["fact_id"])["superseded_by"] == "Встречи/2026-11-15_пересмотр"
    assert proj.fact_by_id(grpc_dec["fact_id"])["origin"] == "owner_confirmed"
    assert proj.fact_by_id(grpc_dec["fact_id"])["status"] == "active"
    assert proj.fact_by_id(cache_dec["fact_id"])["status"] == "rejected"
    assert proj.fact_by_id(stand_loop["fact_id"])["status"] == "closed"
    assert proj.fact_by_id(cert_blocker["fact_id"])["status"] == "active"

    # Rejected fact hidden by default, visible when requested
    assert all(d["fact_id"] != cache_dec["fact_id"] for d in proj.decisions(include_archive=False))
    rej = proj.decisions(status="rejected", include_archive=False)
    assert len(rej) == 1 and rej[0]["fact_id"] == cache_dec["fact_id"]

    # Ledger file itself is never indexed as a regular document or FTS hit
    assert not proj.search_fts("owner_act")
    assert proj.stats()["files"] == 3

    snap_decisions = proj.decisions(include_archive=True, include_rejected=True)
    snap_loops = proj.open_loops(status="all", include_archive=True, include_rejected=True)
    snap_actions = proj.owner_actions()
    snap_revisions = proj.belief_revisions()
    snap_stats = proj.stats()

    # Delete SQLite cache completely and rebuild from Markdown SoT
    db.unlink()
    proj2 = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)
    st2 = proj2.sync()
    assert st2.added == 3 and st2.ledger_errors == 0

    assert proj2.decisions(include_archive=True, include_rejected=True) == snap_decisions
    assert proj2.open_loops(status="all", include_archive=True, include_rejected=True) == snap_loops
    assert proj2.owner_actions() == snap_actions
    assert proj2.belief_revisions() == snap_revisions
    assert proj2.stats() == snap_stats


def test_anti_self_contamination_and_nli_non_autosupersede(tmp_path: pathlib.Path):
    g = _sample_vault(tmp_path)
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE, include_archive=False)

    # Dossier facts are tagged `dossier_derived` and excluded from conflict detection
    all_decs = proj.decisions(include_archive=False)
    dossier_decs = [d for d in all_decs if d["rel"].startswith("Досье/")]
    assert dossier_decs and all(d["origin"] == "dossier_derived" for d in dossier_decs)

    def scorer(a: str, b: str) -> float:
        pair = (a + " " + b).lower()
        return 0.91 if ("rest" in pair and "grpc" in pair) else 0.05

    # Regression: record_nli_conflict(..., mark_disputed=False) keeps status='active' across unrelated sync()
    conflicts_unmarked = tl.find_decision_conflicts(
        proj,
        contradict_scorer=scorer,
        record_candidates=True,
        mark_disputed=False,
        decided_at="2026-12-19",
    )
    assert len(conflicts_unmarked) == 1
    c0 = conflicts_unmarked[0]
    assert proj.fact_by_id(c0.old_entry.fact_id)["status"] == "active"
    _write(g / "Заметки/2026-12-19_прочее.md", "# Прочее\n- Обычная заметка\n")
    proj.sync()
    assert proj.fact_by_id(c0.old_entry.fact_id)["status"] == "active"

    conflicts = tl.find_decision_conflicts(
        proj,
        contradict_scorer=scorer,
        record_candidates=True,
        mark_disputed=True,
        decided_at="2026-12-19",
    )
    # Exactly one primary conflict between the two meetings; dossier never self-contaminates
    assert len(conflicts) == 1
    c = conflicts[0]
    assert c.action == "review"
    assert not c.old_entry.source.startswith("Досье/")
    assert not c.new_entry.source.startswith("Досье/")

    # NLI candidate NEVER auto-supersedes; old decision is at most `disputed`
    old_row = proj.fact_by_id(c.old_entry.fact_id)
    assert old_row is not None
    assert old_row["status"] == "disputed"
    revs = proj.belief_revisions(fact_id=c.old_entry.fact_id, decided_by="nli_candidate")
    assert len(revs) == 1 and revs[0]["status"] == "candidate" and revs[0]["mark_disputed"] == 1

    # Re-recording the same pair with mark_disputed=False clears the stale disputed mark
    assert proj.record_nli_conflict(c.old_entry.fact_id, c.new_entry.fact_id, 0.91, mark_disputed=False) is True
    assert proj.fact_by_id(c.old_entry.fact_id)["status"] == "active"
    # Re-mark disputed before owner confirmation check
    assert proj.record_nli_conflict(c.old_entry.fact_id, c.new_entry.fact_id, 0.91, mark_disputed=True) is True
    assert proj.fact_by_id(c.old_entry.fact_id)["status"] == "disputed"

    # Once owner confirms, NLI cannot reopen or override the owner verdict
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T12:00:00Z",
        action="confirm",
        target_fact_id=c.old_entry.fact_id,
        reason="оба протокола нужны для разных контуров",
    ))
    assert proj.fact_by_id(c.old_entry.fact_id)["status"] == "active"
    assert proj.fact_by_id(c.old_entry.fact_id)["origin"] == "owner_confirmed"
    assert proj.record_nli_conflict(c.old_entry.fact_id, c.new_entry.fact_id, 0.95, mark_disputed=True) is False
    assert tl.find_decision_conflicts(proj, contradict_scorer=scorer) == []

    # Regression: >500 later unrelated acts do not evict earlier owner confirmation
    ledger_file = ol.ledger_path(g)
    extra_lines = [
        ol.format_owner_act(ol.OwnerAct("2026-12-19T12:05:00Z", "merge_decision", f"f_{i:016x}"))
        for i in range(510)
    ]
    ledger_file.write_text(
        ledger_file.read_text(encoding="utf-8") + "\n".join(extra_lines) + "\n",
        encoding="utf-8",
    )
    proj.sync()
    assert tl.find_decision_conflicts(proj, contradict_scorer=scorer) == []

    # Regression: changing confirm -> reopen_loop re-enables conflict detection (effective LWW, not history)
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T13:00:00Z",
        action="reopen_loop",
        target_fact_id=c.old_entry.fact_id,
        reason="пересмотреть решение заново",
    ))
    reopened = tl.find_decision_conflicts(proj, contradict_scorer=scorer)
    assert len(reopened) == 1
    assert reopened[0].old_entry.fact_id == c.old_entry.fact_id

    # Regression: confirming new_entry endpoint also blocks NLI conflict on both ends
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T14:00:00Z",
        action="confirm",
        target_fact_id=c.new_entry.fact_id,
        reason="подтверждён второй конец",
    ))
    assert proj.record_nli_conflict(c.old_entry.fact_id, c.new_entry.fact_id, 0.95) is False
    assert tl.find_decision_conflicts(proj, contradict_scorer=scorer) == []


def test_corrupt_ledger_line_is_fail_visible_without_breaking_sync(tmp_path: pathlib.Path):
    g = _sample_vault(tmp_path)
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE, include_archive=False)
    dec = proj.decisions(include_archive=False, exclude_derived=True)[0]
    ledger_file = ol.ledger_path(g)
    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    valid_line = ol.format_owner_act(ol.OwnerAct("2026-12-19", "confirm", dec["fact_id"]))
    ledger_file.write_text(
        f"# Owner ledger\n- [owner_act] broken line\n{valid_line}\n",
        encoding="utf-8",
    )
    st = proj.sync()
    assert st.ledger_errors == 1
    assert proj.fact_by_id(dec["fact_id"])["origin"] == "owner_confirmed"


# ──────────────────── Threshold-Triggered Dossier Compaction ────────────────────


def test_should_compact_thresholds_and_incomplete_dossier_veto():
    today = dt.date(2026, 12, 19)
    recent_only = _build_valid_dossier([
        "- 2026-12-10: Свежее событие 1 [[Встречи/2026-12-10_а]]",
        "- 2026-12-15: Свежее событие 2 [[Встречи/2026-12-15_б]]",
    ])
    d_small = dc.should_compact(recent_only, today=today)
    assert not d_small.needed
    assert d_small.reason == "below_thresholds"

    aged_lines = [
        f"- 2026-01-{day:02d}: Старый этап {day} [[Встречи/2026-01-{day:02d}_этап]]"
        for day in range(1, 10)
    ] + ["- 2026-12-15: Свежее событие [[Встречи/2026-12-15_свежее]]"]
    aged_doc = _build_valid_dossier(aged_lines)
    d_aged = dc.should_compact(aged_doc, today=today, min_old_entries=8, age_days=90)
    assert d_aged.needed
    assert d_aged.reason.startswith("aged_entries:")
    assert len(d_aged.old_entries) == 9
    assert len(d_aged.recent_entries) == 1

    # Budget threshold triggers even with fewer aged entries if outside recent window
    budget_lines = [
        "- 2026-10-01: " + ("Подробное описание этапа " * 20) + "[[Встречи/2026-10-01_a]]",
        "- 2026-10-15: " + ("Подробное описание этапа " * 20) + "[[Встречи/2026-10-15_b]]",
        "- 2026-12-15: Свежий апдейт [[Встречи/2026-12-15_c]]",
    ]
    budget_doc = _build_valid_dossier(budget_lines)
    d_budget = dc.should_compact(budget_doc, today=today, budget_chars=1200, trigger_ratio=0.75)
    assert d_budget.needed
    assert d_budget.reason.startswith("budget_ratio:")

    # Damaged/incomplete dossier is never eligible
    d_bad = dc.should_compact("# Not a valid dossier\n## Как пришли\n- 2025-01-01: x\n", today=today)
    assert not d_bad.needed


def test_apply_compaction_conserves_invariants_and_rejects_violations():
    history = [
        "- 2026-01-10: Запустили пилот [[Встречи/2026-01-10_старт]]",
        "- 2026-02-12: Выбрали базовый стек [[Встречи/2026-02-12_стек]]",
        "- 2026-12-15: Выкатили обновление [[Встречи/2026-12-15_релиз]]",
    ]
    doc = _build_valid_dossier(history)
    summary = (
        "В январе–феврале 2026 запустили пилот и выбрали базовый стек:\n"
        "- 2026-01-10: пилот запущен [[Встречи/2026-01-10_старт]]\n"
        "- Источники сводки: [[Встречи/2026-01-10_старт]], [[Встречи/2026-02-12_стек]]"
    )
    res = dc.apply_compaction(doc, summary, cutoff_date="2026-09-01", version=1)
    assert res.compacted_count == 2
    assert "<!-- compaction:start v1 cutoff:2026-09-01 -->" in res.text
    assert "### Архивная сводка (до 2026-09-01)" in res.text
    assert "<!-- compaction:end -->" in res.text
    assert "2026-12-15: Выкатили обновление" in res.text
    assert "2026-01-10: Запустили пилот" not in res.text

    parsed = dossier._parse_dossier(res.text)
    assert parsed.complete
    assert parsed.manual == "- Ручная заметка владельца: не трогать!"

    # Second compaction (v2) keeps dated bullets inside v1 archive block from leaking and enforces v1 links
    doc_v2_input = res.text.replace(
        "- 2026-12-15: Выкатили обновление [[Встречи/2026-12-15_релиз]]",
        "- 2026-09-20: Промежуточный этап [[Встречи/2026-09-20_мид]]\n"
        "- 2026-12-15: Выкатили обновление [[Встречи/2026-12-15_релиз]]",
    )
    with pytest.raises(dc.CompactionRefused, match="links"):
        dc.apply_compaction(
            doc_v2_input,
            "Потеряли ссылку из v1 [[Встречи/2026-09-20_мид]]",
            cutoff_date="2026-10-01",
            version=2,
        )
    summary_v2 = (
        "История с января по сентябрь 2026 свёрнута.\n"
        "- Источники сводки: [[Встречи/2026-01-10_старт]], "
        "[[Встречи/2026-02-12_стек]], [[Встречи/2026-09-20_мид]]"
    )
    res2 = dc.apply_compaction(doc_v2_input, summary_v2, cutoff_date="2026-10-01", version=2)
    assert res2.version == 2
    assert "<!-- compaction:start v2 cutoff:2026-10-01 -->" in res2.text
    assert res2.text.count("### Архивная сводка") == 1
    assert "2026-01-10: пилот запущен" not in res2.text
    assert dossier._parse_dossier(res2.text).complete

    # Explicit old_entries validation: rejects missing lines and preserves duplicate/matching recent lines
    dup_doc = _build_valid_dossier([
        "- 2026-01-10: Повторяемая запись [[Встречи/2026-01-10_старт]]",
        "- 2026-01-10: Повторяемая запись [[Встречи/2026-01-10_старт]]",
        "- 2026-12-15: Свежий апдейт [[Встречи/2026-12-15_релиз]]",
    ])
    with pytest.raises(dc.CompactionRefused, match="absent"):
        dc.apply_compaction(
            dup_doc,
            "Сводка [[Встречи/2026-01-10_старт]]",
            cutoff_date="2026-09-01",
            old_entries=["- 2026-01-10: Несуществующая строка [[Встречи/2026-01-10_старт]]"],
        )
    res_dup = dc.apply_compaction(
        dup_doc,
        "Сводка [[Встречи/2026-01-10_старт]]",
        cutoff_date="2026-09-01",
        old_entries=["- 2026-01-10: Повторяемая запись [[Встречи/2026-01-10_старт]]"],
    )
    assert res_dup.text.count("2026-01-10: Повторяемая запись") == 1

    # Malformed compaction marker in existing dossier is refused
    unclosed_doc = doc.replace(
        "## Как пришли\n",
        "## Как пришли\n<!-- compaction:start v1 cutoff:2026-05-01 -->\n",
    )
    assert not dc.should_compact(unclosed_doc, today=dt.date(2026, 12, 19)).needed
    with pytest.raises(dc.CompactionRefused, match="unclosed"):
        dc.apply_compaction(unclosed_doc, summary, cutoff_date="2026-09-01")

    # Violation: explicit old_entries must be dated bullets older than cutoff
    with pytest.raises(dc.CompactionRefused, match="older than cutoff"):
        dc.apply_compaction(
            dup_doc,
            "Сводка [[Встречи/2026-12-15_релиз]]",
            cutoff_date="2026-09-01",
            old_entries=["- 2026-12-15: Свежий апдейт [[Встречи/2026-12-15_релиз]]"],
        )

    # Violation: CRLF and Unicode line separators in archived_summary are refused
    with pytest.raises(dc.CompactionRefused, match="line separators"):
        dc.apply_compaction(
            doc,
            "## Правки автора\r\nПодмена [[Встречи/2026-01-10_старт]] [[Встречи/2026-02-12_стек]]",
            cutoff_date="2026-09-01",
        )
    for sep in ("\r", "\x85", "\u2028", "\u2029"):
        with pytest.raises(dc.CompactionRefused, match="line separators"):
            dc.apply_compaction(
                doc,
                f"Сводка{sep}[[Встречи/2026-01-10_старт]] [[Встречи/2026-02-12_стек]]",
                cutoff_date="2026-09-01",
            )

    # Violation: reserved compaction heading or marker inside archived_summary -> CompactionRefused
    with pytest.raises(dc.CompactionRefused, match="compaction"):
        dc.apply_compaction(
            doc,
            "### Архивная сводка (подделка)\n[[Встречи/2026-01-10_старт]] [[Встречи/2026-02-12_стек]]",
            cutoff_date="2026-09-01",
        )
    with pytest.raises(dc.CompactionRefused, match="compaction"):
        dc.apply_compaction(
            doc,
            "<!-- compaction:end -->\n[[Встречи/2026-01-10_старт]] [[Встречи/2026-02-12_стек]]",
            cutoff_date="2026-09-01",
        )

    # Violation: missing source link -> CompactionRefused
    with pytest.raises(dc.CompactionRefused, match="links"):
        dc.apply_compaction(
            doc,
            "Запустили пилот [[Встречи/2026-01-10_старт]]",
            cutoff_date="2026-09-01",
        )

    # Violation: reserved heading injection -> CompactionRefused
    with pytest.raises(dc.CompactionRefused, match="reserved"):
        dc.apply_compaction(
            doc,
            "## Правки автора\nПодмена [[Встречи/2026-01-10_старт]] [[Встречи/2026-02-12_стек]]",
            cutoff_date="2026-09-01",
        )

    # Violation: unclosed code fence breaks dossier structure -> CompactionRefused
    with pytest.raises(dc.CompactionRefused, match="structure"):
        dc.apply_compaction(
            doc,
            "```md\nСводка [[Встречи/2026-01-10_старт]] [[Встречи/2026-02-12_стек]]",
            cutoff_date="2026-09-01",
        )

    # Invalid arguments / empty / no aged entries -> CompactionRefused
    with pytest.raises(dc.CompactionRefused, match="cutoff_date"):
        dc.apply_compaction(doc, summary, cutoff_date="bad-date")
    with pytest.raises(dc.CompactionRefused, match="version"):
        dc.apply_compaction(doc, summary, cutoff_date="2026-09-01", version=0)
    with pytest.raises(dc.CompactionRefused, match="empty"):
        dc.apply_compaction(doc, "   ", cutoff_date="2026-09-01")
    with pytest.raises(dc.CompactionRefused, match="no aged"):
        dc.apply_compaction(doc, summary, cutoff_date="2025-01-01")
    with pytest.raises(dc.CompactionRefused, match="incomplete"):
        dc.apply_compaction("# broken", summary, cutoff_date="2026-09-01")


def test_compact_dossier_file_backup_symlink_and_cas_guards(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    history = [
        "- 2026-01-10: Запустили пилот [[Встречи/2026-01-10_старт]]",
        "- 2026-02-12: Выбрали базовый стек [[Встречи/2026-02-12_стек]]",
        "- 2026-12-15: Выкатили обновление [[Встречи/2026-12-15_релиз]]",
    ]
    doc = _build_valid_dossier(history)
    summary = (
        "Пилот и выбор стека завершены.\n"
        "- Источники сводки: [[Встречи/2026-01-10_старт]], [[Встречи/2026-02-12_стек]]"
    )
    target = _write(tmp_path / "Досье/Шлюз.md", doc)
    backups = tmp_path / "backups"

    res = dc.compact_dossier_file(
        target, summary, cutoff_date="2026-09-01", version=1, backup_dir=backups,
    )
    assert target.read_text(encoding="utf-8") == res.text
    bfiles = list(backups.glob("Шлюз.pre-compact-v1-*.md"))
    assert len(bfiles) == 1
    assert bfiles[0].read_text(encoding="utf-8") == doc

    # Missing file rejected
    with pytest.raises(dc.CompactionRefused, match="missing"):
        dc.compact_dossier_file(tmp_path / "Досье/Нет.md", summary, cutoff_date="2026-09-01")

    # Symlink target rejected without touching real file
    real = _write(tmp_path / "Досье/Реал.md", doc)
    link = tmp_path / "Досье/Линк.md"
    link.symlink_to(real)
    with pytest.raises(dc.CompactionRefused, match="symlink"):
        dc.compact_dossier_file(link, summary, cutoff_date="2026-09-01")
    assert real.read_text(encoding="utf-8") == doc

    # Symlink backup_dir rejected
    sym_b = tmp_path / "sym_backups"
    sym_b.symlink_to(backups)
    with pytest.raises(dc.CompactionRefused, match="backup_dir"):
        dc.compact_dossier_file(real, summary, cutoff_date="2026-09-01", backup_dir=sym_b)

    # Back-to-back compactions within the same second create distinct backup files
    target.write_text(doc, encoding="utf-8")
    dc.compact_dossier_file(
        target, summary, cutoff_date="2026-09-01", version=1, backup_dir=backups,
    )
    assert len(list(backups.glob("Шлюз.pre-compact-v1-*.md"))) == 2

    # Invalid UTF-8 dossier refused without modifying file or writing a backup
    bad_dossier = tmp_path / "Досье/Битый.md"
    bad_bytes = doc.encode("utf-8") + b"\xff\xfe"
    bad_dossier.write_bytes(bad_bytes)
    bad_backups = tmp_path / "bad_backups"
    with pytest.raises(dc.CompactionRefused, match="invalid UTF-8"):
        dc.compact_dossier_file(bad_dossier, summary, cutoff_date="2026-09-01", backup_dir=bad_backups)
    assert bad_dossier.read_bytes() == bad_bytes
    assert not bad_backups.exists()

    # Nested symlink ancestor in backup_dir rejected consistently both before and inside _before_replace
    sym_parent = tmp_path / "sym_parent"
    sym_parent.symlink_to(backups)
    with pytest.raises(dc.CompactionRefused, match="backup_dir"):
        dc.compact_dossier_file(real, summary, cutoff_date="2026-09-01", backup_dir=sym_parent / "nested" / "dir")

    # System symlink prefix allowlist applies consistently inside _before_replace as well
    allowed_dir = tmp_path / "sys_link"
    allowed_dir.symlink_to(backups)
    monkeypatch.setattr(dc, "_SYSTEM_SYMLINK_PREFIXES", frozenset({str(allowed_dir)}))
    res_sys = dc.compact_dossier_file(
        real, summary, cutoff_date="2026-09-01", backup_dir=allowed_dir / "sub",
    )
    assert real.read_text(encoding="utf-8") == res_sys.text
    monkeypatch.undo()
    real.write_text(doc, encoding="utf-8")

    # Oversized dossier rejected, exact boundary allowed
    exact_bytes = len(real.read_bytes())
    monkeypatch.setattr(dc, "MAX_DOSSIER_BYTES", exact_bytes - 1)
    with pytest.raises(dc.CompactionRefused, match="exceeds"):
        dc.compact_dossier_file(real, summary, cutoff_date="2026-09-01")
    monkeypatch.setattr(dc, "MAX_DOSSIER_BYTES", exact_bytes)
    res_no_backup = dc.compact_dossier_file(real, summary, cutoff_date="2026-09-01", backup_dir=None)
    assert real.read_text(encoding="utf-8") == res_no_backup.text
    monkeypatch.undo()

    # Short os.read loops to EOF without truncation
    import os as _os
    real.write_text(doc, encoding="utf-8")
    real_os_read = _os.read
    monkeypatch.setattr(_os, "read", lambda fd, n: real_os_read(fd, min(n, 32)))
    res_short = dc.compact_dossier_file(real, summary, cutoff_date="2026-09-01")
    monkeypatch.undo()
    assert real.read_text(encoding="utf-8") == res_short.text

    # CAS race: concurrent owner edit blocks overwrite AND writes zero orphan backup files
    real.write_text(doc, encoding="utf-8")
    cas_backups = tmp_path / "cas_backups"
    monkeypatch.setattr(safe_write, "write_text", lambda *a, **k: False)
    with pytest.raises(dc.CompactionRefused, match="concurrently"):
        dc.compact_dossier_file(real, summary, cutoff_date="2026-09-01", backup_dir=cas_backups)
    assert real.read_text(encoding="utf-8") == doc
    assert not list(cas_backups.glob("*"))


def test_verify_compaction_invariants_blocks_every_conservation_breach():
    history = [
        "- 2026-01-10: Старт [[Встречи/2026-01-10_старт]]",
        "- 2026-12-15: Финал [[Встречи/2026-12-15_финал]]",
    ]
    orig = _build_valid_dossier(history)
    # Identical passes
    dc.verify_compaction_invariants(orig, orig, required_link_keys={"2026-01-10_старт"})

    # 1. Broken structure
    with pytest.raises(dc.CompactionRefused, match="structure"):
        dc.verify_compaction_invariants(orig, "# Broken\n")
    # 2. Author edits altered
    with pytest.raises(dc.CompactionRefused, match="Author edits"):
        dc.verify_compaction_invariants(orig, orig.replace("не трогать!", "изменено"))
    # 3. Sources altered
    with pytest.raises(dc.CompactionRefused, match="Sources"):
        dc.verify_compaction_invariants(orig, orig.replace("- [[Встречи/2026-01-10_старт]]", "- [[Встречи/2026-01-99_подмена]]"))
    # 4. Active decision dropped
    with pytest.raises(dc.CompactionRefused, match="active decision"):
        dc.verify_compaction_invariants(orig, orig.replace("- Утвердили новый протокол [[Встречи/2026-11-15_пересмотр]]", "- —"))
    # 5. Active open loop dropped
    with pytest.raises(dc.CompactionRefused, match="open loop"):
        dc.verify_compaction_invariants(orig, orig.replace("- [ ] Проверить нагрузку на шлюз [[Встречи/2026-11-15_пересмотр]]", "- —"))
    # 6. Required source link dropped from history (even if still present in ## Источники!)
    no_hist_link = orig.replace(
        "- 2026-01-10: Старт [[Встречи/2026-01-10_старт]]",
        "- 2026-01-10: Старт без ссылки",
    )
    assert "[[Встречи/2026-01-10_старт]]" in no_hist_link  # still in ## Источники
    with pytest.raises(dc.CompactionRefused, match="history"):
        dc.verify_compaction_invariants(orig, no_hist_link, required_link_keys={"2026-01-10_старт"})

    # 7. Mixed CRLF/LF and pure CRLF newlines rejected consistently before slicing
    mixed_nl = orig.replace("- 2026-01-10: Старт [[Встречи/2026-01-10_старт]]\n", "- 2026-01-10: Старт [[Встречи/2026-01-10_старт]]\r\n")
    with pytest.raises(dc.CompactionRefused, match="line endings"):
        dc.verify_compaction_invariants(orig, mixed_nl)
    with pytest.raises(dc.CompactionRefused, match="line endings"):
        dc.apply_compaction(
            orig.replace("\n", "\r\n"),
            "Сводка [[Встречи/2026-01-10_старт]]",
            cutoff_date="2026-09-01",
        )

    # 8. Duplicate active decision loss caught by Counter (not masked by set)
    dup_dec_orig = _build_valid_dossier(
        history,
        decisions=[
            "- Утвердили новый протокол [[Встречи/2026-11-15_пересмотр]]",
            "- Утвердили новый протокол [[Встречи/2026-11-15_пересмотр]]",
        ],
    )
    dup_dec_dropped = _build_valid_dossier(
        history,
        decisions=["- Утвердили новый протокол [[Встречи/2026-11-15_пересмотр]]"],
    )
    with pytest.raises(dc.CompactionRefused, match="active decision"):
        dc.verify_compaction_invariants(dup_dec_orig, dup_dec_dropped)
