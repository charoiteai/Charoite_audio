"""Isolated synthetic regression tests for external audio import and full-coverage processing."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import pathlib
import subprocess
import sys
import wave

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

import charoite_paths  # noqa: E402
import graph_updater as gu  # noqa: E402
import import_meeting as im  # noqa: E402
import live_sidecar  # noqa: E402
import llm as llm_mod  # noqa: E402
import external_digest  # noqa: E402
import meeting_source  # noqa: E402
import rebuild_transcript as rt  # noqa: E402
import retro_fill as rf  # noqa: E402
import transcribe_file as tf  # noqa: E402
import transcript_origin  # noqa: E402
from exit_codes import EXIT_NO_GRAPH, EXIT_NO_SPEECH  # noqa: E402


def _write_synthetic_wav(
    path: pathlib.Path,
    duration_s: float,
    speech_spans: list[tuple[float, float]] = (),
    sr: int = 16000,
    amp: float = 0.25,
) -> pathlib.Path:
    """Generate a synthetic mono 16-bit WAV with deterministic sine bursts inside speech_spans."""
    n = int(round(duration_s * sr))
    samples = np.zeros(n, dtype=np.float32)
    for start_s, end_s in speech_spans:
        lo = max(0, int(round(start_s * sr)))
        hi = min(n, int(round(end_s * sr)))
        if hi > lo:
            t = np.arange(hi - lo, dtype=np.float32) / sr
            samples[lo:hi] = amp * np.sin(2.0 * math.pi * 440.0 * t)
    pcm = np.clip(samples * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return path


def _base_cfg(graph_dir: pathlib.Path | None = None, *, num_ctx: int | None = None) -> dict:
    llm_cfg: dict = {"base_url": "http://127.0.0.1:11434", "model": "synthetic-model"}
    if num_ctx is not None:
        llm_cfg["num_ctx"] = num_ctx
    return {
        "audio": {
            "samplerate": 16000,
            "chunk_seconds": 3.0,
            "overlap_seconds": 0.5,
            "vad_energy_db": -40.0,
            "vad_backend": "rms",
            "import_keep_days": 2,
        },
        "log": {"transcripts_dir": "transcripts"},
        "llm": llm_cfg,
        "sufler": {
            "role": "test",
            "user_name": "SyntheticOwner",
            "language": "ru",
            "graph_dir": str(graph_dir) if graph_dir is not None else "",
            "diarize_backend": "nemotron",
            "brain": False,
        },
    }


def _run_import_main_preserving_umask() -> None:
    before = os.umask(0o022)
    os.umask(before)
    try:
        im.main()
    finally:
        os.umask(before)


def _long_external_speech(blocks: int = 80) -> str:
    """Build a synthetic multi-speaker transcript with unique markers at start, seams, middle, and end."""
    lines: list[str] = []
    for idx in range(blocks):
        spk = "Собеседник 1" if idx % 2 == 0 else "Собеседник 2"
        minute = idx % 60
        tag = f"BLOCK_{idx:03d}"
        extra = ""
        if idx == 0:
            extra = " MARKER_START: утвердили план релиза платформы."
        elif idx == blocks // 4:
            extra = " MARKER_SEAM_1: перенести аудит безопасности на 14 октября."
        elif idx == blocks // 2:
            extra = " MARKER_MIDDLE_DECISION: выделить квоту 48 ГБ и назначить ответственным Собеседника 2 до пятницы."
        elif idx == (3 * blocks) // 4:
            extra = " MARKER_SEAM_2: закрыть задачу миграции шлюза до 22 октября."
        elif idx == blocks - 1:
            extra = " MARKER_END: контрольная сверка назначена на понедельник."
        lines.append(
            f"**{spk}** [10:{minute:02d}]:\n"
            f"Обсуждение фрагмента {tag}: рабочая деталь номер {idx} по контуру интеграции.{extra}\n"
        )
    return "\n".join(lines)


def _extract_markers(text: str) -> list[str]:
    found: list[str] = []
    for token in (
        "MARKER_START",
        "MARKER_SEAM_1",
        "MARKER_MIDDLE_DECISION",
        "MARKER_SEAM_2",
        "MARKER_END",
    ):
        if token in text:
            found.append(token)
    return found


def test_external_audio_diarizes_multi_speaker_nemotron_without_guessing_owner(tmp_path, monkeypatch):
    wav = _write_synthetic_wav(tmp_path / "sync_call.wav", 16.0, [(0.0, 16.0)])
    cfg = _base_cfg()

    monkeypatch.setattr(
        rt,
        "call_channel_engine",
        lambda _cfg, _wav, _dur, *, gate_call: (
            [(0.0, 4.0, 0), (4.5, 9.0, 1), (9.5, 13.0, 0), (13.2, 16.0, 1)],
            "",
        ),
    )
    monkeypatch.setattr(
        rt,
        "diarize_channel",
        lambda *a, **k: pytest.fail("sherpa fallback must not run when Nemotron succeeds"),
    )

    replies = iter([
        "Первая реплика первого участника.",
        "Ответ второго участника по бюджету.",
        "Уточнение первого участника по срокам.",
        "Подтверждение второго участника.",
    ])

    class FakeSTT:
        def transcribe(self, _chunk, _sr):
            return next(replies)

    text = tf.transcribe_audio_file(
        wav,
        cfg,
        stamp="2026-09-10_1400",
        base=dt.datetime(2026, 9, 10, 14, 0),
        stt=FakeSTT(),
    )

    assert text.startswith(f"# Встреча 2026-09-10_1400 — запись sync_call.wav ({wav.stat().st_size} Б)\n")
    assert "**Голос** [запись, спикеры не разделены]" not in text
    assert "SyntheticOwner" not in text
    assert text.count("**Собеседник 1** [14:00]:") == 2
    assert text.count("**Собеседник 2** [14:00]:") == 2
    assert "Первая реплика первого участника." in text
    assert "Подтверждение второго участника." in text


def test_external_audio_falls_back_to_sherpa_when_nemotron_declines(tmp_path, monkeypatch):
    wav = _write_synthetic_wav(tmp_path / "fallback_call.wav", 12.0, [(0.0, 12.0)])
    cfg = _base_cfg()

    monkeypatch.setattr(
        rt,
        "call_channel_engine",
        lambda _cfg, _wav, _dur, *, gate_call: (None, rt.ENGINE_REFUSED_REASON),
    )
    def sherpa(_audio, _sr, *, num_speakers, threshold=0.8):
        assert num_speakers == -1
        if threshold >= 0.60:
            return [(0.0, 12.0, 0)]
        return [(0.0, 5.5, 0), (6.0, 12.0, 1)]

    monkeypatch.setattr(rt, "diarize", sherpa)

    replies = iter(["Открываем обсуждение.", "Принимаем план работ."])

    class FakeSTT:
        def transcribe(self, _chunk, _sr):
            return next(replies)

    text = tf.transcribe_audio_file(
        wav,
        cfg,
        stamp="2026-09-10_1500",
        base=dt.datetime(2026, 9, 10, 15, 0),
        stt=FakeSTT(),
    )

    assert rt.ENGINE_FALLBACK_NOTE.format(reason=rt.ENGINE_REFUSED_REASON) in text
    assert "**Собеседник 1** [15:00]:" in text
    assert "**Собеседник 2** [15:00]:" in text
    assert "SyntheticOwner" not in text


def test_external_audio_preserves_speech_in_gaps_and_tail(tmp_path, monkeypatch):
    wav = _write_synthetic_wav(
        tmp_path / "gaps_and_tail.wav",
        18.0,
        [(0.0, 4.0), (5.0, 9.0), (10.0, 13.0), (14.0, 18.0)],
    )
    cfg = _base_cfg()

    monkeypatch.setattr(
        rt,
        "call_channel_engine",
        lambda _cfg, _wav, _dur, *, gate_call: ([(0.0, 4.0, 0), (10.0, 13.0, 1)], ""),
    )

    seen_durations: list[float] = []
    labels = iter(["BEGIN_SEGMENT", "MIDDLE_GAP_SPEECH", "SECOND_SPEAKER_SEGMENT", "TAIL_END_SPEECH"])

    class FakeSTT:
        def transcribe(self, chunk, sr):
            seen_durations.append(round(len(chunk) / sr, 1))
            return next(labels)

    text = tf.transcribe_audio_file(
        wav,
        cfg,
        stamp="2026-09-10_1600",
        base=dt.datetime(2026, 9, 10, 16, 0),
        stt=FakeSTT(),
    )

    assert seen_durations == [4.0, 6.0, 3.0, 5.0]
    assert "BEGIN_SEGMENT" in text
    assert "MIDDLE_GAP_SPEECH" in text
    assert "SECOND_SPEAKER_SEGMENT" in text
    assert "TAIL_END_SPEECH" in text
    assert text.index("BEGIN_SEGMENT") < text.index("MIDDLE_GAP_SPEECH") < text.index("SECOND_SPEAKER_SEGMENT") < text.index("TAIL_END_SPEECH")
    assert "**Собеседник** [16:00]:" in text


def test_external_audio_handles_single_voice_and_silence_cleanly(tmp_path, monkeypatch):
    single_wav = _write_synthetic_wav(tmp_path / "solo.wav", 10.0, [(0.0, 10.0)])
    cfg = _base_cfg()
    monkeypatch.setattr(
        rt,
        "call_channel_engine",
        lambda _cfg, _wav, _dur, *, gate_call: ([(0.0, 6.0, 0)], ""),
    )

    solo_parts = iter(["Первая часть монолога.", "Хвостовая часть монолога."])

    class FakeSTT:
        def transcribe(self, _chunk, _sr):
            return next(solo_parts)

    solo_text = tf.transcribe_audio_file(
        single_wav,
        cfg,
        stamp="2026-09-10_1700",
        base=dt.datetime(2026, 9, 10, 17, 0),
        stt=FakeSTT(),
    )
    assert solo_text.count("**Собеседник 1**") == 1
    assert "**Собеседник** [17:00]:" in solo_text
    assert "**Собеседник 2**" not in solo_text
    assert "SyntheticOwner" not in solo_text
    assert "Хвостовая часть монолога." in solo_text

    silent_wav = _write_synthetic_wav(tmp_path / "silence.wav", 8.0, [])
    monkeypatch.setattr(
        rt,
        "call_channel_engine",
        lambda *a, **k: pytest.fail("silent digital-zero WAV should skip diarization"),
    )

    class FailIfCalledSTT:
        def transcribe(self, _chunk, _sr):
            pytest.fail("STT must not be called on pure silence")

    silent_text = tf.transcribe_audio_file(
        silent_wav,
        cfg,
        stamp="2026-09-10_1710",
        base=dt.datetime(2026, 9, 10, 17, 10),
        stt=FailIfCalledSTT(),
    )
    assert silent_text.strip() == f"# Встреча 2026-09-10_1710 — запись silence.wav ({silent_wav.stat().st_size} Б)"
    assert "**Собеседник" not in silent_text


def test_external_audio_diarization_or_stt_failure_writes_no_transcript(tmp_path, monkeypatch):
    root = tmp_path / "root"
    (root / "transcripts").mkdir(parents=True)
    charoite_paths.use_data_root(root, replace=True)
    wav = _write_synthetic_wav(tmp_path / "broken_diar.wav", 8.0, [(0.0, 8.0)])
    cfg = _base_cfg()

    monkeypatch.setattr(tf, "load_user_or_example", lambda _r: cfg)
    monkeypatch.setattr(rt, "call_channel_engine", lambda *a, **k: (None, rt.ENGINE_REFUSED_REASON))
    monkeypatch.setattr(rt, "diarize_channel", lambda *a, **k: None)
    monkeypatch.setattr(sys, "argv", ["transcribe_file.py", str(wav), "1800", "2026-09-10"])

    with pytest.raises(SystemExit) as exc:
        tf.main()
    assert exc.value.code
    assert not (root / "transcripts" / "2026-09-10_1800.md").exists()

    # STT failure must abort without writing a partial transcript.
    monkeypatch.setattr(rt, "call_channel_engine", lambda *a, **k: ([(0.0, 4.0, 0), (4.0, 8.0, 1)], ""))

    class FailingSTT:
        def __init__(self, *_a, **_k):
            self.calls = 0

        def transcribe(self, _chunk, _sr):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("synthetic stt crash")
            return "Часть до сбоя."

    monkeypatch.setattr(tf, "STT", FailingSTT)
    with pytest.raises(RuntimeError, match="synthetic stt crash"):
        tf.main()
    assert not (root / "transcripts" / "2026-09-10_1800.md").exists()


def test_long_external_audio_graph_updater_and_debrief_preserve_middle_and_seams(tmp_path, monkeypatch):
    speech = _long_external_speech(blocks=350)
    cfg = _base_cfg(num_ctx=4096)

    # 1) Strict chunked extraction covers every chunk and keeps middle/seam decisions.
    seen_extract_chunks: list[str] = []

    def fake_extract(_cfg, chunk, _rule="", raise_http=False, strict=False):
        assert strict
        seen_extract_chunks.append(chunk)
        assert len(chunk) <= gu.CHUNK_CHARS
        markers = _extract_markers(chunk)
        return {
            "название": "План релиза",
            "проект": "Рабочий",
            "люди": [{"имя": "Собеседник 1", "роль": "", "вклад": "обсуждение"}],
            "сущности": [],
            "решения": [f"Решение {m}" for m in markers],
            "связи": [],
            "темы": ["Релиз"],
            "ядра": [],
        }

    monkeypatch.setattr(gu, "_yield_to_live", lambda: None)
    monkeypatch.setattr(gu.llm_health, "ensure_alive", lambda _c, _l: True)
    monkeypatch.setattr(gu, "_extract", fake_extract)
    monkeypatch.setattr(gu, "_report", lambda *_a, **_k: None)

    extracted = gu.extract(cfg, speech, "", strict_chunks=True)
    assert extracted is not None
    assert len(seen_extract_chunks) >= 3
    joined_decisions = "\n".join(extracted["решения"])
    for marker in ("MARKER_START", "MARKER_SEAM_1", "MARKER_MIDDLE_DECISION", "MARKER_SEAM_2", "MARKER_END"):
        assert marker in joined_decisions
    assert len(extracted["решения"]) == len(set(extracted["решения"]))

    # 2) Chunked debrief respects token budget, triggers hierarchical reduce when needed, and preserves all markers.
    debrief_prompts: list[str] = []

    class FakeDebriefClient:
        recording_block = llm_mod.LLM.recording_block

        def complete(self, prompt, **kw):
            assert kw["strict"]
            debrief_prompts.append(prompt)
            assert kw["num_ctx"] == 4096
            assert len(prompt) < 4096 * 2
            markers = _extract_markers(prompt)
            if "Фрагмент стенограммы" in prompt:
                # Verbose map reply forces at least one reduce round under tight num_ctx=4096.
                padding = " подробность" * 180
                return "- " + "; ".join(markers or ["без маркеров"]) + padding
            if "Сводки соседних фрагментов" in prompt or "Сводка фрагмента" in prompt:
                return "- " + "; ".join(markers)
            return "# Разбор встречи\n## Задачи\n" + "\n".join(f"- **Собеседник 2** — {m} — до пятницы" for m in markers)

    tpath = tmp_path / "2026-09-10_1900.md"
    full_text = f"# Встреча 2026-09-10_1900 — запись long_call.wav (4096 Б)\n\n{speech}\n"
    tpath.write_text(full_text, encoding="utf-8")
    source = meeting_source.of(tpath, full_text)

    debrief = gu._generate_external_debrief(
        FakeDebriefClient(),
        cfg,
        source=source,
        gctx="",
        cothinking_block="",
        minutes_block="",
    )
    assert any("Фрагмент стенограммы" in p for p in debrief_prompts)
    assert any("Сводки соседних фрагментов" in p or "Сводка фрагмента" in p for p in debrief_prompts)
    for marker in ("MARKER_START", "MARKER_SEAM_1", "MARKER_MIDDLE_DECISION", "MARKER_SEAM_2", "MARKER_END"):
        assert debrief.count(marker) == 1


def test_long_external_audio_minutes_fit_and_retro_fill_preserve_middle_and_theses(tmp_path, monkeypatch):
    speech = _long_external_speech(blocks=350)
    cfg = _base_cfg(num_ctx=4096)

    # 1) Strict minutes digest covers all chunks and never drops the middle.
    client = llm_mod.LLM(cfg)
    fit_prompts: list[str] = []

    def fake_complete(prompt, **kw):
        fit_prompts.append(prompt)
        markers = _extract_markers(prompt)
        return "- " + ", ".join(markers or ["обсуждение"])

    client.summary = lambda part, **kw: iter([fake_complete(part, **kw)])
    fitted = external_digest.fit_minutes(client, speech, extra_chars=0, busy_wait=0)
    assert len(fit_prompts) >= 3
    for marker in ("MARKER_START", "MARKER_SEAM_1", "MARKER_MIDDLE_DECISION", "MARKER_SEAM_2", "MARKER_END"):
        assert marker in fitted

    # 2) retro_fill builds full-coverage debrief and theses for external audio (not truncated at 24000).
    root = tmp_path / "root"
    tdir = root / "transcripts"
    graph = root / "graph"
    tdir.mkdir(parents=True)
    graph.mkdir(parents=True)
    charoite_paths.use_data_root(root, replace=True)
    cfg["sufler"]["graph_dir"] = str(graph)

    tpath = tdir / "2026-09-10_2000.md"
    full_text = f"# Встреча 2026-09-10_2000 — запись board.m4a (8192 Б)\n\n{speech}\n"
    tpath.write_text(full_text, encoding="utf-8")
    assert transcript_origin.remember(tpath, "board.m4a", 8192, transcript_origin.AUDIO)
    assert transcript_origin.is_external_audio(tpath, full_text)

    folder = graph / "Встречи-архив" / "2026-09-10 20-00 — Релиз"
    folder.mkdir(parents=True)

    class FakeRetroLLM:
        lang = "ru"
        recording_block = llm_mod.LLM.recording_block

        def __init__(self, _cfg):
            pass

        def minutes(self, text, recording_note=None, bookmarks=None, *, strict=False):
            assert strict is True
            yield "# Минутки\n- " + ", ".join(_extract_markers(text)) + "\n"

        def complete(self, prompt, **kw):
            markers = _extract_markers(prompt)
            if "📌" in prompt:
                return "\n".join(f"📌 {m}" for m in markers) or "📌 общий итог"
            return "# Разбор встречи\n## Задачи\n" + "\n".join(f"- **Собеседник 1** — {m} — до пятницы" for m in markers)

    monkeypatch.setattr(llm_mod, "LLM", FakeRetroLLM)
    monkeypatch.setattr(rf, "LLM", FakeRetroLLM)
    monkeypatch.setattr(rt, "_yield_to_live", lambda *a, **k: None)
    monkeypatch.setattr(rt, "canonize_file", lambda *a, **k: None)
    monkeypatch.setattr(
        rf,
        "archive_meeting",
        lambda *a, **k: type("Archived", (), {"folder": folder, "summary": type("S", (), {"action": "skipped", "reason": "", "made": False, "line": lambda self: ""})(), "canon": None})(),
    )

    made = rf.process(tpath, cfg, graph, tdir)
    assert "минутки" in made and "разбор" in made and "тезисы" in made

    debrief_text = tdir.joinpath("2026-09-10_2000_разбор.md").read_text(encoding="utf-8")
    theses_text = (folder / "Тезисы.md").read_text(encoding="utf-8")
    for marker in ("MARKER_START", "MARKER_SEAM_1", "MARKER_MIDDLE_DECISION", "MARKER_SEAM_2", "MARKER_END"):
        assert marker in debrief_text
        assert marker in theses_text


def test_external_audio_strict_failure_prevents_partial_success(tmp_path, monkeypatch):
    speech = _long_external_speech(blocks=350)
    cfg = _base_cfg(num_ctx=4096)

    # 1) Strict minutes digest raises when chunk 2 fails instead of skipping or falling back to head+tail.
    client = llm_mod.LLM(cfg)
    calls = {"n": 0}

    def fail_on_second(prompt, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("chunk 2 timeout")
        return "summary"

    client.summary = lambda part, **kw: iter([fail_on_second(part, **kw)])
    with pytest.raises(RuntimeError, match="chunk 2 timeout"):
        external_digest.fit_minutes(client, speech, extra_chars=0, busy_wait=0)

    # 2) graph_updater._extract_long(strict=True) returns None when any required chunk fails.
    monkeypatch.setattr(gu, "_yield_to_live", lambda: None)
    monkeypatch.setattr(gu, "_report", lambda *_a, **_k: None)
    ext_calls = {"n": 0}

    def fail_mid_extract(_cfg, _part, _rule="", **_kw):
        ext_calls["n"] += 1
        return None if ext_calls["n"] == 2 else {"решения": ["ok"]}

    monkeypatch.setattr(gu, "_answer", fail_mid_extract)
    assert gu._extract_long(cfg, speech, "", strict=True) is None

    # 3) generate_chunked_artifact raises on empty fragment reply (no partial debrief/theses).
    class EmptyOnSecond:
        recording_block = llm_mod.LLM.recording_block

        def __init__(self):
            self.n = 0

        def complete(self, _prompt, **kw):
            self.n += 1
            return "" if self.n == 2 else "- факт"

    with pytest.raises(external_digest.ChunkedGenerationError):
        external_digest.generate_chunked_artifact(
            EmptyOnSecond(),
            cfg,
            speech=speech,
            system="sys",
            task="task",
            kind="debrief",
            default_num_ctx=4096,
        )

    # 4) retro_fill.main exits non-zero when external audio debrief/theses fail and writes no partial file.
    root = tmp_path / "root"
    tdir = root / "transcripts"
    graph = root / "graph"
    tdir.mkdir(parents=True)
    graph.mkdir(parents=True)
    charoite_paths.use_data_root(root, replace=True)
    cfg["sufler"]["graph_dir"] = str(graph)

    tpath = tdir / "2026-09-10_2100.md"
    full_text = f"# Встреча 2026-09-10_2100 — запись fail.wav (4096 Б)\n\n{speech}\n"
    tpath.write_text(full_text, encoding="utf-8")
    folder = graph / "Встречи-архив" / "2026-09-10 21-00 — Сбой"
    folder.mkdir(parents=True)

    class FailingDebriefLLM:
        lang = "ru"
        recording_block = llm_mod.LLM.recording_block

        def __init__(self, _cfg):
            self.calls = 0

        def minutes(self, _text, recording_note=None, bookmarks=None, *, strict=False):
            yield "# Минутки\n- ок\n"

        def complete(self, prompt, **kw):
            self.calls += 1
            if self.calls == 2:
                return ""
            return "- пункт"

    monkeypatch.setattr(llm_mod, "LLM", FailingDebriefLLM)
    monkeypatch.setattr(rf, "LLM", FailingDebriefLLM)
    monkeypatch.setattr(rf, "load_user_or_example", lambda _r: cfg)
    monkeypatch.setattr(rt, "_yield_to_live", lambda *a, **k: None)
    monkeypatch.setattr(rt, "canonize_file", lambda *a, **k: None)
    monkeypatch.setattr(rf.meeting_archive, "unhide_graph", lambda _g: None)
    monkeypatch.setattr(
        rf,
        "archive_meeting",
        lambda *a, **k: type("Archived", (), {"folder": folder, "summary": type("S", (), {"action": "skipped", "reason": "", "made": False, "line": lambda self: ""})(), "canon": None})(),
    )

    with pytest.raises(SystemExit) as exc:
        rf.main([str(tpath)])
    assert exc.value.code
    assert not (tdir / "2026-09-10_2100_разбор.md").exists()


def test_import_meeting_external_audio_failure_retry_and_no_false_ready(tmp_path, monkeypatch, capsys):
    root = tmp_path / "root"
    tdir = root / "transcripts"
    graph = root / "graph"
    inbox = tmp_path / "inbox"
    tdir.mkdir(parents=True)
    (graph / "Встречи").mkdir(parents=True)
    inbox.mkdir(parents=True)
    charoite_paths.use_data_root(root, replace=True)

    src = _write_synthetic_wav(inbox / "meeting.wav", 6.0, [(0.0, 6.0)])
    cfg = _base_cfg(graph)
    note = graph / "Встречи" / "2026-09-10_1200.md"

    phase = {"mode": "fail_tail", "transcribe_calls": 0, "graph_calls": 0, "retro_calls": 0}

    def fake_run(cmd, **kw):
        joined = " ".join(str(c) for c in cmd)
        if "transcribe_file.py" in joined:
            phase["transcribe_calls"] += 1
            tpath = tdir / "2026-09-10_1200.md"
            tpath.write_text(
                f"# Встреча 2026-09-10_1200 — запись meeting.wav ({src.stat().st_size} Б)\n\n"
                "**Собеседник 1** [12:00]:\n" + ("Рабочая реплика по релизу. " * 20) + "\n",
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0)
        if "graph_updater.py" in joined:
            phase["graph_calls"] += 1
            if phase["mode"] == "fail_graph":
                return subprocess.CompletedProcess(cmd, EXIT_NO_GRAPH)
            if phase["mode"] == "no_speech":
                return subprocess.CompletedProcess(cmd, EXIT_NO_SPEECH)
            note.write_text("# Встреча 2026-09-10_1200\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)
        if "retro_fill.py" in joined:
            phase["retro_calls"] += 1
            if phase["mode"] == "fail_tail":
                return subprocess.CompletedProcess(cmd, 1)
            return subprocess.CompletedProcess(cmd, 0)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(im.subprocess, "run", fake_run)
    monkeypatch.setattr(im, "_cfg", lambda: cfg)
    monkeypatch.setattr(im.graphs, "graph_dir", lambda _c: graph)
    monkeypatch.setattr(im, "find_meeting_note", lambda _c, _t, **k: note if note.exists() else None)
    monkeypatch.setattr(sys, "argv", ["import_meeting.py", str(src), "--date", "2026-09-10", "--time", "12:00"])

    # Run 1: retro_fill fails -> non-zero exit, status is error (never ready), source remains in inbox.
    with pytest.raises(SystemExit):
        _run_import_main_preserving_umask()
    status_path = root / "logs" / "meeting-status" / "2026-09-10_1200.json"
    assert json.loads(status_path.read_text(encoding="utf-8"))["state"] == "error"
    assert src.exists()
    assert phase["transcribe_calls"] == 1

    # Run 2: repeat import while tail still fails -> resumes (no re-STT), MUST NOT falsely mark ready!
    with pytest.raises(SystemExit):
        _run_import_main_preserving_umask()
    assert json.loads(status_path.read_text(encoding="utf-8"))["state"] == "error"
    assert phase["transcribe_calls"] == 1
    assert phase["retro_calls"] == 2

    # Run 3: tail recovers -> resumes cleanly, marks ready, and scan can move file to done/.
    phase["mode"] = "ok"
    _run_import_main_preserving_umask()
    assert json.loads(status_path.read_text(encoding="utf-8"))["state"] == "ready"
    assert phase["transcribe_calls"] == 1
    assert phase["retro_calls"] == 3
    assert "архив собран" not in capsys.readouterr().out

    # Run 4: silent external audio -> status is empty (no_speech), repeat keeps empty (not ready).
    silent = _write_synthetic_wav(inbox / "quiet.wav", 4.0, [])
    phase["mode"] = "no_speech"
    monkeypatch.setattr(sys, "argv", ["import_meeting.py", str(silent), "--date", "2026-09-10", "--time", "13:00"])

    def fake_run_silent(cmd, **kw):
        joined = " ".join(str(c) for c in cmd)
        if "transcribe_file.py" in joined:
            (tdir / "2026-09-10_1300.md").write_text(
                f"# Встреча 2026-09-10_1300 — запись quiet.wav ({silent.stat().st_size} Б)\n",
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0)
        if "graph_updater.py" in joined:
            return subprocess.CompletedProcess(cmd, EXIT_NO_SPEECH)
        pytest.fail("retro_fill must not run on silent audio")

    monkeypatch.setattr(im.subprocess, "run", fake_run_silent)
    _run_import_main_preserving_umask()
    q_status = root / "logs" / "meeting-status" / "2026-09-10_1300.json"
    assert json.loads(q_status.read_text(encoding="utf-8"))["state"] == "empty"
    _run_import_main_preserving_umask()
    assert json.loads(q_status.read_text(encoding="utf-8"))["state"] == "empty"


def test_import_scan_preserves_failed_external_audio_until_retry(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = _write_synthetic_wav(inbox / "scan_clip.wav", 4.0, [(0.0, 4.0)])
    done = inbox / "done"
    done.mkdir()

    attempts = {"n": 0}

    def fake_child(cmd, timeout=None):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return subprocess.CompletedProcess(cmd, 1, "", "разбор внешней записи не удался")
        res = pathlib.Path(cmd[cmd.index("--result-json") + 1])
        im._write_json(res, {"kind": "meeting", "stamp": "2026-09-10_1200", "transcript": "t.md", "archive_source": None})
        return subprocess.CompletedProcess(cmd, 0, "готово", "")

    monkeypatch.setattr(im, "run_child", fake_child)
    assert im._scan_one(src, done, 2.0) is False
    assert src.exists()
    assert im.error_marker(src).exists()
    assert not (done / "scan_clip.wav").exists()

    assert im._scan_one(src, done, 2.0) is True
    assert not src.exists()
    assert not im.error_marker(src).exists()
    assert (done / "scan_clip.wav").exists()


def test_external_audio_preserves_manual_edits_and_keeps_regular_meetings_unchanged(tmp_path, monkeypatch):
    root = tmp_path / "root"
    tdir = root / "transcripts"
    graph = root / "graph"
    tdir.mkdir(parents=True)
    graph.mkdir(parents=True)
    charoite_paths.use_data_root(root, replace=True)

    cfg = _base_cfg(graph, num_ctx=4096)
    speech = "**Собеседник 1** [10:00]:\n" + ("Согласовали шаги релиза. " * 25) + "\n"

    # Manual edit on external audio debrief is never overwritten and never flagged as failure.
    ext_t = tdir / "2026-09-10_2200.md"
    ext_t.write_text(f"# Встреча 2026-09-10_2200 — запись human.wav (1024 Б)\n\n{speech}", encoding="utf-8")
    debrief_p = tdir / "2026-09-10_2200_разбор.md"
    debrief_p.write_text("# Разбор встречи\nРучная правка владельца.\n", encoding="utf-8")
    live_sidecar.merge(ext_t, {"debrief_sha256": live_sidecar.sha("старый машинный разбор")})
    folder = graph / "Встречи-архив" / "2026-09-10 22-00 — Правка"
    folder.mkdir(parents=True)

    class OkLLM:
        lang = "ru"
        recording_block = llm_mod.LLM.recording_block

        def __init__(self, _cfg):
            pass

        def minutes(self, _text, recording_note=None, bookmarks=None, *, strict=False):
            yield "# Минутки\n- ок\n"

        def complete(self, _prompt, **kw):
            return "📌 контрольная точка"

    monkeypatch.setattr(llm_mod, "LLM", OkLLM)
    monkeypatch.setattr(rf, "LLM", OkLLM)
    monkeypatch.setattr(rt, "_yield_to_live", lambda *a, **k: None)
    monkeypatch.setattr(rt, "canonize_file", lambda *a, **k: None)
    monkeypatch.setattr(
        rf,
        "archive_meeting",
        lambda *a, **k: type("Archived", (), {"folder": folder, "summary": type("S", (), {"action": "skipped", "reason": "", "made": False, "line": lambda self: ""})(), "canon": None})(),
    )

    rf.process(ext_t, cfg, graph, tdir)
    assert "Ручная правка владельца." in debrief_p.read_text(encoding="utf-8")

    # Regular meeting stays on original non-strict semantics.
    reg_t = tdir / "2026-09-10_2300.md"
    reg_text = "# Встреча 2026-09-10_2300\n\n" + speech
    reg_t.write_text(reg_text, encoding="utf-8")
    assert transcript_origin.is_external_audio(reg_t, reg_text) is False

    monkeypatch.setattr(gu, "_yield_to_live", lambda: None)
    monkeypatch.setattr(gu, "_report", lambda *_a, **_k: None)
    reg_calls = {"n": 0}

    def regular_partial(_cfg, _part, _rule="", **_kw):
        reg_calls["n"] += 1
        return None if reg_calls["n"] == 2 else {"решения": [f"r{reg_calls['n']}"]}

    monkeypatch.setattr(gu, "_answer", regular_partial)
    reg_long = gu._extract_long(cfg, _long_external_speech(blocks=350), "", strict=False)
    assert reg_long is not None and "r1" in reg_long["решения"]


def test_short_turn_survives_a_long_monologue(tmp_path, monkeypatch):
    wav = _write_synthetic_wav(tmp_path / "duet.wav", 42, [(0, 42)])
    monkeypatch.setattr(rt, "call_channel_engine", lambda *a, **kw: (
        [(0, 20, 9), (20, 22, 7), (22, 42, 9)], ""))
    replies = iter(["First turn.", "A short decision.", "Last turn."])

    class Recognizer:
        def transcribe(self, samples, sr):
            return next(replies)

    text = tf.transcribe_audio_file(wav, _base_cfg(), stamp="2026-01-01_1200", stt=Recognizer())
    assert text.count("**Собеседник 1**") == 2
    assert "**Собеседник 2** [12:00]:\nA short decision." in text


@pytest.mark.parametrize("separator", ["", " ", "\n", "\n**"])
def test_input_coverage_and_actual_boundary(separator):
    speech = separator.join(f"word{i:05d}" for i in range(5000))
    parts = list(external_digest.split_speech_chunks(speech, max_chars=2000, overlap_chars=200))
    covered = 0
    for part in parts:
        assert 0 < len(part) <= 2000
        start = speech.index(part)
        assert start <= covered
        assert start + len(part) > covered
        covered = start + len(part)
    assert covered == len(speech)
    seam = len(parts[0])
    assert speech[seam - 100:seam + 100] in parts[1]


@pytest.mark.parametrize("segments", [[(0, 60, 0)], [(0, 20, 0), (20, 21, 1), (21, 60, 0)]])
def test_empty_middle_stt_window_cannot_produce_a_complete_transcript(tmp_path, monkeypatch, segments):
    wav = _write_synthetic_wav(tmp_path / "middle.wav", 60, [(0, 60)])
    monkeypatch.setattr(rt, "call_channel_engine", lambda *a, **kw: (segments, ""))
    replies = iter(["В начале собрания.", "", "Закрытие выставки."])

    class DropMiddle:
        def transcribe(self, samples, sr):
            return next(replies)

    with pytest.raises(tf.ExternalDiarizationError, match="фрагмент"):
        tf.transcribe_audio_file(wav, _base_cfg(), stamp="2026-09-10_1800", stt=DropMiddle())


def test_explicit_short_audio_gets_derivatives_without_expanding_bulk_walk(tmp_path):
    short = tmp_path / "2026-09-10_1800.md"
    short.write_text("# Встреча 2026-09-10_1800 — запись short.wav (4096 Б)\n\nПривет!")
    assert not rf._walk_candidate(short)
    assert rf._walk_candidate(short, explicit=True)


@pytest.mark.parametrize("body", [
    {"done": True, "done_reason": "length", "message": {"content": "partial"}},
    {"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]},
])
def test_external_documents_reject_truncated_replies(body):
    client = llm_mod.LLM(_base_cfg())

    class Response:
        status_code = 200

        def json(self):
            return body

    assert client._checked_body(Response()) == body
    with pytest.raises(llm_mod.LLMHTTPError, match="не завершила"):
        client._checked_body(Response(), strict=True)


@pytest.mark.parametrize("raw", [[], [(-2, -1, 0), (40, 42, 1)]])
def test_long_speech_without_usable_speaker_spans_is_not_a_monologue(tmp_path, monkeypatch, raw):
    wav = _write_synthetic_wav(tmp_path / "group.wav", 40, [(0, 40)])
    monkeypatch.setattr(rt, "call_channel_engine", lambda *a, **kw: (None, rt.ENGINE_REFUSED_REASON))
    monkeypatch.setattr(rt, "diarize_channel", lambda *a, **kw: raw)
    with pytest.raises(tf.ExternalDiarizationError, match="разделить голоса"):
        tf.transcribe_audio_file(wav, _base_cfg(), stamp="2026-09-10_1800", stt=object())
