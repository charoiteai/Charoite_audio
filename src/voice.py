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
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import charoite_schema  # noqa: E402
import graphs  # noqa: E402
from charoite_paths import name_data_root_or_exit, resolve_root  # noqa: E402
from charoite_voice.config import load_voice_config  # noqa: E402
from charoite_voice.engine import VoiceEngine  # noqa: E402
from charoite_voice.evidence import ReadOnlyMemoryBridge  # noqa: E402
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


def _resolve_graph_dir(cfg: dict, override: pathlib.Path | None) -> pathlib.Path | None:
    if override is not None:
        return override.expanduser().resolve()
    try:
        primary = graphs.graph_dir(cfg)
        return primary if primary is not None and primary.is_dir() else None
    except Exception:  # noqa: BLE001 — degrade honestly when graph is not configured
        return None


def main(argv: list[str] | None = None) -> int:
    ap = _build_parser()
    args = ap.parse_args(argv)

    root = _root()
    raw_cfg = load_user_or_example(root) or {}
    vcfg = load_voice_config(raw_cfg)
    if not vcfg.enabled and not args.force:
        print(
            "Charoite Voice выключен в конфиге (voice.enabled: false). "
            "Включите voice.enabled: true или передайте --force.",
            file=sys.stderr,
        )
        return 2
    if args.tts is not None:
        vcfg = dataclasses.replace(vcfg, tts_backend=args.tts)

    graph_dir = _resolve_graph_dir(raw_cfg, args.graph)
    cache_dir = root / "data" / "voice_cache"
    bridge = ReadOnlyMemoryBridge(
        graph_dir=graph_dir,
        cache_dir=cache_dir,
        schema=charoite_schema.CHAROITE,
        max_items=vcfg.max_evidence_items,
    )
    engine = VoiceEngine(vcfg, data_root=root, memory_bridge=bridge)

    if args.ask:
        engine.start()
        try:
            tel = engine.handle_utterance(args.ask)
            if args.json:
                print(json.dumps(dataclasses.asdict(tel), ensure_ascii=False))
            else:
                if tel.paused_for_meeting:
                    print("Голосовой режим на паузе: идёт живая запись встречи.", file=sys.stderr)
                    return 3
                if tel.ack_text:
                    print(f"[ack] {tel.ack_text}")
                print(tel.answer_text)
        finally:
            engine.close()
        return 0

    if args.mode == "ndjson":
        return engine.run_ndjson_stdio(sys.stdin, sys.stdout)

    engine.start()
    print("Charoite Voice готов (введите вопрос, «стоп» или Ctrl-D для выхода).", flush=True)
    try:
        for line in sys.stdin:
            text = line.strip()
            if not text:
                continue
            tel = engine.handle_utterance(text)
            if args.json:
                print(json.dumps(dataclasses.asdict(tel), ensure_ascii=False), flush=True)
            elif tel.paused_for_meeting:
                print("[пауза: активна живая запись встречи]", flush=True)
            else:
                if tel.ack_text:
                    print(f"[ack] {tel.ack_text}", flush=True)
                if tel.answer_text:
                    print(f"→ {tel.answer_text}", flush=True)
    finally:
        engine.close()
    return 0


if __name__ == "__main__":
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        _build_parser().parse_args(sys.argv[1:])
    name_data_root_or_exit(__file__)
    raise SystemExit(main())
