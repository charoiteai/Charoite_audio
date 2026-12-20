"""Tests for Wave 4: owner semantic ledger, GraphProjection v2, belief revision, CLI and MCP."""
from __future__ import annotations

import json
import os
import pathlib
import stat
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from charoite_graph import cli  # noqa: E402
from charoite_graph import graph_projection as gp  # noqa: E402
from charoite_graph import owner_ledger as ol  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
from charoite_graph import temporal_ledger as tl  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
import mcp_server  # noqa: E402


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
        '- [owner_act] 2026-12-19 | act: confirm | target: f_1111111111111111 | reason: "unterminated\n'
        "- [owner_act] 2026-12-19 | act: confirm | act: confirm | target: f_1111111111111111\n"
        "- [owner_act] 2026-12-19 | bad_segment | target: f_1111111111111111\n"
        "- [owner_act] 2026-12-20T09:00:00Z | act: revoke | target: f_1111111111111111\n"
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
    assert parsed.acts[1].action == "revoke"


def test_owner_ledger_keeps_reason_and_quote_readable_in_markdown(tmp_path):
    act = ol.OwnerAct("2026-12-19T10:00:00Z", "confirm", "f_aaaaaaaaaaaaaaaa",
                      reason="Проверено", quote="Текст | цитаты")
    text = ol.append_owner_act(tmp_path, act).read_text(encoding="utf-8")
    assert 'reason: "Проверено"' in text
    assert 'quote: "Текст | цитаты"' in text
    saved, = ol.read_owner_ledger(tmp_path).acts
    assert (saved.reason, saved.quote) == (act.reason, act.quote)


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
    acts_tz = [
        ol.OwnerAct("2026-12-19T14:00:00+03:00", "confirm", "f_aaaaaaaaaaaaaaaa", line_no=2),
        ol.OwnerAct("2026-12-19T12:00:00Z", "reject", "f_aaaaaaaaaaaaaaaa", line_no=1),
    ]
    eff_tz = ol.resolve_effective_acts(acts_tz)
    assert eff_tz["f_aaaaaaaaaaaaaaaa"].action == "reject"

    acts_prec = [
        ol.OwnerAct("2026-12-19T09:00Z", "confirm", "f_bbbbbbbbbbbbbbbb", line_no=2),
        ol.OwnerAct("2026-12-19T09:00:59Z", "supersede", "f_bbbbbbbbbbbbbbbb", line_no=1),
    ]
    eff_prec = ol.resolve_effective_acts(acts_prec)
    assert eff_prec["f_bbbbbbbbbbbbbbbb"].action == "supersede"

    raw = (
        "# Header\n"
        '- [owner_act] 2026-12-19 | act: confirm | target: f_1111111111111111 | reason: "a\u2028b"\n'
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

    # Nested relative path creates missing parent directories (parents=True)
    nested_rel = "_memory/nested/deep/_owner.md"
    nested_p = ol.append_owner_act(g, act1, rel_path=nested_rel, max_cas_retries=0)
    assert nested_p == g / nested_rel
    assert nested_p.is_file()
    # Appending to a file that already ends with '\n' must NOT insert a blank line
    ol.append_owner_act(g, act2, rel_path=nested_rel)
    nested_lines = nested_p.read_text(encoding="utf-8").splitlines()
    assert nested_lines[-2].startswith("- [owner_act] 2026-12-19T10:00:00Z")
    assert nested_lines[-1].startswith("- [owner_act] 2026-12-19T11:00:00Z")

    p1 = ol.append_owner_act(g, act1)
    assert p1.exists()
    # Append without trailing newline in existing file still separates cleanly on its own line
    p1.write_text(p1.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    p2 = ol.append_owner_act(g, act2)
    assert p2 == p1
    p1_lines = p1.read_text(encoding="utf-8").splitlines()
    assert p1_lines[-2].startswith("- [owner_act] 2026-12-19T10:00:00Z")
    assert p1_lines[-1].startswith("- [owner_act] 2026-12-19T11:00:00Z")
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
    real_os_read = os.read
    monkeypatch.setattr(os, "read", lambda fd, n: real_os_read(fd, min(n, 16)))
    p_short = ol.append_owner_act(g, ol.OwnerAct("2026-12-19T12:00:00Z", "reject", "f_cccccccccccccccc"))
    monkeypatch.undo()
    assert len(ol.read_owner_ledger(g).acts) == 3
    assert p_short == p1

    # CAS race on initial creation: another writer creates the file before replace;
    # expect_absent=True must reject the stale create and retry via append without losing either act.
    race_rel = "_memory/_race_create.md"
    race_file = g / race_rel
    real_write = safe_write.write_text
    seen_create_kwargs: list[dict] = []

    def racing_create(path, text, **kwargs):
        seen_create_kwargs.append(dict(kwargs))
        if len(seen_create_kwargs) == 1:
            assert kwargs.get("expect_absent") is True
            assert callable(kwargs.get("before_replace"))
            # Concurrent writer creates the ledger before our create lands
            race_file.write_text(ol._LEDGER_HEADER + ol.format_owner_act(act1) + "\n", encoding="utf-8")
        return real_write(path, text, **kwargs)

    monkeypatch.setattr(safe_write, "write_text", racing_create)
    ol.append_owner_act(g, act2, rel_path=race_rel, max_cas_retries=3)
    monkeypatch.undo()
    assert len(seen_create_kwargs) == 2
    assert seen_create_kwargs[1].get("expect") is not None
    assert callable(seen_create_kwargs[1].get("before_replace"))
    race_acts = ol.read_owner_ledger(g, rel_path=race_rel).acts
    assert [a.target_fact_id for a in race_acts] == [act1.target_fact_id, act2.target_fact_id]

    # TOCTOU symlink swap right before replace must be caught by before_replace guard on both create and append
    toctou_rel = "_memory/_toctou.md"
    toctou_file = g / toctou_rel

    def swap_to_symlink_create(path, text, **kwargs):
        guard = kwargs["before_replace"]
        toctou_file.symlink_to(outside)
        guard(os.lstat(toctou_file))
        return True

    monkeypatch.setattr(safe_write, "write_text", swap_to_symlink_create)
    with pytest.raises(ValueError, match="symlink"):
        ol.append_owner_act(g, act1, rel_path=toctou_rel)
    monkeypatch.undo()
    toctou_file.unlink()
    assert outside.read_text(encoding="utf-8") == "secret\n"

    ol.append_owner_act(g, act1, rel_path=toctou_rel)

    def swap_to_symlink_append(path, text, **kwargs):
        guard = kwargs["before_replace"]
        toctou_file.unlink()
        toctou_file.symlink_to(outside)
        guard(os.lstat(toctou_file))
        return True

    monkeypatch.setattr(safe_write, "write_text", swap_to_symlink_append)
    with pytest.raises(ValueError, match="symlink"):
        ol.append_owner_act(g, act2, rel_path=toctou_rel)
    monkeypatch.undo()
    toctou_file.unlink()
    assert outside.read_text(encoding="utf-8") == "secret\n"

    # CAS retry recovers on transient conflict and raises when retries are exhausted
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


def test_projection_v2_owner_acts_and_revoke_survive_full_sqlite_rebuild(tmp_path: pathlib.Path):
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

    # Apply semantic owner decisions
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

    assert proj.fact_by_id(rest_dec["fact_id"])["status"] == "superseded"
    assert proj.fact_by_id(rest_dec["fact_id"])["superseded_by"] == "Встречи/2026-11-15_пересмотр"
    assert proj.fact_by_id(grpc_dec["fact_id"])["origin"] == "owner_confirmed"
    assert proj.fact_by_id(grpc_dec["fact_id"])["status"] == "active"
    assert proj.fact_by_id(cache_dec["fact_id"])["status"] == "rejected"
    assert proj.fact_by_id(stand_loop["fact_id"])["status"] == "closed"
    assert proj.fact_by_id(cert_blocker["fact_id"])["status"] == "active"

    # Revoking an act returns the fact to its raw Markdown status and origin while keeping ledger history
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T09:30:00+03:00",
        action="revoke",
        target_fact_id=cache_dec["fact_id"],
        reason="вернули кэширование токенов в работу",
    ))
    revoked_cache = proj.fact_by_id(cache_dec["fact_id"])
    assert revoked_cache["status"] == "active"
    assert revoked_cache["origin"] == "primary_quote"
    assert any(d["fact_id"] == cache_dec["fact_id"] for d in proj.decisions(include_archive=False))

    stats_before = proj.stats()
    assert stats_before["owner_actions"] == 7
    assert stats_before["owner_confirmed"] == 1
    assert stats_before["owner_revoked"] == 1
    assert stats_before["rejected_facts"] == 0

    # Ledger file itself is never indexed as a regular document or FTS hit
    assert not proj.search_fts("owner_act")
    assert stats_before["files"] == 3

    snap_decisions = proj.decisions(include_archive=True, include_rejected=True)
    snap_loops = proj.open_loops(status="all", include_archive=True, include_rejected=True)
    snap_actions = proj.owner_actions()
    snap_revisions = proj.belief_revisions()

    # Delete SQLite cache completely and rebuild from Markdown SoT
    db.unlink()
    proj2 = gp.GraphProjection(g, db, schema=CHAROITE, include_archive=True)
    st2 = proj2.sync()
    assert st2.added == 3 and st2.ledger_errors == 0

    assert proj2.decisions(include_archive=True, include_rejected=True) == snap_decisions
    assert proj2.open_loops(status="all", include_archive=True, include_rejected=True) == snap_loops
    assert proj2.owner_actions() == snap_actions
    assert proj2.belief_revisions() == snap_revisions
    assert proj2.stats() == stats_before


def test_anti_self_contamination_nli_non_autosupersede_and_revoke(tmp_path: pathlib.Path):
    g = _sample_vault(tmp_path)
    proj = gp.open_projection(g, tmp_path / "cache", schema=CHAROITE, include_archive=False)

    all_decs = proj.decisions(include_archive=False)
    dossier_decs = [d for d in all_decs if d["rel"].startswith("Досье/")]
    assert dossier_decs and all(d["origin"] == "dossier_derived" for d in dossier_decs)

    def scorer(a: str, b: str) -> float:
        pair = (a + " " + b).lower()
        return 0.91 if ("rest" in pair and "grpc" in pair) else 0.05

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
    assert len(conflicts) == 1
    c = conflicts[0]
    assert c.action == "review"
    assert not c.old_entry.source.startswith("Досье/")
    assert not c.new_entry.source.startswith("Досье/")

    old_row = proj.fact_by_id(c.old_entry.fact_id)
    assert old_row is not None and old_row["status"] == "disputed"
    revs = proj.belief_revisions(fact_id=c.old_entry.fact_id, decided_by="nli_candidate")
    assert len(revs) == 1 and revs[0]["status"] == "candidate" and revs[0]["mark_disputed"] == 1

    # Re-recording with mark_disputed=False clears stale disputed mark
    assert proj.record_nli_conflict(c.old_entry.fact_id, c.new_entry.fact_id, 0.91, mark_disputed=False) is True
    assert proj.fact_by_id(c.old_entry.fact_id)["status"] == "active"
    assert proj.record_nli_conflict(c.old_entry.fact_id, c.new_entry.fact_id, 0.91, mark_disputed=True) is True
    assert proj.fact_by_id(c.old_entry.fact_id)["status"] == "disputed"

    # Owner confirmation blocks NLI override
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

    # >500 later unrelated acts do not evict earlier owner confirmation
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

    # Revoking owner confirmation restores original origin and re-enables NLI candidate visibility
    proj.apply_owner_act(ol.OwnerAct(
        acted_at="2026-12-19T13:00:00Z",
        action="revoke",
        target_fact_id=c.old_entry.fact_id,
        reason="отзываем подтверждение",
    ))
    revoked_row = proj.fact_by_id(c.old_entry.fact_id)
    assert revoked_row["origin"] == "primary_quote"
    assert revoked_row["status"] == "disputed"
    revs_after = proj.belief_revisions(fact_id=c.old_entry.fact_id, decided_by="nli_candidate")
    assert len(revs_after) == 1 and revs_after[0]["status"] == "candidate"

    # Confirming new_entry endpoint also blocks NLI conflict on both ends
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


# ──────────────────── End-to-End Owner CLI & Read-Only MCP ────────────────────


def test_cli_facts_decide_revoke_and_rebuild_roundtrip(tmp_path: pathlib.Path, capsys):
    g = _sample_vault(tmp_path)
    cache = tmp_path / "cache"

    # 1. List facts with stable fact_id
    assert cli.main(["facts", str(g), "--data-dir", str(cache), "--kind", "decision", "--json"]) == cli.EXIT_OK
    initial = json.loads(capsys.readouterr().out)
    rest = next(f for f in initial["facts"] if "протокол REST" in f["text"] and f["rel"].startswith("Встречи/"))
    fid = rest["fact_id"]
    assert rest["status"] == "active"
    assert rest["origin"] == "primary_quote"

    # 2. Owner confirms via CLI (with --data-dir for immediate projection sync) and checks private file mode
    old_umask = os.umask(0o022)
    try:
        code = cli.main([
            "decide", str(g), "confirm", fid,
            "--acted-at", "2026-12-20T09:00:00Z",
            "--reason", "подтверждено владельцем",
            "--data-dir", str(cache),
            "--json",
        ])
        assert code == cli.EXIT_OK
        assert os.umask(0o022) == 0o022
    finally:
        os.umask(old_umask)
    decided = json.loads(capsys.readouterr().out)
    assert decided["fact"]["origin"] == "owner_confirmed"
    assert decided["fact"]["status"] == "active"
    ledger_path = pathlib.Path(decided["ledger"])
    assert stat.S_IMODE(ledger_path.stat().st_mode) & 0o077 == 0

    # 3. Owner rejects without --data-dir (writes Markdown SoT only), then facts sees it on sync
    assert cli.main([
        "decide", str(g), "reject", fid,
        "--acted-at", "2026-12-20T09:05:00Z",
        "--reason", "ошибочная формулировка",
    ]) == cli.EXIT_OK
    assert "Записано: reject" in capsys.readouterr().out

    assert cli.main(["facts", str(g), "--data-dir", str(cache), "--kind", "decision", "--json"]) == cli.EXIT_OK
    after_reject = json.loads(capsys.readouterr().out)
    assert all(f["fact_id"] != fid for f in after_reject["facts"])
    assert after_reject["stats"]["rejected_facts"] == 1

    # 4. Owner revokes via CLI -> returns to active primary_quote
    assert cli.main([
        "decide", str(g), "revoke", fid,
        "--acted-at", "2026-12-20T09:10:00Z",
        "--reason", "передумал",
        "--data-dir", str(cache),
        "--json",
    ]) == cli.EXIT_OK
    after_revoke = json.loads(capsys.readouterr().out)
    assert after_revoke["fact"]["status"] == "active"
    assert after_revoke["fact"]["origin"] == "primary_quote"

    # 5. Delete SQLite cache completely and re-run facts -> exact state reconstructed
    for sqlite_file in cache.glob("*.sqlite*"):
        sqlite_file.unlink()
    assert cli.main(["facts", str(g), "--data-dir", str(cache), "--kind", "decision", "--json"]) == cli.EXIT_OK
    rebuilt = json.loads(capsys.readouterr().out)
    rebuilt_rest = next(f for f in rebuilt["facts"] if f["fact_id"] == fid)
    assert rebuilt_rest["status"] == "active"
    assert rebuilt_rest["origin"] == "primary_quote"
    assert rebuilt["stats"]["owner_actions"] == 3
    assert rebuilt["stats"]["owner_revoked"] == 1

    # 6. Invalid arguments return EXIT_USAGE without traceback
    assert cli.main(["decide", str(g), "confirm", "bad id!"]) == cli.EXIT_USAGE
    assert "target_fact_id" in capsys.readouterr().err
    assert cli.main(["decide", str(g), "confirm", fid, "--acted-at", "not-a-date"]) == cli.EXIT_USAGE
    assert "acted_at" in capsys.readouterr().err


def test_mcp_tools_expose_fact_id_and_reflect_owner_acts_and_revoke(tmp_path: pathlib.Path, monkeypatch):
    g = _sample_vault(tmp_path)
    cache = tmp_path / "cache"
    monkeypatch.setattr(mcp_server, "_cfg", lambda: {"graph": {"dir": str(g)}})
    monkeypatch.setattr(mcp_server.graphs, "graph_dir", lambda _cfg: g)
    monkeypatch.setattr(
        mcp_server.graphs,
        "open_projection",
        lambda gdir, **kw: gp.open_projection(gdir, cache, schema=CHAROITE, include_archive=True, sync=True),
    )

    proj = gp.open_projection(g, cache, schema=CHAROITE, include_archive=True)
    rest = next(d for d in proj.decisions(include_archive=False, exclude_derived=True) if "протокол REST" in d["text"])
    stand = next(it for it in proj.open_loops(status="open", exclude_derived=True) if "стенд нагрузки" in it["text"])

    # MCP outputs include stable fact_id before any owner acts
    tl_before = mcp_server.sufler_timeline(topic="REST")
    assert rest["fact_id"] in tl_before
    loops_before = mcp_server.sufler_open_loops(topic="стенд")
    assert stand["fact_id"] in loops_before
    node_before = mcp_server.sufler_node("2026-09-10_архитектура")
    assert rest["fact_id"] in node_before

    # Confirm decision & close loop -> reflected in read-only MCP tools
    proj.apply_owner_act(ol.OwnerAct("2026-12-20T10:00:00Z", "confirm", rest["fact_id"]))
    proj.apply_owner_act(ol.OwnerAct("2026-12-20T10:01:00Z", "close_loop", stand["fact_id"]))

    tl_confirmed = mcp_server.sufler_timeline(topic="REST")
    assert f"[active ✓] [{rest['fact_id']}]" in tl_confirmed
    loops_closed = mcp_server.sufler_open_loops(topic="стенд")
    assert stand["fact_id"] not in loops_closed

    # Revoke both -> MCP reflects restored original Markdown state
    proj.apply_owner_act(ol.OwnerAct("2026-12-20T10:05:00Z", "revoke", rest["fact_id"]))
    proj.apply_owner_act(ol.OwnerAct("2026-12-20T10:06:00Z", "revoke", stand["fact_id"]))

    tl_revoked = mcp_server.sufler_timeline(topic="REST")
    assert f"[active] [{rest['fact_id']}]" in tl_revoked
    assert stand["fact_id"] in mcp_server.sufler_open_loops(topic="стенд")


def test_revoke_lifecycle_idempotency_and_cli_isolation_regressions(
    tmp_path: pathlib.Path, capsys, monkeypatch: pytest.MonkeyPatch,
):
    g = _sample_vault(tmp_path)
    cache = tmp_path / "cache"
    proj = gp.open_projection(g, cache, schema=CHAROITE, include_archive=True)

    decs = proj.decisions(include_archive=False, exclude_derived=True)
    rest = next(d for d in decs if "протокол REST" in d["text"])
    grpc = next(d for d in decs if "переходим на gRPC" in d["text"])

    def scorer(a: str, b: str) -> float:
        pair = (a + " " + b).lower()
        return 0.92 if ("rest" in pair and "grpc" in pair) else 0.05

    # 1. confirm BEFORE first NLI scan -> scan finds 0 -> revoke -> second scan finds 1 -> matches full rebuild
    proj.apply_owner_act(ol.OwnerAct("2026-12-20T08:00:00Z", "confirm", rest["fact_id"]))
    assert tl.find_decision_conflicts(proj, contradict_scorer=scorer, record_candidates=True, mark_disputed=True) == []

    proj.apply_owner_act(ol.OwnerAct("2026-12-20T08:05:00Z", "revoke", rest["fact_id"]))
    after_revoke_conflicts = tl.find_decision_conflicts(
        proj, contradict_scorer=scorer, record_candidates=True, mark_disputed=True, decided_at="2026-12-20",
    )
    assert len(after_revoke_conflicts) == 1
    assert proj.fact_by_id(rest["fact_id"])["status"] == "disputed"
    assert proj.fact_by_id(rest["fact_id"])["origin"] == "primary_quote"

    # 2. supersede -> revoke restores status, origin, superseded_by and clears owner revision
    proj.apply_owner_act(ol.OwnerAct(
        "2026-12-20T08:10:00Z", "supersede", rest["fact_id"],
        by_fact_id=grpc["fact_id"], by_source="Встречи/2026-11-15_пересмотр",
    ))
    assert proj.fact_by_id(rest["fact_id"])["status"] == "superseded"
    assert proj.fact_by_id(rest["fact_id"])["superseded_by"] == "Встречи/2026-11-15_пересмотр"
    assert proj.belief_revisions(fact_id=rest["fact_id"], decided_by="owner")

    proj.apply_owner_act(ol.OwnerAct("2026-12-20T08:15:00Z", "revoke", rest["fact_id"]))
    restored = proj.fact_by_id(rest["fact_id"])
    assert restored["superseded_by"] == ""
    assert restored["origin"] == "primary_quote"
    assert proj.belief_revisions(fact_id=rest["fact_id"], decided_by="owner") == []

    # 3. confirm -> reject -> revoke returns cleanly to Markdown state and two consecutive syncs are idempotent
    proj.apply_owner_act(ol.OwnerAct("2026-12-20T08:20:00Z", "confirm", grpc["fact_id"]))
    proj.apply_owner_act(ol.OwnerAct("2026-12-20T08:25:00Z", "reject", grpc["fact_id"]))
    assert proj.fact_by_id(grpc["fact_id"])["status"] == "rejected"
    proj.apply_owner_act(ol.OwnerAct("2026-12-20T08:30:00Z", "revoke", grpc["fact_id"]))
    grpc_after = proj.fact_by_id(grpc["fact_id"])
    assert grpc_after["status"] == "active" and grpc_after["origin"] == "primary_quote"

    snap1 = (proj.decisions(include_rejected=True), proj.open_loops(status="all", include_rejected=True),
             proj.owner_actions(), proj.belief_revisions(), proj.stats())
    proj.sync(min_interval_s=0.0)
    proj.sync(min_interval_s=0.0)
    snap2 = (proj.decisions(include_rejected=True), proj.open_loops(status="all", include_rejected=True),
             proj.owner_actions(), proj.belief_revisions(), proj.stats())
    assert snap1 == snap2

    # 4. Separate --ledger-rel in the same --data-dir use distinct SQLite caches and do not mix acts
    alt_cache = tmp_path / "cli_cache"
    assert cli.main([
        "decide", str(g), "reject", grpc["fact_id"],
        "--acted-at", "2026-12-20T09:00:00Z",
        "--ledger-rel", "_memory/_ledger_a.md",
        "--data-dir", str(alt_cache),
        "--json",
    ]) == cli.EXIT_OK
    capsys.readouterr()
    assert cli.main([
        "facts", str(g), "--data-dir", str(alt_cache),
        "--ledger-rel", "_memory/_ledger_a.md", "--kind", "decision", "--json",
    ]) == cli.EXIT_OK
    a_facts = json.loads(capsys.readouterr().out)["facts"]
    assert all(f["fact_id"] != grpc["fact_id"] for f in a_facts)

    assert cli.main([
        "facts", str(g), "--data-dir", str(alt_cache),
        "--ledger-rel", "_memory/_ledger_b.md", "--kind", "decision", "--json",
    ]) == cli.EXIT_OK
    b_facts = json.loads(capsys.readouterr().out)["facts"]
    assert any(f["fact_id"] == grpc["fact_id"] and f["status"] == "active" for f in b_facts)

    # 5. Symlink folder and symlink --data-dir are rejected with EXIT_USAGE in both facts and decide
    sym_graph = tmp_path / "sym_graph"
    sym_graph.symlink_to(g)
    sym_cache = tmp_path / "sym_cache"
    sym_cache.symlink_to(alt_cache)
    assert cli.main(["facts", str(sym_graph), "--data-dir", str(alt_cache)]) == cli.EXIT_USAGE
    assert cli.main(["facts", str(g), "--data-dir", str(sym_cache)]) == cli.EXIT_USAGE
    assert cli.main(["decide", str(sym_graph), "confirm", grpc["fact_id"]]) == cli.EXIT_USAGE
    assert cli.main(["decide", str(g), "confirm", grpc["fact_id"], "--data-dir", str(sym_cache)]) == cli.EXIT_USAGE
    capsys.readouterr()

    # 6. Unsafe or symlink --ledger-rel is rejected BEFORE open_projection creates any SQLite cache
    fresh_cache = tmp_path / "fresh_cache"
    fresh_cache.mkdir()
    outside = tmp_path / "outside_ledger.md"
    outside.write_text("# outside\n", encoding="utf-8")
    sym_ledger = g / "_memory" / "_sym_ledger.md"
    sym_ledger.parent.mkdir(parents=True, exist_ok=True)
    sym_ledger.symlink_to(outside)

    for bad_rel in ("../escape.md", "_memory/_sym_ledger.md"):
        assert cli.main([
            "facts", str(g), "--data-dir", str(fresh_cache), "--ledger-rel", bad_rel,
        ]) == cli.EXIT_USAGE
        assert capsys.readouterr().err.strip()
        assert cli.main([
            "decide", str(g), "confirm", grpc["fact_id"],
            "--data-dir", str(fresh_cache), "--ledger-rel", bad_rel,
        ]) == cli.EXIT_USAGE
        assert capsys.readouterr().err.strip()
    assert list(fresh_cache.glob("*.sqlite*")) == []

    # 7. Malformed owner ledger is fail-visible in text mode (stderr warning) as well as JSON
    bad_ledger_rel = "_memory/_corrupt_cli.md"
    (g / bad_ledger_rel).write_text("# Ledger\n- [owner_act] broken line\n", encoding="utf-8")
    assert cli.main([
        "facts", str(g), "--data-dir", str(alt_cache), "--ledger-rel", bad_ledger_rel,
    ]) == cli.EXIT_OK
    corrupt_io = capsys.readouterr()
    assert "ошибок в журнале" in corrupt_io.err

    # 8. Incomplete graph walk (walk_errors > 0) returns EXIT_LEFT instead of silent EXIT_OK
    monkeypatch.setattr(gp.GraphProjection, "_walk_markdown", lambda self: ({}, 1))
    code_walk = cli.main([
        "facts", str(g), "--data-dir", str(alt_cache), "--json",
    ])
    walk_io = capsys.readouterr()
    assert code_walk == cli.EXIT_LEFT
    assert "обход графа неполон" in walk_io.err
    monkeypatch.undo()

    # 9. Non-canonical --ledger-rel (./ and //) normalizes to the same SQLite cache and never indexes the ledger
    g_norm = _sample_vault(tmp_path / "norm_vault")
    norm_cache = tmp_path / "norm_cache"
    assert cli.main([
        "decide", str(g_norm), "confirm", grpc["fact_id"],
        "--acted-at", "2026-12-20T09:30:00Z",
        "--ledger-rel", "./_memory/_norm_ledger.md",
        "--data-dir", str(norm_cache),
        "--json",
    ]) == cli.EXIT_OK
    capsys.readouterr()
    assert cli.main([
        "facts", str(g_norm), "--data-dir", str(norm_cache),
        "--ledger-rel", "_memory//_norm_ledger.md",
        "--kind", "decision", "--json",
    ]) == cli.EXIT_OK
    norm_out = json.loads(capsys.readouterr().out)
    assert len(list(norm_cache.glob("*.sqlite"))) == 1
    assert norm_out["stats"]["files"] == 3
    norm_proj = gp.open_projection(g_norm, norm_cache, ledger_rel="_memory/_norm_ledger.md", sync=False)
    assert not norm_proj.search_fts("owner_act")
    norm_grpc = next(f for f in norm_out["facts"] if f["fact_id"] == grpc["fact_id"])
    assert norm_grpc["origin"] == "owner_confirmed"

    # Trailing slash or dot-only ledger_rel is rejected cleanly even via direct GraphProjection API
    for bad_rel in ("_memory/_norm_ledger.md/", ".", "../escape.md"):
        with pytest.raises(ValueError):
            gp.GraphProjection(g, tmp_path / "should_not_exist.sqlite", ledger_rel=bad_rel)
    assert not (tmp_path / "should_not_exist.sqlite").exists()

    # 10. merge_decision on the same target_fact_id must NOT overwrite or revoke prior fact-status verdicts
    g_merge = _sample_vault(tmp_path / "merge_vault")
    merge_proj = gp.open_projection(g_merge, tmp_path / "merge_cache", schema=CHAROITE, include_archive=False)
    merge_proj.apply_owner_act(ol.OwnerAct("2026-12-20T10:00:00Z", "confirm", rest["fact_id"]))
    merge_proj.apply_owner_act(ol.OwnerAct("2026-12-20T10:05:00Z", "merge_decision", rest["fact_id"], reason="keep_separate"))
    after_merge = merge_proj.fact_by_id(rest["fact_id"])
    assert after_merge["origin"] == "owner_confirmed"
    assert after_merge["status"] == "active"
    assert merge_proj.stats()["owner_revoked"] == 0
    assert merge_proj.record_nli_conflict(rest["fact_id"], grpc["fact_id"], 0.95, mark_disputed=True) is False
    assert tl.find_decision_conflicts(merge_proj, contradict_scorer=scorer) == []
