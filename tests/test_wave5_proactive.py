"""Tests for Wave 5: Owner Profile, Operational SQLite, Salience/Decay, Curiosity Loop, and Shadow Triggers."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import datetime as dt
import json
import os
import pathlib
import sqlite3
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from charoite_graph import graph_projection as gp  # noqa: E402
from charoite_graph import owner_profile as op  # noqa: E402
from charoite_graph import proactive as pr  # noqa: E402
from charoite_graph import proactive_ops as po  # noqa: E402
from charoite_graph import temporal_ledger as tl  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
import exit_codes  # noqa: E402
import morning_brief  # noqa: E402
import proactive_shadow  # noqa: E402


def _write(path: pathlib.Path, text: str) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _sample_vault(root: pathlib.Path, *, name: str = "graph") -> pathlib.Path:
    g = root / name
    _write(
        g / "Встречи/2026-11-01_платформа.md",
        "# Платформа шлюза\n\n"
        "## Решения\n"
        "- Переводим платёжный шлюз на протокол gRPC\n"
        "- Отключаем шумный баннер рассылки\n\n"
        "## Открыто\n"
        "- [ ] Подготовить стенд нагрузки для платёжного шлюза @Анна\n"
        "- [ ] Обновить баннер рассылки @Коллега\n\n"
        "## Блокеры\n"
        "- Нет сертификатов для gRPC шлюза\n",
    )
    _write(
        g / "Встречи/2026-12-18_релиз.md",
        "# Релиз декабря\n\n"
        "## Решения\n"
        "- Запускаем канареечный релиз платёжного шлюза\n\n"
        "## Открыто\n"
        "- [ ] Сверить метрики задержек после канарейки @Анна\n",
    )
    _write(
        g / "Встречи-архив/2026-12-18 — Релиз декабря/Саммари.md",
        "# Релиз декабря\n\n## Суть\nОбсудили канареечный релиз.\n\n## Решения\n- Запускаем канарейку.\n",
    )
    _write(
        g / "Ядра/Шлюз.md",
        "# Шлюз\n\n## Статус\nобновлено 2026-12-18 · активен (возможный дубль с [[Ядра/Шлюз-v2]])\n",
    )
    return g


def _snapshot_tree(root: pathlib.Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


# ─────────────────────────── Owner Profile ───────────────────────────


def test_owner_profile_parsing_scope_isolation_and_boost(tmp_path: pathlib.Path):
    g = tmp_path / "vault"
    g.mkdir()

    # Absent profile returns neutral state without creating any file
    absent = op.read_owner_profile(g)
    assert absent.present is False and absent.errors == ()
    assert op.profile_boost("платёжный шлюз", "Встречи/a.md", absent) == (0.0, False)
    assert not (g / op.DEFAULT_PROFILE_REL).exists()

    # Valid graph-scoped profile
    _write(
        g / op.DEFAULT_PROFILE_REL,
        "---\nscope: graph\n---\n# Профиль владельца\n\n"
        "## Фокус\n"
        "- платёжный шлюз\n"
        "- платёжный шлюз\n"
        "- —\n"
        "- it\n\n"
        "## Цели\n"
        "- канареечный релиз\n\n"
        "## Правила\n"
        "- не дёргать в выходные\n\n"
        "## Игнорировать\n"
        "- баннер рассылки\n"
        "```\n- фейковый пункт в коде\n```\n",
    )
    prof = op.read_owner_profile(g)
    assert prof.present is True and prof.errors == () and prof.scope == "graph"
    assert prof.focus == ("платёжный шлюз", "it")
    assert prof.goals == ("канареечный релиз",)
    assert prof.rules == ("не дёргать в выходные",)
    assert prof.ignored == ("баннер рассылки",)

    # Focus + Goal boost caps at MAX_PROFILE_BOOST; short term (<3 chars) does not falsely match
    assert op.profile_boost("платёжный шлюз стабилен", "a.md", prof) == (op.FOCUS_BOOST, False)
    assert op.profile_boost("", "платёжный шлюз.md", prof) == (op.FOCUS_BOOST, False)
    assert op.profile_boost("платёжный шлюз", "", prof) == (op.FOCUS_BOOST, False)
    assert op.profile_boost("канареечный релиз завтра", "a.md", prof) == (op.GOAL_BOOST, False)
    assert op.profile_boost("платёжный шлюз и канареечный релиз", "a.md", prof) == (op.MAX_PROFILE_BOOST, False)
    assert op.profile_boost("обычный item без совпадений", "a.md", prof) == (0.0, False)
    assert op.profile_boost("обновить баннер рассылки", "a.md", prof) == (0.0, True)
    assert op.profile_boost("фейковый пункт в коде", "a.md", prof) == (0.0, False)
    assert op.profile_boost("платёжный шлюз", "a.md", None) == (0.0, False)

    # Unsupported or duplicate scope degrades cleanly to neutral boost with error (including UTF-8 BOM)
    bad_global = op.parse_owner_profile("---\nscope: global\n---\n## Фокус\n- платёжный шлюз\n")
    assert bad_global.errors and op.profile_boost("платёжный шлюз", "a.md", bad_global) == (0.0, False)
    bad_dup = op.parse_owner_profile("---\nscope: graph\nscope: graph\n---\n## Фокус\n- платёжный шлюз\n")
    assert bad_dup.errors and op.profile_boost("платёжный шлюз", "a.md", bad_dup) == (0.0, False)
    bad_bom_global = op.parse_owner_profile("\ufeff---\nscope: global\n---\n## Фокус\n- платёжный шлюз\n")
    assert bad_bom_global.errors and op.profile_boost("платёжный шлюз", "a.md", bad_bom_global) == (0.0, False)
    bad_bom_dup = op.parse_owner_profile("\ufeff---\nscope: graph\nscope: graph\n---\n## Фокус\n- платёжный шлюз\n")
    assert bad_bom_dup.errors
    _write(g / "_memory/_bom_valid.md", "\ufeff---\nscope: graph\n---\n## Фокус\n- платёжный шлюз\n")
    bom_valid = op.read_owner_profile(g, rel_path="_memory/_bom_valid.md")
    assert bom_valid.present is True and not bom_valid.errors and bom_valid.focus == ("платёжный шлюз",)
    _write(g / "_memory/_bom_global.md", "\ufeff---\nscope: global\n---\n## Фокус\n- платёжный шлюз\n")
    bom_global_disk = op.read_owner_profile(g, rel_path="_memory/_bom_global.md")
    assert bom_global_disk.errors and op.profile_boost("платёжный шлюз", "a.md", bom_global_disk) == (0.0, False)


def test_owner_profile_security_symlinks_size_and_utf8(tmp_path: pathlib.Path):
    g = tmp_path / "vault"
    g.mkdir()
    outside = tmp_path / "external_profile.md"
    outside.write_text("## Фокус\n- внешний текст\n", encoding="utf-8")

    # Symlink graph dir, symlink parent dir, symlink target file, and unsafe rel paths fail safely
    sym_root = tmp_path / "sym_vault"
    sym_root.symlink_to(g)
    sym_res = op.read_owner_profile(sym_root)
    assert sym_res.present is False and sym_res.errors
    assert op.read_owner_profile(g, rel_path="../external_profile.md").present is False
    assert op.read_owner_profile(g, rel_path="../external_profile.md").errors
    assert op.read_owner_profile(g, rel_path="_memory/_owner_profile.md/").errors

    sym_dir = g / "_sym"
    sym_dir.symlink_to(tmp_path)
    assert op.read_owner_profile(g, rel_path="_sym/external_profile.md").errors

    sym_file = g / "_memory" / "_link.md"
    sym_file.parent.mkdir(parents=True, exist_ok=True)
    sym_file.symlink_to(outside)
    res_sym = op.read_owner_profile(g, rel_path="_memory/_link.md")
    assert res_sym.errors and "внешний текст" not in " ".join(res_sym.errors)

    # Directory instead of regular file fails safely
    dir_as_file = g / "_memory" / "_dir_profile.md"
    dir_as_file.mkdir(parents=True)
    assert op.read_owner_profile(g, rel_path="_memory/_dir_profile.md").errors

    # Exact max_bytes boundary passes; max_bytes + 1 fails without echoing contents
    bound_file = _write(g / "_memory/_bound.md", "## Фокус\n- кедр\n")
    exact_len = len(bound_file.read_bytes())
    ok_exact = op.read_owner_profile(g, rel_path="_memory/_bound.md", max_bytes=exact_len)
    assert ok_exact.present is True and not ok_exact.errors
    over_one = op.read_owner_profile(g, rel_path="_memory/_bound.md", max_bytes=exact_len - 1)
    assert over_one.present is False and over_one.errors
    assert "кедр" not in " ".join(over_one.errors)

    # Invalid UTF-8 fails cleanly without crashing
    bad_utf8 = g / "_memory/_bad_utf8.md"
    bad_utf8.write_bytes(b"\xff\xfe## Focus\n")
    res_utf8 = op.read_owner_profile(g, rel_path="_memory/_bad_utf8.md")
    assert res_utf8.present is False and res_utf8.errors


# ─────────────────────────── Operational SQLite ───────────────────────────


def test_proactive_ops_isolation_atomic_gate_feedback_and_security(tmp_path: pathlib.Path):
    data_dir = tmp_path / "data"
    ops = po.open_ops_store(data_dir)
    assert stat.S_IMODE(ops.db_path.stat().st_mode) == 0o600

    gid_a = "graph_one_000001"
    gid_b = "graph_two_000002"
    key1 = "p_item_00000001"
    key2 = "p_item_00000002"
    key3 = "p_item_00000003"
    t0 = dt.datetime(2026, 12, 20, 9, 0, tzinfo=dt.timezone.utc)

    # Invalid inputs rejected strictly
    with pytest.raises(ValueError, match="graph_id"):
        ops.evaluate_and_record(graph_id="bad", trigger_kind="morning_console", item_key=key1, salience=0.8, now_utc=t0)
    with pytest.raises(ValueError, match="trigger_kind"):
        ops.evaluate_and_record(graph_id=gid_a, trigger_kind="unknown", item_key=key1, salience=0.8, now_utc=t0)
    with pytest.raises(ValueError, match="item_key"):
        ops.evaluate_and_record(graph_id=gid_a, trigger_kind="morning_console", item_key="bad key!", salience=0.8, now_utc=t0)
    with pytest.raises(ValueError, match="signal"):
        ops.record_feedback(graph_id=gid_a, item_key=key1, signal="confirm", now_utc=t0)
    with pytest.raises(ValueError, match="snooze_hours"):
        ops.record_feedback(graph_id=gid_a, item_key=key1, signal="snooze", now_utc=t0, snooze_hours=0)
    with pytest.raises(ValueError, match="snooze_hours"):
        ops.record_feedback(graph_id=gid_a, item_key=key1, signal="snooze", now_utc=t0, snooze_hours=float("inf"))
    with pytest.raises(ValueError, match="salience"):
        ops.evaluate_and_record(
            graph_id=gid_a, trigger_kind="morning_console", item_key=key1, salience=float("nan"), now_utc=t0,
        )
    with pytest.raises(ValueError, match="filename"):
        po.open_ops_store(data_dir, filename="../escape.sqlite")

    # Default parameter boundaries: shadow_only=True, min_salience=0.20, cooldown_hours=24.0, snooze_hours=24.0
    def_key = "p_item_default_1"
    t_def = t0 - dt.timedelta(days=5)
    def_low = ops.evaluate_and_record(
        graph_id=gid_b, trigger_kind="post_stop_debrief", item_key=def_key, salience=0.19, now_utc=t_def,
    )
    assert def_low.outcome == "suppressed" and def_low.reason == "below_salience_threshold" and def_low.shadow_only is True
    def_ok = ops.evaluate_and_record(
        graph_id=gid_b, trigger_kind="post_stop_debrief", item_key=def_key, salience=0.20, now_utc=t_def,
    )
    assert def_ok.outcome == "would_deliver" and def_ok.shadow_only is True
    def_cd_in = ops.evaluate_and_record(
        graph_id=gid_b, trigger_kind="post_stop_debrief", item_key=def_key, salience=0.50,
        now_utc=t_def + dt.timedelta(hours=23, minutes=59),
    )
    assert def_cd_in.outcome == "suppressed" and def_cd_in.reason == "duplicate_cooldown"
    def_cd_out = ops.evaluate_and_record(
        graph_id=gid_b, trigger_kind="post_stop_debrief", item_key=def_key, salience=0.50,
        now_utc=t_def + dt.timedelta(hours=24),
    )
    assert def_cd_out.outcome == "would_deliver"

    def_snz_rec = ops.record_feedback(graph_id=gid_b, item_key=def_key, signal="snooze", now_utc=t_def + dt.timedelta(days=2))
    assert def_snz_rec["snooze_until_utc"] == po._fmt_utc(t_def + dt.timedelta(days=3))
    # Exact snooze expiry boundary (`snooze_until_utc == now_iso`) is NO LONGER snoozed (`>`, not `>=`)
    at_exact_expiry = ops.evaluate_and_record(
        graph_id=gid_b, trigger_kind="post_stop_debrief", item_key=def_key, salience=0.90,
        now_utc=t_def + dt.timedelta(days=3),
    )
    assert at_exact_expiry.outcome == "would_deliver"

    # Exact salience threshold boundary: == min_salience admitted, < min_salience suppressed
    low = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key1,
        salience=0.19, min_salience=0.20, now_utc=t0, shadow_only=True,
    )
    assert low.outcome == "suppressed" and low.reason == "below_salience_threshold"

    # Ignored by profile suppressed immediately
    ign = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key1,
        salience=0.95, now_utc=t0, shadow_only=True, ignored_by_profile=True,
    )
    assert ign.outcome == "suppressed" and ign.reason == "ignored_by_profile"

    # Shadow admission + cooldown + daily budget=2
    d1 = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key1,
        salience=0.20, min_salience=0.20, now_utc=t0, shadow_only=True, daily_budget=2, cooldown_hours=24.0,
    )
    assert d1.outcome == "would_deliver" and d1.reason == "admitted" and d1.shadow_only is True

    # Same item within cooldown suppressed; same item in graph B is completely independent!
    dup_a = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key1,
        salience=0.9, now_utc=t0 + dt.timedelta(hours=1), shadow_only=True, daily_budget=2, cooldown_hours=24.0,
    )
    assert dup_a.outcome == "suppressed" and dup_a.reason == "duplicate_cooldown"

    admit_b = ops.evaluate_and_record(
        graph_id=gid_b, trigger_kind="morning_console", item_key=key1,
        salience=0.9, now_utc=t0 + dt.timedelta(hours=1), shadow_only=True, daily_budget=2, cooldown_hours=24.0,
    )
    assert admit_b.outcome == "would_deliver"

    # Shadow events do NOT burn real delivered budget or delivered cooldown
    real_a = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key1,
        salience=0.9, now_utc=t0 + dt.timedelta(hours=1), shadow_only=False, daily_budget=1, cooldown_hours=24.0,
    )
    assert real_a.outcome == "delivered" and real_a.shadow_only is False

    # Second distinct item uses remaining shadow budget (2/2), third exceeds daily budget
    d2 = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key2,
        salience=0.8, now_utc=t0 + dt.timedelta(hours=2), shadow_only=True, daily_budget=2, cooldown_hours=24.0,
    )
    assert d2.outcome == "would_deliver"
    d3 = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key3,
        salience=0.8, now_utc=t0 + dt.timedelta(hours=2), shadow_only=True, daily_budget=2, cooldown_hours=24.0,
    )
    assert d3.outcome == "suppressed" and d3.reason == "daily_budget_exceeded"

    # Snooze blocks until expiry and does NOT leak to graph B
    t_next = t0 + dt.timedelta(days=2)
    ops.record_feedback(graph_id=gid_a, item_key=key1, signal="snooze", now_utc=t_next, snooze_hours=12.0)
    snz = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key1,
        salience=0.9, now_utc=t_next + dt.timedelta(hours=6), shadow_only=True,
    )
    assert snz.outcome == "suppressed" and snz.reason == "snoozed"
    b_not_snoozed = ops.evaluate_and_record(
        graph_id=gid_b, trigger_kind="morning_console", item_key=key1,
        salience=0.9, now_utc=t_next + dt.timedelta(hours=6), shadow_only=True,
    )
    assert b_not_snoozed.outcome == "would_deliver"

    # After snooze expires, candidate is admitted again
    after_snz = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key1,
        salience=0.9, now_utc=t_next + dt.timedelta(hours=13), shadow_only=True,
    )
    assert after_snz.outcome == "would_deliver"

    # Noise suppresses until superseded by useful; repeated feedback on same item does not inflate metrics
    t_fb = t_next + dt.timedelta(days=2)
    ops.record_feedback(graph_id=gid_a, item_key=key2, signal="noise", now_utc=t_fb)
    ns = ops.evaluate_and_record(
        graph_id=gid_a, trigger_kind="morning_console", item_key=key2,
        salience=0.95, now_utc=t_fb + dt.timedelta(hours=1), shadow_only=True,
    )
    assert ns.outcome == "suppressed" and ns.reason == "noise_suppressed"

    # Metrics before any rating in graph B return None rates
    m_b = ops.metrics(gid_b, now_utc=t_fb + dt.timedelta(hours=2), days=14)
    assert m_b["usefulness_rate"] is None and m_b["noise_rate"] is None and m_b["useful"] == 0

    ops.record_feedback(graph_id=gid_a, item_key=key1, signal="useful", now_utc=t_fb + dt.timedelta(minutes=1))
    ops.record_feedback(graph_id=gid_a, item_key=key1, signal="useful", now_utc=t_fb + dt.timedelta(minutes=2))
    m_a = ops.metrics(gid_a, now_utc=t_fb + dt.timedelta(hours=2), days=14)
    assert m_a["useful"] == 1 and m_a["noise"] == 1 and m_a["snoozed"] == 0
    assert m_a["usefulness_rate"] == 0.5 and m_a["noise_rate"] == 0.5
    assert m_a["delivered"] == 1 and m_a["would_deliver"] >= 3
    assert m_a["suppressed_by_reason"]["snoozed"] == 1
    assert m_a["suppressed_by_reason"]["noise_suppressed"] == 1
    assert m_a["suppressed_by_reason"]["daily_budget_exceeded"] == 1

    # Concurrent calls on the same candidate admit at most once (atomic BEGIN IMMEDIATE)
    conc_key = "p_item_race_0001"
    t_conc = t_fb + dt.timedelta(days=3)

    def _race(_: int) -> str:
        return ops.evaluate_and_record(
            graph_id=gid_a, trigger_kind="curiosity_question", item_key=conc_key,
            salience=0.9, now_utc=t_conc, shadow_only=True, daily_budget=1, cooldown_hours=24.0,
        ).outcome

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_race, range(2)))
    assert sorted(outcomes) == ["suppressed", "would_deliver"]

    # Security: symlink dir, symlink DB, symlink sidecar (-wal/-shm/-journal), hardlink, foreign DB rejected
    sym_dir = tmp_path / "sym_data"
    sym_dir.symlink_to(data_dir)
    with pytest.raises(ValueError, match="symlink"):
        po.open_ops_store(sym_dir)

    sym_db = tmp_path / "sym.sqlite"
    sym_db.symlink_to(ops.db_path)
    with pytest.raises(ValueError, match="symlink"):
        po.ProactiveOpsStore(sym_db)

    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = pathlib.Path(f"{ops.db_path}{suffix}")
        sidecar.symlink_to(tmp_path / "dummy")
        try:
            with pytest.raises(ValueError, match="symlink"):
                po.validate_ops_path(ops.db_path)
        finally:
            sidecar.unlink()

    hardlink_db = tmp_path / "hardlink.sqlite"
    os.link(ops.db_path, hardlink_db)
    try:
        with pytest.raises(ValueError, match="unsafe"):
            ops.metrics(gid_a, now_utc=t_conc)
    finally:
        hardlink_db.unlink()

    foreign = tmp_path / "foreign.sqlite"
    conn = sqlite3.connect(foreign)
    try:
        conn.execute("CREATE TABLE notes (body TEXT)")
        conn.execute("INSERT INTO notes VALUES ('keep')")
        conn.commit()
    finally:
        conn.close()
    before_bytes = foreign.read_bytes()
    with pytest.raises(ValueError, match="another schema"):
        po.ProactiveOpsStore(foreign)
    assert foreign.read_bytes() == before_bytes


# ──────────────────── Salience, Curiosity Loop & 3 Shadow Triggers ────────────────────


def test_salience_adapter_curiosity_and_three_shadow_triggers(tmp_path: pathlib.Path):
    g = _sample_vault(tmp_path)
    _write(
        g / op.DEFAULT_PROFILE_REL,
        "---\nscope: graph\n---\n## Фокус\n- платёжный шлюз\n\n## Игнорировать\n- баннер рассылки\n",
    )
    proj = gp.open_projection(g, tmp_path / "proj_cache", schema=CHAROITE, include_archive=True)
    ops = po.open_ops_store(tmp_path / "data")
    prof = op.read_owner_profile(g)
    gid = tl.graph_identity_hash(g)
    now = dt.datetime(2026, 12, 20, 9, 0, tzinfo=dt.timezone.utc)
    vault_before = _snapshot_tree(g)

    # 1. Adapter supports both Wave 3 rows (dict without origin/effective_status), Wave 4 rows, and sqlite3.Row
    w3_row = {
        "rel": "Встречи/2026-11-01_платформа.md",
        "kind": "decision",
        "status": "active",
        "text": "Переводим платёжный шлюз на протокол gRPC",
        "valid_from": "2026-11-01",
    }
    w4_row = {**w3_row, "effective_status": "active", "origin": "owner_confirmed", "fact_id": "ignored_for_stability"}
    c3 = pr.normalize_candidate(w3_row)
    c4 = pr.normalize_candidate(w4_row)
    assert c3.stable_fact_id == c4.stable_fact_id
    assert c3.owner_confirmed is False and c3.origin == "unknown"
    assert c4.owner_confirmed is True and c4.origin == "owner_confirmed"

    # sqlite3.Row support (no .get() method)
    mem_conn = sqlite3.connect(":memory:")
    mem_conn.row_factory = sqlite3.Row
    sql_row = mem_conn.execute(
        "SELECT 'a.md' AS rel, 'open_loop' AS kind, 'open' AS status, 'Проверить шлюз' AS text, '2026-12-01' AS valid_from"
    ).fetchone()
    mem_conn.close()
    assert not hasattr(sql_row, "get")
    c_sql = pr.normalize_candidate(sql_row)
    assert c_sql.status == "open" and c_sql.kind == "open_loop"

    # 2. Salience decay, open-loop floor, owner_confirmed boost, noise penalty, ignored, unknown status
    # Exact half-life equations: 30d decision == 0.5, 45d open_loop == 0.5, profile focus boost adds +FOCUS_BOOST
    dec_30d = pr.normalize_candidate({
        "rel": "Встречи/m.md", "kind": "decision", "status": "active",
        "text": "Нейтральное решение", "valid_from": (now.date() - dt.timedelta(days=30)).isoformat(),
    })
    assert pr.compute_salience(dec_30d, now=now) == (0.5, False)
    dec_30d_focus = pr.normalize_candidate({
        "rel": "Встречи/m.md", "kind": "decision", "status": "active",
        "text": "Платёжный шлюз решение", "valid_from": (now.date() - dt.timedelta(days=30)).isoformat(),
    })
    assert pr.compute_salience(dec_30d_focus, now=now, profile=prof) == (round(0.5 + op.FOCUS_BOOST, 4), False)
    loop_45d = pr.normalize_candidate({
        "rel": "Встречи/m.md", "kind": "open_loop", "status": "open",
        "text": "Нейтральная петля", "valid_from": (now.date() - dt.timedelta(days=45)).isoformat(),
    })
    assert pr.compute_salience(loop_45d, now=now) == (0.5, False)

    s3, ign3 = pr.compute_salience(c3, now=now, profile=prof)
    s4, ign4 = pr.compute_salience(c4, now=now, profile=prof)
    assert ign3 is False and ign4 is False and s4 > s3
    s_noise, _ = pr.compute_salience(c4, now=now, profile=prof, feedback_signal="noise")
    assert s_noise < s4

    ancient_loop = pr.normalize_candidate({
        "rel": "Встречи/old.md", "kind": "open_loop", "status": "open",
        "text": "Древнее обязательство", "valid_from": "2020-01-01",
    })
    s_ancient, _ = pr.compute_salience(ancient_loop, now=now)
    assert s_ancient == pr.OPEN_LOOP_FLOOR

    unknown_st = pr.normalize_candidate({
        "rel": "a.md", "kind": "open_loop", "status": "mystery", "text": "x", "valid_from": "2026-12-19",
    })
    assert pr.compute_salience(unknown_st, now=now) == (0.0, False)

    derived = pr.normalize_candidate({
        "rel": "Досье/Шлюз.md", "kind": "decision", "status": "active",
        "origin": "dossier_derived", "text": "Пересказ", "valid_from": "2026-12-19",
    })
    assert pr.compute_salience(derived, now=now) == (0.0, False)

    # 3. Curiosity Loop returns 0 questions when nothing is stale/conflicting/duplicate, and caps at <= 3
    empty_g = _write(tmp_path / "empty_vault" / "Встречи/2026-12-20_ok.md", "# Свежая встреча\n- Всё ок\n").parents[1]
    empty_proj = gp.open_projection(empty_g, tmp_path / "empty_cache", schema=CHAROITE)
    zero_run = pr.curiosity_questions(
        empty_proj, graph_id=tl.graph_identity_hash(empty_g), ops=ops, now_utc=now, shadow_only=True,
    )
    assert zero_run.admitted == ()

    zero_budget = pr.curiosity_questions(
        proj, graph_id=gid, ops=ops, profile=prof, now_utc=now, max_questions=0, shadow_only=True,
    )
    assert zero_budget.admitted == ()

    conflict = SimpleNamespace(
        old_entry=tl.FactEntry("decision", "Переводим платёжный шлюз на REST", "2026-10-01", "Встречи/2026-10-01.md"),
        new_entry=tl.FactEntry("decision", "Переводим платёжный шлюз на gRPC", "2026-11-01", "Встречи/2026-11-01_платформа.md"),
        score=0.91,
    )
    q_run = pr.curiosity_questions(
        proj,
        graph_id=gid,
        ops=ops,
        profile=prof,
        now_utc=now,
        conflicts=[conflict],
        merge_candidates=["Шлюз", "Шлюз-резерв"],
        stale_days=7,
        max_questions=5,  # must still cap at MAX_CURIOSITY_QUESTIONS == 3
        shadow_only=True,
    )
    assert 1 <= len(q_run.admitted) <= 3
    assert all(it.shadow_only is True and it.outcome == "would_deliver" for it in q_run.admitted)
    # Ignored topic ("баннер рассылки") must be suppressed, not surfaced
    assert all("баннер рассылки" not in it.prompt.lower() for it in q_run.admitted)
    assert q_run.suppressed_by_reason.get("ignored_by_profile", 0) >= 1

    # Older stale loop beyond 40 newer loops is still surfaced by Curiosity Loop
    many_g = tmp_path / "many_loops_vault"
    many_lines = ["# Много задач\n\n## Открыто\n"]
    for i in range(45):
        many_lines.append(f"- [ ] Свежая задача номер {i}\n")
    _write(many_g / "Встречи/2026-12-19_свежие.md", "".join(many_lines))
    _write(many_g / "Встречи/2026-10-01_старая.md", "# Старая\n\n## Открыто\n- [ ] Забытая старая задача октября\n")
    many_proj = gp.open_projection(many_g, tmp_path / "many_cache", schema=CHAROITE)
    many_run = pr.curiosity_questions(
        many_proj, graph_id=tl.graph_identity_hash(many_g), ops=ops, now_utc=now, stale_days=7, shadow_only=True,
    )
    assert len(many_run.admitted) == 1
    assert "Забытая старая задача октября" in many_run.admitted[0].prompt

    # 4. All 3 proactive shadow triggers work end-to-end
    m_run = pr.run_morning_console(proj, graph_id=gid, ops=ops, profile=prof, now_utc=now, shadow_only=True)
    assert m_run.admitted and m_run.shadow_only is True
    assert all("баннер рассылки" not in it.prompt.lower() for it in m_run.admitted)

    pre_run = pr.run_pre_meeting_brief(
        proj, graph_id=gid, ops=ops, profile=prof, now_utc=now,
        meeting_title="шлюз", participants=["Анна"], shadow_only=True,
    )
    assert pre_run.admitted and pre_run.trigger_kind == "pre_meeting_brief"

    stop_run = pr.run_post_stop_debrief(
        proj, graph_id=gid, ops=ops, profile=prof, now_utc=now,
        meeting_rel="Встречи/2026-12-18_релиз.md", shadow_only=True,
    )
    assert stop_run.admitted and stop_run.trigger_kind == "post_stop_debrief"

    # 5. Content-free SQLite check: NO fact/meeting/profile texts persisted in proactive_ops.sqlite
    conn = sqlite3.connect(ops.db_path)
    try:
        dump = "\n".join(str(r) for tbl in ("shadow_events", "feedback")
                         for r in conn.execute(f"SELECT * FROM {tbl}").fetchall())
    finally:
        conn.close()
    for forbidden in ("платёжный шлюз", "баннер рассылки", "канареечный", "сертификатов"):
        assert forbidden not in dump.lower()

    # 6. Silence / repeated runs / feedback NEVER modify any Markdown file in the vault
    ops.record_feedback(graph_id=gid, item_key=q_run.admitted[0].item_key, signal="useful", now_utc=now)
    assert _snapshot_tree(g) == vault_before

    # Deleting operational SQLite leaves Markdown knowledge intact and rebuilds cleanly
    ops.db_path.unlink()
    assert _snapshot_tree(g) == vault_before
    fresh_ops = po.open_ops_store(tmp_path / "data")
    assert fresh_ops.metrics(gid, now_utc=now)["shadow_events"] == 0


# ──────────────────── Morning Brief & CLI Integration ────────────────────


def test_morning_brief_opt_in_gates_shadow_and_curiosity_modes(tmp_path: pathlib.Path, monkeypatch):
    # Strict `is True` gates (truthy strings/ints, non-dict sufler, or missing parent flag must stay False)
    assert morning_brief.proactive_shadow_enabled(None) is False
    assert morning_brief.proactive_shadow_enabled({}) is False
    assert morning_brief.proactive_shadow_enabled({"sufler": True}) is False
    assert morning_brief.proactive_shadow_enabled({"sufler": "true"}) is False
    assert morning_brief.proactive_shadow_enabled({"sufler": []}) is False
    assert morning_brief.proactive_shadow_enabled({"sufler": {"proactive_shadow": "true"}}) is False
    assert morning_brief.proactive_shadow_enabled({"sufler": {"proactive_shadow": 1}}) is False
    assert morning_brief.proactive_shadow_enabled({"sufler": {"proactive_shadow": True}}) is True
    assert morning_brief.curiosity_in_brief_enabled(None) is False
    assert morning_brief.curiosity_in_brief_enabled({"sufler": True}) is False
    assert morning_brief.curiosity_in_brief_enabled({"sufler": []}) is False
    assert morning_brief.curiosity_in_brief_enabled({"sufler": {"curiosity_in_brief": True}}) is False
    assert morning_brief.curiosity_in_brief_enabled({"sufler": {"proactive_shadow": True, "curiosity_in_brief": 1}}) is False
    assert morning_brief.curiosity_in_brief_enabled({"sufler": {"proactive_shadow": True, "curiosity_in_brief": True}}) is True

    g = _sample_vault(tmp_path)
    data_root = tmp_path / "root"
    (data_root / "data").mkdir(parents=True)
    monkeypatch.setattr(morning_brief, "resolve_root", lambda _: data_root)
    monkeypatch.setattr(morning_brief.nli, "is_available", lambda: False)
    monkeypatch.setattr(morning_brief.graphs, "search_cache_dir", lambda: data_root / "cache")

    # Mode 1: Both flags off -> no ops DB created, no Curiosity section
    monkeypatch.setattr(morning_brief.graphs, "load_config", lambda: {"sufler": {}})
    brief_off = morning_brief.build_brief(g)
    assert brief_off is not None
    assert "Curiosity Loop" not in brief_off
    assert not (data_root / "data" / "proactive_ops.sqlite").exists()

    # Mode 2: Only proactive_shadow=True -> shadow events logged in ops DB, _Сегодня.md unchanged
    monkeypatch.setattr(morning_brief.graphs, "load_config", lambda: {"sufler": {"proactive_shadow": True}})
    brief_shadow = morning_brief.build_brief(g)
    assert brief_shadow == brief_off
    ops_db = data_root / "data" / "proactive_ops.sqlite"
    assert ops_db.is_file()
    gid = tl.graph_identity_hash(g)
    m_shadow = po.ProactiveOpsStore(ops_db).metrics(gid)
    assert m_shadow["shadow_events"] > 0 and m_shadow["delivered"] == 0

    # Mode 3: Both flags True -> Curiosity Loop rendered in brief and recorded as delivered
    monkeypatch.setattr(
        morning_brief.graphs,
        "load_config",
        lambda: {"sufler": {"proactive_shadow": True, "curiosity_in_brief": True}},
    )
    brief_both = morning_brief.build_brief(g)
    assert "## Вопросы к владельцу (Curiosity Loop)" in brief_both
    assert "Пропуск вопроса ничего не подтверждает" in brief_both
    m_both = po.ProactiveOpsStore(ops_db).metrics(gid)
    assert m_both["delivered"] >= 1

    # Mode 4: Proactive layer error never breaks morning_brief generation
    monkeypatch.setattr(morning_brief.proactive_ops, "open_ops_store", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("boom")))
    brief_resilient = morning_brief.build_brief(g)
    assert brief_resilient is not None and "# Сегодня" in brief_resilient


def test_proactive_shadow_cli_end_to_end_and_root_contract(tmp_path: pathlib.Path, monkeypatch, capsys):
    # Contract check: --help succeeds without CHAROITE_ROOT; bare invocation refuses with EXIT_ROOT_UNNAMED
    clean_env = {k: v for k, v in os.environ.items() if k != "CHAROITE_ROOT"}
    r_help = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "proactive_shadow.py"), "--help"],
        env=clean_env, capture_output=True, text=True, timeout=20,
    )
    assert r_help.returncode == 0 and "usage" in r_help.stdout.lower()

    r_refuse = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "proactive_shadow.py")],
        env=clean_env, capture_output=True, text=True, timeout=20,
    )
    assert r_refuse.returncode == exit_codes.EXIT_ROOT_UNNAMED and "CHAROITE_ROOT" in (r_refuse.stderr + r_refuse.stdout)

    # End-to-end CLI flow: run triggers -> curiosity -> feedback -> metrics
    g = _sample_vault(tmp_path)
    data_root = tmp_path / "root"
    (data_root / "data").mkdir(parents=True)
    monkeypatch.setenv("CHAROITE_ROOT", str(data_root))
    monkeypatch.setattr(proactive_shadow, "harden_umask", lambda: None)
    monkeypatch.setattr(proactive_shadow.graphs, "search_cache_dir", lambda: data_root / "cache")

    assert proactive_shadow.main(["run", "--trigger", "morning", "--graph", str(g), "--json"]) == 0
    m_out = json.loads(capsys.readouterr().out)
    assert m_out["shadow_only"] is True and m_out["admitted"]

    assert proactive_shadow.main([
        "run", "--trigger", "pre-meeting", "--title", "шлюз", "--participants", "Анна",
        "--graph", str(g), "--json",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["admitted"]

    assert proactive_shadow.main([
        "run", "--trigger", "post-stop", "--meeting-rel", "Встречи/2026-12-18_релиз.md",
        "--graph", str(g), "--json",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["admitted"]

    assert proactive_shadow.main(["curiosity", "--graph", str(g), "--json"]) == 0
    c_out = json.loads(capsys.readouterr().out)
    assert c_out["admitted"]
    item_key = c_out["admitted"][0]["item_key"]

    assert proactive_shadow.main(["feedback", item_key, "useful", "--graph", str(g), "--json"]) == 0
    fb_out = json.loads(capsys.readouterr().out)
    assert fb_out["signal"] == "useful" and fb_out["item_key"] == item_key

    assert proactive_shadow.main(["metrics", "--days", "14", "--graph", str(g), "--json"]) == 0
    met_out = json.loads(capsys.readouterr().out)
    assert met_out["useful"] == 1 and met_out["usefulness_rate"] == 1.0

    # Symlink graph rejected with exit code 2
    sym_g = tmp_path / "sym_g"
    sym_g.symlink_to(g)
    assert proactive_shadow.main(["metrics", "--graph", str(sym_g)]) == 2
    assert capsys.readouterr().err.strip()


def test_wave5_boundary_guards_fences_dates_and_ops_schema(tmp_path: pathlib.Path, monkeypatch):
    # Owner profile: "." and "./." collapse to empty PurePosixPath.parts and must be rejected
    for dot_rel in (".", "./.", ".//"):
        with pytest.raises(ValueError, match="unsafe segment|relative file path"):
            op.canonical_profile_rel(dot_rel)
    g_dot = tmp_path / "vault_dot"
    g_dot.mkdir()
    with pytest.raises(ValueError, match="unsafe segment"):
        op.profile_path(g_dot, rel_path=".")

    # Owner profile: duplicate/unsupported scope must mark present=True with errors
    dup = op.parse_owner_profile("---\nscope: graph\nscope: graph\n---\n## Фокус\n- кедр\n")
    assert dup.present is True and dup.errors and not dup.focus
    bad_scope = op.parse_owner_profile("---\nscope: global\n---\n## Фокус\n- кедр\n")
    assert bad_scope.present is True and bad_scope.errors and not bad_scope.focus

    # Owner profile: indented 4-backtick fence ignores shorter/mismatched closers and resumes after exact close
    fenced_md = (
        "---\nscope: graph\n---\n## Фокус\n"
        "  ````markdown\n"
        "- скрытый внутри блока\n"
        "  ```\n"
        "- скрытый после короткого маркера\n"
        "  ~~~~\n"
        "- скрытый после чужого маркера\n"
        "  ````\n"
        "- живой фокус после блока\n"
    )
    fenced = op.parse_owner_profile(fenced_md)
    assert fenced.present is True and not fenced.errors
    assert fenced.focus == ("живой фокус после блока",)

    # Owner profile: exact MIN_TERM_LEN=3 match and strict False on miss
    assert op._matches_any("релиз код модуля", ("код",)) is True
    assert op._matches_any("релиз модуля", ("код",)) is False

    # Owner profile: exact max_bytes allowed, while read-loop growth beyond max_bytes fails
    g = tmp_path / "vault_exact"
    (g / "_memory").mkdir(parents=True)
    exact_text = "---\nscope: graph\n---\n## Фокус\n- кедр\n"
    exact_bytes = exact_text.encode("utf-8")
    (g / "_memory" / "_owner_profile.md").write_bytes(exact_bytes)
    ok_exact = op.read_owner_profile(g, max_bytes=len(exact_bytes))
    assert ok_exact.present is True and ok_exact.focus == ("кедр",)
    real_fstat = op.os.fstat
    monkeypatch.setattr(
        op.os,
        "fstat",
        lambda fd: type("St", (), {"st_mode": real_fstat(fd).st_mode, "st_size": 0})(),
    )
    grown = op.read_owner_profile(g, max_bytes=len(exact_bytes) - 1)
    assert grown.present is False and grown.errors
    monkeypatch.setattr(op.os, "fstat", real_fstat)

    # Proactive salience: empty or malformed valid_from defaults to 14-day decay
    now = dt.datetime(2026, 12, 20, 9, 0, tzinfo=dt.timezone.utc)
    expected_14d = round(0.5 ** (14.0 / pr.DECISION_HALF_LIFE_DAYS), 4)
    for bad_date in ("", "not-a-date"):
        cand = pr.ProactiveCandidate(
            stable_fact_id="f_0000000000000001",
            rel="Встречи/m.md",
            kind="decision",
            status="active",
            origin="extracted",
            owner_confirmed=False,
            text="План релиза кедр",
            valid_from=bad_date,
        )
        sal, ignored = pr.compute_salience(cand, now=now)
        assert sal == expected_14d and ignored is False

    # Ops store: naive and non-UTC datetimes normalize deterministically to UTC
    naive_ts = po._utc_now(dt.datetime(2026, 12, 20, 9, 0))
    assert naive_ts == dt.datetime(2026, 12, 20, 9, 0, tzinfo=dt.timezone.utc)
    plus3 = dt.datetime(2026, 12, 20, 12, 0, tzinfo=dt.timezone(dt.timedelta(hours=3)))
    assert po._utc_now(plus3) == dt.datetime(2026, 12, 20, 9, 0, tzinfo=dt.timezone.utc)

    # Ops store: explicit uri=True and exact ?mode=rw / ?mode=ro on sqlite3.connect
    store = po.open_ops_store(tmp_path / "ops_data")
    gid = "graph_one_000001"
    connect_calls: list[tuple[str, object]] = []
    real_connect = po.sqlite3.connect

    def _spy_connect(target, *args, **kwargs):
        connect_calls.append((str(target), kwargs.get("uri")))
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr(po.sqlite3, "connect", _spy_connect)
    store.evaluate_and_record(
        graph_id=gid, trigger_kind="morning_console", item_key="p_item_00000001",
        salience=0.8, now_utc=dt.datetime(2026, 12, 20, 9, 0),
    )
    assert connect_calls and all(uri is True for _, uri in connect_calls)
    assert connect_calls[-1][0].endswith("?mode=rw")
    connect_calls.clear()
    met = store.metrics(gid, now_utc=now)
    assert met["would_deliver"] == 1
    assert connect_calls and connect_calls[-1][0].endswith("?mode=ro")
    assert all(uri is True for _, uri in connect_calls)
    assert store.latest_feedback_map(gid) == {}
    monkeypatch.setattr(po.sqlite3, "connect", real_connect)

    with pytest.raises(ValueError, match="out of range"):
        store.record_feedback(
            graph_id=gid, item_key="p_item_00000001", signal="snooze",
            now_utc=now, snooze_hours=1e9,
        )

    # Direct _schema_matches strict False checks + runtime schema drift detection (initialize=False)
    mem_v0 = sqlite3.connect(":memory:")
    mem_v0.row_factory = sqlite3.Row
    assert store._schema_matches(mem_v0) is False
    mem_v0.execute("PRAGMA user_version = 1")
    assert store._schema_matches(mem_v0) is False
    mem_v0.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    assert store._schema_matches(mem_v0) is False
    mem_v0.execute("INSERT INTO meta (key, value) VALUES ('ops_kind', 'other_kind')")
    assert store._schema_matches(mem_v0) is False
    mem_v0.close()

    # Foreign DB with user_version=1 without meta table and with wrong ops_kind rejected at open
    no_meta_db = tmp_path / "ops_no_meta" / "proactive_ops.sqlite"
    no_meta_db.parent.mkdir()
    c1 = sqlite3.connect(no_meta_db)
    c1.execute("PRAGMA user_version = 1")
    c1.execute("CREATE TABLE t (id INTEGER)")
    c1.commit()
    c1.close()
    with pytest.raises(ValueError, match="another schema"):
        po.open_ops_store(no_meta_db.parent)

    wrong_kind_db = tmp_path / "ops_wrong_kind" / "proactive_ops.sqlite"
    wrong_kind_db.parent.mkdir()
    c2 = sqlite3.connect(wrong_kind_db)
    c2.execute("PRAGMA user_version = 1")
    c2.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    c2.execute("INSERT INTO meta (key, value) VALUES ('ops_kind', 'other_kind')")
    c2.commit()
    c2.close()
    with pytest.raises(ValueError, match="another schema"):
        po.open_ops_store(wrong_kind_db.parent)

    # Post-init schema corruption detected on subsequent normal read/write calls (initialize=False default)
    c3 = sqlite3.connect(store.db_path)
    c3.execute("PRAGMA user_version = 99")
    c3.commit()
    c3.close()
    with pytest.raises(ValueError, match="another schema"):
        store.metrics(gid, now_utc=now)
    with pytest.raises(ValueError, match="another schema"):
        store.evaluate_and_record(
            graph_id=gid, trigger_kind="morning_console", item_key="p_item_00000002",
            salience=0.8, now_utc=now,
        )
