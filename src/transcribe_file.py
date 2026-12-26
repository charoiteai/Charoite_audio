"""Offline external audio transcription into the regular meeting transcript format.

Usage: .venv/bin/python src/transcribe_file.py <file.m4a|wav> [HHMM] [YYYY-MM-DD]
Converts input audio to 16 kHz mono WAV, runs standard meeting diarization
(configured Nemotron with sherpa fallback), preserves speech in gaps and tails,
transcribes per-speaker paragraphs via STT, and writes transcripts/<stamp>.md
with neutral stable speaker labels ("Собеседник N") without guessing the owner.
"""
from __future__ import annotations

import datetime as dt
import pathlib
import subprocess
import sys
import wave

import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import channel_labels  # noqa: E402
import meeting_stamp  # noqa: E402
import privacy  # noqa: E402
import rebuild_transcript as rt  # noqa: E402
import speech_gate  # noqa: E402
import stt as stt_mod  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
from stt import AFCONVERT_TIMEOUT, STT  # noqa: E402

from charoite_paths import harden_umask, resolve_root  # noqa: E402
from config_loader import load_user_or_example  # noqa: E402
from scratch_files import scratch_dir as _scratch_dir  # noqa: E402


def _root() -> pathlib.Path:
    """Resolve the data root at call time: configuration may change after import."""
    return resolve_root(__file__)


STT_RATE = 16000   # STT.transcribe contract: float32 mono 16 kHz (stt.py)
MIN_GAP_SPEECH_S = 0.6
# A mono export lacks the separate microphone track and live speaker count.
# Keep distinct voices at clustering time, then let sherpa's normal shard
# reconciliation join fragments. The channel default collapsed a two-voice mix.
MIXED_VOICE_THRESHOLD = 0.55


class ExternalDiarizationError(RuntimeError):
    """Raised when diarization of an external audio file fails."""


def _audio_gate_settings(cfg: dict) -> dict:
    """Return audio config with safe defaults for speech-gate inspection."""
    audio_cfg = dict(cfg.get("audio") or {})
    audio_cfg.setdefault("chunk_seconds", 3.0)
    audio_cfg.setdefault("overlap_seconds", 0.5)
    audio_cfg.setdefault("vad_energy_db", -40.0)
    return audio_cfg


def span_has_speech(samples: np.ndarray, sr: int, audio_cfg: dict, gate) -> bool:
    """Return True when an audio slice contains speech, including short tails."""
    chunk_s, overlap_s, _ = speech_gate.settings(audio_cfg)
    need = max(1, int(sr * chunk_s))
    step = max(1, int(sr * speech_gate.step_seconds(chunk_s, overlap_s)))
    if not samples.size:
        return False
    # Stop at the first hit. Always examine the last partial window.
    for start in range(0, len(samples), step):
        end = min(start + need, len(samples))
        if gate(samples[max(0, end - need):end]):
            return True
        if end == len(samples):
            break
    return False


def diarize_external_audio(
    cfg: dict,
    wav: pathlib.Path,
    audio: np.ndarray,
    sr: int,
    *,
    gate_has_speech: bool,
) -> tuple[list[tuple[float, float, int]], str]:
    """Run regular meeting diarization (Nemotron with sherpa fallback) on external audio.

    Returns (raw_segments, fallback_note).
    Raises ExternalDiarizationError on diarizer failure so no silent monologue
    fallback or false success can occur.
    """
    duration_s = len(audio) / sr
    if not speech_gate.has_sound(audio):
        return [], ""
    if duration_s < rt.MIN_SEGMENT_S:
        return [], ""

    raw, engine_note = rt.call_channel_engine(cfg, wav, duration_s, gate_call=gate_has_speech)
    if raw is not None:
        return raw, ""

    raw = rt.diarize_channel(audio, sr, min_len=MIN_GAP_SPEECH_S,
                             threshold=MIXED_VOICE_THRESHOLD)
    if raw is None:
        detail = f" ({engine_note})" if engine_note else ""
        raise ExternalDiarizationError(f"diarization failed for external audio{detail}")
    return raw, engine_note if raw else ""


def build_external_paragraphs(
    raw_segs: list[tuple[float, float, int]],
    audio: np.ndarray,
    sr: int,
    *,
    audio_cfg: dict,
    gate,
) -> list[list]:
    """Normalize diarized spans into neutral paragraphs while preserving speech in gaps and tail."""
    if not audio.size:
        return []
    duration_s = len(audio) / sr

    clamped = [
        (max(0.0, min(float(s), duration_s)), max(0.0, min(float(e), duration_s)), int(k))
        for s, e, k in raw_segs
    ]
    clamped = [seg for seg in clamped if seg[1] > seg[0]]

    if not clamped and duration_s > rt.MIN_DIARIZE_S and span_has_speech(audio, sr, audio_cfg, gate):
        raise ExternalDiarizationError("в записи есть речь, но не удалось разделить голоса")
    if clamped:
        segments, _chan, _unsup = rt.resolve_channel_segments(
            clamped,
            None,
            owner_label="",
            call=False,
            bh_dwarf_s=0.0,  # A short guest turn can be the only other speaker.
        )
        merged = rt.paragraphs(segments)
    else:
        merged = []

    # Unknown speech outside the diarizer spans must not inherit an identified voice.
    result = []
    cursor = 0.0
    for start, end, label in [*merged, (duration_s, duration_s, None)]:
        gap = audio[round(cursor * sr):round(start * sr)]
        if start - cursor >= MIN_GAP_SPEECH_S or not merged:
            if span_has_speech(gap, sr, audio_cfg, gate):
                result.append([cursor, start, channel_labels.NEUTRAL_OTHER])
        elif speech_gate.has_sound(gap):
            # STT skips slices below 0.6 s. Attach that audio to the adjacent turn.
            if result:
                result[-1][1] = start
            else:
                start = cursor
        if label is not None:
            result.append([start, end, label])
        cursor = end
    return result


def _afconvert(src: pathlib.Path, out: pathlib.Path) -> pathlib.Path:
    """Свести что угодно к моно 16 бит 16 кГц; потолок — против зависшего входа."""
    subprocess.run(["afconvert", "-f", "WAVE", "-d", f"LEI16@{STT_RATE}", "-c", "1",
                    str(src), str(out)], check=True, capture_output=True,
                   timeout=AFCONVERT_TIMEOUT)
    return out


def wav_is_mono_16bit(path: pathlib.Path, rate: int = STT_RATE) -> bool:
    """WAV уже в формате STT: моно, 16 бит, нужная частота. Не разобрали —
    False: пусть сводит afconvert, он и скажет, что с файлом не так."""
    try:
        with wave.open(str(path), "rb") as w:
            return (w.getnchannels() == 1 and w.getsampwidth() == 2
                    and w.getframerate() == rate)
    except (wave.Error, EOFError, OSError):
        return False


def to_wav16k(src: pathlib.Path, pcm_rate: int = STT_RATE) -> pathlib.Path:
    if src.suffix.lower() == ".wav" and wav_is_mono_16bit(src):
        return src
    # Стерео или не 16 кГц: до 13.09 такой WAV отдавался как есть — стерео
    # читалось моно двойной скорости, 44,1 кГц уходило в модель под своей
    # частотой, стенограмма выходила мусором без единой ошибки (аудит 13.09,
    # DS I3 / GLM I1). Сводим тем же afconvert, что и m4a.
    if src.suffix.lower() == ".pcm":  # сырая запись AudioHub после крэша: s16le mono
        out = _scratch_dir() / "rec.wav"
        with wave.open(str(out), "wb") as w, src.open("rb") as f:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(pcm_rate)  # из audio.samplerate конфига, не хардкод
            while chunk := f.read(1 << 20):
                w.writeframes(chunk)
        if pcm_rate == STT_RATE:
            return out
        # крэш-запись на частоте конфига (audio.samplerate ≠ 16000): гейт ниже
        # её не пропустит, сводим тем же afconvert (DS r1 I1 / GLM M4 по #555)
        return _afconvert(out, _scratch_dir() / "rec16k.wav")
    return _afconvert(src, _scratch_dir() / "rec.wav")


def transcribe_audio_file(
    src: pathlib.Path,
    cfg: dict,
    *,
    stamp: str,
    base: dt.datetime | None = None,
    stt=None,
) -> str:
    """Convert, diarize, and transcribe an external audio file into regular meeting markdown."""
    pcm_rate = int((cfg.get("audio") or {}).get("samplerate", STT_RATE))
    wav = to_wav16k(src, pcm_rate=pcm_rate)
    with wave.open(str(wav), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != STT_RATE:
            raise ValueError(
                f"{wav.name}: expected mono 16-bit WAV @ {STT_RATE} Hz, "
                f"got {w.getnchannels()} ch x {w.getsampwidth() * 8} bit @ {w.getframerate()} Hz"
            )
        sr = w.getframerate()
        frames = w.getnframes()
        audio = np.frombuffer(w.readframes(frames), dtype=np.int16).astype(np.float32)
        if len(audio) != frames:
            raise ValueError("incomplete WAV input")
        audio /= 32768.0
    dur = len(audio) / sr
    print(f"{src.name}: {dur/60:.1f} мин @ {sr} Гц")

    audio_cfg = _audio_gate_settings(cfg)
    gate = speech_gate.build_gate(audio_cfg, sr=sr)
    gate_has_speech = span_has_speech(audio, sr, audio_cfg, gate)
    raw_segs, engine_note = diarize_external_audio(
        cfg, wav, audio, sr, gate_has_speech=gate_has_speech
    )
    paras = build_external_paragraphs(
        raw_segs, audio, sr, audio_cfg=audio_cfg, gate=gate
    )

    def check_empty(piece: np.ndarray) -> None:
        # A short guest reply matters just as much as a full speech window.
        if span_has_speech(piece, sr, audio_cfg, gate):
            raise ExternalDiarizationError("не удалось распознать фрагмент с речью")

    lines: list[tuple[float, float, str, str]] = []
    if paras:
        if stt is None:
            stt = stt_mod.load_rebuild_stt(cfg, factory=STT, log=print)
        t0 = dt.datetime.now()
        for i, (s, e, spk) in enumerate(paras, 1):
            lo = max(0, int(round(s * sr)))
            hi = min(len(audio), int(round(e * sr)))
            samples = audio[lo:hi]
            if len(samples) < sr * MIN_GAP_SPEECH_S:
                samples = np.pad(samples, (0, sr - len(samples)))
            text = rt.stt_segment(stt, samples, sr, on_empty=check_empty)
            if text:
                lines.append((s, e, spk, text))
            print(f"\r  {i / len(paras) * 100:3.0f}% ({i}/{len(paras)} абз.)", end="", flush=True)
        took = (dt.datetime.now() - t0).total_seconds()
        print(f"\nраспознано за {took:.0f}с (RTF {dur/max(took, 0.1):.0f}x)")

    if not lines and gate_has_speech:
        raise ExternalDiarizationError("речь обнаружена, но распознать её не удалось")
    mt = dt.datetime.fromtimestamp(src.stat().st_mtime)
    origin_time = base or meeting_stamp.started_at(stamp) or mt
    fmt = lambda sec: (origin_time + dt.timedelta(seconds=sec)).strftime("%H:%M")  # noqa: E731

    # File size in header distinguishes distinct recordings with the same filename
    # (e.g. phone voice memo exports) from repeat imports of the same file.
    body: list[str] = [f"# Встреча {stamp} — запись {src.name} ({src.stat().st_size} Б)", ""]
    if engine_note and lines:
        body += [rt.ENGINE_FALLBACK_NOTE.format(reason=engine_note), ""]
    for s, e, spk, text in lines:
        span = fmt(s) if fmt(s) == fmt(e) else f"{fmt(s)}–{fmt(e)}"
        body += [f"**{spk}** [{span}]:", text, ""]

    final_text, _scrub = privacy.scrub_local_paths("\n".join(body).rstrip() + "\n")
    return final_text


def main():
    harden_umask()  # meeting transcripts are owner-only
    src = pathlib.Path(sys.argv[1]).expanduser()
    if not src.exists():
        sys.exit(f"нет файла: {src}")
    cfg = load_user_or_example(_root())

    mt = dt.datetime.fromtimestamp(src.stat().st_mtime)
    hhmm = sys.argv[2] if len(sys.argv) > 2 else f"{mt:%H%M}"
    day = sys.argv[3] if len(sys.argv) > 3 else f"{mt:%Y-%m-%d}"
    stamp = f"{day}_{hhmm}"

    out_dir = _root() / cfg["log"]["transcripts_dir"]
    tpath = out_dir / f"{stamp}.md"
    try:
        body = transcribe_audio_file(src, cfg, stamp=stamp)
    except (ExternalDiarizationError, ValueError, wave.Error, subprocess.SubprocessError, OSError) as exc:
        sys.exit(f"расшифровка не удалась: {exc}")

    out_dir.mkdir(parents=True, exist_ok=True)
    if not safe_write.write_text(tpath, body, expect_absent=True):
        sys.exit("стенограмма уже существует, перезапись отменена")
    print(f"стенограмма: {tpath} ({len(body)} зн.)")
    print("дальше: .venv/bin/python src/graph_updater.py", tpath)


if __name__ == "__main__":
    # корень данных называет тот, кто запускает: приложение и демон передают
    # CHAROITE_ROOT, ручной запуск без него получает рецепт и код 5 (№340)
    from charoite_paths import name_data_root_or_exit
    name_data_root_or_exit(__file__)
    main()
