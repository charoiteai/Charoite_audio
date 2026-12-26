"""Boundary cases for audio import, speaker turns, strict responses and retries."""
from __future__ import annotations

import datetime as dt
import json
import pathlib
import subprocess
import sys
import wave

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import graph_updater as gu  # noqa: E402
import import_meeting as im  # noqa: E402
import llm as llm_mod  # noqa: E402
import external_digest  # noqa: E402
import meeting_source  # noqa: E402
import rebuild_transcript as rt  # noqa: E402
import retro_fill as rf  # noqa: E402
import transcribe_file as tf  # noqa: E402
import transcript_origin  # noqa: E402
from exit_codes import EXIT_NO_GRAPH, EXIT_NO_SPEECH  # noqa: E402
from test_external_audio_import import _base_cfg, _run_import_main_preserving_umask, _write_synthetic_wav  # noqa: E402


def test_long_word_split_makes_progress_without_a_separator():
    parts = external_digest.split_speech_chunks("a" * 12 + "b" * 12, max_chars=12)
    assert next(parts) == "a" * 12
    assert next(parts) == "aaa" + "b" * 9
    assert next(parts) == "b" * 6
    assert next(parts, None) is None


@pytest.mark.parametrize(("state", "updated", "outcome"), [
    ("ready", None, "repeat"),
    ("empty", None, "silent"),
    ("processing", 10_000, "busy"),
    ("processing", "unknown", "invalid"),
    ("processing", 10_000 - im.STALE_PROCESSING, "retry"),
    ("processing", None, "retry"),
    ("error", None, "retry"),
])
def test_external_repeat_uses_original_timestamp_and_status(
    tmp_path, monkeypatch, capsys, state, updated, outcome,
):
    src = tmp_path / "meeting.m4a"
    src.write_bytes(b"duplicate")
    target = tmp_path / "2026-10-10_120001.md"
    target.write_text("Manual correction", encoding="utf-8")
    status = {"state": state, "updated_at": updated}
    report = tmp_path / "result.json"
    monkeypatch.setattr(im, "_root", lambda: tmp_path)
    monkeypatch.setattr(im, "_cfg", _base_cfg)
    monkeypatch.setattr(im, "import_stamp", lambda *_: (target.stem, target))
    monkeypatch.setattr(im.MeetingStatusStore, "read_status", lambda *_: status)
    monkeypatch.setattr(im.time, "time", lambda: 10_000)
    monkeypatch.setattr(im, "note_origin", lambda *_: pytest.fail("changed existing origin"))
    statuses = []
    monkeypatch.setattr(im, "_status", lambda stage, *_: statuses.append(stage))
    monkeypatch.setattr(sys, "argv", ["import_meeting.py", str(src), "--date", "2026-10-10",
                                      "--time", "1200", "--result-json", str(report)])
    calls = []

    def refuse_graph(cmd, **kw):
        calls.append(pathlib.Path(cmd[1]).name)
        return subprocess.CompletedProcess(cmd, EXIT_NO_GRAPH)

    monkeypatch.setattr(im.subprocess, "run", refuse_graph)
    if outcome in ("repeat", "silent"):
        _run_import_main_preserving_umask()
        result = json.loads(report.read_text())
        assert result["repeat"] is True and result["stamp"] == target.stem
        assert result.get("no_speech") is (True if outcome == "silent" else None)
    else:
        reason = {"busy": "уже обрабатывается", "invalid": "не удалось определить",
                  "retry": "модель не дала разбор"}[outcome]
        with pytest.raises(SystemExit, match=reason):
            _run_import_main_preserving_umask()
        assert not report.exists()
    if outcome in ("silent", "repeat"):
        assert statuses == (["no_speech"] if outcome == "silent" else [])
    assert calls == (["graph_updater.py"] if outcome == "retry" else [])
    output = capsys.readouterr().out
    assert "уже есть другая встреча" not in output and "архив собран" not in output
    assert target.read_text() == "Manual correction" and src.read_bytes() == b"duplicate"


def test_external_repeat_rejects_empty_transcript(tmp_path, monkeypatch):
    src = tmp_path / "meeting.m4a"
    src.write_bytes(b"duplicate")
    target = tmp_path / "2026-10-10_1200.md"
    target.touch()
    monkeypatch.setattr(im, "_root", lambda: tmp_path)
    monkeypatch.setattr(im, "_cfg", _base_cfg)
    monkeypatch.setattr(im, "import_stamp", lambda *_: (target.stem, target))
    monkeypatch.setattr(sys, "argv", ["import_meeting.py", str(src)])
    monkeypatch.setattr(im.subprocess, "run", lambda *_a, **_kw: pytest.fail("empty transcript"))
    with pytest.raises(SystemExit, match="повреждена"):
        _run_import_main_preserving_umask()
    assert src.read_bytes() == b"duplicate"


def test_chunk_edges_preserve_the_next_speaker_and_bound_overlap():
    split = external_digest.split_speech_chunks
    with pytest.raises(ValueError):
        next(split("abc", max_chars=0))
    assert next(split("", max_chars=12), None) is None
    assert next(split("a" * 10 + " b", max_chars=12)) == "a" * 10 + " b"
    # A word break at the left edge of the search window is allowed, one earlier isn't.
    assert next(split("a" * 8 + " bbbb", max_chars=12)) == "a" * 8 + " bbb"
    pieces = split("a" * 9 + " bcdefghijklm", max_chars=12)
    assert next(pieces) == "a" * 9 + " "
    assert next(pieces).startswith("aa bc")
    # Include the full previous speaker header when it falls in the overlap.
    text = "a" * 12 + "\n**A**: abcdefghijklmnopqrstuvwxyz"
    parts = split(text, max_chars=24, overlap_chars=4)
    assert next(parts) == "a" * 12 + "\n**A**: "
    assert next(parts).startswith("**A**: abc")


def test_document_context_boundary_and_minute_fallback_state():
    from types import SimpleNamespace

    assert external_digest._input_chars(768, 256, 368) == 400
    with pytest.raises(external_digest.ChunkedGenerationError):
        external_digest._input_chars(768, 256, 369)
    parts = []
    client = SimpleNamespace(num_ctx=2048, _fell_back_local=True,
                             summary=lambda part, **kw: parts.append((part, kw)) or ["short"])
    for n in (500, 501):
        result = external_digest.fit_minutes(client, "x" * n, extra_chars=60, busy_wait=2)
        assert client._fell_back_local is False
        if n == 500:
            assert result == "x" * 500 and not parts
        else:
            assert result == "[Часть 1 из 2]\nshort\n\n[Часть 2 из 2]\nshort"
            assert parts == [("x" * size, {"busy_wait": 2, "strict": True}) for size in (500, 126)]


def test_reduction_stops_on_stagnation_and_allows_the_last_round():
    calls = []

    stagnate = True

    def reduce(part, reducing):
        calls.append(reducing)
        return "x" * (len(part) - len("[Часть 1 из 1]\n") - int(not stagnate))

    def run(summary):
        return external_digest.fit_all("x" * 107, limit=100, chunk_budget=200, summarize=summary)

    with pytest.raises(external_digest.ChunkedGenerationError):
        run(reduce)
    assert calls == [False]
    calls.clear()
    stagnate = False
    assert len(run(reduce)) == 100
    assert calls == [False] + [True] * 6


@pytest.mark.parametrize("kind", ["theses", "debrief"])
def test_document_budgets_preserve_context_and_choose_the_right_prompt(kind):
    from types import SimpleNamespace

    sent = []
    client = SimpleNamespace(recording_block=lambda _: "note",
                             complete=lambda text, **opts: sent.append((text, opts)) or "ok")
    cfg = _base_cfg(num_ctx=1000)
    prefix = getattr(external_digest, f"_{kind.upper()}_FINAL_PREFIX")
    extract = getattr(external_digest, f"_{kind.upper()}_MAP_PROMPT")
    reduce = getattr(external_digest, f"_{kind.upper()}_REDUCE_PROMPT")
    fixed = len("sys") + len("note") + 160
    remaining = (1000 - 128 - 256) * 2 - fixed
    available = remaining - len("task") - len(prefix)
    context = "C" * (available // 2)
    limit = available - len(context)

    def generate(n):
        sent.clear()
        assert external_digest.generate_chunked_artifact(
            client, cfg, speech="x" * n, system="sys", task="task", kind=kind,
            cothinking_block=context, minutes_block_text="do not include",
        ) == "ok"
        assert all(opts["timeout"] == 300 and opts["think"] is False and opts["revive"] is False and opts["num_predict"] == 256
                   for _, opts in sent)
        assert context + "note" in sent[-1][0] and "do not include" not in sent[-1][0]

    generate(limit)
    assert "Стенограмма ЭТОЙ встречи" in sent[0][0]
    assert len(sent) == 1 and "x" * limit in sent[0][0]
    generate(limit + 1)
    assert "Сводки всех частей" in sent[-1][0] and prefix in sent[-1][0] and sent[0][0].endswith(extract)
    generate(3000)
    assert sent[0][0].split("\n\n")[1] == "x" * (remaining - max(len(extract), len(reduce)))
    cfg["llm"].pop("num_ctx")
    client.complete = lambda *_a, **_kw: " "
    with pytest.raises(external_digest.ChunkedGenerationError, match="empty debrief reply"):
        external_digest.generate_chunked_artifact(client, cfg, speech="words", system="", task="")


def test_graph_uses_strict_replies_for_each_external_part(monkeypatch):
    calls = []
    cfg = _base_cfg()
    monkeypatch.setattr(gu, "_yield_to_live", lambda: None)
    monkeypatch.setattr(gu.llm_health, "ensure_alive", lambda *_: True)
    monkeypatch.setattr(gu.install_profile, "graph_second_pass_enabled", lambda _: False)
    monkeypatch.setattr(gu, "_report", lambda *_: None)

    def answer(self, prompt, **opts):
        calls.append((prompt, opts))
        return '{"решения":["готово"]}'

    monkeypatch.setattr(gu.LLM, "complete", answer)
    for kwargs in ({}, {"strict_chunks": True}):
        calls.clear()
        assert gu._extract_all(cfg, "one turn", **kwargs)
        assert len(calls) == 1
        _, opts = calls[0]
        assert opts.get("strict", False) is bool(kwargs)
        assert (opts["num_ctx"], opts["num_predict"]) == (16384, 3000)

    calls.clear()
    overlap = gu.CHUNK_OVERLAP
    body = "z" * (2 * gu.CHUNK_CHARS - overlap)
    assert gu._extract_long(cfg, body, strict=True)
    assert len(calls) == 2 and all(opts.get("strict") is True for _, opts in calls)
    calls.clear()
    assert gu._extract_long(cfg, body)
    assert len(calls) == 3 and all("strict" not in opts for _, opts in calls)
    calls.clear()
    assert gu.extract(cfg, body)
    assert len(calls) == 3 and all("strict" not in opts for _, opts in calls)
    progress = []
    monkeypatch.setattr(gu, "_report", lambda i, total: progress.append((i, total)))
    monkeypatch.setattr(gu.install_profile, "graph_second_pass_enabled", lambda _: True)
    monkeypatch.setattr(gu, "_with_second_pass", lambda cfg, data, *a: data)
    assert gu.extract(cfg, body, strict_chunks=True)
    second = gu._split(body, gu.CHUNK_CHARS_2, gu.CHUNK_OVERLAP_2, short_tail=False)
    assert progress == [(1, 2 + len(second)), (2, 2 + len(second))]

    def fail(*args, **kw):
        raise llm_mod.LLMHTTPError(200, "broken")

    monkeypatch.setattr(gu.LLM, "complete", fail)
    assert gu._extract(cfg, "one turn") is None


def test_origin_prefers_explicit_kind_to_legacy_header(tmp_path):
    p = tmp_path / "2026-10-10_1200.md"
    assert transcript_origin.is_external_audio(p) is False
    legacy = "# Встреча 2026-10-10_1200 — запись A.M4A (32 Б)\n\nSome text"
    p.write_text(legacy)
    assert transcript_origin.is_external_audio(p)
    assert not transcript_origin.is_external_audio(p, "# Notes\n" + legacy)
    assert transcript_origin.remember(p, "notes.txt", 32, transcript_origin.TEXT)
    assert not transcript_origin.is_external_audio(p, legacy)
    assert transcript_origin.remember(p, "clip.wav", 32, transcript_origin.AUDIO)
    assert transcript_origin.is_external_audio(p, "# Edited title")


def test_voice_gate_last_window_and_defaults():
    cfg = tf._audio_gate_settings({})
    assert tf.speech_gate.settings(cfg) == (3.0, 0.5, -40.0)
    windows = []

    def detect(window):
        windows.append(window.tolist())
        return bool(window.size and window[-1] == 13)

    assert tf.span_has_speech(np.array([]), 2, cfg, detect) is False
    assert tf.span_has_speech(np.arange(14), 2, cfg, detect)
    assert windows == [list(range(6)), list(range(5, 11)), list(range(8, 14))]
    assert tf.span_has_speech(np.arange(2), 2, cfg, detect) is False
    assert windows[-1] == [0, 1]
    cfg.update(chunk_seconds=0.1, overlap_seconds=0.0)
    assert tf.span_has_speech(np.array([12, 13]), 1, cfg, detect)
    assert windows[-2:] == [[12], [13]]


def test_diarization_short_audio_and_custom_sherpa_parameters(monkeypatch, tmp_path):
    calls = []
    cfg = _base_cfg()
    monkeypatch.setattr(rt, "call_channel_engine",
                        lambda *a, **kw: calls.append(a[2]) or (None, "retry"))
    monkeypatch.setattr(rt, "diarize",
                        lambda *a, **kw: calls.append(kw) or [(0, 0.6, 1), (0.6, 1, 2)])

    def voices(samples):
        return tf.diarize_external_audio(cfg, tmp_path / "a.wav", samples, 10, gate_has_speech=True)

    for samples in (np.zeros(10), np.ones(9), np.array([])):
        assert voices(samples) == ([], "")
    assert calls == []
    assert voices(np.ones(10)) == ([(0, 0.6, 1)], "retry")
    assert calls == [1, {"num_speakers": -1, "threshold": 0.55}]
    rt.diarize_channel(np.ones(15), 10, veto=0.5)
    assert calls[-1] == {"num_speakers": -1, "veto": 0.5}


def test_gap_threshold_and_clipped_spans_keep_exact_sample_positions(monkeypatch):
    cfg = _base_cfg()["audio"]
    neutral = tf.channel_labels.NEUTRAL_OTHER
    seen = []

    def segments(raw, *_args, **opts):
        assert opts["call"] is False and opts["bh_dwarf_s"] == 0.0
        seen.extend(raw)
        return raw, None, None

    monkeypatch.setattr(rt, "resolve_channel_segments", segments)
    monkeypatch.setattr(rt, "paragraphs", lambda items: items)

    def build(spans, samples):
        return tf.build_external_paragraphs(spans, samples, 10, audio_cfg=cfg, gate=tf.speech_gate.has_sound)

    assert build([(0, 2, 5)], np.array([])) == []
    assert not seen
    assert build([], np.ones(200)) == [[0, 20, neutral]]
    assert build([], np.ones(3)) == [[0, 0.3, neutral]]
    assert build([(0, 0, 5), (0.6, 1.5, 1), (2, 4, 2)], np.ones(32)) == [
        [0, 0.6, neutral], [0.6, 2, 1], [2, 3.2, 2]]
    assert seen == [(0.6, 1.5, 1), (2, 3.2, 2)]
    # A silent gap should not inherit sound from the previous turn.
    assert build([(0, 1, 2)], np.r_[np.ones(10), np.zeros(15)]) == [[0, 1, 2]]
    assert build([(0.3, 1.0, 9)], np.ones(12)) == [[0, 1.2, 9]]


def test_local_model_protects_input_and_requires_complete_replies(monkeypatch):
    from types import SimpleNamespace

    client = llm_mod.LLM(_base_cfg())
    payloads = []
    body = {"message": {"content": "ok"}, "done": True, "done_reason": "stop"}

    def send(url, payload, *_args, **_kwargs):
        payloads.append(payload)
        return SimpleNamespace(status_code=200, json=lambda: body)

    monkeypatch.setattr(client, "resolve_model", lambda: client.model)
    monkeypatch.setattr(client, "_post_with_revive", send)
    assert client.complete("test") == "ok"
    assert {"shift", "truncate"}.isdisjoint(payloads[-1])
    assert client.complete("test", strict=True) == "ok"
    assert payloads[-1]["shift"] is False and payloads[-1]["truncate"] is False

    for bad_body in (
        {"done": False, "done_reason": "stop"},
        {"message": {"content": "ok"}},
        {"done": True, "done_reason": "length"},
        {"choices": []},
        {"choices": "bad"},
        {"choices": [None]},
        {"choices": [{"message": {"content": "ok"}}]},
        {"choices": [{"finish_reason": "length"}]},
    ):
        body = bad_body
        with pytest.raises(llm_mod.LLMHTTPError, match="не завершила"):
            client.complete("test", strict=True)

    body = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}
    assert client._checked_body(SimpleNamespace(status_code=200, json=lambda: body), strict=True) == body

    def iter_stream(url, payload, **kw):
        payloads.append(payload)
        return kw["iter_fn"](None)

    monkeypatch.setattr(client, "_iter_strict_stream", iter_stream)
    monkeypatch.setattr(client, "_iter_ollama_stream", lambda r, **kw: [kw["require_natural_stop"]])
    assert list(client.stream("test")) == [False]
    assert {"shift", "truncate"}.isdisjoint(payloads[-1])
    assert list(client.stream("test", shift=False)) == [True]
    assert list(client.stream("test", output_schema={"type": "object"})) == [True]
    assert list(client.summary("test", strict=True)) == [True]
    assert payloads[-1]["shift"] is False and payloads[-1]["truncate"] is False


def test_minutes_budget_includes_template_note_and_marks(monkeypatch):
    client = llm_mod.LLM(_base_cfg())
    client.minutes_template = "check"
    monkeypatch.setattr(client, "stream", lambda *args, **kw: kw)
    def fit(text, *, cache):
        assert cache is False
        return text

    monkeypatch.setattr(client, "_fit", fit)
    assert "strict" not in client.summary("test")
    assert "strict" not in client.minutes("test")
    calls = []
    monkeypatch.setattr(external_digest, "fit_minutes",
                        lambda _, text, **kw: calls.append(kw) or text)
    monkeypatch.setattr(client, "recording_block", lambda note: note)
    monkeypatch.setattr(client, "bookmarks_block", lambda marks: "".join(marks))
    assert client.minutes("test", "abc", bookmarks=("def",), strict=True)["strict"] is True
    assert calls == [{"extra_chars": 11, "busy_wait": llm_mod.FIT_PART_BUSY_WAIT}]
    assert client.summary("test", strict=True)["strict"] is True


def _fake_stream_resp(lines):
    from contextlib import nullcontext
    from types import SimpleNamespace

    return nullcontext(SimpleNamespace(status_code=200, iter_lines=lambda: iter(lines)))


def _stream_client(engine):
    client = llm_mod.LLM(_base_cfg())
    client.engine = engine
    client.cloud_ready = engine == "cloud"
    client._key = None
    client.cloud_model = client.mlx_model = client.small
    client.fallback_local = True
    return client


@pytest.mark.parametrize("engine", ["mlx-server", "cloud"])
def test_strict_sse_requires_explicit_stop_and_done_without_midstream_fallback(monkeypatch, engine):
    client = _stream_client(engine)
    monkeypatch.setattr(llm_mod, "LLM", lambda *a, **kw: pytest.fail("unexpected local fallback"))
    first = b'data: {"choices": [{"delta": {"content": "Part 1. "}}]}'
    last = b'data: {"choices": [{"delta": {"content": "Part 2."}, "finish_reason": "stop"}]}'
    usage = b'data: {"choices": [], "usage": {"completion_tokens": 5}}'
    done = b"data: [DONE]"
    length = b'data: {"choices": [{"delta": {}, "finish_reason": "length"}]}'
    lines = [first, last, usage, done]
    monkeypatch.setattr(client, "_open_stream", lambda *a, **kw: _fake_stream_resp(lines))
    assert "".join(client.summary("text", strict=True)) == "Part 1. Part 2."
    assert "".join(client.minutes("text", strict=True)) == "Part 1. Part 2."
    for tail, pattern in (
        ([length, done], "stream stopped"),
        ([length, last, done], "stream stopped"),
        ([done], "without stop"),
        ([last], "стрим оборван"),
        ([b"data: {broken-json"], "не-JSON"),
        ([b'data: {"choices":[{"delta":{"content":42}}]}', last, done], "неожиданная форма SSE"),
    ):
        lines = [first, *tail]
        with pytest.raises(llm_mod.LLMHTTPError, match=pattern):
            "".join(client.summary("text", strict=True))
    for lines in ([first, length, done], [first, done]):
        assert "".join(client.summary("text")) == "Part 1. "


def test_strict_cloud_fallback_before_first_token_protects_local_ollama_and_mlx(monkeypatch):
    client = _stream_client("cloud")
    seen = []

    def cloud_down(*args, **kw):
        raise llm_mod.requests.ConnectionError("gateway unreachable")

    def local_stream(self, url, payload, *args, **kwargs):
        seen.append(payload)
        return _fake_stream_resp(lines)

    monkeypatch.setattr(client, "_open_stream", cloud_down)
    monkeypatch.setattr(llm_mod.LLM, "_open_stream", local_stream)
    monkeypatch.setattr(llm_mod.LLM, "resolve_model", lambda self: self.model)
    client.fallback_engine = "ollama"
    lines = [b'{"message":{"content":"ok"},"done":true,"done_reason":"stop"}']
    assert "".join(client.summary("text", strict=True)) == "ok"
    assert client._fell_back_local is True
    assert seen[-1]["truncate"] is False and seen[-1]["shift"] is False
    monkeypatch.setattr(client, "_open_stream", lambda *a, **kw: _fake_stream_resp([b"data: {broken"]))
    assert "".join(client.summary("text", strict=True)) == "ok"
    assert seen[-1]["truncate"] is False and seen[-1]["shift"] is False
    monkeypatch.setattr(client, "_open_stream", cloud_down)
    lines = [b'{"message":{"content":"cut"},"done":true,"done_reason":"length"}']
    with pytest.raises(llm_mod.LLMHTTPError, match="stream stopped"):
        "".join(client.summary("text", strict=True))
    assert "".join(client.summary("text")) == "cut"
    assert {"truncate", "shift"}.isdisjoint(seen[-1])
    lines = [b'{"message":{"content":"ok"},"done":true}']
    assert "".join(client.summary("text", strict=True)) == "ok"
    lines = [b'{"message":{"content":"half"}}']
    with pytest.raises(llm_mod.LLMHTTPError, match="стрим оборван"):
        "".join(client.summary("text", strict=True))

    client.fallback_engine = "mlx-server"
    lines = [b'data: {"choices":[{"delta":{"content":"cut"},"finish_reason":"length"}]}', b"data: [DONE]"]
    with pytest.raises(llm_mod.LLMHTTPError, match="stream stopped"):
        "".join(client.summary("text", strict=True))
    lines = [b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}', b"data: [DONE]"]
    assert "".join(client.summary("text", strict=True)) == "ok"


@pytest.mark.parametrize("done", ["false", 1, {}, []])
def test_strict_ollama_requires_boolean_completion(monkeypatch, done):
    client = llm_mod.LLM(_base_cfg())
    frame = {"message": {"content": "partial"}, "done": done, "done_reason": "stop"}
    lines = [json.dumps(frame).encode()]
    monkeypatch.setattr(client, "_open_stream", lambda *a, **kw: _fake_stream_resp(lines))
    with pytest.raises(llm_mod.LLMHTTPError):
        list(client.summary("text", strict=True))
    if done:
        assert list(client.summary("text")) == ["partial"]
    frame["done"] = True
    lines[:] = [json.dumps(frame).encode()]
    assert list(client.summary("text", strict=True)) == ["partial"]


@pytest.mark.parametrize("external", [False, True])
def test_external_graph_second_pass_discards_truncated_extras(monkeypatch, external):
    from types import SimpleNamespace

    cfg = _base_cfg()
    monkeypatch.setattr(gu, "_yield_to_live", lambda: None)
    monkeypatch.setattr(gu, "_live_now", lambda: False)
    monkeypatch.setattr(gu.llm_health, "ensure_alive", lambda *_: True)
    monkeypatch.setattr(gu.install_profile, "graph_second_pass_enabled", lambda _: True)
    monkeypatch.setattr(gu, "_report", lambda *_: None)
    calls = []

    def reply(self, url, payload, *a, **kw):
        calls.append(payload)
        desc, reason = [
            ("first", "stop"), ("partial", "length"), ("last", "stop")
        ][len(calls) - 1]
        content = json.dumps({"решения": [desc]})
        body = {"message": {"content": content}, "done": True, "done_reason": reason}
        return SimpleNamespace(status_code=200, json=lambda: body)

    monkeypatch.setattr(gu.LLM, "_post_with_revive", reply)
    result = gu._extract_all(cfg, "a" * (gu.CHUNK_CHARS_2 + 1), strict_chunks=external)
    assert len(calls) == 3
    assert result["решения"] == (["first", "last"] if external else ["first", "partial", "last"])
    assert all(p.get("truncate") is (False if external else None) for p in calls)


def test_stream_helpers_keep_regular_defaults(monkeypatch):
    lines = [b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"length"}]}', b"data: [DONE]"]
    client = _stream_client("cloud")
    monkeypatch.setattr(client, "_open_stream", lambda *a, **kw: _fake_stream_resp(lines))
    assert list(client.stream_messages([])) == ["ok"]
    assert list(client._stream_cloud([], num_predict=None, temperature=None, busy_wait=1)) == ["ok"]
    assert list(client._sse("synthetic", {}, 1)) == ["ok"]
    client = _stream_client("mlx-server")
    monkeypatch.setattr(client, "_open_stream", lambda *a, **kw: _fake_stream_resp(lines))
    assert list(client._stream_mlx([], think=False, num_predict=None, temperature=None)) == ["ok"]


def test_transcription_uses_exact_audio_and_turn_times(tmp_path, monkeypatch):
    from types import SimpleNamespace

    wav = _write_synthetic_wav(tmp_path / "input.wav", 60, [(0, 60)])
    base = dt.datetime(2026, 10, 10, 12, 0)
    clock = SimpleNamespace(now=lambda: base, fromtimestamp=dt.datetime.fromtimestamp)
    monkeypatch.setattr(tf, "dt", SimpleNamespace(datetime=clock, timedelta=dt.timedelta))
    monkeypatch.setattr(tf, "diarize_external_audio", lambda *a, **kw: ([], ""))
    turns = [[0, 0.5, "A"], [0.5, 1.1, "B"], [1.1, 60, "A"]]
    monkeypatch.setattr(tf, "build_external_paragraphs", lambda *a, **kw: turns)
    progress = []
    monkeypatch.setattr(tf, "print", lambda msg, **kw: progress.append((msg.strip(), kw)), raising=False)
    pieces = []

    def read(stt, samples, sr, **kwargs):
        pieces.append(samples)
        return "words"

    monkeypatch.setattr(rt, "stt_segment", read)
    monkeypatch.setattr(tf.stt_mod, "load_rebuild_stt", lambda *a, **kw: object())
    body = tf.transcribe_audio_file(wav, _base_cfg(), stamp="2026-10-10_1600", base=base)
    assert "**A** [12:00]:\nwords" in body and "**A** [12:00–12:01]:" in body
    assert [len(p) for p in pieces] == [16000, 9600, 942400]
    assert not np.any(pieces[0][8000:])
    with wave.open(str(wav)) as data:
        raw = np.frombuffer(data.readframes(data.getnframes()), dtype=np.int16)
    np.testing.assert_array_equal(np.concatenate([pieces[0][:8000], *pieces[1:]]), raw / 32768)
    assert progress[1] == ("33% (1/3 абз.)", {"end": "", "flush": True})
    assert "600x" in progress[-1][0]
    assert rt.ENGINE_FALLBACK_NOTE.partition("{")[0] not in body


def test_audio_cli_rejects_bad_format_and_preserves_existing_file(tmp_path, monkeypatch):
    src = _write_synthetic_wav(tmp_path / "input.wav", 1, sr=8000)
    rates = []
    monkeypatch.setattr(tf, "to_wav16k", lambda path, **kw: rates.append(kw["pcm_rate"]) or path)
    with pytest.raises(ValueError, match="1 ch x 16 bit @ 8000 Hz"):
        tf.transcribe_audio_file(src, {"audio": {"samplerate": 44100}}, stamp="2026-10-10_1600")
    assert rates == [44100]
    monkeypatch.setattr(tf, "harden_umask", lambda: None)
    monkeypatch.setattr(tf, "_root", lambda: tmp_path / "data")
    monkeypatch.setattr(tf, "load_user_or_example", lambda root: _base_cfg())
    monkeypatch.setattr(tf, "transcribe_audio_file", lambda *a, **kw: "first")
    monkeypatch.setattr(sys, "argv", ["transcribe_file.py", str(src), "1600", "2026-10-10"])
    tf.main()
    target = tmp_path / "data/transcripts/2026-10-10_1600.md"
    assert target.read_text() == "first"
    target.write_text("edited")
    with pytest.raises(SystemExit, match="перезапись"):
        tf.main()
    assert target.read_text() == "edited"
    sys.argv[1] = str(tmp_path / "missing.wav")
    with pytest.raises(SystemExit, match="нет файла"):
        tf.main()


def test_graph_entry_applies_short_cutoff_only_to_live_meetings(tmp_path, monkeypatch):
    graph = tmp_path / "graph"
    for folder in ("Встречи", "Системы", "Люди"):
        (graph / folder).mkdir(parents=True)
    tpath = tmp_path / "transcripts/2026-10-10_1600.md"
    tpath.parent.mkdir()
    cfg = _base_cfg(graph)
    monkeypatch.setenv("CHAROITE_GRAPH_DIR", str(graph))
    monkeypatch.setattr(gu, "_root", lambda: tmp_path)
    monkeypatch.setattr(gu, "load_cfg", lambda: cfg)
    for name in ("_open_progress", "harden_umask", "_yield_to_live", "_report",
                 "reindex_memory", "run_post_hook", "meeting_facts_to_brain", "archive_and_publish"):
        monkeypatch.setattr(gu, name, lambda *_a, **_kw: None)
    monkeypatch.setattr(sys, "argv", ["graph_updater.py", str(tpath)])
    graph_calls = []
    prompts = []

    def extract(cfg, context, rule, **kw):
        graph_calls.append(kw)
        return {"решения": ["event"]}

    def complete(self, text, **kw):
        prompts.append((text, kw))
        return "finished"

    monkeypatch.setattr(gu, "extract", extract)
    monkeypatch.setattr(gu.LLM, "complete", complete)
    tpath.write_text("x" * 299)
    with pytest.raises(SystemExit) as stopped:
        gu.main()
    assert stopped.value.code == EXIT_NO_SPEECH
    assert not graph_calls
    tpath.write_text("x" * 300)
    gu.main()
    assert graph_calls == [{}]
    prompt, opts = prompts.pop()
    assert "x" * 300 in prompt and gu.DEBRIEF_TASK in prompt
    assert opts["num_ctx"] == 8192 and opts["revive"] is True and opts["think"] is None
    assert tpath.with_name(tpath.stem + "_разбор.md").is_file()
    tpath = tpath.with_name("2026-10-10_1601.md")
    sys.argv[1] = str(tpath)
    head = "# Встреча 2026-10-10_1601 — запись input.wav (200 Б)\n\n"
    tpath.write_text(head)
    with pytest.raises(SystemExit) as empty:
        gu.main()
    assert empty.value.code == EXIT_NO_SPEECH
    tpath.write_text(head + "**Собеседник 1** [16:01]:\nПроверить договор.\n")
    gu.main()
    assert graph_calls[-1] == {"strict_chunks": True}
    prompt, opts = prompts.pop()
    assert "Проверить договор" in prompt
    assert opts["num_ctx"] == 8192 and opts["revive"] is True and opts["think"] is False
    assert opts["strict"] is True

    monkeypatch.setattr(gu, "extract", lambda *a, **kw: None)
    with pytest.raises(SystemExit) as failed:
        gu.main()
    assert failed.value.code == EXIT_NO_GRAPH
    assert not prompts


def test_retro_default_and_external_requests(monkeypatch):
    sent = []

    def send(self, prompt, **kw):
        sent.append(kw)
        return "ok"

    monkeypatch.setattr(rf.LLM, "complete", send)
    for options in ({}, {"full_coverage": True}):
        assert rf.gen(_base_cfg(), "sys", "words", "task", **options) == "ok"
        kw = sent.pop()
        assert kw["temperature"] == 0.3 and kw["timeout"] == 900
        assert kw["num_ctx"] == 16384 and kw["think"] is False
        assert kw.get("strict", False) is bool(options)
    assert rf.gen(_base_cfg(), "sys", " ", "task", full_coverage=True) == ""


@pytest.mark.parametrize("outcome", ["skipped", "fresh"])
def test_retro_requires_minutes_at_exact_minimum(tmp_path, monkeypatch, outcome):
    from types import SimpleNamespace

    graph = tmp_path / "graph"
    graph.mkdir()
    f = tmp_path / "2026-10-10_1600.md"
    f.write_text("x" * rt.MINUTES_MIN_CHARS)
    assert transcript_origin.remember(f, "source.wav", 123, transcript_origin.AUDIO)
    assert len(meeting_source.of(f, f.read_text()).speech) == rt.MINUTES_MIN_CHARS
    monkeypatch.setattr(rt, "finalize_minutes", lambda *_a: outcome)
    monkeypatch.setattr(rt, "record_minutes_passport", lambda *_a: None)
    monkeypatch.setattr(rf, "gen", lambda *a, **kw: "body")
    archive = SimpleNamespace(folder=graph, summary=SimpleNamespace(line=lambda: ""), canon=None)
    monkeypatch.setattr(rf, "archive_meeting", lambda *a, **kw: archive)
    if outcome == "fresh":
        assert rf.process(f, _base_cfg(graph), graph, tmp_path) == ["разбор", "тезисы"]
    else:
        with pytest.raises(rf.ExternalFailure, match="минутки"):
            rf.process(f, _base_cfg(graph), graph, tmp_path)


def test_text_import_reports_time_collision_and_still_archives_when_graph_fails(tmp_path, monkeypatch, capsys):
    src = tmp_path / "input.txt"
    src.write_text("Planning the exhibition. " * 20)
    (tmp_path / "transcripts").mkdir()
    monkeypatch.setattr(im, "_root", lambda: tmp_path)
    monkeypatch.setattr(im, "_cfg", _base_cfg)
    monkeypatch.setattr(im, "_status", lambda *args: None)
    monkeypatch.setattr(im, "import_stamp", lambda *_: ("2026-10-10_120001", None))
    monkeypatch.setattr(sys, "argv", ["import_meeting.py", str(src), "--date", "2026-10-10", "--time", "1200"])
    calls = []

    def run(cmd, **kw):
        calls.append(pathlib.Path(cmd[1]).name)
        return subprocess.CompletedProcess(cmd, EXIT_NO_GRAPH if len(calls) == 1 else 0)

    monkeypatch.setattr(im.subprocess, "run", run)
    _run_import_main_preserving_umask()
    assert calls == ["graph_updater.py", "retro_fill.py"]
    output = capsys.readouterr().out
    assert "уже есть другая встреча" in output and "архив собран" in output
