"""Tests for Wave 0 (№1306): per-topic budget guard, partial sequential commit, and batched claim audit."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import dossier_incremental as inc  # noqa: E402
import dossier_telemetry as telemetry  # noqa: E402
import nightly_dossier as nd  # noqa: E402
from charoite_graph import dossier  # noqa: E402


LOCAL_CFG = {"llm": {"engine": "ollama", "model": "qwen4:35b-a3b", "url": "http://127.0.0.1:11434"}}


def _old_dossier() -> dossier.DossierLoad:
    body = (
        "## Сейчас\n"
        "- Первичный план согласован [[2026-09-01_старт]].\n\n"
        "## Как пришли\n"
        "- 2026-09-01: стартовали [[2026-09-01_старт]].\n\n"
        "## Решено\n"
        "- —\n\n"
        "## Открыто\n"
        "- —\n\n"
        "## Кто в теме\n"
        "- —\n"
    )
    files = {"2026-09-01_старт": {"kind": "Встречи", "text": "старт"}}
    text = dossier.render("Альфа", body, ["2026-09-01_старт"], files, "fp1", "2026-09-01", "test")
    text = dossier.with_composition(text, ["2026-09-01_старт"])
    return dossier.DossierLoad("ok", text, raw=text.encode("utf-8"))


def test_budget_guard_stops_local_complete_before_llm_call(monkeypatch):
    called = []
    monkeypatch.setattr(inc, "local_config", lambda c: (called.append(c), c)[1])

    with inc.budget_guard(lambda: "бюджет темы досье вышел (600 с)"):
        with pytest.raises(inc.BudgetExhausted, match="бюджет темы"):
            inc.local_complete("hello", LOCAL_CFG, system="sys")

    assert called == []


def test_append_sequential_commits_verified_prefix_on_later_failure(monkeypatch):
    loaded = _old_dossier()
    files = {
        "2026-09-02_шаг1": {"text": "Факт 1"},
        "2026-09-03_шаг2": {"text": "Факт 2"},
        "2026-09-04_шаг3": {"text": "Факт 3"},
    }
    calls: list[list[str]] = []

    def fake_append(theme, current, names, fls, cfg):
        calls.append(list(names))
        if names == ["2026-09-02_шаг1"]:
            return current.parsed.body + "\n<!-- шаг 1 -->"
        raise inc.BudgetExhausted("бюджет темы досье вышел")

    monkeypatch.setattr(inc, "append", fake_append)
    committed: list[str] = []
    body = nd._append_sequential(
        "Альфа", loaded, ["2026-09-02_шаг1", "2026-09-03_шаг2", "2026-09-04_шаг3"],
        files, LOCAL_CFG, committed=committed,
    )

    assert committed == ["2026-09-02_шаг1"]
    assert "<!-- шаг 1 -->" in body
    assert calls == [["2026-09-02_шаг1"], ["2026-09-03_шаг2"]]


def test_append_sequential_raises_when_zero_progress(monkeypatch):
    loaded = _old_dossier()
    files = {"2026-09-02_шаг1": {"text": "Факт 1"}}

    def fake_append(theme, current, names, fls, cfg):
        raise inc.BudgetExhausted("бюджет шага вышел")

    monkeypatch.setattr(inc, "append", fake_append)
    committed: list[str] = []
    with pytest.raises(inc.BudgetExhausted):
        nd._append_sequential("Альфа", loaded, ["2026-09-02_шаг1"], files, LOCAL_CFG, committed=committed)
    assert committed == []


def test_audit_claims_batch_uses_two_calls_for_multiple_claims(monkeypatch):
    loaded = _old_dossier()
    claims = [
        {"text": "- Решили X [[m1]].", "quote": "Решили X", "source": "m1"},
        {"text": "- Решили Y [[m1]].", "quote": "Решили Y", "source": "m1"},
        {"text": "- Решили Z [[m1]].", "quote": "Решили Z", "source": "m1"},
    ]
    calls: list[tuple[bool, int]] = []

    def fake_complete(prompt, cfg, *, system, num_predict=1800, think=False, output_schema=None, **kw):
        assert cfg["llm"]["num_ctx"] >= num_predict
        assert "Решили X" in prompt
        calls.append((think, num_predict))
        field = "supported" if system == inc.SUPPORT_BATCH_AUDIT_SYSTEM else "relevant"
        schema = output_schema["properties"]["items"]
        assert schema["minItems"] == schema["maxItems"] == len(claims)
        item_schema = schema["items"]
        assert item_schema["properties"]["idx"] == {"type": "integer", "minimum": 0, "maximum": 2}
        assert set(item_schema["required"]) == {"idx", "verdict", field, "reason"}
        assert not output_schema["additionalProperties"] and not item_schema["additionalProperties"]
        items = [{"idx": i, "verdict": "accept", field: True, "reason": f"ok {i}"} for i in range(len(claims))]
        return "```json\n" + json.dumps({"items": items}) + "\n```"

    monkeypatch.setattr(inc, "local_complete", fake_complete)
    inc.audit_claims_batch("Альфа", loaded, claims, LOCAL_CFG, quote_context="Решили X\nРешили Y\nРешили Z")

    assert calls == [(False, 1200), (False, 1050)]


def test_audit_claims_batch_rejects_any_failed_or_missing_claim(monkeypatch):
    loaded = _old_dossier()
    claims = [
        {"text": "- Решили X [[m1]].", "quote": "Решили X", "source": "m1"},
        {"text": "- Выдумка Y [[m1]].", "quote": "Решили X", "source": "m1"},
    ]

    def fake_complete_reject(prompt, cfg, *, system, think=False, **kw):
        return json.dumps({
            "items": [
                {"idx": 0, "verdict": "accept", "supported": True, "reason": "ok"},
                {"idx": 1, "verdict": "reject", "supported": False, "reason": "not in source"},
            ]
        })

    monkeypatch.setattr(inc, "local_complete", fake_complete_reject)
    with pytest.raises(inc.Refused) as exc_info:
        inc.audit_claims_batch("Альфа", loaded, claims, LOCAL_CFG, quote_context="Решили X")
    assert exc_info.value.detail == telemetry.Detail.AUDIT_SUPPORT_REJECTED
    assert exc_info.value.rejected_claims == ("- Выдумка Y [[m1]].",)

    def fake_complete_dup_idx(prompt, cfg, *, system, think=False, **kw):
        return json.dumps({
            "items": [
                {"idx": 0, "verdict": "accept", "supported": True, "reason": "ok"},
                {"idx": 0, "verdict": "accept", "supported": True, "reason": "dup"},
            ]
        })

    monkeypatch.setattr(inc, "local_complete", fake_complete_dup_idx)
    with pytest.raises(inc.Refused) as exc_info2:
        inc.audit_claims_batch("Альфа", loaded, claims, LOCAL_CFG, quote_context="Решили X")
    assert exc_info2.value.detail == telemetry.Detail.AUDIT_SUPPORT_REJECTED


def test_partial_append_result_preserves_prior_fingerprint():
    loaded = _old_dossier()
    assert dossier.read_fingerprint(loaded) == "fp1"

    class _FakeGraphRun:
        files = {
            "2026-09-01_старт": {"kind": "Встречи", "text": "старт"},
            "2026-09-02_шаг1": {"kind": "Встречи", "text": "шаг 1"},
        }
        snapshot = dossier.GraphSnapshot(files, {}, {}, {})
        today = "2026-09-02"

    partial_text = nd._append_result(
        loaded, loaded.parsed.body, ["2026-09-02_шаг1"], [], _FakeGraphRun(), "fp_full_new", partial=True,
    )
    assert dossier.read_fingerprint(dossier.DossierLoad("ok", partial_text)) == "fp1"

    full_text = nd._append_result(
        loaded, loaded.parsed.body, ["2026-09-02_шаг1"], [], _FakeGraphRun(), "fp_full_new",
    )
    assert dossier.read_fingerprint(dossier.DossierLoad("ok", full_text)) == "fp_full_new"


def test_partial_commit_restart_idempotency_plans_only_remaining_source():
    """Fault-injection: A+B -> partial(A) -> save -> restart -> dossier.plan() sees only [B]."""
    from charoite_schema import CHAROITE

    loaded = _old_dossier()
    files = {
        "2026-09-01_старт": {"kind": "Встречи", "text": "старт", "mtime": 1.0},
        "2026-09-02_шаг1": {"kind": "Встречи", "text": "шаг 1", "mtime": 2.0},
        "2026-09-03_шаг2": {"kind": "Встречи", "text": "шаг 2", "mtime": 3.0},
    }
    snap = dossier.GraphSnapshot(files, {}, {}, {})

    class _FakeGraphRun:
        pass

    g = _FakeGraphRun()
    g.files = files
    g.snapshot = snap
    g.today = "2026-09-03"

    body_after_a = loaded.parsed.body.replace(
        "- Первичный план согласован [[2026-09-01_старт]].",
        "- Первичный план согласован [[2026-09-01_старт]].\n- Добавлен шаг 1 [[2026-09-02_шаг1]].",
    )
    partial_md = nd._append_result(
        loaded, body_after_a, ["2026-09-02_шаг1"], [], g, "fp_all", partial=True,
    )
    # Simulate restart by re-loading saved partial markdown from bytes
    reloaded = dossier.DossierLoad("ok", partial_md, raw=partial_md.encode("utf-8"))
    members = ["2026-09-01_старт", "2026-09-02_шаг1", "2026-09-03_шаг2"]
    plan_after = dossier.plan(reloaded, members, snap, schema=CHAROITE, on_disk=False)

    assert plan_after.action == "add"
    assert plan_after.new == ("2026-09-03_шаг2",)
    assert partial_md.count("Добавлен шаг 1") == 1


def test_audit_claims_batch_chunks_above_cap(monkeypatch):
    loaded = _old_dossier()
    claims = [
        {"text": f"- Факт {i} [[m1]].", "quote": f"Факт {i}", "source": "m1"}
        for i in range(10)
    ]
    batch_sizes: list[int] = []

    def fake_complete(prompt, cfg, *, system, think=False, **kw):
        payload = json.loads(prompt)
        n = len(payload["claims"])
        is_support = system == inc.SUPPORT_BATCH_AUDIT_SYSTEM
        if is_support:
            batch_sizes.append(n)
        field = "supported" if is_support else "relevant"
        return json.dumps({"items": [{"idx": i, "verdict": "accept", field: True, "reason": "ok"} for i in range(n)]})

    monkeypatch.setattr(inc, "local_complete", fake_complete)
    inc.audit_claims_batch("Альфа", loaded, claims, LOCAL_CFG, quote_context="\n".join(f"Факт {i}" for i in range(10)))
    assert batch_sizes == [8, 2]


def test_budget_remaining_caps_transport_timeout_and_stops_on_zero():
    with inc.budget_guard(None, remaining_s=lambda: None):
        assert inc._remaining_budget_s() is None
    with inc.budget_guard(None, remaining_s=lambda: 5.0):
        assert inc._remaining_budget_s() == 5.0
    with inc.budget_guard(None, remaining_s=lambda: 0.0):
        with pytest.raises(inc.BudgetExhausted, match="бюджет времени"):
            inc._remaining_budget_s()
    # Remaining budget below minimum call floor (5s) must stop instead of stretching timeout to 5s
    with inc.budget_guard(None, remaining_s=lambda: 0.2):
        with pytest.raises(inc.BudgetExhausted):
            inc._remaining_budget_s()
    with inc.budget_guard(None, remaining_s=lambda: 12.5):
        assert inc._remaining_budget_s() == 12.5


def test_append_sequential_records_budget_stop_reason(monkeypatch):
    loaded = _old_dossier()
    calls: list[list[str]] = []

    def fake_append(theme, cur, names, files, c, **kw):
        calls.append(list(names))
        if names == ["s2"]:
            raise inc.BudgetExhausted("бюджет темы досье вышел (600 с)")
        return cur.parsed.body + "\n- Факт из s1 [[s1]]"

    monkeypatch.setattr(inc, "append", fake_append)
    committed: list[str] = []
    stop_exc: list[Exception] = []
    body = nd._append_sequential("Тест", loaded, ["s1", "s2"], {}, {}, committed=committed, stop_exc=stop_exc)
    assert committed == ["s1"]
    assert "Факт из s1" in body
    assert len(stop_exc) == 1
    assert isinstance(stop_exc[0], inc.BudgetExhausted)


def test_budget_caps_both_transport_timeouts_and_stops_stream(monkeypatch):
    import llm

    calls = []
    expired = False

    class Adapter:
        cloud_ready = False
        engine = "ollama"
        base = LOCAL_CFG["llm"]["url"]
        _fell_back_local = False

        def require_local_ollama_model(self, model):
            return model + ":local"

        def stream(self, prompt, **kwargs):
            nonlocal expired
            calls.append(kwargs["timeout"])
            yield "first"
            expired = True
            yield "late"
            pytest.fail("stream consumed after budget expired")

    monkeypatch.setattr(llm, "LLM", lambda cfg: Adapter())
    with inc.budget_guard(lambda: "expired" if expired else None, remaining_s=lambda: 12.5):
        with pytest.raises(inc.BudgetExhausted, match="expired"):
            inc.local_complete("prompt", LOCAL_CFG, system="test")
    assert calls == [(10.0, 12.5)]


@pytest.mark.parametrize("bad", [
    None, [], [None, None], [{"idx": 0}, {"idx": 1}],
    {"idx": -1}, {"idx": 2}, {"idx": False}, {"reason": None},
    {"reason": "  "}, {"verdict": "uncertain"}, {"supported": 1}, {"extra": True},
])
def test_batch_refuses_incomplete_or_ambiguous_evidence(monkeypatch, bad):
    claims = [{"text": s, "quote": s, "source": "m"} for s in ("first", "second")]
    good = {"idx": 0, "verdict": "accept", "supported": True, "reason": "exact"}
    items = [{**good, **bad}, {**good, "idx": 1}] if isinstance(bad, dict) else bad
    monkeypatch.setattr(inc, "local_complete", lambda *a, **kw: json.dumps({"items": items}))
    with pytest.raises(inc.Refused) as stopped:
        inc.audit_claims_batch("Topic", _old_dossier(), claims, LOCAL_CFG, quote_context="first second")
    assert stopped.value.detail == telemetry.Detail.AUDIT_SUPPORT_REJECTED
    assert "first" in stopped.value.rejected_claims


def test_batch_maps_rejections_by_index_and_keeps_the_first_reason(monkeypatch):
    claims = [{"text": s, "quote": s, "source": "m"} for s in ("first", "second")]

    def judge(prompt, cfg, *, system, think, **kwargs):
        is_support = system == inc.SUPPORT_BATCH_AUDIT_SYSTEM
        field = "supported" if is_support else "relevant"
        return json.dumps({"items": [
            {"idx": idx, "verdict": "accept", field: is_support, "reason": note}
            for idx, note in [(1, "unrelated"), (0, "off topic")]
        ]})

    monkeypatch.setattr(inc, "local_complete", judge)
    with pytest.raises(inc.Refused) as stopped:
        inc.audit_claims_batch("Topic", _old_dossier(), claims, LOCAL_CFG, quote_context="first second")
    assert stopped.value.detail == telemetry.Detail.AUDIT_TOPIC_REJECTED
    assert stopped.value.rejected_claims == ("second", "first")
    assert stopped.value.validator_note == "unrelated"
    assert stopped.value.rejected_claim_notes == (("second", "unrelated"), ("first", "off topic"))


def test_batch_empty_and_singleton_tails_do_not_start_a_second_batch(monkeypatch):
    calls = []
    monkeypatch.setattr(inc, "audit_claim", lambda t, d, row, *a, **k: calls.append(row["text"]))
    monkeypatch.setattr(inc, "_audit_claims_batch_chunk", lambda t, d, rows, *a, **k: calls.append(len(rows)))
    for count in (0, 1, 9):
        claims = [{"text": str(i)} for i in range(count)]
        inc.audit_claims_batch("Topic", _old_dossier(), claims, LOCAL_CFG, quote_context="text")
    assert calls == ["0", 8, "8"]


def test_semantic_audit_groups_by_source_and_pins_one_window(monkeypatch):
    loaded = _old_dossier()
    files = {"alpha": {"text": "first source"}, "beta": {"text": "second source"}}
    claims = [
        {"source": source, "quote": text, "text": text}
        for source, text in (("alpha", "one"), ("beta", "two"), ("alpha", "three"))
    ]
    initial = dict(verdict="accept", conserved=True, supported=True, corrections_valid=True, reason="ok", claims=[])
    monkeypatch.setattr(inc, "local_complete", lambda *a, **k: json.dumps(initial))
    monkeypatch.setattr(inc, "_resolve_judge_claims", lambda *a, **kw: claims)
    monkeypatch.setattr(inc, "_check_claims", lambda *a, **kw: None)
    monkeypatch.setattr(inc, "_audit_batch_config", lambda *a: {"llm": {"num_ctx": 16384}})
    monkeypatch.setattr(inc, "_audit_config", lambda *a: {"llm": {"num_ctx": 8192}})
    seen = []

    def batch(theme, old, rows, cfg, *, quote_context, prompt):
        payload = json.loads(prompt)
        assert payload["source_context"] == quote_context
        assert [r["source_quotation"] for r in payload["claims"]] == ["one", "three"]
        seen.append(([r["text"] for r in rows], quote_context, cfg["llm"]["num_ctx"]))

    def single(theme, old, row, cfg, *, quote_context):
        seen.append(([row["text"]], quote_context, cfg["llm"]["num_ctx"]))

    monkeypatch.setattr(inc, "_audit_claims_batch_chunk", batch)
    monkeypatch.setattr(inc, "audit_claim", single)
    args = ("Topic", loaded, list(files), files, LOCAL_CFG, loaded.parsed.body, [])
    with inc.batch_audit_mode():
        inc.semantic_check(*args)
        assert seen == [(["one", "three"], "first source", 16384), (["two"], "second source", 16384)]
        seen.clear()
        inc.semantic_check(*args, batch_audit=False)
        assert seen == [(["one"], "first source", 8192), (["two"], "second source", 8192),
                        (["three"], "first source", 8192)]


@pytest.mark.parametrize("override", [None, False, True])
def test_validation_forwards_explicit_audit_mode_only(monkeypatch, override):
    seen = []
    monkeypatch.setattr(inc, "deterministic_check", lambda *a: None)
    monkeypatch.setattr(inc, "semantic_check", lambda *a, **kw: seen.append(kw))
    monkeypatch.setattr(inc, "local_complete", lambda *a, **kw: '{"additions": [], "corrections": []}')
    monkeypatch.setattr(inc, "_apply_patch", lambda old, *a: (old.parsed.body, [], []))
    inc.append("Topic", _old_dossier(), ["new"], {"new": {"text": "new"}}, LOCAL_CFG, batch_audit=override)
    assert seen == [{} if override is None else {"batch_audit": override}]


@pytest.mark.parametrize("context", ["  ", None])
def test_batch_requires_source_context_before_inference(monkeypatch, context):
    monkeypatch.setattr(inc, "local_complete", lambda *a, **kw: pytest.fail("no evidence"))
    with pytest.raises(inc.Refused, match="complete source context"):
        inc.audit_claims_batch("Topic", _old_dossier(), [{}, {}], LOCAL_CFG, quote_context=context)


def test_batch_rejects_configured_window_above_cap_before_inference(monkeypatch):
    monkeypatch.setattr(inc, "local_complete", lambda *a, **kw: pytest.fail("over budget"))
    claims = [{"text": s, "quote": s} for s in ("one", "two")]
    config = {"llm": {**LOCAL_CFG["llm"], "num_ctx": inc.MAX_AUDIT_CONTEXT + 1}}
    with pytest.raises(inc.Refused, match="maximum context budget"):
        inc.audit_claims_batch("Topic", _old_dossier(), claims, config, quote_context="one two")


@pytest.mark.parametrize("model_name", ["qwen4:35b-a3b", "qwen4:35b-a3b:local", "  QWEN4:35B-A3B:local  "])
def test_batch_support_disables_thinking_for_measured_qwen4_and_scales_predict(monkeypatch, model_name):
    cfg = {"llm": {**LOCAL_CFG["llm"], "model": model_name}}
    loaded = _old_dossier()
    for n, exp_support, exp_topic in [(2, 800, 700), (3, 1200, 1050), (8, 3200, 2800)]:
        claims = [{"text": f"- Факт {i} [[m1]].", "quote": f"Факт {i}", "source": "m1"} for i in range(n)]
        seen: list[tuple[str, bool, int]] = []

        def fake_complete(prompt, call_cfg, *, system, num_predict=1800, think=False, output_schema=None, **kw):
            seen.append((system, think, num_predict))
            field = "supported" if system == inc.SUPPORT_BATCH_AUDIT_SYSTEM else "relevant"
            assert output_schema["properties"]["items"]["minItems"] == n
            assert output_schema["properties"]["items"]["maxItems"] == n
            return json.dumps({"items": [{"idx": i, "verdict": "accept", field: True, "reason": "ok"} for i in range(n)]})

        monkeypatch.setattr(inc, "local_complete", fake_complete)
        inc.audit_claims_batch("Альфа", loaded, claims, cfg, quote_context="\n".join(f"Факт {i}" for i in range(n)))
        assert seen == [
            (inc.SUPPORT_BATCH_AUDIT_SYSTEM, False, exp_support),
            (inc.TOPIC_BATCH_AUDIT_SYSTEM, False, exp_topic),
        ]


def test_batch_support_profile_conservatively_keeps_think_for_unmeasured_models():
    assert inc.BATCH_SUPPORT_PREDICT == 6144
    assert inc.BATCH_SUPPORT_PREDICT_PER_CLAIM == 400
    assert inc._batch_support_profile({"llm": {"model": "qwen3.6:35b-mlx"}}, 8) == (True, 6144)
    assert inc._batch_support_profile({"llm": {"model": "qwen4:35b-a3b"}}, 8) == (False, 3200)
    assert inc._batch_support_profile({"llm": {"model": "qwen4:35b-a3b"}}, 20) == (False, 4096)
    assert inc._batch_support_profile({"llm": {}}, 4) == (True, 6144)
    assert inc._batch_support_profile({}, 4) == (True, 6144)
    assert inc._batch_support_profile(None, 4) == (True, 6144)


def test_audit_batch_config_reserves_audit_predict_for_qwen4_and_batch_predict_for_unmeasured():
    longest = max(len(inc.SUPPORT_BATCH_AUDIT_SYSTEM), len(inc.TOPIC_BATCH_AUDIT_SYSTEM))
    q4_cfg = {"llm": {"engine": "ollama", "url": "http://127.0.0.1:11434", "model": "qwen4:35b-a3b", "num_ctx": 8192}}
    q36_cfg = {"llm": {"engine": "ollama", "url": "http://127.0.0.1:11434", "model": "qwen3.6:35b-mlx", "num_ctx": 8192}}
    # Boundary at MIN_AUTO_CONTEXT=8192 for AUDIT_PREDICT=4096: fits for qwen4 (reserve 4096), escalates for qwen3.6 (reserve 6144).
    q4_max_prompt = "x" * ((inc.MIN_AUTO_CONTEXT - inc.AUDIT_PREDICT - inc.CONTEXT_RESERVE) * inc.ADMISSION_CHARS_PER_TOKEN - longest)
    assert inc._audit_batch_config(q4_cfg, q4_max_prompt)["llm"]["num_ctx"] == inc.MIN_AUTO_CONTEXT
    assert inc._audit_batch_config(q4_cfg, q4_max_prompt + "x")["llm"]["num_ctx"] == inc.MID_AUTO_CONTEXT
    assert inc._audit_batch_config(q36_cfg, q4_max_prompt)["llm"]["num_ctx"] == inc.MID_AUTO_CONTEXT
    # Exact MAX_AUDIT_CONTEXT boundary for qwen4 still leaves full AUDIT_PREDICT room for singleton fallback.
    max_prompt = "x" * ((inc.MAX_AUDIT_CONTEXT - inc.AUDIT_PREDICT - inc.CONTEXT_RESERVE) * inc.ADMISSION_CHARS_PER_TOKEN - longest)
    assert inc._audit_batch_config(q4_cfg, max_prompt)["llm"]["num_ctx"] == inc.MAX_AUDIT_CONTEXT
    with pytest.raises(inc.Refused, match="maximum context budget"):
        inc._audit_batch_config(q4_cfg, max_prompt + "x")


@pytest.mark.parametrize("n,expected_halves", [
    (2, [["c0"], ["c1"]]),
    (3, [["c0"], ["c1", "c2"]]),
    (4, [["c0", "c1"], ["c2", "c3"]]),
])
def test_batch_splits_on_http_200_stream_length_and_skips_full_topic_stage(monkeypatch, n, expected_halves):
    import llm

    loaded = _old_dossier()
    claims = [{"text": f"c{i}", "quote": f"c{i}", "source": "m1"} for i in range(n)]
    cfg = {"llm": {**LOCAL_CFG["llm"], "model": "qwen4:35b-a3b", "num_ctx": 16384}}
    calls: list[tuple[str, list[str], int]] = []
    truncated_once = False

    def fake_complete(prompt, call_cfg, *, system, output_schema=None, **kw):
        nonlocal truncated_once
        payload = json.loads(prompt)
        if "claims" in payload:
            texts = [c["candidate_text"] for c in payload["claims"]]
            calls.append((system, texts, call_cfg["llm"]["num_ctx"]))
            assert [c["idx"] for c in payload["claims"]] == list(range(len(texts)))
            assert output_schema["properties"]["items"]["minItems"] == len(texts)
            assert output_schema["properties"]["items"]["maxItems"] == len(texts)
            if not truncated_once:
                truncated_once = True
                raise llm.LLMHTTPError(200, "stream stopped (length)")
            field = "supported" if system == inc.SUPPORT_BATCH_AUDIT_SYSTEM else "relevant"
            return json.dumps({"items": [{"idx": i, "verdict": "accept", field: True, "reason": "ok"} for i in range(len(texts))]})
        calls.append((system, [payload["candidate_text"]], call_cfg["llm"]["num_ctx"]))
        field = "supported" if system == inc.SUPPORT_AUDIT_SYSTEM else "relevant"
        return json.dumps({"verdict": "accept", field: True, "reason": "ok"})

    monkeypatch.setattr(inc, "local_complete", fake_complete)
    inc.audit_claims_batch("Альфа", loaded, claims, cfg, quote_context=" ".join(f"c{i}" for i in range(n)))

    # First call was the full batch support that hit length; no full-batch topic call may follow it.
    assert calls[0] == (inc.SUPPORT_BATCH_AUDIT_SYSTEM, [f"c{i}" for i in range(n)], 16384)
    assert not any(sys == inc.TOPIC_BATCH_AUDIT_SYSTEM and len(ts) == n for sys, ts, _ in calls)
    # Each split half completed both support and topic with pinned num_ctx=16384.
    expected_tail: list[tuple[str, list[str], int]] = []
    for half in expected_halves:
        if len(half) == 1:
            expected_tail.append((inc.SUPPORT_AUDIT_SYSTEM, half, 16384))
            expected_tail.append((inc.TOPIC_AUDIT_SYSTEM, half, 16384))
        else:
            expected_tail.append((inc.SUPPORT_BATCH_AUDIT_SYSTEM, half, 16384))
            expected_tail.append((inc.TOPIC_BATCH_AUDIT_SYSTEM, half, 16384))
    assert calls[1:] == expected_tail


def test_batch_chunk_singleton_length_error_propagates_without_infinite_recursion(monkeypatch):
    import llm

    claims = [{"text": "only", "quote": "only", "source": "m1"}]
    count = 0

    def fail_length(*args, **kwargs):
        nonlocal count
        count += 1
        raise llm.LLMHTTPError(200, "stream stopped (length)")

    monkeypatch.setattr(inc, "local_complete", fail_length)
    with pytest.raises(llm.LLMHTTPError, match="stream stopped"):
        inc._audit_claims_batch_chunk("Альфа", _old_dossier(), claims, LOCAL_CFG, quote_context="only")
    assert count == 1


@pytest.mark.parametrize("exc_factory", [
    lambda llm: llm.LLMHTTPError(500, "stream stopped (length)"),
    lambda llm: llm.LLMHTTPError(200, "stream stopped (unload)"),
    lambda llm: llm.LLMHTTPError(200, "стрим оборван без завершения"),
    lambda _llm: inc.BudgetExhausted("бюджет вышел"),
    lambda _llm: inc.Refused("bad", detail=telemetry.Detail.AUDIT_SUPPORT_REJECTED),
])
def test_batch_does_not_split_on_non_length_errors(monkeypatch, exc_factory):
    import llm

    claims = [{"text": "c0", "quote": "c0", "source": "m1"}, {"text": "c1", "quote": "c1", "source": "m1"}]
    exc = exc_factory(llm)
    calls = 0

    def fail(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise exc

    monkeypatch.setattr(inc, "local_complete", fail)
    with pytest.raises(type(exc)):
        inc.audit_claims_batch("Альфа", _old_dossier(), claims, LOCAL_CFG, quote_context="c0 c1")
    assert calls == 1


def test_split_on_length_clears_transient_stream_error_from_topic_telemetry(monkeypatch):
    import llm

    loaded = _old_dossier()
    claims = [{"text": "c0", "quote": "c0", "source": "m1"}, {"text": "c1", "quote": "c1", "source": "m1"}]
    cfg = {"llm": {**LOCAL_CFG["llm"], "model": "qwen4:35b-a3b"}}
    step = 0

    class FakeAdapter:
        cloud_ready = False
        engine = "ollama"
        base = LOCAL_CFG["llm"]["url"]
        _fell_back_local = False

        def require_local_ollama_model(self, model):
            return model + ":local"

        def stream(self, prompt, *, system, **kwargs):
            nonlocal step
            step += 1
            if step == 1:
                raise llm.LLMHTTPError(200, "stream stopped (length)")
            if system == inc.SUPPORT_AUDIT_SYSTEM:
                payload = json.loads(prompt)
                if payload["candidate_text"] == "c1":
                    yield json.dumps({"verdict": "reject", "supported": False, "reason": "not supported"})
                    return
                yield json.dumps({"verdict": "accept", "supported": True, "reason": "ok"})
                return
            yield json.dumps({"verdict": "accept", "relevant": True, "reason": "ok"})

    monkeypatch.setattr(llm, "LLM", lambda _cfg: FakeAdapter())
    collector = telemetry.Collector()
    with collector.activate(), collector.topic():
        with telemetry.stage(telemetry.Stage.SEMANTIC):
            with pytest.raises(inc.Refused) as exc_info:
                inc.audit_claims_batch("Альфа", loaded, claims, cfg, quote_context="c0 c1")
            assert exc_info.value.detail == telemetry.Detail.AUDIT_SUPPORT_REJECTED
            telemetry.request_refusal(telemetry.Reason.VALIDATION)
        collector.complete_topic(attempted=True, committed=0, refused=1)
    snap = collector.snapshot()
    # Physical stream_error is preserved in request_outcomes, while topic verdict reflects the real validation refusal.
    assert snap["request_outcomes"]["stream"]["stream_error"] == 1
    assert snap["final_reasons"] == {"validation_refused": 1}
    assert snap["stage_refusals"] == {"audit_support": {"audit_support_rejected": 1}}


def test_split_on_length_restores_outer_stage_when_both_halves_succeed(monkeypatch):
    import llm

    loaded = _old_dossier()
    claims = [{"text": "c0", "quote": "c0", "source": "m1"}, {"text": "c1", "quote": "c1", "source": "m1"}]
    cfg = {"llm": {**LOCAL_CFG["llm"], "model": "qwen4:35b-a3b"}}
    first = True

    class FakeAdapter:
        cloud_ready = False
        engine = "ollama"
        base = LOCAL_CFG["llm"]["url"]
        _fell_back_local = False

        def require_local_ollama_model(self, model):
            return model + ":local"

        def stream(self, prompt, *, system, **kwargs):
            nonlocal first
            if first:
                first = False
                raise llm.LLMHTTPError(200, "stream stopped (length)")
            field = "supported" if system == inc.SUPPORT_AUDIT_SYSTEM else "relevant"
            yield json.dumps({"verdict": "accept", field: True, "reason": "ok"})

    monkeypatch.setattr(llm, "LLM", lambda _cfg: FakeAdapter())
    collector = telemetry.Collector()
    with collector.activate(), collector.topic():
        with telemetry.stage(telemetry.Stage.SEMANTIC):
            inc.audit_claims_batch("Альфа", loaded, claims, cfg, quote_context="c0 c1")
            # Simulate a subsequent semantic failure after successful split recovery.
            telemetry.detail(telemetry.Detail.RENDER_INVALID)
            telemetry.request_refusal(telemetry.Reason.VALIDATION)
        collector.complete_topic(attempted=True, committed=0, refused=1)
    snap = collector.snapshot()
    assert snap["request_outcomes"]["stream"]["stream_error"] == 1
    assert snap["final_reasons"] == {"validation_refused": 1}
    assert snap["stage_refusals"] == {"semantic_check": {"render_invalid": 1}}


def test_incremental_input_tracks_batch_support_constants(monkeypatch):
    base = inc.incremental_input("qwen4:35b-a3b", 16384)
    monkeypatch.setattr(inc, "BATCH_SUPPORT_PREDICT_PER_CLAIM", inc.BATCH_SUPPORT_PREDICT_PER_CLAIM + 1)
    assert inc.incremental_input("qwen4:35b-a3b", 16384) != base
    monkeypatch.undo()
    monkeypatch.setattr(inc, "BATCH_SUPPORT_NO_THINK_MODELS", frozenset())
    assert inc.incremental_input("qwen4:35b-a3b", 16384) != base
    monkeypatch.undo()
    monkeypatch.setattr(inc, "BATCH_SUPPORT_PREDICT", inc.BATCH_SUPPORT_PREDICT + 1)
    assert inc.incremental_input("qwen4:35b-a3b", 16384) != base
