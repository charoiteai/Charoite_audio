"""Regression tests for №1811 + №1306: adaptive topic budget, expensive relevance narrowing,
append reserve protection across retries, targeted opaque-markup feedback, and correlated telemetry.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import dossier_incremental as inc  # noqa: E402
import dossier_telemetry as telemetry  # noqa: E402
import nightly_dossier  # noqa: E402
import test_dossier_budget_boundaries as boundaries  # noqa: E402
from charoite_graph import dossier  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
from test_dossier_budget_boundaries import CFG, GOOD_BODY, _stub_queue, _with_fact  # noqa: E402
from test_nightly_exit import _run, _status  # noqa: E402

env = boundaries.env


def _make_graph(
    tmp_path: pathlib.Path,
    name: str,
    themes: tuple[tuple[str, tuple[tuple[str, str], ...]], ...],
    *,
    old_fp: str = "old-fp",
) -> pathlib.Path:
    g = tmp_path / name
    for folder in ("Ядра", "Встречи", CHAROITE.dossier_dir):
        (g / folder).mkdir(parents=True, exist_ok=True)
    for theme, new_meetings in themes:
        base = f"база_старт_{theme}"
        (g / "Ядра" / f"{theme}.md").write_text(f"# {theme}\nОписание темы.\n", encoding="utf-8")
        (g / "Встречи" / f"{base}.md").write_text(
            f"# Старт\nУпоминание [[Ядра/{theme}]].\n", encoding="utf-8",
        )
        for m_name, m_body in new_meetings:
            (g / "Встречи" / f"{m_name}.md").write_text(
                f"# {m_name}\n[[Ядра/{theme}]]\n{m_body}\n", encoding="utf-8",
            )
        body = GOOD_BODY.replace("база_старт", base)
        files_meta = {theme: {"kind": "Ядра"}, base: {"kind": "Встречи"}}
        dtext = dossier.render(theme, body, [base, theme], files_meta, old_fp, "2026-09-01", "")
        dtext = dossier.with_composition(dtext, [base])
        (g / CHAROITE.dossier_dir / f"{theme}.md").write_text(dtext, encoding="utf-8")
    return g


def test_term_during_first_request_counts_attempt_without_completion(tmp_path, monkeypatch, env):
    data_root, nd, _, wall = env
    graph = _make_graph(tmp_path, "term", (("Кварц", (("этап1", "Факт."),)),))
    snapshots = []

    @telemetry.observe_request(inc.Refused)
    def interrupted(*args, **kwargs):
        nd._terminate(15, None)

    monkeypatch.setattr(inc, "source_relevance", interrupted)
    with pytest.raises(SystemExit) as exit_info:
        nd.run_all([graph], CFG, full=False, dry=False, budget_s=5400, on_telemetry=snapshots.append)
    assert exit_info.value.code == 143
    snap, = snapshots
    assert snap["topics_started"] == snap["topics_interrupted"] == 1
    assert snap["legacy_attempts"] == snap["local_completion_attempts"] == 1
    assert snap["topics_completed"] == snap["committed_topics"] == 0
    assert snap["budget_stopped_topics"] == snap["final_refusals"] == 0
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}


@pytest.mark.parametrize("start", ["after_relevance", "append_stream", "rebuild_stream"])
def test_mid_topic_meeting_yields_model_without_rejection_or_timeout(tmp_path, monkeypatch, env, start):
    import llm

    data_root, nd, _, wall = env
    graph = _make_graph(tmp_path, "meeting", (("Кварц", (("этап1", "Факт."),)),))
    path = graph / CHAROITE.dossier_dir / "Кварц.md"
    original = path.read_bytes()
    held, events = [], []

    def start_meeting():
        lock, _ = nd.live_gate.hold_meeting(data_root)
        assert lock is not None
        held.append(lock)
        assert nd.live_gate.daemon_alive(data_root)

    def relevant(*args, **kwargs):
        if start == "after_relevance":
            start_meeting()
        return True

    class Local:
        cloud_ready = _fell_back_local = False
        engine = "ollama"
        base = "http://127.0.0.1:11434"

        def __init__(self, config):
            self.num_ctx = config["llm"]["num_ctx"]

        def effective_model(self, model):
            return model

        def require_local_ollama_model(self, requested):
            events.append("admitted")
            return requested + ":local"

        def stream(self, *args, **kwargs):
            events.append("stream")
            yield "first"
            start_meeting()
            yield "second"
            pytest.fail("continued generation during a live meeting")

    monkeypatch.setattr(inc, "source_relevance", relevant)
    monkeypatch.setattr(llm, "LLM", Local)
    try:
        out = nd.run_all([graph], CFG, full=start == "rebuild_stream", dry=False, budget_s=5400)
    finally:
        for lock in held:
            lock.close()
    assert len(held) == 1
    assert events == ([] if start == "after_relevance" else ["admitted", "stream"])
    snap = out.telemetry.snapshot()
    assert snap["local_completion_attempts"] == snap["legacy_attempts"] == 1
    assert snap["adapter_stream_entries"] == int(start != "after_relevance")
    assert snap["committed_topics"] == snap["budget_stopped_topics"] == snap["final_refusals"] == 0
    assert out.graphs[0].late == out.graphs[0].skipped == 1
    assert path.read_bytes() == original
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}
    monkeypatch.setattr(inc, "source_relevance", lambda *a, **kw: True)
    monkeypatch.setattr(inc, "append", lambda _, cur, names, *a, **kw: _with_fact(cur, "Факт.", names[0]))
    resumed = nd.run_all([graph], CFG, full=False, dry=False, budget_s=5400)
    assert resumed.telemetry.snapshot()["committed_full_topics"] == 1


def test_brief_meeting_during_second_relevance_blocks_append_and_timeout(tmp_path, monkeypatch, env):
    data_root, nd, clk, wall = env
    graph = _make_graph(tmp_path, "brief_meeting", (("Кварц", (("м1", "Факт 1."), ("м2", "Факт 2."))),))
    path = graph / CHAROITE.dossier_dir / "Кварц.md"
    before = path.read_bytes()
    seen_rel: list[str] = []

    @telemetry.observe_request(inc.Refused)
    def fake_rel(theme, loaded, name, meta, c):
        seen_rel.append(name)
        if name == "м1":
            clk.t += 40.0
            return True
        lock, _ = nd.live_gate.hold_meeting(data_root)
        assert lock is not None
        try:
            inc._check_budget()
        finally:
            lock.close()
        pytest.fail("second relevance continued during a brief live meeting")

    monkeypatch.setattr(inc, "source_relevance", fake_rel)
    monkeypatch.setattr(inc, "append", lambda *a, **kw: pytest.fail("append must not run after meeting"))

    out = nd.run_all([graph], CFG, full=False, dry=False, budget_s=600.0)
    snap = out.telemetry.snapshot()
    assert seen_rel == ["м1", "м2"]
    assert path.read_bytes() == before
    assert (out.graphs[0].built, out.graphs[0].skipped, out.graphs[0].late, out.graphs[0].budget_stopped) == (0, 1, 1, 0)
    assert snap["legacy_attempts"] == snap["topics_completed"] == 1
    assert snap["committed_topics"] == snap["budget_stopped_topics"] == snap["final_refusals"] == 0
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}


def test_heavy_topic_stalls_at_600s_but_commits_partial_on_long_step_with_queue(
    tmp_path, monkeypatch, env,
):
    data_root, nd, clk, wall = env
    heavy_meetings = (
        ("встр1_кварц", "Факт 1."),
        ("встр2_циркон", "Факт 2."),
        ("встр3_топаз", "Факт 3."),
    )

    # 1) Short 600s step: 140s relevance + 520s append exceeds 600s -> zero write, no quarantine.
    g_short = _make_graph(tmp_path, "short_600", (("Альфа", heavy_meetings),))
    dpath_short = g_short / CHAROITE.dossier_dir / "Альфа.md"
    before_short = dpath_short.read_bytes()

    seen_rel = []
    seen_app = []

    def rel_heavy(theme, loaded, name, meta, c):
        seen_rel.append((theme, name))
        clk.t += 140.0 if theme == "Альфа" else 10.0
        nd.dossier_incremental._check_budget()
        return True

    def app_heavy(theme, cur, names, files, c, **kw):
        seen_app.append((theme, list(names)))
        clk.t += 520.0 if theme == "Альфа" else 20.0
        nd.dossier_incremental._check_budget()
        return _with_fact(cur, f"Факт {names[0]}.", names[0])

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", rel_heavy)
    monkeypatch.setattr(nd.dossier_incremental, "append", app_heavy)

    out_short = nd.run_all([g_short], CFG, full=False, dry=False, budget_s=600.0)
    snap_short = out_short.telemetry.snapshot()
    assert dpath_short.read_bytes() == before_short
    assert snap_short["committed_topics"] == 0
    assert snap_short["committed_full_topics"] == 0
    assert snap_short["committed_partial_topics"] == 0
    assert snap_short["budget_stopped_topics"] == 1
    assert snap_short["final_refusals"] == 0
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}

    # 2) Long 5400s step with 6-topic queue: Альфа gets up to 1800s, narrows expensive batch to
    #    1 accepted source, writes real synthetic partial dossier, and leaves budget for the queue.
    themes = (
        ("Альфа", heavy_meetings),
        ("Бета", (("встр_бета", "Факт Бета."),)),
        ("Гамма", (("встр_гамма", "Факт Гамма."),)),
        ("Дельта", (("встр_дельта", "Факт Дельта."),)),
        ("Эпсилон", (("встр_эпсилон", "Факт Эпсилон."),)),
        ("Дзета", (("встр_дзета", "Факт Дзета."),)),
    )
    g_long = _make_graph(tmp_path, "long_5400", themes)
    seen_rel.clear()
    seen_app.clear()
    out_long = nd.run_all([g_long], CFG, full=False, dry=False, budget_s=5400.0)
    snap_long = out_long.telemetry.snapshot()
    assert [n for t, n in seen_rel if t == "Альфа"] == ["встр1_кварц"]
    assert [ns for t, ns in seen_app if t == "Альфа"] == [["встр1_кварц"]]

    reloaded_alpha = dossier.load_dossier(g_long / CHAROITE.dossier_dir / "Альфа.md")
    assert dossier.read_fingerprint(reloaded_alpha) == "old-fp"
    assert dossier.composition(reloaded_alpha.text, schema=CHAROITE) == ["база_старт_Альфа", "встр1_кварц"]
    assert "Факт встр1_кварц." in reloaded_alpha.text
    assert "встр2_циркон" not in reloaded_alpha.text
    assert snap_long["committed_topics"] == 6
    assert snap_long["committed_partial_topics"] == 1
    assert snap_long["committed_full_topics"] == 5
    assert snap_long["budget_stopped_topics"] == 0
    assert snap_long["final_refusals"] == 0


@pytest.mark.parametrize("window,expected_fast", [(1500, 2), (1220, 0)])
def test_initial_timeouts_do_not_price_out_short_topics_or_use_the_night_tail(
    tmp_path, monkeypatch, env, window, expected_fast,
):
    data_root, nd, clk, wall = env
    deadline = wall.t + window + nd.live_gate.NIGHT_TAIL_S
    monkeypatch.setenv(nd.live_gate.NIGHTLY_UNTIL_ENV, str(int(deadline)))
    graph = _make_graph(tmp_path, "tail", tuple(
        (theme, ((f"этап_{theme}", "Факт."),)) for theme in ("Альфа", "Бета", "Гамма", "Дельта")
    ))
    seen = []

    def relevant(theme, *args):
        seen.append(theme)
        duration = 600 if len(seen) <= 2 else 20
        clk.t += duration
        wall.t += duration
        inc._check_budget()
        return True

    monkeypatch.setattr(inc, "source_relevance", relevant)
    monkeypatch.setattr(inc, "append", lambda _, cur, names, *a, **kw: _with_fact(cur, "Факт.", names[0]))
    out = nd.run_all([graph], CFG, full=False, dry=False, budget_s=5400)
    snap = out.telemetry.snapshot()
    assert len(seen) == out.attempts == 2 + expected_fast
    assert snap["budget_stopped_topics"] == 2
    assert snap["committed_full_topics"] == expected_fast
    assert snap["final_refusals"] == 0
    assert deadline - wall.t >= nd.live_gate.NIGHT_TAIL_S
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}


@pytest.mark.parametrize("step_rem,remaining_topics,expected", [
    (5400.0, 6, 1800.0),  # 5400s with queue -> 1800s cap, leaves 3600s for queue
    (5400.0, 3, 1800.0),  # exact cap boundary at divisor 3
    (5400.0, 2, 1800.0),  # 2 topics still capped at 1800s
    (5400.0, 1, 5400.0),  # last topic gets remaining step > 1800s
    (3600.0, 2, 1800.0),  # queue backpressure: 2 topics -> 1800s
    (3600.0, 6, 1200.0),  # queue backpressure: 6 topics -> 1200s
    (2400.0, 6, 800.0),   # weekday 40m with queue -> > 600s while leaving 1600s
    (1800.0, 3, 600.0),   # exact floor boundary at base 600s
    (1500.0, 6, 600.0),   # floor at base 600s when step allows it
    (400.0, 6, 400.0),    # short remainder never exceeds step
    (0.0, 2, 0.0),        # zero remainder stays zero
    (-5.0, 1, 0.0),       # negative remainder clamps to zero
    (None, 3, None),      # unbounded manual --full stays unbounded
])
def test_topic_budget_adapts_to_queue_backpressure_and_short_remainder(
    step_rem, remaining_topics, expected,
):
    assert nightly_dossier._topic_budget_s(step_rem, remaining_topics) == expected


def test_append_reserve_and_relevance_guard_boundaries():
    assert nightly_dossier._append_reserve_s(0.0) == nightly_dossier.RELEVANCE_APPEND_RESERVE_S
    assert nightly_dossier._append_reserve_s(80.0) == nightly_dossier.RELEVANCE_APPEND_RESERVE_S
    assert nightly_dossier._append_reserve_s(81.0) == pytest.approx(243.0)
    assert nightly_dossier._append_reserve_s(120.0) == pytest.approx(360.0)

    # Unbounded outer step: neither check nor remaining invents a reserve limit.
    with nightly_dossier._relevance_guard(None, lambda: None, 240.0):
        inc._check_budget()
        assert inc._remaining_budget_s() is None

    # Dynamic remaining across retries: above reserve passes, exact equality and below stop.
    state = {"left": 246.0, "stop": None}
    with nightly_dossier._relevance_guard(lambda: state["stop"], lambda: state["left"], 240.0):
        inc._check_budget()
        assert inc._remaining_budget_s() == pytest.approx(6.0)

        # Still strictly above reserve (check passes), but below MIN_CALL_WINDOW_S for a new call.
        state["left"] = 244.0
        inc._check_budget()
        with pytest.raises(inc.BudgetExhausted):
            inc._remaining_budget_s()

        # Exact equality with reserve stops immediately on retry.
        state["left"] = 240.0
        with pytest.raises(inc.BudgetExhausted, match="резерв бюджета темы на добавку"):
            inc._check_budget()
        with pytest.raises(inc.BudgetExhausted):
            inc._remaining_budget_s()

        # Below reserve clamps remaining to zero and stops.
        state["left"] = 200.0
        with pytest.raises(inc.BudgetExhausted, match="резерв бюджета темы на добавку"):
            inc._check_budget()
        with pytest.raises(inc.BudgetExhausted):
            inc._remaining_budget_s()

        # Outer stop always takes precedence over the reserve message.
        state["stop"] = "внешняя остановка"
        with pytest.raises(inc.BudgetExhausted, match="внешняя остановка"):
            inc._check_budget()

        state["left"] = None
        with pytest.raises(inc.BudgetExhausted, match="внешняя остановка"):
            inc._check_budget()


@pytest.mark.parametrize("budget_s,expect_second", [
    (340.0, False),  # 340 - 85 == 255 == _append_reserve_s(85) -> stop before second source
    (346.0, True),   # 346 - 85 == 261 > 255 (6s allowance >= MIN_CALL_WINDOW_S) -> evaluate second
])
def test_scaled_reserve_boundary_stops_at_exact_equality_and_allows_above(
    tmp_path, monkeypatch, env, budget_s, expect_second,
):
    _, nd, clk, _ = env
    g = _make_graph(
        tmp_path, f"scaled_reserve_{int(budget_s)}",
        (("Шлюз", (("м1", "Факт 1."), ("м2", "Шум 2."))),),
    )
    seen_rel: list[tuple[str, float | None]] = []

    def fake_rel(theme, loaded, name, meta, c):
        seen_rel.append((name, inc._remaining_budget_s()))
        if name == "м1":
            clk.t += 85.0  # < EXPENSIVE_RELEVANCE_S, scales reserve to 255.0 > 240.0
            return True
        clk.t += 5.0
        return False

    monkeypatch.setattr(inc, "source_relevance", fake_rel)
    monkeypatch.setattr(inc, "append", lambda _, cur, names, *a, **kw: _with_fact(cur, f"Факт {names[0]}.", names[0]))

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=budget_s)
    snap = out.telemetry.snapshot()
    if expect_second:
        assert seen_rel == [("м1", pytest.approx(346.0)), ("м2", pytest.approx(6.0))]
        assert snap["committed_full_topics"] == 1 and snap["committed_partial_topics"] == 0
    else:
        assert seen_rel == [("м1", pytest.approx(340.0))]
        assert snap["committed_partial_topics"] == 1 and snap["committed_full_topics"] == 0
    assert snap["budget_stopped_topics"] == 0 and snap["final_refusals"] == 0


def test_drive_wall_clock_jump_shrinks_remaining_s_and_protects_night_tail(
    tmp_path, monkeypatch, env,
):
    _, nd, clk, wall = env
    _, single = _stub_queue(nd, tmp_path, ("Финал",))
    monkeypatch.setenv(
        nd.live_gate.NIGHTLY_UNTIL_ENV,
        str(wall.t + nd.live_gate.NIGHT_TAIL_S + 300.0),
    )
    probe_out: list[tuple[float | None, str | None]] = []

    def probe_tail(cand, c, lock_wait, *, budget_check, remaining_s):
        probe_out.append((remaining_s(), budget_check()))
        # Wall-clock jump (e.g. sleep) shrinks remaining_s even before monotonic clock advances.
        wall.t += 200.0
        probe_out.append((remaining_s(), budget_check()))
        clk.t += 100.0
        wall.t += 100.0
        probe_out.append((remaining_s(), budget_check()))
        return 100.0

    monkeypatch.setattr(nd, "_build", probe_tail)
    nd._drive(single, CFG, full=False, dry=False, limit=None, budget_s=5400.0, started=clk.t)
    assert probe_out == [
        (300.0, None),
        (100.0, None),
        (0.0, "до конца ночи — только время шагов после досье"),
    ]


def test_drive_caps_need_after_heavy_topic(tmp_path, monkeypatch, env):
    _, nd, clk, _ = env
    _, pair = _stub_queue(nd, tmp_path, ("Тяжёлая", "Вторая"))
    visited: list[tuple[str, float | None]] = []

    def probe_pair(cand, c, lock_wait, *, budget_check, remaining_s):
        visited.append((cand.theme, remaining_s()))
        spent = 1200.0 if cand.theme == "Тяжёлая" else 50.0
        clk.t += spent
        return spent

    monkeypatch.setattr(nd, "_build", probe_pair)
    nd._drive(pair, CFG, full=False, dry=False, limit=None, budget_s=2100.0, started=clk.t)
    assert visited == [("Тяжёлая", 1050.0), ("Вторая", 900.0)]


@pytest.mark.parametrize("themes,budget_s,limit,cost,expected_seen,expected_counts", [
    # Two short completed topics (80s each -> avg 80s, sum 160s); third runs with 90s remaining.
    (("К1", "К2", "К3"), 250.0, None, 80.0, [("К1", 250.0), ("К2", 170.0), ("К3", 90.0)], (3, 0)),
    # Writing 1 of 2 allowed topics out of 3 gives the second the entire remaining step.
    (("Л1", "Л2", "Л3"), 3000.0, 2, 100.0, [("Л1", 1500.0), ("Л2", 2900.0)], (2, 1)),
])
def test_drive_budget_allocation_by_average_and_limit(
    tmp_path, monkeypatch, env, themes, budget_s, limit, cost, expected_seen, expected_counts,
):
    _, nd, clk, _ = env
    g, queue = _stub_queue(nd, tmp_path, themes)
    seen: list[tuple[str, float | None]] = []

    def probe(cand, c, lock_wait, *, budget_check, remaining_s):
        seen.append((cand.theme, remaining_s()))
        clk.t += cost
        cand.g.built += 1
        return cost

    monkeypatch.setattr(nd, "_build", probe)
    nd._drive(queue, CFG, full=False, dry=False, limit=limit, budget_s=budget_s, started=clk.t)
    assert seen == expected_seen
    assert (g.built, g.over_limit) == expected_counts


@pytest.mark.parametrize("limit,budget_s,ok_themes,build_ok,cost,expected_seen,expected_counts", [
    # limit=1 caps remaining_topics to 1; Б1 marks g_busy busy (drops Б2), О1 builds -> О2 over_limit.
    (1, 3000.0, ("О1", "О2"), True, 10.0, [("Б1", 3000.0), ("О1", 3000.0)], (1, 1, 1)),
    # No limit: Б1 starts with 3 active (3600/3=1200s); after g_busy becomes busy, О1 gets full 3600s.
    (None, 3600.0, ("О1",), False, 0.0, [("Б1", 1200.0), ("О1", 3600.0)], (1, 0, 0)),
])
def test_drive_busy_graph_retires_siblings_from_budget(
    tmp_path, monkeypatch, env, limit, budget_s, ok_themes, build_ok, cost, expected_seen, expected_counts,
):
    _, nd, clk, _ = env
    g_busy = nd._GraphRun(tmp_path / "g_busy", {}, {}, "2026-09-10", "s1")
    g_ok = nd._GraphRun(tmp_path / "g_ok", {}, {}, "2026-09-10", "s1")
    g_busy.indexed = g_ok.indexed = True
    missing = dossier.DossierLoad("missing", None)
    queue = [
        nd.Candidate(g_busy, "Б1", ["база"], "f1", nd.NEW, "", missing, None),
        nd.Candidate(g_ok, ok_themes[0], ["база"], "f2", nd.NEW, "", missing, None),
        nd.Candidate(g_busy, "Б2", ["база"], "f3", nd.NEW, "", missing, None),
        *(nd.Candidate(g_ok, t, ["база"], f"f-{t}", nd.NEW, "", missing, None) for t in ok_themes[1:]),
    ]
    g_busy.pending, g_ok.pending = 2, len(ok_themes)
    seen: list[tuple[str, float | None]] = []

    def probe(cand, c, lock_wait, *, budget_check, remaining_s):
        seen.append((cand.theme, remaining_s()))
        if cand.theme == "Б1":
            cand.g.busy = True
        elif build_ok:
            cand.g.built += 1
        return cost

    monkeypatch.setattr(nd, "_build", probe)
    nd._drive(queue, CFG, full=False, dry=False, limit=limit, budget_s=budget_s, started=clk.t)
    assert seen == expected_seen
    assert (g_busy.locked, g_ok.over_limit, g_ok.built) == expected_counts


@pytest.mark.parametrize("budget,delays,expected_calls,second_cap", [
    (2400.0, (10, 10, 10), [["м1", "м3"]], 2150.0),
    (2400.0, (85, 50, 44), [["м1", "м3"]], 2060.0),
    (2400.0, (85, 50, 45), [["м1"], ["м3"]], 2060.0),
    (None, (120, 120, 120), [["м1", "м3"]], None),
])
def test_relevance_cost_controls_reserve_and_sequential_append(
    tmp_path, monkeypatch, env, budget, delays, expected_calls, second_cap,
):
    _, nd, clk, _ = env
    g = _make_graph(
        tmp_path, "fast_common",
        (("Кварц", (
            ("м1", "Факт 1."),
            ("м2", "Шум 2."),
            ("м3", "Факт 3."),
        )),),
    )
    app_calls: list[list[str]] = []

    caps = []

    def judge(theme, loaded, name, meta, c):
        caps.append(inc._remaining_budget_s())
        clk.t += delays[len(caps) - 1]
        return name != "м2"

    def append(theme, cur, names, files, c, **kw):
        app_calls.append(list(names))
        body = cur.parsed.body
        for n in names:
            body = body.replace("## Как пришли", f"- Факт {n}. [[{n}]]\n\n## Как пришли")
        return body

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", judge)
    monkeypatch.setattr(nd.dossier_incremental, "append", append)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=budget)
    snap = out.telemetry.snapshot()
    reloaded = dossier.load_dossier(g / CHAROITE.dossier_dir / "Кварц.md")
    assert app_calls == expected_calls
    assert caps[1] == second_cap
    assert dossier.composition(reloaded.text, schema=CHAROITE) == ["база_старт_Кварц", "м1", "м3"]
    assert dossier.read_fingerprint(reloaded) != "old-fp"
    assert snap["committed_full_topics"] == 1
    assert snap["committed_partial_topics"] == 0
    assert snap["budget_stopped_topics"] == 0


@pytest.mark.parametrize("index_state", ["normal", "missing", "stale"])
def test_expensive_partial_resumes_across_runs_without_duplicate_and_seals_fingerprint(
    tmp_path, monkeypatch, env, index_state,
):
    _, nd, clk, _ = env
    g = _make_graph(
        tmp_path, "resume_no_dup",
        (("Шлюз", (
            ("в1_один", "Факт 1."),
            ("в2_два", "Факт 2."),
            ("в3_три", "Факт 3."),
        )),),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    rel_runs: list[list[str]] = []
    app_runs: list[list[list[str]]] = []

    def run_once():
        cur_rel: list[str] = []
        cur_app: list[list[str]] = []

        def slow_rel(theme, loaded, name, meta, c):
            cur_rel.append(name)
            clk.t += nd.EXPENSIVE_RELEVANCE_S  # exact 90s threshold already narrows to 1 accepted source
            return True

        def single_app(theme, cur, names, files, c, **kw):
            cur_app.append(list(names))
            clk.t += 100.0
            return _with_fact(cur, f"Уникальный факт {names[0]}.", names[0])

        monkeypatch.setattr(nd.dossier_incremental, "source_relevance", slow_rel)
        monkeypatch.setattr(nd.dossier_incremental, "append", single_app)
        monkeypatch.setattr(
            nd, "_append_sequential",
            lambda *a, **kw: pytest.fail("single accepted source under expensive relevance must use direct append"),
        )
        out = nd.run_all([g], CFG, full=False, dry=False, budget_s=5400.0)
        rel_runs.append(cur_rel)
        app_runs.append(cur_app)
        return out.telemetry.snapshot()

    if index_state == "stale":
        dossier.rebuild_index(g, schema=CHAROITE)
    previous = dossier.load_index(dpath.parent)
    assert bool(previous) == (index_state == "stale")

    def fail_index(*a, **kw):
        raise OSError("interrupted index publication")

    with monkeypatch.context() as patch:
        if index_state != "normal":
            patch.setattr(dossier, "rebuild_index", fail_index)
        snap1 = run_once()
    assert snap1["index_failed"] == int(index_state != "normal")
    if index_state != "normal":
        assert dossier.load_index(dpath.parent) == previous
    snap2 = run_once()
    assert snap2["index_failed"] == 0
    assert dossier.load_index(dpath.parent)[0]["отпечаток"] == "old-fp"
    snap3 = run_once()
    assert snap3["index_failed"] == 0

    assert rel_runs == [["в1_один"], ["в2_два"], ["в3_три"]]
    assert app_runs == [[["в1_один"]], [["в2_два"]], [["в3_три"]]]
    assert (snap1["committed_partial_topics"], snap1["committed_full_topics"]) == (1, 0)
    assert (snap2["committed_partial_topics"], snap2["committed_full_topics"]) == (1, 0)
    assert (snap3["committed_partial_topics"], snap3["committed_full_topics"]) == (0, 1)

    final_doc = dossier.load_dossier(dpath)
    published, = dossier.load_index(dpath.parent)
    assert published["отпечаток"] == dossier.read_fingerprint(final_doc) != "old-fp"
    assert dossier.composition(final_doc.text, schema=CHAROITE) == [
        "база_старт_Шлюз", "в1_один", "в2_два", "в3_три",
    ]
    for src in ("в1_один", "в2_два", "в3_три"):
        assert final_doc.text.count(f"Уникальный факт {src}. [[{src}]]") == 1
    snap_after = dossier.scan_snapshot(g, schema=CHAROITE, strict=True)
    members = dossier.clusters(snap_after.files, snap_after.backlinks, schema=CHAROITE)["Шлюз"]
    assert dossier.plan(final_doc, members, snap_after, schema=CHAROITE, on_disk=False).action == "skip"


@pytest.mark.parametrize("exhaust_on", ["first_attempt", "retry"])
def test_second_relevance_cannot_eat_append_reserve_and_accepted_source_commits(
    tmp_path, monkeypatch, env, exhaust_on,
):
    _, nd, clk, _ = env
    g = _make_graph(
        tmp_path, f"reserve_{exhaust_on}",
        (("Контур", (
            ("м1_быстрый", "Факт по контуру 1."),
            ("м2_повтор", "Факт по контуру 2."),
        )),),
    )
    dpath = g / CHAROITE.dossier_dir / "Контур.md"
    rel_attempts = {"м2_повтор": 0}
    append_rem_seen: list[float | None] = []

    def fake_complete(prompt, cfg, *, system, **kwargs):
        inc._check_budget()
        rem_cap = inc._remaining_budget_s()
        payload = json.loads(prompt.split("\n", 1)[0])
        src = payload["source"]
        if src == "м1_быстрый":
            clk.t += 40.0
            return json.dumps({"verdict": "relevant", "reason": "ok", "line_span": [1, 1]})
        rel_attempts[src] += 1
        if exhaust_on == "first_attempt":
            # First attempt of second source hits the nested reserve ceiling directly (560 - 240 = 320s).
            assert rem_cap == pytest.approx(320.0)
            clk.t += rem_cap
            inc._check_budget()
            pytest.fail("nested reserve guard must stop second relevance before touching append reserve")
        if rel_attempts[src] == 1:
            # First attempt returns invalid span (triggers retry inside source_relevance).
            clk.t += 200.0
            return json.dumps({"verdict": "relevant", "reason": "too wide", "line_span": [1, 99]})
        # Retry must see only the remaining relevance allowance above RELEVANCE_APPEND_RESERVE_S.
        assert rem_cap == pytest.approx(120.0)
        clk.t += rem_cap
        inc._check_budget()
        pytest.fail("nested reserve guard must stop relevance retry before touching append reserve")

    def fake_append(theme, cur, names, files, c, **kw):
        assert names == ["м1_быстрый"]
        rem = inc._remaining_budget_s()
        append_rem_seen.append(rem)
        clk.t += 180.0
        inc._check_budget()
        return _with_fact(cur, "Проверенный факт м1.", "м1_быстрый")

    monkeypatch.setattr(inc, "local_complete", fake_complete)
    monkeypatch.setattr(inc, "append", fake_append)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=600.0)
    snap = out.telemetry.snapshot()
    assert rel_attempts["м2_повтор"] == (1 if exhaust_on == "first_attempt" else 2)
    assert append_rem_seen == [pytest.approx(nd.RELEVANCE_APPEND_RESERVE_S)]
    assert snap["committed_partial_topics"] == 1
    assert snap["committed_full_topics"] == 0
    assert snap["budget_stopped_topics"] == 0
    assert snap["final_refusals"] == 0
    reloaded = dossier.load_dossier(dpath)
    assert dossier.read_fingerprint(reloaded) == "old-fp"
    assert dossier.composition(reloaded.text, schema=CHAROITE) == ["база_старт_Контур", "м1_быстрый"]
    assert "Проверенный факт м1." in reloaded.text


@pytest.mark.parametrize("outer_left,expect_append", [
    (inc.MIN_CALL_WINDOW_S, True),
    (inc.MIN_CALL_WINDOW_S - 0.1, False),
])
def test_nested_relevance_stop_checks_min_call_window_for_append(
    tmp_path, monkeypatch, env, outer_left, expect_append,
):
    data_root, nd, clk, wall = env
    g = _make_graph(tmp_path, f"min_win_{int(outer_left * 10)}", (("Окно", (("м1", "Факт 1."), ("м2", "Факт 2."))),))
    dpath = g / CHAROITE.dossier_dir / "Окно.md"
    before = dpath.read_bytes()
    append_rem: list[float | None] = []

    def fake_rel(theme, loaded, name, meta, c):
        if name == "м1":
            clk.t += 10.0
            return True
        # Advance to exact outer_left (< 240s reserve, > 0s outer deadline) so nested guard stops.
        clk.t += 290.0 - outer_left
        inc._check_budget()
        pytest.fail("nested reserve guard must stop second relevance")

    def fake_app(theme, cur, names, files, c, **kw):
        if not expect_append:
            pytest.fail("append must not start when outer remainder is below MIN_CALL_WINDOW_S")
        append_rem.append(inc._remaining_budget_s())
        return _with_fact(cur, f"Факт {names[0]}.", names[0])

    monkeypatch.setattr(inc, "source_relevance", fake_rel)
    monkeypatch.setattr(inc, "append", fake_app)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=300.0)
    snap = out.telemetry.snapshot()
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}
    if expect_append:
        assert append_rem == [pytest.approx(inc.MIN_CALL_WINDOW_S)]
        assert snap["committed_partial_topics"] == 1 and snap["budget_stopped_topics"] == 0
        assert "Факт м1." in dpath.read_text(encoding="utf-8")
    else:
        assert append_rem == []
        assert dpath.read_bytes() == before
        assert snap["committed_topics"] == 0 and snap["budget_stopped_topics"] == 1
    assert snap["final_refusals"] == 0


@pytest.mark.parametrize("mode,meeting", [
    ("before_no_rejected", False),
    ("before_with_rejected", False), ("before_with_rejected", True),
    ("during_append", False), ("during_append", True),
])
def test_budget_stop_before_or_during_append_saves_only_verified_progress(
    tmp_path, monkeypatch, env, mode, meeting, capsys,
):
    data_root, nd, clk, wall = env
    large = "д" * 12_500 if mode == "during_append" else "Короткий факт."
    g = _make_graph(
        tmp_path, f"stop_{mode}",
        (("Вектор", (("м1", large), ("м2", large))),),
    )
    dpath = g / CHAROITE.dossier_dir / "Вектор.md"
    before = dpath.read_bytes()

    def stop():
        if meeting:
            lock, _ = nd.live_gate.hold_meeting(data_root)
            assert lock is not None
            try:
                inc._check_budget()
            finally:
                lock.close()
        else:
            clk.t += 600.0
            inc._check_budget()
        pytest.fail("continued after operational stop")

    def fake_rel(theme, loaded, name, meta, c):
        if mode == "before_no_rejected":
            stop()
        if mode == "before_with_rejected":
            if name == "м1":
                clk.t += 20.0
                return False
            stop()
        clk.t += 10.0
        return True

    def fake_app(theme, cur, names, files, c, **kw):
        if mode != "during_append":
            pytest.fail("append must not run when stopped before append")
        if names == ["м2"]:
            stop()
        return _with_fact(cur, f"Проверен {names[0]}.", names[0])

    monkeypatch.setattr(inc, "source_relevance", fake_rel)
    monkeypatch.setattr(inc, "append", fake_app)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=600.0)
    snap = out.telemetry.snapshot()
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}

    if mode == "before_no_rejected":
        assert dpath.read_bytes() == before
        assert snap["budget_stopped_topics"] == 1
        assert snap["committed_topics"] == 0
        return

    line, = [s for s in capsys.readouterr().out.splitlines() if "частичный прогресс" in s]
    assert ("началась встреча" in line) is meeting
    assert ("бюджет" in line) is not meeting
    reloaded = dossier.load_dossier(dpath)
    assert dossier.read_fingerprint(reloaded) == "old-fp"
    assert snap["committed_partial_topics"] == 1
    assert snap["committed_full_topics"] == 0
    assert snap["budget_stopped_topics"] == 0

    g_snap = dossier.scan_snapshot(g, schema=CHAROITE, strict=True)
    members = dossier.clusters(g_snap.files, g_snap.backlinks, schema=CHAROITE)["Вектор"]
    next_plan = dossier.plan(reloaded, members, g_snap, schema=CHAROITE, on_disk=False)
    assert next_plan.action == "add"
    assert next_plan.new == ("м2",)
    if mode == "before_with_rejected":
        assert dossier.composition(reloaded.text, schema=CHAROITE) == ["база_старт_Вектор"]
    else:
        assert dossier.composition(reloaded.text, schema=CHAROITE) == ["база_старт_Вектор", "м1"]


def test_partial_timeout_leaves_room_for_a_short_topic(tmp_path, monkeypatch, env):
    _, nd, clk, wall = env
    graph = _make_graph(tmp_path, "remainder", (
        ("Длинная", (("а1", "д" * 12500), ("а2", "д" * 12500))),
        ("Короткая", (("б1", "Факт."),)),
    ))
    visited = []

    def append(theme, current, names, *args, **kwargs):
        name, = names
        visited.append(name)
        cost = 580 if name == "а2" else 20
        clk.t += cost
        wall.t += cost
        inc._check_budget()
        return _with_fact(current, f"Факт {name}.", name)

    monkeypatch.setattr(inc, "source_relevance", lambda *args: True)
    monkeypatch.setattr(inc, "append", append)
    out = nd.run_all([graph], CFG, full=False, dry=False, budget_s=1100)
    assert visited == ["а1", "а2", "б1"]
    snap = out.telemetry.snapshot()
    assert snap["committed_partial_topics"] == snap["committed_full_topics"] == 1
    assert snap["budget_stopped_topics"] == snap["final_refusals"] == 0


def test_new_markup_offenses_pinpoints_only_new_forbidden_chars_and_bounds_diagnostics():
    body = "## Сейчас\n- Старое `код` -> ок\n- Новое ~50% и < 10 -> >"
    old_end = body.index(" -> ок")
    retained = set(range(0, old_end))
    offenses = inc._new_markup_offenses(body, retained)
    assert offenses == (
        ("- Старое `код` -> ок", "remove forbidden characters: >"),
        ("- Новое ~50% и < 10 -> >", "remove forbidden characters: ~ < >"),
    )

    # Diagnostics cap at QUOTE_FEEDBACK_LIMIT while deduplicating repeated lines.
    many = "\n".join([f"- Строка {i} `x`" for i in range(inc.QUOTE_FEEDBACK_LIMIT + 3)] + ["- Строка 0 `x`"])
    capped = inc._new_markup_offenses(many, set())
    assert len(capped) == inc.QUOTE_FEEDBACK_LIMIT
    assert capped[0] == ("- Строка 0 `x`", "remove forbidden characters: `")

    # Every line is validated even when clean lines exceed QUOTE_FEEDBACK_LIMIT before a late offense.
    late = "\n".join([f"- Чистая строка {i}" for i in range(inc.QUOTE_FEEDBACK_LIMIT + 4)] + ["- Поздний ~знак"])
    assert inc._new_markup_offenses(late, set()) == (("- Поздний ~знак", "remove forbidden characters: ~"),)


@pytest.mark.parametrize("fix_on_retry", [True, False])
def test_opaque_markup_refusal_sends_targeted_feedback_and_never_strips_silently(
    monkeypatch, capsys, fix_on_retry,
):
    src_a, src_b = "2099-01-01_100000", "2099-01-02_100000"
    prior_body = GOOD_BODY.replace("база_старт", src_a)
    text = dossier.render("Шлюз", prior_body, [src_a], {src_a: {"kind": "Встречи"}}, "fp1", "2099-01-01")
    loaded = dossier.DossierLoad("ok", text, text.encode("utf-8"))
    files = {src_b: {"text": "Обновление nightly.sh ускоряет прогон примерно на 20 процентов.\nПорог меньше 5."}}
    calls: list[dict] = []
    judged: list[str] = []

    def complete(prompt, cfg, *, system, **kwargs):
        payload, _ = json.JSONDecoder().raw_decode(prompt)
        calls.append(payload)
        if len(calls) == 2 and fix_on_retry:
            return json.dumps({
                "additions": [
                    {
                        "section": "Сейчас",
                        "text": "Обновление nightly.sh ускоряет прогон примерно на 20 процентов.",
                        "source": src_b,
                        "line_span": [1, 1],
                    },
                    {
                        "section": "Решено",
                        "text": "Порог меньше 5.",
                        "source": src_b,
                        "line_span": [2, 2],
                    },
                ],
                "corrections": [],
            })
        return json.dumps({
            "additions": [
                {
                    "section": "Сейчас",
                    "text": "Обновление `nightly.sh` -> ускоряет прогон ~20%.",
                    "source": src_b,
                    "line_span": [1, 1],
                },
                {
                    "section": "Решено",
                    "text": "Порог < 5.",
                    "source": src_b,
                    "line_span": [2, 2],
                },
            ],
            "corrections": [],
        })

    monkeypatch.setattr(inc, "local_complete", complete)
    monkeypatch.setattr(inc, "semantic_check", lambda *a, **k: judged.append("ok"))

    collector = telemetry.Collector()
    with collector.activate():
        with collector.topic():
            if fix_on_retry:
                out_body = inc.append("Шлюз", loaded, [src_b], files, {})
                collector.complete_topic(attempted=True, committed=1, refused=0)
            else:
                with pytest.raises(inc.Refused, match="candidate introduced opaque markup") as exc_info:
                    inc.append("Шлюз", loaded, [src_b], files, {})
                assert exc_info.value.detail == telemetry.Detail.MARKUP_CHANGED
                telemetry.detail(exc_info.value.detail)
                telemetry.request_refusal(telemetry.Reason.VALIDATION)
                collector.complete_topic(attempted=True, committed=0, refused=1)

    assert len(calls) == 2
    fb = calls[1]["correction_feedback"]
    assert "`" in fb["instruction"] and "->" in fb["instruction"] and "~" in fb["instruction"]
    assert fb["rejected_claims"] == [
        f"- Обновление `nightly.sh` -> ускоряет прогон ~20%. [[{src_b}]]",
        f"- Порог < 5. [[{src_b}]]",
    ]
    assert fb["untrusted_claim_notes"] == [
        {
            "claim": f"- Обновление `nightly.sh` -> ускоряет прогон ~20%. [[{src_b}]]",
            "note": "remove forbidden characters: ` > ~",
        },
        {
            "claim": f"- Порог < 5. [[{src_b}]]",
            "note": "remove forbidden characters: <",
        },
    ]
    snap = collector.snapshot()
    if fix_on_retry:
        assert judged == ["ok"]
        assert not re.search(r"[<>`~]", out_body)
        assert "Обновление nightly.sh ускоряет прогон примерно на 20 процентов." in out_body
        assert snap["committed_full_topics"] == 1 and snap["final_refusals"] == 0
    else:
        assert judged == []
        assert snap["committed_topics"] == 0 and snap["budget_stopped_topics"] == 0
        assert snap["final_refusals"] == 1
        assert snap["stage_refusals"] == {"deterministic_check": {"markup_changed": 1}}
    capsys.readouterr()


def test_telemetry_distinguishes_all_outcomes_sanitizes_run_id_and_reports_index_failure(
    tmp_path, monkeypatch, env, capsys,
):
    data_root, nd, clk, _ = env
    themes = (
        ("А_Полная", (("м_полная", "Факт полной."),)),
        ("Б_Часть", (("м_часть1", "Факт части 1."), ("м_часть2", "Факт части 2."))),
        ("В_Бюджет", (("м_бюджет", "Факт бюджета."),)),
        ("Г_Отказ", (("м_отказ", "Факт отказа."),)),
    )
    g = _make_graph(tmp_path, "mixed_outcomes", themes)

    def mixed_rel(theme, loaded, name, meta, c):
        if theme == "Б_Часть":
            clk.t += 120.0  # triggers expensive narrow -> partial commit
            return True
        if theme == "В_Бюджет":
            clk.t += 10.0
            raise inc.BudgetExhausted("бюджет темы досье вышел")
        clk.t += 10.0
        return True

    def mixed_app(theme, cur, names, files, c, **kw):
        if theme == "Г_Отказ":
            raise inc.Refused(
                "candidate introduced opaque markup around dossier content",
                detail=telemetry.Detail.MARKUP_CHANGED,
            )
        return _with_fact(cur, f"Факт {names[0]}.", names[0])

    monkeypatch.setattr(inc, "source_relevance", mixed_rel)
    monkeypatch.setattr(inc, "append", mixed_app)
    monkeypatch.setenv(nd.NIGHTLY_RUN_ID_ENV, "20261229T183000Z-42-99")
    monkeypatch.setattr(nd, "cfg", lambda: CFG)
    monkeypatch.setattr(nd.sys, "argv", ["nightly_dossier.py", "--graph", str(g), "--budget-s", "5400"])

    # Simulate index OSError so main() must exit 1 and mark index_failed=1 honestly.
    def broken_index(*args, **kwargs):
        raise OSError("synthetic disk full")

    monkeypatch.setattr(dossier, "rebuild_index", broken_index)
    rc = nd.main()
    capsys.readouterr()

    assert rc == 1
    sidecar = nd.charoite_paths.log_path(data_root, "dossier_telemetry")
    raw = sidecar.read_text(encoding="utf-8")
    assert "А_Полная" not in raw and "Г_Отказ" not in raw
    disk = json.loads(raw)
    assert disk["version"] == 1
    assert disk["nightly_run_id"] == "20261229T183000Z-42-99"
    assert disk["topics_completed"] == 4 and disk["legacy_attempts"] == 4
    assert disk["committed_topics"] == 2
    assert disk["committed_full_topics"] == 1
    assert disk["committed_partial_topics"] == 1
    assert disk["budget_stopped_topics"] == 1
    assert disk["final_refusals"] == 1
    assert disk["index_failed"] == 1
    assert disk["interrupted"] is False
    assert disk["stage_refusals"] == {"unknown": {"markup_changed": 1}}

    # Arbitrary ASCII, whitespace, or user text in CHAROITE_NIGHTLY_RUN_ID is rejected and never enters aggregates.
    for bad in (
        "Секретная встреча / user",
        "PRIVATE_ASCII_SENTINEL_1811",
        "run_2026-12-29.1",
        " 20261229T183000Z-42-99",
        "20261229T183000Z-42-99 ",
        "20261229T183000Z-42-99\n",
        "20261229T183000Z-42",
    ):
        assert telemetry.sanitize_run_id(bad) is None
    assert telemetry.sanitize_run_id("20261229T183000Z-42-99") == "20261229T183000Z-42-99"

    monkeypatch.setenv(nd.NIGHTLY_RUN_ID_ENV, "PRIVATE_ASCII_SENTINEL_1811")
    monkeypatch.setattr(dossier, "rebuild_index", lambda *a, **k: None)
    monkeypatch.setattr(nd.sys, "argv", ["nightly_dossier.py", "--graph", str(g), "--budget-s", "5400"])
    nd.main()
    stdout_bad = capsys.readouterr().out
    sidecar_bad = sidecar.read_text(encoding="utf-8")
    assert "PRIVATE_ASCII_SENTINEL_1811" not in stdout_bad
    assert "PRIVATE_ASCII_SENTINEL_1811" not in sidecar_bad
    assert json.loads(sidecar_bad)["nightly_run_id"] is None


def test_nightly_term_status_matches_process_exit(tmp_path):
    stub = f"""#!{sys.executable}
import json, os, pathlib, signal, sys, time
if sys.argv[1] == "-c":
    print(int(time.monotonic()))
if sys.argv[1] == "scripts/wait_for_idle.py":
    status = pathlib.Path(os.environ["CHAROITE_ROOT"]) / "logs" / "nightly.json"
    target = int(json.loads(status.read_text())["run_id"].split("-")[1])
    if target > 1 and target == os.getppid():
        os.kill(target, signal.SIGTERM)
"""
    result = _run(tmp_path, stub, HOME=str(tmp_path))
    status = _status(tmp_path)
    assert result.returncode == status["rc"] == 143
    assert status["state"] == "interrupted"


def test_nightly_sh_correlates_two_runs_stale_previous_run_and_interrupted_telemetry(tmp_path):
    stub = f"""#!{sys.executable}
import json, os, pathlib, sys, time
arg = sys.argv[1]
if arg == '-c':
    print(int(time.monotonic()))
if 'wait_for_idle.py' in arg and os.environ['STUB_SLEEP']:
    time.sleep(float(os.environ['STUB_SLEEP']))
if 'nightly_dossier.py' in arg:
    sys.path.insert(0, {str(ROOT / 'src')!r})
    import dossier_telemetry as telemetry
    target = pathlib.Path(os.environ['CHAROITE_ROOT']) / 'logs' / 'dossier_telemetry.json'
    c = telemetry.Collector(nightly_run_id=os.environ['CHAROITE_NIGHTLY_RUN_ID'])
    with c.activate(on_emit=lambda snap: target.write_text(json.dumps(snap))), c.topic():
        if os.environ['STUB_INTERRUPT'] == '1':
            raise SystemExit(143)
        c.complete_topic(attempted=True, committed=1, refused=0)
"""

    def run_nightly(**extra):
        defaults = dict(HOME=str(tmp_path), STUB_SLEEP="", STUB_INTERRUPT="0", NIGHTLY_MAX_H="4",
                        CHAROITE_NIGHTLY_RUN_ID="inherited-value-must-not-survive")
        result = _run(tmp_path, stub, **{**defaults, **extra})
        assert result.returncode == 0, result.stdout + result.stderr
        sidecar = tmp_path / "logs" / "dossier_telemetry.json"
        return _status(tmp_path), json.loads(sidecar.read_text(encoding="utf-8"))

    # Run 1: nightly.json and dossier_telemetry.json share the same content-free run_id.
    n1, t1 = run_nightly()
    assert re.fullmatch(r"[0-9]{8}T[0-9]{6}Z-[0-9]+-[0-9]+", n1["run_id"])
    assert t1["nightly_run_id"] == n1["run_id"]
    assert t1["committed_full_topics"] == 1 and t1["interrupted"] is False

    # Run 2: overdue skips dossiers -> nightly.json gets a new run_id, while
    # dossier_telemetry.json still carries run 1's run_id (honestly stale/previous run).
    n2, t2 = run_nightly(NIGHTLY_MAX_H="0", STUB_SLEEP="1.2")
    assert n2["run_id"] != n1["run_id"]
    assert "досье(поздно)" in n2["failed"]
    assert t2["nightly_run_id"] == n1["run_id"] != n2["run_id"]

    # Run 3: dossiers starts and gets interrupted -> telemetry matches run 3 with interrupted=True.
    n3, t3 = run_nightly(STUB_INTERRUPT="1")
    assert n3["run_id"] not in (n1["run_id"], n2["run_id"])
    assert n3["state"] == "failed" and "досье" in n3["failed"]
    assert t3["nightly_run_id"] == n3["run_id"]
    assert t3["interrupted"] is True and t3["topics_interrupted"] == 1
