#!/usr/bin/env python3
"""CLI for Wave 5 shadow proactive triggers, Curiosity Loop, owner feedback, and metrics.

Stores operational telemetry strictly in `<CHAROITE_ROOT>/data/proactive_ops.sqlite`
(never inside the Obsidian vault) and binds `graph_id` exclusively to the resolved
graph directory so multi-graph contexts remain isolated.

    CHAROITE_ROOT=/path/to/root .venv/bin/python scripts/proactive_shadow.py run --trigger morning --json
    CHAROITE_ROOT=/path/to/root .venv/bin/python scripts/proactive_shadow.py curiosity --json
    CHAROITE_ROOT=/path/to/root .venv/bin/python scripts/proactive_shadow.py patterns --json
    CHAROITE_ROOT=/path/to/root .venv/bin/python scripts/proactive_shadow.py feedback p_... useful --json
    CHAROITE_ROOT=/path/to/root .venv/bin/python scripts/proactive_shadow.py metrics --days 14 --json
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
import graphs  # noqa: E402
import nli  # noqa: E402
from charoite_graph import owner_profile  # noqa: E402
from charoite_graph import patterns  # noqa: E402
from charoite_graph import proactive  # noqa: E402
from charoite_graph import proactive_ops  # noqa: E402
from charoite_graph import temporal_ledger  # noqa: E402
from charoite_paths import harden_umask, name_data_root_or_exit  # noqa: E402


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Shadow-прогон проактивных триггеров Wave 5, Curiosity Loop, feedback и метрики.",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="запустить один из трёх проактивных триггеров")
    run_p.add_argument("--trigger", choices=("morning", "pre-meeting", "post-stop"), required=True)
    run_p.add_argument("--graph", type=pathlib.Path, default=None, help="каталог графа (по умолчанию основной)")
    run_p.add_argument("--title", default="", help="тема встречи (для pre-meeting)")
    run_p.add_argument("--participants", nargs="*", default=[], help="участники встречи (для pre-meeting)")
    run_p.add_argument("--meeting-rel", default="", help="путь заметки встречи (для post-stop)")
    run_p.add_argument("--deliver", action="store_true", help="учесть как фактический показ (иначе shadow)")
    run_p.add_argument("--json", action="store_true", help="вывод в JSON")

    cur_p = sub.add_parser("curiosity", help="сформировать 0-3 вопроса Curiosity Loop")
    cur_p.add_argument("--graph", type=pathlib.Path, default=None, help="каталог графа")
    cur_p.add_argument("--max-questions", type=int, default=3, help="максимум вопросов (0-3)")
    cur_p.add_argument("--stale-days", type=int, default=proactive.DEFAULT_STALE_LOOP_DAYS,
                       help="возраст просроченной петли в днях")
    cur_p.add_argument("--deliver", action="store_true", help="учесть как фактический показ (иначе shadow)")
    cur_p.add_argument("--json", action="store_true", help="вывод в JSON")

    fb_p = sub.add_parser("feedback", help="записать оценку владельца (useful/noise/snooze)")
    fb_p.add_argument("item_key", help="непрозрачный ключ элемента (p_...)")
    fb_p.add_argument("signal", choices=sorted(proactive_ops.VALID_SIGNALS), help="сигнал полезности")
    fb_p.add_argument("--snooze-hours", type=float, default=24.0, help="срок откладывания в часах (для snooze)")
    fb_p.add_argument("--graph", type=pathlib.Path, default=None, help="каталог графа")
    fb_p.add_argument("--json", action="store_true", help="вывод в JSON")

    met_p = sub.add_parser("metrics", help="показать метрики полезности, шума и подавлений")
    met_p.add_argument("--days", type=int, default=14, help="окно наблюдения в днях")
    met_p.add_argument("--graph", type=pathlib.Path, default=None, help="каталог графа")
    met_p.add_argument("--json", action="store_true", help="вывод в JSON")

    pat_p = sub.add_parser(
        "patterns",
        help="показать кросс-встречные паттерны и уроки (только чтение, >= 3 независимых источника)",
    )
    pat_p.add_argument("--graph", type=pathlib.Path, default=None, help="каталог графа")
    pat_p.add_argument(
        "--min-sources",
        type=int,
        default=patterns.MIN_INDEPENDENT_SOURCES,
        help="минимум независимых первичных источников (>= 3)",
    )
    pat_p.add_argument(
        "--min-span-days",
        type=int,
        default=patterns.DEFAULT_MIN_SPAN_DAYS,
        help="минимальный разброс дат источников в днях",
    )
    pat_p.add_argument(
        "--include-dismissed",
        action="store_true",
        help="включить отклонённые владельцем паттерны (dismissed)",
    )
    pat_p.add_argument("--json", action="store_true", help="вывод в JSON")
    return ap


def resolve_graph_context(graph_arg: pathlib.Path | None) -> tuple[pathlib.Path, str]:
    """Resolve graph directory strictly from explicit path or config and derive trusted `graph_id`."""
    if graph_arg is not None:
        raw = graph_arg.expanduser()
    else:
        cfg = graphs.load_config()
        raw = graphs.graph_dir(cfg)
    if raw is None:
        raise ValueError("граф не настроен — укажите --graph или настройте config.yaml")
    if raw.is_symlink() or not raw.is_dir():
        raise ValueError(f"недопустимый каталог графа: {raw}")
    resolved = raw.resolve()
    return resolved, temporal_ledger.graph_identity_hash(resolved)


def _run_to_dict(run: proactive.TriggerRun, graph_id: str) -> dict[str, object]:
    return {
        "graph_id": graph_id,
        "trigger_kind": run.trigger_kind,
        "shadow_only": run.shadow_only,
        "admitted": [dataclasses.asdict(it) for it in run.admitted],
        "suppressed_count": run.suppressed_count,
        "suppressed_by_reason": run.suppressed_by_reason,
    }


def main(argv: list[str] | None = None) -> int:
    harden_umask()
    ap = _build_parser()
    # Parse --help first (without requiring CHAROITE_ROOT), then enforce data root door for real execution.
    if argv is None:
        argv = sys.argv[1:]
    if any(flag in argv for flag in ("-h", "--help")):
        ap.parse_args(argv)
        return 0
    root = name_data_root_or_exit(__file__)
    args = ap.parse_args(argv)

    try:
        gdir, gid = resolve_graph_context(args.graph)
    except (ValueError, OSError) as exc:
        print(f"proactive_shadow: {exc}", file=sys.stderr)
        return 2

    if args.command == "patterns":
        try:
            existing = patterns.read_patterns_file(gdir)
            proj = graphs.open_projection(gdir, sync=True, min_sync_interval_s=5.0)
            detected = patterns.detect_patterns(
                proj,
                min_sources=args.min_sources,
                min_span_days=args.min_span_days,
                existing=existing,
                include_dismissed=bool(args.include_dismissed),
            )
        except (ValueError, OSError) as exc:
            print(f"proactive_shadow: {exc}", file=sys.stderr)
            return 2
        payload = {
            "graph_id": gid,
            "min_sources": args.min_sources,
            "min_span_days": args.min_span_days,
            "include_dismissed": bool(args.include_dismissed),
            "read_only": True,
            "patterns": [dataclasses.asdict(p) for p in detected],
        }
        if args.json:
            print(json.dumps(payload, ensure_ascii=False))
        else:
            print(f"[patterns · read-only] найдено: {len(detected)} (граф {gid[:8]})")
            for p in detected:
                print(
                    f"- [{p.pattern_id}] ({p.kind}, {p.review_status}, sources={len(p.sources)}) "
                    f"{p.label}"
                )
        return 0

    try:
        ops = proactive_ops.open_ops_store(root / "data")
    except (ValueError, OSError) as exc:
        print(f"proactive_shadow: {exc}", file=sys.stderr)
        return 2

    if args.command == "feedback":
        try:
            rec = ops.record_feedback(
                graph_id=gid,
                item_key=args.item_key,
                signal=args.signal,
                snooze_hours=args.snooze_hours,
            )
        except (ValueError, OSError) as exc:
            print(f"proactive_shadow: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(rec, ensure_ascii=False))
        else:
            print(f"Записан сигнал {rec['signal']} для {rec['item_key']} (граф {gid[:8]})")
        return 0

    if args.command == "metrics":
        try:
            rep = ops.metrics(gid, days=args.days)
        except (ValueError, OSError) as exc:
            print(f"proactive_shadow: {exc}", file=sys.stderr)
            return 2
        if args.json:
            print(json.dumps(rep, ensure_ascii=False))
        else:
            print(
                f"Метрики ({rep['days']} дн., граф {gid[:8]}): shadow={rep['shadow_events']}, "
                f"would_deliver={rep['would_deliver']}, delivered={rep['delivered']}, "
                f"useful={rep['useful']}, noise={rep['noise']}, snoozed={rep['snoozed']}, "
                f"usefulness_rate={rep['usefulness_rate']}, noise_rate={rep['noise_rate']}"
            )
        return 0

    proj = graphs.open_projection(gdir, sync=True, min_sync_interval_s=5.0)
    profile = owner_profile.read_owner_profile(gdir)
    if profile.errors:
        print(
            f"proactive_shadow: owner profile ignored ({'; '.join(profile.errors)})",
            file=sys.stderr,
        )
    shadow_only = not bool(args.deliver)

    if args.command == "curiosity":
        conflicts: list[temporal_ledger.DecisionConflict] = []
        try:
            if nli.is_available():
                conflicts = temporal_ledger.find_decision_conflicts(
                    proj, contradict_scorer=nli.contradict_prob,
                )
        except Exception as exc:  # noqa: BLE001 — optional NLI never blocks shadow Curiosity Loop
            print(f"proactive_shadow: nli conflicts skipped ({type(exc).__name__})", file=sys.stderr)
            conflicts = []
        run = proactive.curiosity_questions(
            proj,
            graph_id=gid,
            ops=ops,
            profile=profile,
            conflicts=conflicts,
            stale_days=args.stale_days,
            max_questions=args.max_questions,
            shadow_only=shadow_only,
        )
    elif args.trigger == "morning":
        run = proactive.run_morning_console(
            proj, graph_id=gid, ops=ops, profile=profile, shadow_only=shadow_only,
        )
    elif args.trigger == "pre-meeting":
        run = proactive.run_pre_meeting_brief(
            proj,
            graph_id=gid,
            ops=ops,
            profile=profile,
            meeting_title=args.title,
            participants=args.participants,
            shadow_only=shadow_only,
        )
    else:
        run = proactive.run_post_stop_debrief(
            proj,
            graph_id=gid,
            ops=ops,
            meeting_rel=args.meeting_rel,
            profile=profile,
            shadow_only=shadow_only,
        )

    payload = _run_to_dict(run, gid)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        mode = "shadow" if run.shadow_only else "delivered"
        print(f"[{run.trigger_kind} · {mode}] допущено: {len(run.admitted)}, подавлено: {run.suppressed_count}")
        for it in run.admitted:
            print(f"- [{it.item_key}] ({it.salience:.2f}) {it.prompt} ({it.source_rel})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
