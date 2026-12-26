#!/usr/bin/env python3
"""Standalone entry point for Charoite Voice (isolated from live meeting daemon).

Usage:
    CHAROITE_ROOT=/path/to/data .venv/bin/python src/voice.py --mode cli
    CHAROITE_ROOT=/path/to/data .venv/bin/python src/voice.py --mode ndjson
    CHAROITE_ROOT=/path/to/data .venv/bin/python src/voice.py --ask "Какие открытые задачи по релизу?"
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import pathlib
import signal
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import charoite_schema  # noqa: E402
import graphs  # noqa: E402
from charoite_paths import harden_umask, name_data_root_or_exit, resolve_root  # noqa: E402
from charoite_voice.config import load_voice_config  # noqa: E402
from charoite_voice.engine import VoiceEngine  # noqa: E402
from charoite_voice.evidence import (  # noqa: E402
    ReadOnlyMemoryBridge,
    extract_short_web_vocabulary_terms,
    extract_vocabulary_terms,
)
from config_loader import load_user_or_example  # noqa: E402


def _root() -> pathlib.Path:
    """Resolve the data root at call time (never snapshot at import)."""
    return resolve_root(__file__)


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Charoite Voice — изолированный локальный голосовой компаньон по графу памяти.",
    )
    ap.add_argument(
        "--mode",
        choices=("cli", "ndjson"),
        default="cli",
        help="интерактивный режим терминала или NDJSON-протокол по stdio",
    )
    ap.add_argument("--ask", default="", help="одиночный вопрос (выполнить один ход и выйти)")
    ap.add_argument("--tts", choices=("macos_say", "local_http", "null"), default=None,
                    help="переопределить TTS-бэкенд (null — без озвучки)")
    ap.add_argument("--graph", type=pathlib.Path, default=None,
                    help="каталог графа знаний (по умолчанию основной граф из конфига)")
    ap.add_argument("--force", action="store_true",
                    help="запустить даже при voice.enabled: false в конфиге")
    ap.add_argument("--json", action="store_true", help="печатать телеметрию хода в JSON")
    return ap


def _resolve_graph_state(cfg: dict, override: pathlib.Path | None) -> tuple[pathlib.Path | None, bool]:
    """Return ``(resolved_graph_dir, graph_configured)`` fail-closed for outbound guards."""
    if override is not None:
        resolved = override.expanduser().resolve()
        return (resolved if resolved.is_dir() else None), True
    sufler = cfg.get("sufler") if isinstance(cfg, dict) and isinstance(cfg.get("sufler"), dict) else {}
    declared = bool(str(sufler.get("graph_dir") or "").strip() or sufler.get("graphs"))
    try:
        primary = graphs.graph_dir(cfg)
    except Exception:  # noqa: BLE001 — degrade honestly when graph is unreadable, but mark configured fail-closed
        return None, True
    if primary is None:
        return None, declared
    return (primary if primary.is_dir() else None), True


def _resolve_graph_dir(cfg: dict, override: pathlib.Path | None) -> pathlib.Path | None:
    return _resolve_graph_state(cfg, override)[0]


def _local_transcriber(cfg: dict):
    """Load recognition lazily on the single input worker. Keep PCM off disk."""
    recognizer = None

    def transcribe(pcm: bytes) -> str:
        nonlocal recognizer
        import numpy as np

        if recognizer is None:
            # Only the in-memory STT adapters are supported. Parakeet needs a WAV file.
            if cfg.get("stt", {}).get("backend") not in {"gigaam", "sensevoice", "mlx_whisper", "whisper"}:
                raise ValueError("in-memory STT backend required")
            from stt import STT

            recognizer = STT(cfg)
        samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        return recognizer.transcribe(samples, 16000)

    return transcribe


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)

    root = _root()
    raw_cfg = load_user_or_example(root) or {}
    if args.tts is not None:
        # Validate overrides together with the config, including the HTTP endpoint.
        section = raw_cfg.get("voice")
        if section is None or isinstance(section, dict):
            raw_cfg = {**raw_cfg, "voice": {**(section or {}), "tts_backend": args.tts}}
    vcfg = load_voice_config(raw_cfg)
    if not vcfg.enabled and not args.force:
        print(
            "Charoite Voice выключен в конфиге (voice.enabled: false). "
            "Включите voice.enabled: true или передайте --force.",
            file=sys.stderr,
        )
        return 2
    graph_dir, graph_configured = _resolve_graph_state(raw_cfg, args.graph)
    shared_proj_dir = root / "data" / "graph_projection"
    use_shared_proj = (
        not shared_proj_dir.parent.is_symlink()
        and shared_proj_dir.is_dir()
        and not shared_proj_dir.is_symlink()
    )
    cache_dir = shared_proj_dir if use_shared_proj else (root / "data" / "voice_cache")
    sync_interval_s = (
        vcfg.projection_sync_interval_s
        if vcfg.projection_sync_interval_s is not None
        else (120.0 if use_shared_proj else 0.0)
    )
    bridge = ReadOnlyMemoryBridge(
        graph_dir=graph_dir,
        graph_configured=graph_configured,
        cache_dir=cache_dir,
        schema=charoite_schema.CHAROITE,
        max_items=vcfg.max_evidence_items,
        min_sync_interval_s=sync_interval_s,
        allow_stale_on_busy=use_shared_proj,
        extra_entity_terms=extract_vocabulary_terms(raw_cfg),
        web_extra_entity_terms=extract_short_web_vocabulary_terms(raw_cfg),
    )
    engine = VoiceEngine(vcfg, data_root=root, memory_bridge=bridge)

    try:
        if not args.ask and args.mode == "ndjson":
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            return engine.run_ndjson_stdio(sys.stdin, sys.stdout, transcribe=_local_transcriber(raw_cfg))
        engine.start()
        if not args.ask:
            print("Charoite Voice готов. Введите вопрос или «стоп» для выхода.", file=sys.stderr, flush=True)
        for line in [args.ask] if args.ask else sys.stdin:
            text = line.strip()
            if not text:
                continue
            if text.casefold().strip(" .!?") in {"стоп", "выход", "stop", "exit"}:
                break
            tel = engine.handle_utterance(text)
            if args.json:
                print(json.dumps(dataclasses.asdict(tel), ensure_ascii=False), flush=True)
            elif tel.paused_for_meeting:
                print("Голосовой режим на паузе до окончания записи.", file=sys.stderr, flush=True)
            else:
                if tel.ack_text:
                    print(f"[ack] {tel.ack_text}", flush=True)
                if tel.answer_text:
                    print(tel.answer_text, flush=True)
                if tel.error:
                    print(f"Ошибка голосового режима ({tel.error})", file=sys.stderr, flush=True)
            if args.ask and (tel.paused_for_meeting or tel.error or tel.interrupted):
                return 3 if tel.paused_for_meeting else 1
    finally:
        engine.close()
        bridge.close()
    return 0


def _terminate(_signum, _frame):
    # Unwind the reader and run the engine's finally blocks before exiting.
    raise SystemExit(0)


if __name__ == "__main__":
    harden_umask()
    signal.signal(signal.SIGTERM, _terminate)
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        _build_parser().parse_args(sys.argv[1:])
    name_data_root_or_exit(__file__)
    raise SystemExit(main())
