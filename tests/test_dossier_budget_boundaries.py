"""Behavioral boundary tests for nightly_dossier _drive and _build budget handling (№1470)."""
from __future__ import annotations

import datetime as dt
import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from charoite_graph import dossier  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402

CFG = {"llm": {"engine": "ollama", "model": "synthetic-local:35b", "num_ctx": 8192}, "sufler": {}}

GOOD_BODY = (
    "## Сейчас\n"
    "- Первичный план согласован [[база_старт]].\n\n"
    "## Как пришли\n"
    "- 2026-09-01: стартовали [[база_старт]].\n\n"
    "## Решено\n"
    "- —\n\n"
    "## Открыто\n"
    "- —\n\n"
    "## Кто в теме\n"
    "- —\n"
)


def _load_nightly():
    path = ROOT / "scripts" / "nightly_dossier.py"
    spec = importlib.util.spec_from_file_location("nightly_dossier", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _Clock:
    def __init__(self, start: float = 1000.0):
        self.t = start

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def env(tmp_path, monkeypatch):
    nd = _load_nightly()
    clk = _Clock(1000.0)
    wall = _Clock(1_800_000_000.0)
    base_dt = dt.datetime(2026, 9, 10, 3, 0, 0)
    tick = {"n": 0}

    class _AdvancingDatetime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            step = tick["n"]
            tick["n"] += 1
            return base_dt + dt.timedelta(seconds=step)

    monkeypatch.delenv(nd.live_gate.NIGHTLY_UNTIL_ENV, raising=False)
    monkeypatch.delenv("CHAROITE_NIGHTLY_RUN_ID", raising=False)
    monkeypatch.setattr(nd, "clock", clk)
    monkeypatch.setattr(nd, "wall_clock", wall)
    monkeypatch.setattr(nd, "datetime", _AdvancingDatetime)
    monkeypatch.setattr(nd.live_gate, "night_window_open", lambda *a, **k: True)
    # The autouse fixture in conftest owns publication and cleanup.
    data_root = nd._root()
    assert data_root.resolve().is_relative_to(tmp_path.resolve())
    return data_root, nd, clk, wall


def _make_graph(
    tmp_path: pathlib.Path,
    name: str,
    *,
    theme: str = "Шлюз",
    existing: bool = True,
    new_meetings: tuple[tuple[str, str], ...] = (("этап1кварц", "Обновление контура."),),
    old_fp: str = "old-fp",
) -> pathlib.Path:
    g = tmp_path / name
    for d in ("Ядра", "Встречи", CHAROITE.dossier_dir):
        (g / d).mkdir(parents=True, exist_ok=True)
    (g / "Ядра" / f"{theme}.md").write_text(f"# {theme}\nОписание темы.\n", encoding="utf-8")
    (g / "Встречи" / "база_старт.md").write_text(
        f"# Старт\nУпоминание [[Ядра/{theme}]].\n", encoding="utf-8",
    )
    for m_name, m_body in new_meetings:
        (g / "Встречи" / f"{m_name}.md").write_text(
            f"# {m_name}\n[[Ядра/{theme}]]\n{m_body}\n", encoding="utf-8",
        )
    if existing:
        files_meta = {theme: {"kind": "Ядра"}, "база_старт": {"kind": "Встречи"}}
        dtext = dossier.render(theme, GOOD_BODY, ["база_старт", theme], files_meta, old_fp, "2026-09-01", "")
        dtext = dossier.with_composition(dtext, ["база_старт"])
        (g / CHAROITE.dossier_dir / f"{theme}.md").write_text(dtext, encoding="utf-8")
    return g


def _with_fact(loaded: dossier.DossierLoad, fact: str, source: str) -> str:
    return loaded.parsed.body.replace("## Как пришли", f"- {fact} [[{source}]]\n\n## Как пришли")


def _stub_queue(nd, tmp_path: pathlib.Path, themes: tuple[str, ...]):
    g = nd._GraphRun(tmp_path / "stub_graph", {}, {}, "2026-09-10", "s1")
    g.indexed = True
    cands = [
        nd.Candidate(g, t, ["база_старт"], f"fp-{t}", nd.NEW, "", dossier.DossierLoad("missing", None), None)
        for t in themes
    ]
    g.pending = len(cands)
    return g, cands


TOPIC = "бюджет темы досье вышел (600 с)"
STEP = "бюджет шага досье вышел"
NIGHT = "до конца ночи — только время шагов после досье"


@pytest.mark.parametrize("budget,night,elapsed,remaining,reason", [
    (1500, None, 0, 600, None),
    (1500, None, 599.5, 0.5, None),
    (1500, None, 600, 0, TOPIC),
    (1500, None, 650, 0, TOPIC),
    (1500, None, 1400, 0, STEP),
    (300, None, 199.5, 0.5, None),
    (300, None, 200, 0, STEP),
    (None, None, 850, None, None),
    (None, 970, 850, 120, None),
    (None, 970, 970, 0, NIGHT),
    (2400, 90, 0, 90, None),
    (2400, 90, 90, 0, NIGHT),
])
def test_drive_uses_earliest_deadline(tmp_path, monkeypatch, env, budget, night, elapsed, remaining, reason):
    _, nd, clk, wall = env
    _, queue = _stub_queue(nd, tmp_path, ("Т1", "Т2", "Т3"))
    if night is not None:
        monkeypatch.setenv(nd.live_gate.NIGHTLY_UNTIL_ENV, str(wall.t + nd.live_gate.NIGHT_TAIL_S + night))
    seen = []

    def probe(cand, c, lock_wait, *, budget_check, remaining_s):
        if cand.theme == "Т1":
            clk.t += elapsed
            wall.t += elapsed
            seen.append((remaining_s(), budget_check()))
        return elapsed

    monkeypatch.setattr(nd, "_build", probe)
    nd._drive(queue, CFG, full=budget is None, dry=False, limit=None, budget_s=budget, started=clk.t - 100)
    assert seen == [(remaining, reason)]


def test_drive_resets_topic_budget_window_for_each_candidate(tmp_path, monkeypatch, env):
    _, nd, clk, _ = env
    _, cands = _stub_queue(nd, tmp_path, ("Т1", "Т2", "Т3", "Т4"))
    second: dict[str, object] = {}
    t2_budget = 1900.0 / nd.TOPIC_QUEUE_SHARE_DIVISOR

    def fake_build(cand, c, lock_wait, *, budget_check=None, remaining_s=None):
        if cand.theme == "Т1":
            clk.t += 500.0
            return 500.0
        if cand.theme == "Т2":
            # T2 starts at t=1500 (step_rem=1900, 3 topics left => t2_budget); +200s into T2
            clk.t += 200.0
            second["mid_rem"] = remaining_s()
            second["mid_chk"] = budget_check()
            clk.t += t2_budget - 200.0
            second["end_chk"] = budget_check()
            return 100.0
        return 0.0

    monkeypatch.setattr(nd, "_build", fake_build)
    clk.t = 1000.0
    nd._drive(cands, CFG, full=False, dry=False, limit=None, budget_s=2400.0, started=1000.0)

    assert second["mid_rem"] == pytest.approx(t2_budget - 200.0)
    assert second["mid_chk"] is None
    assert second["end_chk"] == f"бюджет темы досье вышел ({t2_budget:.0f} с)"


@pytest.mark.parametrize(
    "elapsed,budget,completed,attempts,expected_seen,expected_after,expected_g,expected_snap",
    [
        (None, 60, False, 0, [("Т1", 60)], [(30, None)], (0, 2, 2, 0, 0), (0, 0, 0)),
        (100, 139, False, 1, [("Т1", 139)], [(39, None)], (1, 1, 2, 0, 0), (0, 1, 0)),
        (100, 140, False, 2, [("Т1", 140), ("Т2", 40)], [(40, None), (0, STEP)], (1, 1, 2, 0, 1), (0, 1, 1)),
        (100, 150, False, 2, [("Т1", 150), ("Т2", 50)], [(50, None), (0, STEP)], (1, 1, 2, 0, 1), (0, 1, 1)),
        (100, 150, True, 1, [("Т1", 150)], [(50, None)], (1, 1, 1, 0, 0), (1, 0, 0)),
    ],
)
def test_drive_counts_only_started_attempts(
    tmp_path, monkeypatch, env, elapsed, budget, completed, attempts,
    expected_seen, expected_after, expected_g, expected_snap,
):
    _, nd, clk, _ = env
    g, queue = _stub_queue(nd, tmp_path, ("Т1", "Т2"))
    started = clk.t
    seen = []
    after = []

    def stop(cand, *args, budget_check, remaining_s):
        rem = remaining_s()
        assert rem is not None
        seen.append((cand.theme, rem))
        step = 30 if elapsed is None else min(elapsed, rem)
        clk.t += step
        reason = budget_check()
        after.append((remaining_s(), reason))
        if elapsed is None:
            cand.g.skipped += 1
            cand.g.late += 1
            return None
        if reason is not None:
            with nd.dossier_incremental.budget_guard(budget_check, remaining_s=remaining_s):
                with pytest.raises(nd.dossier_incremental.BudgetExhausted, match=STEP):
                    nd.dossier_incremental._check_budget()
            cand.g.skipped += 1
            cand.g.late += 1
            cand.g.budget_stopped += 1
            return step
        cand.g.built += 1
        if not completed:
            cand.g.late += 1
        return step

    monkeypatch.setattr(nd, "_build", stop)
    collector = nd.telemetry.Collector()
    with collector.activate():
        assert nd._drive(queue, CFG, full=False, dry=False, limit=None, budget_s=budget, started=started) == attempts
    assert seen == expected_seen
    assert after == expected_after
    assert clk.t - started <= budget
    assert (g.built, g.skipped, g.late, g.отказы, g.budget_stopped) == expected_g
    exp_full, exp_partial, exp_budget_stopped = expected_snap
    snapshot = collector.snapshot()
    assert snapshot["topics_started"] == snapshot["topics_completed"] == len(expected_seen)
    assert snapshot["legacy_attempts"] == attempts
    assert snapshot["committed_topics"] == exp_full + exp_partial
    assert snapshot["committed_full_topics"] == exp_full
    assert snapshot["committed_partial_topics"] == exp_partial
    assert snapshot["budget_stopped_topics"] == exp_budget_stopped
    assert snapshot["final_refusals"] == 0 and snapshot["final_reasons"] == {}


@pytest.mark.parametrize("started", [False, True])
def test_rebuild_budget_stop_does_not_quarantine(tmp_path, monkeypatch, env, started):
    _, nd, clk, _ = env
    g = _make_graph(tmp_path, "rebuild", existing=False)
    run, (candidate,) = nd._scan(g, False, "2026-09-10", "s1",
                                 quarantine_sigs={"add": "sig-add", "rebuild": "sig-rebuild"})
    temps = []

    def generate(*args, temperature, **kwargs):
        temps.append(temperature)
        clk.t += 45
        return "неформатный ответ без обязательных заголовков"

    monkeypatch.setattr(nd, "generate", generate)
    elapsed = nd._build(candidate, CFG, lock_wait=lambda: 0, budget_check=lambda: TOPIC if temps or not started else None)
    assert temps == ([dossier.GEN_TEMPERATURES[0]] if started else [])
    assert elapsed == (45 if started else None)
    assert (run.skipped, run.late, run.отказы, run.built) == (1, 1, 0, 0)
    assert run.quarantine_failures == {}
    assert not (g / CHAROITE.dossier_dir / "Шлюз.md").exists()


def test_rebuild_budget_exhausted_inside_generate_never_quarantines_across_runs(tmp_path, monkeypatch, env):
    data_root, nd, clk, wall = env
    g = _make_graph(tmp_path, "rebuild_exc", existing=False)
    temps: list[float] = []
    guard_seen: list[tuple[bool, bool]] = []

    def fake_generate(theme, members, files, c, *, temperature=None, fell_back=None):
        temps.append(temperature)
        guard_seen.append((
            nd.dossier_incremental._BUDGET_GUARD.get() is not None,
            nd.dossier_incremental._BATCH_AUDIT.get(),
        ))
        clk.t += nd.TOPIC_BUDGET_S
        nd.dossier_incremental._check_budget()
        return GOOD_BODY

    monkeypatch.setattr(nd, "generate", fake_generate)
    for _ in range(2):
        r = nd.run(g, CFG, full=False, dry=False, limit=None, budget_s=600.0)
        assert r["пропущено"] == 1 and r["не_успели"] == 1
        assert r["отказы"] == 0 and r["собрано"] == 0 and r["карантин"] == 0

    assert temps == [dossier.GEN_TEMPERATURES[0], dossier.GEN_TEMPERATURES[0]]
    assert guard_seen == [(True, False), (True, False)]
    assert nd.dossier_incremental._BUDGET_GUARD.get() is None
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}
    assert not (g / CHAROITE.dossier_dir / "Шлюз.md").exists()


@pytest.mark.parametrize("stage", ["relevance", "batch_append", "presplit_first"])
def test_add_budget_exhausted_zero_progress_never_retries_or_quarantines(tmp_path, monkeypatch, env, stage):
    data_root, nd, clk, wall = env
    chunk = ("ф" * 12_500) if stage == "presplit_first" else "Короткий факт."
    g = _make_graph(
        tmp_path, f"add_zero_{stage}",
        new_meetings=(("этап1кварц", chunk), ("этап2циркон", chunk)),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    before = dpath.read_bytes()
    append_calls: list[list[str]] = []
    ctx_seen: list[tuple[bool, bool]] = []

    def fake_relevance(theme, loaded, name, meta, c):
        ctx_seen.append((
            nd.dossier_incremental._BUDGET_GUARD.get() is not None,
            nd.dossier_incremental._BATCH_AUDIT.get(),
        ))
        if stage == "relevance":
            clk.t += nd.TOPIC_BUDGET_S
            nd.dossier_incremental._check_budget()
        return True

    def fake_append(theme, loaded, names, files, c, **kw):
        append_calls.append(list(names))
        # Reason.CONTEXT would trigger retry-split for plain Refused, but must NOT for BudgetExhausted
        raise nd.dossier_incremental.BudgetExhausted(
            "бюджет темы досье вышел (600 с)",
            reason=nd.telemetry.Reason.CONTEXT,
        )

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", fake_relevance)
    monkeypatch.setattr(nd.dossier_incremental, "append", fake_append)

    for _ in range(2):
        r = nd.run(g, CFG, full=False, dry=False, limit=None, budget_s=600.0)
        assert r["пропущено"] == 1 and r["не_успели"] == 1
        assert r["отказы"] == 0 and r["собрано"] == 0 and r["карантин"] == 0

    if stage == "relevance":
        assert append_calls == []
    elif stage == "batch_append":
        assert append_calls == [["этап1кварц", "этап2циркон"], ["этап1кварц", "этап2циркон"]]
    else:
        assert append_calls == [["этап1кварц"], ["этап1кварц"]]

    assert ctx_seen and all(pair == (True, True) for pair in ctx_seen)
    assert nd.dossier_incremental._BUDGET_GUARD.get() is None
    assert nd.dossier_incremental._BATCH_AUDIT.get() is False
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}
    assert dpath.read_bytes() == before
    assert not (g / CHAROITE.dossier_dir / ".backup").exists()


@pytest.mark.parametrize("interrupt_at", [None, "report", "replace"])
def test_add_presplit_partial_commit_on_budget_updates_counters_entries_and_completes_next_run(
    tmp_path, monkeypatch, env, interrupt_at,
):
    data_root, nd, clk, wall = env
    large = "м" * 12_500
    g = _make_graph(
        tmp_path, "presplit_partial",
        new_meetings=(
            ("этап1кварц", large),
            ("этап2циркон", large),
            ("этап3топаз", large),
        ),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", lambda *a, **k: True)

    calls_run1: list[list[str]] = []

    def append_stop_on_second(theme, cur, names, files, c, **kw):
        calls_run1.append(list(names))
        if names == ["этап2циркон"]:
            clk.t += nd.TOPIC_BUDGET_S
            nd.dossier_incremental._check_budget()
        return _with_fact(cur, f"Факт {names[0]}.", names[0])

    if interrupt_at:
        def refuse(*args, **kwargs):
            raise nd.dossier_incremental.Refused("audit", detail=nd.telemetry.Detail.AUDIT_SUPPORT_REJECTED)

        def interrupt(message):
            if "частичный прогресс" in message:
                nd._terminate(15, None)

        # Seed a real refusal for the same input so a missing clear is observable on disk.
        monkeypatch.setattr(nd.dossier_incremental, "append", refuse)
        nd.run_all([g], CFG, full=False, dry=False, budget_s=2400.0)
        key = nd.graphs.quarantine_topic_key(nd.graphs.quarantine_graph_key(g), "Шлюз")
        assert nd.graphs.read_dossier_quarantine(data_root, now=wall())[key]["count"] == 1

    monkeypatch.setattr(nd.dossier_incremental, "append", append_stop_on_second)
    if interrupt_at:
        out1 = nd.RunResult()
        with monkeypatch.context() as patch:
            patch.setattr(nd, "RunResult", lambda: out1)
            if interrupt_at == "report":
                patch.setattr(nd, "print", interrupt, raising=False)
            else:
                write = nd.safe_write.write_text

                def interrupt_write(path, *args, **kwargs):
                    written = write(path, *args, **kwargs)
                    if written and path.name == dpath.name:
                        nd._terminate(15, None)
                    return written

                patch.setattr(nd.safe_write, "write_text", interrupt_write)
            with pytest.raises(SystemExit) as exc:
                nd.run_all([g], CFG, full=False, dry=False, budget_s=600.0)
        assert exc.value.code == 143 and out1.attempts == 1
        assert key in out1.graphs[0].quarantine_clears
    else:
        out1 = nd.run_all([g], CFG, full=False, dry=False, budget_s=600.0)
    g1 = out1.graphs[0]
    snap = out1.telemetry.snapshot()
    assert snap["committed_topics"] == snap["committed_partial_topics"] == snap["legacy_attempts"] == 1
    assert snap["committed_full_topics"] == snap["budget_stopped_topics"] == 0
    assert snap["topics_completed"] == int(interrupt_at is None)
    assert snap["topics_interrupted"] == int(interrupt_at is not None)

    assert calls_run1 == [["этап1кварц"], ["этап2циркон"]]
    assert g1.built == 1 and g1.late == 1 and g1.skipped == 0 and g1.отказы == 0
    assert g1.quarantine_failures == {}
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}

    reloaded1 = dossier.load_dossier(dpath)
    assert dossier.read_fingerprint(reloaded1) == "old-fp"
    assert dossier.composition(reloaded1.text, schema=CHAROITE) == ["база_старт", "этап1кварц"]
    assert "Факт этап1кварц." in reloaded1.text
    assert "этап2циркон" not in reloaded1.text and "этап3топаз" not in reloaded1.text

    entry1 = g1.entries["Шлюз"]
    assert entry1["отпечаток"] == "old-fp"
    assert entry1["источников"] == 2
    assert "этап1кварц" in entry1["ключи"]
    assert "этап2циркон" not in entry1["ключи"] and "этап3топаз" not in entry1["ключи"]

    snap1 = dossier.scan_snapshot(g, schema=CHAROITE, strict=True)
    members = dossier.clusters(snap1.files, snap1.backlinks, schema=CHAROITE)["Шлюз"]
    plan_after_partial = dossier.plan(reloaded1, members, snap1, schema=CHAROITE, on_disk=False)
    assert plan_after_partial.action == "add"
    assert plan_after_partial.new == ("этап2циркон", "этап3топаз")

    # Second run completes the remaining two presplit sources and seals the full fingerprint
    calls_run2: list[list[str]] = []

    def append_finish(theme, cur, names, files, c, **kw):
        calls_run2.append(list(names))
        return _with_fact(cur, f"Факт {names[0]}.", names[0])

    monkeypatch.setattr(nd.dossier_incremental, "append", append_finish)
    out2 = nd.run_all([g], CFG, full=False, dry=False, budget_s=2400.0)
    g2 = out2.graphs[0]

    assert calls_run2 == [["этап2циркон"], ["этап3топаз"]]
    assert g2.built == 1 and g2.late == 0 and g2.skipped == 0 and g2.отказы == 0

    reloaded2 = dossier.load_dossier(dpath)
    expected_fp = dossier.fingerprint(members, snap1.files)
    assert dossier.read_fingerprint(reloaded2) == expected_fp
    assert expected_fp != "old-fp"
    assert dossier.composition(reloaded2.text, schema=CHAROITE) == [
        "база_старт", "этап1кварц", "этап2циркон", "этап3топаз",
    ]
    entry2 = g2.entries["Шлюз"]
    assert entry2["отпечаток"] == expected_fp
    assert entry2["источников"] == len(members)
    assert dossier.plan(reloaded2, members, snap1, schema=CHAROITE, on_disk=False).action == "skip"


@pytest.mark.parametrize("missing_composition", [False, True])
def test_retry_split_only_commits_verifiable_prefix(tmp_path, monkeypatch, env, missing_composition):
    data_root, nd, _, wall = env
    g = _make_graph(
        tmp_path, "retry_split_partial",
        new_meetings=(("этап1кварц", "Факт один."), ("этап2циркон", "Факт два.")),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", lambda *a, **k: True)

    before = dpath.read_bytes()
    if missing_composition:
        render = nd._append_result

        def damaged(*args, **kwargs):
            return dossier.with_composition(render(*args, **kwargs), [])

        monkeypatch.setattr(nd, "_append_result", damaged)
    calls: list[list[str]] = []

    def fake_append(theme, cur, names, files, c, **kw):
        calls.append(list(names))
        if len(names) > 1:
            raise nd.dossier_incremental.Refused(
                "context exceeded", reason=nd.telemetry.Reason.CONTEXT,
            )
        if names == ["этап1кварц"]:
            return _with_fact(cur, "Факт из ретрая.", "этап1кварц")
        raise nd.dossier_incremental.BudgetExhausted("бюджет темы досье вышел (600 с)")

    monkeypatch.setattr(nd.dossier_incremental, "append", fake_append)
    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=2400.0)
    g_run = out.graphs[0]

    assert calls == [["этап1кварц", "этап2циркон"], ["этап1кварц"], ["этап2циркон"]]
    if missing_composition:
        assert g_run.built == 0 and g_run.отказы == 1 and g_run.late == 0
        assert dpath.read_bytes() == before
        return
    assert g_run.built == 1 and g_run.late == 1 and g_run.skipped == 0 and g_run.отказы == 0
    assert g_run.quarantine_failures == {}
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}

    reloaded = dossier.load_dossier(dpath)
    assert dossier.read_fingerprint(reloaded) == "old-fp"
    assert dossier.composition(reloaded.text, schema=CHAROITE) == ["база_старт", "этап1кварц"]
    assert "Факт из ретрая." in reloaded.text
    assert g_run.entries["Шлюз"]["отпечаток"] == "old-fp"
    assert g_run.entries["Шлюз"]["источников"] == 2

    snap = dossier.scan_snapshot(g, schema=CHAROITE, strict=True)
    members = dossier.clusters(snap.files, snap.backlinks, schema=CHAROITE)["Шлюз"]
    plan_next = dossier.plan(reloaded, members, snap, schema=CHAROITE, on_disk=False)
    assert plan_next.action == "add" and plan_next.new == ("этап2циркон",)


def test_add_presplit_refused_on_second_source_rolls_back_prefix_and_quarantines(tmp_path, monkeypatch, env):
    _, nd, _, _ = env
    large = "р" * 12_500
    g = _make_graph(
        tmp_path, "presplit_refused",
        new_meetings=(("этап1кварц", large), ("этап2циркон", large)),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    before = dpath.read_bytes()
    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", lambda *a, **k: True)

    calls: list[list[str]] = []

    def fail_second_with_refused(theme, cur, names, files, c, **kw):
        calls.append(list(names))
        if names == ["этап1кварц"]:
            return _with_fact(cur, "Не должен записаться.", "этап1кварц")
        raise nd.dossier_incremental.Refused(
            "independent claim audit was not accepted (supported)",
            detail=nd.telemetry.Detail.AUDIT_SUPPORT_REJECTED,
        )

    monkeypatch.setattr(nd.dossier_incremental, "append", fail_second_with_refused)
    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=2400.0)
    g_run = out.graphs[0]

    assert calls == [["этап1кварц"], ["этап2циркон"]]
    assert g_run.built == 0 and g_run.отказы == 1 and g_run.late == 0 and g_run.skipped == 0
    assert dpath.read_bytes() == before
    assert not (g / CHAROITE.dossier_dir / ".backup").exists()
    assert len(g_run.quarantine_failures) == 1
    assert next(iter(g_run.quarantine_failures.values()))[2] == nd.telemetry.Detail.AUDIT_SUPPORT_REJECTED.value

    snap = dossier.scan_snapshot(g, schema=CHAROITE, strict=True)
    members = dossier.clusters(snap.files, snap.backlinks, schema=CHAROITE)["Шлюз"]
    plan_after = dossier.plan(dossier.load_dossier(dpath), members, snap, schema=CHAROITE, on_disk=False)
    assert plan_after.action == "add" and plan_after.new == ("этап1кварц", "этап2циркон")

    # Direct check: _append_sequential never converts Refused into a partial return
    loaded = dossier.load_dossier(dpath)
    committed: list[str] = []
    stop_exc: list[Exception] = []
    with pytest.raises(nd.dossier_incremental.Refused):
        nd._append_sequential(
            "Шлюз", loaded, ["этап1кварц", "этап2циркон"], snap.files, CFG,
            committed=committed, stop_exc=stop_exc,
        )
    assert committed == ["этап1кварц"]
    assert stop_exc == []


@pytest.mark.parametrize("single", [True, False])
def test_add_no_retry_for_single_source_or_conservation_loss(tmp_path, monkeypatch, env, single):
    _, nd, _, _ = env
    text = "в" * 13000 if single else "Факт"
    g = _make_graph(tmp_path, "refusal", new_meetings=(("этап1кварц", text), ("этап2циркон", text)))
    path = g / CHAROITE.dossier_dir / "Шлюз.md"
    before = path.read_bytes()
    calls = []

    def refuse(theme, cur, names, files, c, **kwargs):
        calls.append(names)
        if single:
            raise nd.dossier_incremental.Refused("context exceeded", reason=nd.telemetry.Reason.CONTEXT)
        raise nd.dossier_incremental.Refused("conservation lost", detail=nd.telemetry.Detail.CONSERVATION_LOST)

    monkeypatch.setattr(nd, "_append_sequential", lambda *a, **k: pytest.fail("unexpected split"))
    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", lambda t, d, name, *a: not single or name == "этап1кварц")
    monkeypatch.setattr(nd.dossier_incremental, "append", refuse)
    run = nd.run_all([g], CFG, full=False, dry=False, budget_s=2400.0).graphs[0]
    assert calls == [["этап1кварц"] if single else ["этап1кварц", "этап2циркон"]]
    assert run.built == 0 and run.отказы == 1
    assert path.read_bytes() == before
    if not single:
        assert next(iter(run.quarantine_failures.values()))[2] == nd.telemetry.Detail.CONSERVATION_LOST.value


def test_append_sequential_chains_body_forwards_batch_audit_and_requires_committed_list(monkeypatch, env):
    _, nd, _, _ = env
    base_text = dossier.with_composition(
        dossier.render(
            "Шлюз", GOOD_BODY, ["база_старт", "Шлюз"],
            {"Шлюз": {"kind": "Ядра"}, "база_старт": {"kind": "Встречи"}},
            "old-fp", "2026-09-01", "",
        ),
        ["база_старт"],
    )
    loaded = dossier.DossierLoad("ok", base_text, raw=base_text.encode("utf-8"))

    # 1) Default batch_audit=None omits kwarg; each step sees body produced by previous step
    seen_steps: list[tuple[list[str], bool, dict]] = []

    def strict_append(theme, cur, names, files, c, **kw):
        seen_steps.append((list(names), "Факт 1." in cur.parsed.body, dict(kw)))
        return _with_fact(cur, f"Факт {len(seen_steps)}.", names[0])

    monkeypatch.setattr(nd.dossier_incremental, "append", strict_append)
    body = nd._append_sequential("Шлюз", loaded, ["s1", "s2"], {}, CFG)
    assert seen_steps == [(["s1"], False, {}), (["s2"], True, {})]
    assert "Факт 1." in body and "Факт 2." in body

    seen_kw: list[dict] = []

    def capture_kw(theme, cur, names, files, c, **kw):
        seen_kw.append(dict(kw))
        return cur.parsed.body

    monkeypatch.setattr(nd.dossier_incremental, "append", capture_kw)
    nd._append_sequential("Шлюз", loaded, ["s1"], {}, CFG, batch_audit=False)
    assert seen_kw == [{"batch_audit": False}]

    # 3) Without committed list, BudgetExhausted on step 2 propagates instead of returning partial body
    def budget_on_second(theme, cur, names, files, c, **kw):
        if names == ["s2"]:
            raise nd.dossier_incremental.BudgetExhausted("бюджет темы досье вышел")
        return _with_fact(cur, "Факт 1.", "s1")

    monkeypatch.setattr(nd.dossier_incremental, "append", budget_on_second)
    with pytest.raises(nd.dossier_incremental.BudgetExhausted):
        nd._append_sequential("Шлюз", loaded, ["s1", "s2"], {}, CFG, committed=None)


def test_add_all_sources_rejected_commits_without_calling_append_or_setting_late(tmp_path, monkeypatch, env):
    _, nd, _, _ = env
    g = _make_graph(
        tmp_path, "all_rejected",
        new_meetings=(("этап1кварц", "Шум 1."), ("этап2циркон", "Шум 2.")),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", lambda *a, **k: False)
    monkeypatch.setattr(
        nd.dossier_incremental, "append",
        lambda *a, **k: pytest.fail("append must not run when all sources are rejected"),
    )

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=2400.0)
    g_run = out.graphs[0]

    assert g_run.built == 1 and g_run.late == 0 and g_run.skipped == 0 and g_run.отказы == 0
    snap = dossier.scan_snapshot(g, schema=CHAROITE, strict=True)
    members = dossier.clusters(snap.files, snap.backlinks, schema=CHAROITE)["Шлюз"]
    assert dossier.plan(dossier.load_dossier(dpath), members, snap, schema=CHAROITE, on_disk=False).action == "skip"


@pytest.mark.parametrize("failure", ["timeout", "rejected", "transport"])
def test_failed_add_charges_elapsed_time_only(tmp_path, monkeypatch, env, failure):
    _, nd, clk, _ = env
    graph = _make_graph(tmp_path, "stopped")
    run, (candidate,) = nd._scan(graph, False, "2026-09-10", "s1", quarantine_sigs={"add": "sig"})
    before = (graph / CHAROITE.dossier_dir / "Шлюз.md").read_bytes()

    def interrupted(*args):
        clk.t += 7
        if failure == "timeout":
            raise nd.dossier_incremental.BudgetExhausted(TOPIC)
        if failure == "rejected":
            raise nd.dossier_incremental.Refused("incomplete", detail=nd.telemetry.Detail.RELEVANCE_INCOMPLETE)
        raise OSError("unavailable")

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", interrupted)
    assert nd._build(candidate, CFG) == 7
    assert run.built == 0
    assert (run.skipped, run.late, run.отказы) == ((1, 1, 0) if failure == "timeout" else (0, 0, 1))
    assert run.budget_stopped == (1 if failure == "timeout" else 0)
    assert bool(run.quarantine_failures) == (failure == "rejected")
    assert (graph / CHAROITE.dossier_dir / "Шлюз.md").read_bytes() == before


@pytest.mark.parametrize("elapsed_second,expect_stop", [
    (60.0, True),   # 40 + 60 = 100 from 340 => remaining 240.0 == RELEVANCE_APPEND_RESERVE_S -> stop
    (59.0, False),  # 40 + 59 = 99 from 340 => remaining 241.0 > RELEVANCE_APPEND_RESERVE_S -> continue
])
def test_add_relevance_reserves_append_budget_and_commits_partial_progress(
    tmp_path, monkeypatch, env, elapsed_second, expect_stop,
):
    _, nd, clk, _ = env
    g = _make_graph(
        tmp_path, f"rel_reserve_{int(elapsed_second)}",
        new_meetings=(
            ("этап1кварц", "Факт один."),
            ("этап2циркон", "Шум два."),
            ("этап3топаз", "Факт три."),
        ),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    seen_rel: list[str] = []
    seen_app: list[list[str]] = []

    def fake_rel(theme, loaded, name, meta, c):
        seen_rel.append(name)
        if name == "этап1кварц":
            clk.t += 40.0
            return True
        if name == "этап2циркон":
            clk.t += elapsed_second
            return False
        clk.t += 10.0
        return True

    def fake_app(theme, cur, names, files, c, **kw):
        seen_app.append(list(names))
        body = cur.parsed.body
        for n in names:
            body = body.replace("## Как пришли", f"- Факт {n}. [[{n}]]\n\n## Как пришли")
        return body

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", fake_rel)
    monkeypatch.setattr(nd.dossier_incremental, "append", fake_app)

    out1 = nd.run_all([g], CFG, full=False, dry=False, budget_s=340.0)
    g1 = out1.graphs[0]
    reloaded1 = dossier.load_dossier(dpath)

    if expect_stop:
        assert seen_rel == ["этап1кварц", "этап2циркон"]
        assert seen_app == [["этап1кварц"]]
        assert (g1.built, g1.late, g1.skipped, g1.budget_stopped, g1.отказы) == (1, 1, 0, 0, 0)
        assert dossier.read_fingerprint(reloaded1) == "old-fp"
        assert dossier.composition(reloaded1.text, schema=CHAROITE) == ["база_старт", "этап1кварц"]
        snap1 = dossier.scan_snapshot(g, schema=CHAROITE, strict=True)
        members = dossier.clusters(snap1.files, snap1.backlinks, schema=CHAROITE)["Шлюз"]
        plan_next = dossier.plan(reloaded1, members, snap1, schema=CHAROITE, on_disk=False)
        assert plan_next.action == "add"
        # этап1кварц is already committed; этап2циркон was rejected against the old body
        # and is intentionally re-evaluated once the body changes, while этап3топаз was deferred.
        assert plan_next.new == ("этап2циркон", "этап3топаз")

        # Next run processes only the remaining sources and seals the full fingerprint.
        seen_rel.clear()
        seen_app.clear()
        out2 = nd.run_all([g], CFG, full=False, dry=False, budget_s=2400.0)
        g2 = out2.graphs[0]
        assert seen_rel == ["этап2циркон", "этап3топаз"]
        assert seen_app == [["этап3топаз"]]
        assert (g2.built, g2.late, g2.budget_stopped) == (1, 0, 0)
        reloaded2 = dossier.load_dossier(dpath)
        assert dossier.read_fingerprint(reloaded2) == dossier.fingerprint(members, snap1.files)
    else:
        assert seen_rel == ["этап1кварц", "этап2циркон", "этап3топаз"]
        assert seen_app == [["этап1кварц", "этап3топаз"]]
        assert (g1.built, g1.late, g1.budget_stopped) == (1, 0, 0)
        assert dossier.read_fingerprint(reloaded1) != "old-fp"


def test_add_relevance_truncated_validation_refusal_does_not_quarantine(tmp_path, monkeypatch, env):
    data_root, nd, clk, wall = env
    g = _make_graph(
        tmp_path, "rel_trunc_refused",
        new_meetings=(("этап1кварц", "Факт один."), ("этап2циркон", "Факт два.")),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    before = dpath.read_bytes()

    def fake_rel(theme, loaded, name, meta, c):
        clk.t += 400.0  # remaining 200 <= 240 triggers relevance_stop before second source
        return True

    def refuse_append(*a, **k):
        raise nd.dossier_incremental.Refused("audit", detail=nd.telemetry.Detail.AUDIT_SUPPORT_REJECTED)

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", fake_rel)
    monkeypatch.setattr(nd.dossier_incremental, "append", refuse_append)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=2400.0)
    g1 = out.graphs[0]
    assert (g1.built, g1.отказы, g1.budget_stopped) == (0, 1, 0)
    assert g1.quarantine_failures == {}
    assert nd.graphs.read_dossier_quarantine(data_root, now=wall()) == {}
    assert dpath.read_bytes() == before


@pytest.mark.parametrize("stop_in", ["relevance", "relevance_with_accepted", "append"])
def test_add_budget_exhausted_commits_already_rejected_sources(tmp_path, monkeypatch, env, stop_in):
    _, nd, clk, _ = env
    meetings = (
        (("этап0топаз", "Факт 0."), ("этап1кварц", "Шум."), ("этап2циркон", "Факт."))
        if stop_in == "relevance_with_accepted"
        else (("этап1кварц", "Шум."), ("этап2циркон", "Факт."))
    )
    g = _make_graph(tmp_path, f"commit_rejected_{stop_in}", new_meetings=meetings)
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    append_called = []

    def fake_rel(theme, loaded, name, meta, c):
        if name == "этап0топаз":
            clk.t += 20.0
            return True
        if name == "этап1кварц":
            clk.t += 50.0
            return False
        if stop_in in ("relevance", "relevance_with_accepted"):
            clk.t += nd.TOPIC_BUDGET_S
            nd.dossier_incremental._check_budget()
        return True

    def fake_app(theme, cur, names, files, c, **kw):
        append_called.append(list(names))
        clk.t += nd.TOPIC_BUDGET_S
        nd.dossier_incremental._check_budget()
        return cur.parsed.body

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", fake_rel)
    monkeypatch.setattr(nd.dossier_incremental, "append", fake_app)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=600.0)
    g1 = out.graphs[0]
    assert (g1.built, g1.late, g1.skipped, g1.budget_stopped, g1.отказы) == (1, 1, 0, 0, 0)
    assert append_called == ([["этап2циркон"]] if stop_in == "append" else [])

    reloaded = dossier.load_dossier(dpath)
    assert dossier.read_fingerprint(reloaded) == "old-fp"
    assert reloaded.parsed.body == GOOD_BODY.strip()
    assert "Первичный" in " ".join(g1.entries["Шлюз"]["ключи"]) or "согласован" in " ".join(g1.entries["Шлюз"]["ключи"])
    snap = dossier.scan_snapshot(g, schema=CHAROITE, strict=True)
    members = dossier.clusters(snap.files, snap.backlinks, schema=CHAROITE)["Шлюз"]
    plan_next = dossier.plan(reloaded, members, snap, schema=CHAROITE, on_disk=False)
    assert plan_next.action == "add"
    expected_next = ("этап0топаз", "этап2циркон") if stop_in == "relevance_with_accepted" else ("этап2циркон",)
    assert plan_next.new == expected_next


def test_add_relevance_truncated_and_presplit_tail_stop_commits_verified_prefix(tmp_path, monkeypatch, env):
    _, nd, clk, _ = env
    large = "м" * 12_500
    g = _make_graph(
        tmp_path, "rel_trunc_presplit",
        new_meetings=(
            ("этап1кварц", large),
            ("этап2циркон", large),
            ("этап3топаз", large),
        ),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"

    def fake_rel(theme, loaded, name, meta, c):
        if name == "этап1кварц":
            clk.t += 50.0
            return True
        if name == "этап2циркон":
            clk.t += 315.0  # remaining 235 <= 240 -> stops before этап3топаз
            return True
        pytest.fail("third source should not be evaluated after reserve stop")

    def fake_app(theme, cur, names, files, c, **kw):
        if names == ["этап2циркон"]:
            clk.t += nd.TOPIC_BUDGET_S
            nd.dossier_incremental._check_budget()
        return _with_fact(cur, f"Факт {names[0]}.", names[0])

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", fake_rel)
    monkeypatch.setattr(nd.dossier_incremental, "append", fake_app)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=600.0)
    g1 = out.graphs[0]
    assert (g1.built, g1.late, g1.budget_stopped) == (1, 1, 0)
    reloaded = dossier.load_dossier(dpath)
    assert dossier.composition(reloaded.text, schema=CHAROITE) == ["база_старт", "этап1кварц"]
    assert dossier.read_fingerprint(reloaded) == "old-fp"


@pytest.mark.parametrize("relevance_stopped,expected_fraction,unexpected_fraction", [
    (True, "1/3", "1/2"),
    (False, "1/2", "1/3"),
])
def test_add_presplit_partial_progress_denominator_tracks_relevance_stop(
    tmp_path, monkeypatch, env, capsys,
    relevance_stopped, expected_fraction, unexpected_fraction,
):
    _, nd, clk, _ = env
    large = "м" * 12_500
    g = _make_graph(
        tmp_path, f"rel_denom_{int(relevance_stopped)}",
        new_meetings=(
            ("этап1кварц", large),
            ("этап2циркон", large),
            ("этап3топаз", large),
        ),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    seen_rel: list[str] = []

    def fake_rel(theme, loaded, name, meta, c):
        seen_rel.append(name)
        if relevance_stopped:
            if name == "этап1кварц":
                clk.t += 50.0
                return True
            if name == "этап2циркон":
                clk.t += 315.0  # remaining 235 <= 240 -> stops before этап3топаз
                return True
            pytest.fail("third source must not be judged after relevance reserve stop")
        clk.t += 10.0
        return name != "этап3топаз"

    def fake_app(theme, cur, names, files, c, **kw):
        if names == ["этап2циркон"]:
            clk.t += nd.TOPIC_BUDGET_S
            nd.dossier_incremental._check_budget()
        return _with_fact(cur, f"Факт {names[0]}.", names[0])

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", fake_rel)
    monkeypatch.setattr(nd.dossier_incremental, "append", fake_app)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=600.0)
    stdout = capsys.readouterr().out
    g1 = out.graphs[0]

    assert seen_rel == (
        ["этап1кварц", "этап2циркон"] if relevance_stopped
        else ["этап1кварц", "этап2циркон", "этап3топаз"]
    )
    assert f"частичный прогресс {expected_fraction} источников" in stdout
    assert f"частичный прогресс {unexpected_fraction} источников" not in stdout
    assert (g1.built, g1.late, g1.skipped, g1.budget_stopped, g1.отказы) == (1, 1, 0, 0, 0)
    reloaded = dossier.load_dossier(dpath)
    assert dossier.composition(reloaded.text, schema=CHAROITE) == ["база_старт", "этап1кварц"]
    assert dossier.read_fingerprint(reloaded) == "old-fp"


def test_add_relevance_reserve_waits_for_accepted_source_even_with_low_remaining(
    tmp_path, monkeypatch, env,
):
    _, nd, clk, _ = env
    g = _make_graph(
        tmp_path, "rel_reserve_empty_accepted",
        new_meetings=(
            ("этап1кварц", "Шум один."),
            ("этап2циркон", "Факт два."),
            ("этап3топаз", "Факт три."),
        ),
    )
    dpath = g / CHAROITE.dossier_dir / "Шлюз.md"
    seen_rel: list[str] = []
    seen_app: list[list[str]] = []

    def fake_rel(theme, loaded, name, meta, c):
        seen_rel.append(name)
        if name == "этап1кварц":
            # Consumes enough time that remaining (200s) <= RELEVANCE_APPEND_RESERVE_S (240s),
            # but accepted is still empty, so the next source must still be evaluated.
            clk.t += 400.0
            return False
        if name == "этап2циркон":
            clk.t += 10.0
            return True
        pytest.fail("third source must be deferred once accepted is non-empty and remaining <= reserve")

    def fake_app(theme, cur, names, files, c, **kw):
        seen_app.append(list(names))
        return _with_fact(cur, f"Факт {names[0]}.", names[0])

    monkeypatch.setattr(nd.dossier_incremental, "source_relevance", fake_rel)
    monkeypatch.setattr(nd.dossier_incremental, "append", fake_app)

    out = nd.run_all([g], CFG, full=False, dry=False, budget_s=600.0)
    g1 = out.graphs[0]

    assert seen_rel == ["этап1кварц", "этап2циркон"]
    assert seen_app == [["этап2циркон"]]
    assert (g1.built, g1.late, g1.skipped, g1.budget_stopped, g1.отказы) == (1, 1, 0, 0, 0)
    reloaded = dossier.load_dossier(dpath)
    assert dossier.composition(reloaded.text, schema=CHAROITE) == ["база_старт", "этап2циркон"]
    assert dossier.read_fingerprint(reloaded) == "old-fp"


@pytest.mark.parametrize("n_themes,n_ok,n_refuse,expected_rc", [
    (3, 0, 0, 3),  # 3/3 budget-stopped, 0 built -> exit 3
    (2, 0, 0, 0),  # 2/2 below mass threshold (3) -> exit 0
    (4, 1, 0, 0),  # 1 built + 3 budget-stopped -> progress made -> exit 0
    (4, 0, 2, 3),  # 2 refusals + 2 budget-stopped, 0 built -> combined stall >= 3 -> exit 3
    (2, 0, 2, 0),  # 2 refusals + 0 budget-stopped -> existing threshold unchanged -> exit 0
])
def test_main_exits_3_only_on_mass_budget_stall_with_zero_built(
    tmp_path, monkeypatch, env, n_themes, n_ok, n_refuse, expected_rc,
):
    _, nd, clk, _ = env
    g = tmp_path / "stall_graph"
    for d in ("Ядра", "Встречи", CHAROITE.dossier_dir):
        (g / d).mkdir(parents=True, exist_ok=True)
    for idx in range(n_themes):
        t = f"Тема{idx}"
        (g / "Ядра" / f"{t}.md").write_text(f"# {t}\nОписание.\n", encoding="utf-8")
        (g / "Встречи" / f"база{idx}.md").write_text(
            f"# База {idx}\nУпоминание [[Ядра/{t}]].\n", encoding="utf-8",
        )
        (g / "Встречи" / f"встр{idx}.md").write_text(
            f"# Встреча {idx}\nУпоминание [[Ядра/{t}]].\n", encoding="utf-8",
        )

    calls = {"n": 0}

    def fake_gen(theme, members, files, c, *, temperature=None, fell_back=None):
        calls["n"] += 1
        if calls["n"] <= n_ok:
            clk.t += 10.0
            return GOOD_BODY
        if calls["n"] <= n_ok + n_refuse:
            clk.t += 10.0
            raise nd.dossier_incremental.Refused("format", detail=nd.telemetry.Detail.FORMAT_REFUSED)
        clk.t += 10.0
        raise nd.dossier_incremental.BudgetExhausted("бюджет темы досье вышел")

    monkeypatch.setattr(nd, "generate", fake_gen)
    monkeypatch.setattr(nd, "cfg", lambda: CFG)
    monkeypatch.setattr(sys, "argv", ["nightly_dossier.py", "--graph", str(g), "--budget-s", "7200"])
    assert nd.main() == expected_rc


def test_rebuild_budget_stop_tracks_budget_stopped_only_when_model_called(tmp_path, monkeypatch, env):
    _, nd, clk, _ = env
    g = _make_graph(tmp_path, "rebuild_bs", existing=False)
    run0, (cand0,) = nd._scan(g, False, "2026-09-10", "s1")
    monkeypatch.setattr(nd, "generate", lambda *a, **k: pytest.fail("must not call model"))
    assert nd._build(cand0, CFG, lock_wait=lambda: 0, budget_check=lambda: TOPIC) is None
    assert run0.budget_stopped == 0

    run1, (cand1,) = nd._scan(g, False, "2026-09-10", "s1")

    def boom(*a, **k):
        clk.t += 10.0
        raise nd.dossier_incremental.BudgetExhausted(TOPIC)

    monkeypatch.setattr(nd, "generate", boom)
    assert nd._build(cand1, CFG, lock_wait=lambda: 0, budget_check=lambda: None) == 10.0
    assert run1.budget_stopped == 1
