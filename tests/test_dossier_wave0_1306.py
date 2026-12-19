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
        calls.append((think, num_predict))
        field = "supported" if think else "relevant"
        items = [{"idx": i, "verdict": "accept", field: True, "reason": f"ok {i}"} for i in range(len(claims))]
        return json.dumps({"items": items})

    monkeypatch.setattr(inc, "local_complete", fake_complete)
    inc.audit_claims_batch("Альфа", loaded, claims, LOCAL_CFG, quote_context="Решили X\nРешили Y\nРешили Z")

    assert len(calls) == 2
    assert calls[0][0] is True
    assert calls[1][0] is False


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
        loaded, loaded.parsed.body, ["2026-09-02_шаг1"], [], _FakeGraphRun(), "fp_full_new", partial=False,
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
        if think:
            batch_sizes.append(n)
        field = "supported" if think else "relevant"
        return json.dumps({"items": [{"idx": i, "verdict": "accept", field: True, "reason": "ok"} for i in range(n)]})

    monkeypatch.setattr(inc, "local_complete", fake_complete)
    inc.audit_claims_batch("Альфа", loaded, claims, LOCAL_CFG, quote_context="\n".join(f"Факт {i}" for i in range(10)))
    assert batch_sizes == [8, 2]


def test_budget_remaining_caps_transport_timeout_and_stops_on_zero():
    with inc.budget_guard(None, remaining_s=lambda: 0.0):
        with pytest.raises(inc.BudgetExhausted):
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
