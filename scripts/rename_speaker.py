#!/usr/bin/env python3
"""Переименовать или слить спикеров встречи из UI или терминала (№1209).

Меняет метки спикеров одним проходом (поддерживает обмен А ↔ Б и слияние
дорожек) в стенограмме (`transcripts/<stem>.md`), строке участников минуток
(`<stem>_minutes.md`), архивной папке (`Стенограмма.md`, `Минутки.md`,
`meeting.meta.json` без вызова LLM), копии в «Документация/Стенограммы встреч»
и признаке `names_pending` статуса встречи.

Защита ручных правок:
- `transcript_sha256` в `.live.json` НЕ обновляется, поэтому последующее
  «Пересобрать результат» не затрёт введённые имена повторной диаризацией;
- `minutes_sha256` обновляется, если до правки минутки были машинными, чтобы
  «Пересобрать результат» мог пересобрать их с новыми именами;
- версия до правки сохраняется в `.prev/`.

Примеры:
    .venv/bin/python scripts/rename_speaker.py 2026-08-03_1130 --list-json
    .venv/bin/python scripts/rename_speaker.py 2026-08-03_1130 --map "Собеседник 1=Иван Петров" --plan-json
    .venv/bin/python scripts/rename_speaker.py 2026-08-03_1130 --map "Собеседник 1=Иван Петров" --yes
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import pathlib
import re
import sys

# Код и данные — разные корни: CHAROITE_ROOT переносит ДАННЫЕ, а `src/`
# всегда лежит рядом с этим файлом. См. src/charoite_paths.py.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
import channel_labels  # noqa: E402
import charoite_paths  # noqa: E402
from charoite_paths import resolve_root  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
import debrief_pipeline  # noqa: E402
import file_locks  # noqa: E402
import graphs  # noqa: E402
import live_sidecar  # noqa: E402
import meeting_archive  # noqa: E402
from meeting_processing import MeetingStatusStore  # noqa: E402
import meeting_stamp  # noqa: E402
import name_fixes  # noqa: E402
import rebuild_transcript  # noqa: E402
import review_bridge  # noqa: E402
import transcript  # noqa: E402
from config_loader import load_user_or_example  # noqa: E402

LOCK_WAIT = 10.0
STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{4}(?:\d{2}(?:-\d+)?)?")


def _root() -> pathlib.Path:
    """Resolve the data root at call time: configuration may change after import."""
    return resolve_root(__file__)


def _transcripts_dir(cfg: dict) -> pathlib.Path:
    raw = os.environ.get("SUFLER_TRANSCRIPTS_DIR")
    if raw:
        return pathlib.Path(raw).expanduser()
    return _root() / cfg["log"]["transcripts_dir"]


def _recordings_dir(cfg: dict) -> pathlib.Path:
    raw = os.environ.get("SUFLER_RECORDINGS_DIR")
    if raw:
        return pathlib.Path(raw).expanduser()
    return _root() / (cfg.get("log", {}) or {}).get("recordings_dir", "recordings")


def _resolve_graph(cfg: dict, explicit: str | None) -> pathlib.Path | None:
    if explicit:
        return pathlib.Path(explicit).expanduser()
    return graphs.graph_dir(cfg)


def resolve_transcript(
    target: str,
    tdir: pathlib.Path,
    graph: pathlib.Path | None,
) -> tuple[pathlib.Path, str]:
    """Найти каноническую стенограмму и ключ графа по штампу или пути внутри `tdir`."""
    raw = target.strip()
    if not raw:
        raise SystemExit("пустая цель встречи")
    if not tdir.is_dir():
        raise SystemExit(f"каталог стенограмм не найден: {tdir}")
    tdir_real = tdir.resolve()

    # Явный путь к .md файлу внутри transcripts/ (использует macOS UI по snapshot.transcriptPath).
    cand = pathlib.Path(raw).expanduser()
    if raw.endswith(".md") or os.sep in raw or (os.altsep and os.altsep in raw):
        if cand.is_symlink():
            raise SystemExit(f"симлинк стенограммы отклонён: {cand.name}")
        if not cand.is_file():
            raise SystemExit(f"стенограмма не найдена: {cand}")
        if cand.resolve().parent != tdir_real:
            raise SystemExit("стенограмма должна находиться в каталоге transcripts/ текущего корня")
        if meeting_stamp.stamp_of(cand.stem) is None:
            raise SystemExit(f"файл не похож на главную стенограмму встречи: {cand.name}")
        key = meeting_stamp.graph_key(tdir, cand.stem, graph)
        return cand, key

    m = STAMP_RE.match(raw)
    if not m:
        raise SystemExit(f"это не штамп встречи: {raw!r} — нужен вид 2026-08-03_1130")
    stamp = m.group(0)
    minute = meeting_stamp.minute_of(stamp)
    mains = [
        p for p in sorted(tdir.glob(f"{minute}*.md"))
        if not p.is_symlink()
        and (s := meeting_stamp.stamp_of(p.stem)) is not None
        and meeting_stamp.minute_of(s) == minute
    ]
    if not mains:
        raise SystemExit(f"стенограмма для {stamp} не найдена в {tdir}")

    if stamp != minute:
        exact = [p for p in mains if meeting_stamp.stamp_of(p.stem) == stamp]
        if not exact:
            # После наката темы посекундный штамп мог переехать в `.live.json` (`stamp`).
            exact = [
                p for p in mains
                if live_sidecar.claims(p.with_name(p.name + ".live.json"), stamp)
            ]
        if not exact:
            raise SystemExit(f"стенограмма для {stamp} не найдена в {tdir}")
        live = exact[0]
        return live, meeting_stamp.graph_key(tdir, live.stem, graph)

    by_key: dict[str, pathlib.Path] = {}
    for p in mains:
        k = meeting_stamp.graph_key(tdir, p.stem, graph)
        by_key.setdefault(k, p)
    if len(by_key) > 1:
        raise SystemExit(
            f"в минуте {stamp} несколько встреч ({', '.join(sorted(by_key))}) — укажите штамп с секундами"
        )
    live = by_key.get(stamp) or next(iter(by_key.values()))
    return live, meeting_stamp.graph_key(tdir, live.stem, graph)


def _busy_reason(live: pathlib.Path, cfg: dict, *, check_lock: bool = True) -> str | None:
    """Причина отказа, если встреча прямо сейчас записывается или обрабатывается."""
    status = MeetingStatusStore(_root()).read_status(live)
    state = status.get("state")
    if state == "processing":
        return "встреча сейчас обрабатывается — дождитесь окончания"
    if check_lock:
        pid = rebuild_transcript.running_elsewhere(live, quiet=True)
        if pid is not None:
            return f"пересборка этой встречи уже идёт (pid {pid}) — дождитесь окончания"
    rec_dir = _recordings_dir(cfg)
    if rec_dir.is_dir():
        stamps = {
            s for s in (
                live_sidecar.meeting_key(live),
                meeting_stamp.stamp_of(live.stem),
            )
            if s
        }
        for s in stamps:
            for p in meeting_stamp.files_with_stamp(rec_dir, s):
                if meeting_stamp.recording_unfinished(p.name):
                    return "идёт запись этой встречи — дождитесь остановки"
    return None


def _speaker_inventory(text: str) -> list[dict]:
    """Спикеры стенограммы в порядке первого появления с числом реплик."""
    counts: dict[str, int] = {}
    order: list[str] = []
    for block in transcript.parse_blocks(text):
        spk = block["speaker"]
        if spk not in counts:
            counts[spk] = 0
            order.append(spk)
        counts[spk] += 1
    return [
        {
            "name": spk,
            "utterances": counts[spk],
            "is_neutral": channel_labels.is_neutral_label(spk),
        }
        for spk in order
    ]


def _parse_map_args(raw_maps: list[str]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for spec in raw_maps:
        old, sep, new = spec.partition("=")
        if not sep:
            raise SystemExit(f"неверный формат --map {spec!r} — ожидается «Старое=Новое»")
        pairs.append((old.strip(), new.strip()))
    return pairs


def _snap_list(path: pathlib.Path) -> list[int] | None:
    snap = safe_write.stat_snapshot(path)
    return list(snap) if snap is not None else None


def _plan_token(
    root: pathlib.Path,
    graph: pathlib.Path | None,
    live: pathlib.Path,
    mapping: dict[str, str],
    mpath: pathlib.Path,
) -> str:
    payload = {
        "root": str(root.resolve()),
        "graph": str(graph.resolve()) if graph is not None else "",
        "live": live.name,
        "mapping": sorted(mapping.items()),
        "live_snap": _snap_list(live),
        "minutes_snap": _snap_list(mpath),
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _existing_archive_folder(graph: pathlib.Path | None, key: str) -> pathlib.Path | None:
    if graph is None or not graph.is_dir():
        return None
    folders = meeting_archive._folders_for(graph, key)
    return folders[0] if folders else None


def _stale_artifacts(
    live: pathlib.Path,
    graph: pathlib.Path | None,
    key: str,
    *,
    folder: pathlib.Path | None = None,
) -> list[str]:
    """Какие производные встречи останутся со старыми именами до пересборки."""
    stale: list[str] = []
    has_debrief = debrief_pipeline.binding_path(live).is_file() or (
        folder is not None and (folder / "Разбор.md").is_file()
    )
    if has_debrief:
        stale.append("debrief")
    if folder is not None and (folder / "Саммари.md").is_file():
        stale.append("summary")
    if graph is not None and graph.is_dir():
        note = meeting_stamp.find_note(graph, key, live.parent)
        if note is not None and note.is_file():
            stale.append("graph_note")
    return stale


def _format_plan_text(
    live: pathlib.Path,
    mapping: dict[str, str],
    counts: dict[str, int],
    warnings: list[str],
    stale: list[str],
    has_minutes: bool,
    has_archive: bool,
) -> str:
    lines = [f"Стенограмма: {live.name}"]
    for old, new in mapping.items():
        n = counts.get(old, 0)
        lines.append(f"  {old} → {new} ({n} реплик)")
    touched = ["стенограмма (копия до правки в .prev/)"]
    if has_minutes:
        touched.append("участники минуток")
    if has_archive:
        touched.append("архив встречи (Стенограмма, Минутки, meeting.meta.json)")
    lines.append("Обновится сразу: " + ", ".join(touched) + ".")
    if warnings:
        lines.append("")
        for w in warnings:
            lines.append(f"! {w}")
    if stale:
        rebuildable = [
            {"summary": "Саммари", "graph_note": "заметка графа"}[k]
            for k in stale if k in ("summary", "graph_note")
        ]
        if rebuildable:
            lines.append("")
            lines.append(
                f"Останутся со старыми именами до «Пересобрать результат»: {', '.join(rebuildable)}."
            )
        if "debrief" in stale:
            lines.append("")
            lines.append("Разбор относится к версии стенограммы до правки имён.")
    return "\n".join(lines)


def _compute_plan(
    live: pathlib.Path,
    key: str,
    graph: pathlib.Path | None,
    pairs: list[tuple[str, str]],
    cfg: dict,
    *,
    check_lock: bool = True,
    render_text: bool = True,
) -> tuple[dict, pathlib.Path | None]:
    """Внутренний расчёт плана без лишних сканов архива и лишнего рендера текста."""
    busy = _busy_reason(live, cfg, check_lock=check_lock)
    if busy:
        raise SystemExit(busy)
    try:
        speech = live.read_text(encoding="utf-8")
    except UnicodeDecodeError as e:
        raise SystemExit(f"{live.name} не в UTF-8 ({e.reason})") from None
    except OSError as e:
        raise SystemExit(f"не удалось прочитать {live.name}: {e.strerror or type(e).__name__}") from None

    inventory = _speaker_inventory(speech)
    counts = {item["name"]: item["utterances"] for item in inventory}
    headers = set(counts)
    mp = name_fixes.plan_manual(pairs, headers, name_fixes.guard_for(cfg))
    if mp.dropped:
        raise SystemExit("отклонено:\n" + "\n".join(f"- {d}" for d in mp.dropped))
    if not mp.mapping:
        raise SystemExit("нет применимых замен спикеров")

    mpath = review_bridge.minutes_path(live)
    folder = _existing_archive_folder(graph, key)
    stale = _stale_artifacts(live, graph, key, folder=folder)
    token = _plan_token(_root(), graph, live, mp.mapping, mpath)
    text = (
        _format_plan_text(
            live,
            mp.mapping,
            counts,
            mp.warnings,
            stale,
            has_minutes=mpath.is_file(),
            has_archive=folder is not None,
        )
        if render_text
        else ""
    )
    return {
        "token": token,
        "text": text,
        "mapping": mp.mapping,
        "counts": {k: counts[k] for k in mp.mapping},
        "merges": [[src, dst] for src, dst in mp.merges],
        "warnings": mp.warnings,
        "stale_artifacts": stale,
    }, folder


def build_plan(
    live: pathlib.Path,
    key: str,
    graph: pathlib.Path | None,
    pairs: list[tuple[str, str]],
    cfg: dict,
    *,
    check_lock: bool = True,
) -> dict:
    """Построить и проверить план ручного переименования без записи на диск."""
    plan_data, _folder = _compute_plan(
        live, key, graph, pairs, cfg, check_lock=check_lock, render_text=True
    )
    return plan_data


def apply_plan(
    live: pathlib.Path,
    key: str,
    graph: pathlib.Path | None,
    pairs: list[tuple[str, str]],
    cfg: dict,
    *,
    expected_plan: str | None = None,
) -> dict:
    """Применить переименование спикеров под замками встречи и графа."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(rebuild_transcript.hold_meeting_lock(live, strict=True))
        except rebuild_transcript.RunningElsewhere as e:
            raise SystemExit(f"нельзя переименовать: {e} — дождитесь окончания") from None
        except OSError as e:
            raise SystemExit(f"замок встречи недоступен: {e.strerror or type(e).__name__}") from None

        if graph is not None and graph.is_dir():
            try:
                taken = stack.enter_context(file_locks.graph_locks([graph], LOCK_WAIT))
            except OSError as e:
                raise SystemExit(f"замок графа не взять: {e.strerror or type(e).__name__}") from None
            if not taken:
                raise SystemExit("граф занят разбором встречи или ночной задачей — повторите позже")

        current, folder = _compute_plan(
            live, key, graph, pairs, cfg, check_lock=False, render_text=False
        )
        if expected_plan is not None and current["token"] != expected_plan:
            raise SystemExit(
                "файлы встречи изменились после построения плана — откройте диалог и повторите"
            )

        mpath = review_bridge.minutes_path(live)
        if mpath.is_symlink():
            raise SystemExit(f"{mpath.name}: символическая ссылка — переименование отклонено")

        mapping: dict[str, str] = current["mapping"]
        try:
            heads = name_fixes.restamp_transcript_manual(live, mapping)
        except review_bridge.LostRace as e:
            raise SystemExit(str(e)) from None
        except UnicodeDecodeError as e:
            raise SystemExit(f"{live.name} не в UTF-8 ({e.reason})") from None
        except OSError as e:
            raise SystemExit(f"не удалось записать {live.name}: {e.strerror or type(e).__name__}") from None

        warnings = list(current["warnings"])
        minutes_updated = False
        try:
            minutes_updated = name_fixes.restamp_minutes_manual(live, mapping)
        except review_bridge.LostRace as e:
            warnings.append(str(e))
        except UnicodeDecodeError as e:
            warnings.append(f"{mpath.name} не в UTF-8 — участники минуток не обновлены ({e.reason})")
        except OSError as e:
            warnings.append(f"{mpath.name}: участники минуток не обновлены ({e.strerror or type(e).__name__})")

        archive_updated = False
        archived_folder = folder
        if graph is not None and graph.is_dir():
            if folder is not None:
                try:
                    archived = meeting_archive.archive_meeting(
                        graph,
                        live.parent,
                        key,
                        meeting_stamp.title_from_stem(live.stem),
                        files_key=live.stem,
                        mode=meeting_archive.SummaryMode.ADOPT,
                        unhide=False,
                        exclude_debrief=True,
                    )
                    archive_updated = archived is not None
                    if archived is not None:
                        archived_folder = archived.folder
                except Exception as e:  # noqa: BLE001 — стенограмма уже сохранена
                    warnings.append(f"архив встречи не обновился: {e}")

            if archived_folder is not None:
                canon_path = archived_folder / meeting_archive.CANON_NAME
                if canon_path.is_file() and not canon_path.is_symlink():
                    try:
                        canon_text = canon_path.read_text(encoding="utf-8")
                        canon_fixed = name_fixes.rename_participants(
                            canon_text, mapping, exact_items=True
                        )
                        if canon_fixed != canon_text:
                            safe_write.write_text(canon_path, canon_fixed)
                            archive_updated = True
                    except (OSError, UnicodeDecodeError) as e:
                        warnings.append(f"участники в архивных минутках не обновлены: {e}")

            docs_root = graph / meeting_archive.DOCS_DIR
            docs_copy = docs_root / live.name
            if docs_copy.is_file() and not docs_copy.is_symlink():
                try:
                    safe_write.copy_if_changed(live, docs_copy)
                except OSError as e:
                    warnings.append(
                        f"копия в Документации не обновилась: {e.strerror or type(e).__name__}"
                    )

            docs_minutes = docs_root / mpath.name
            if docs_minutes.is_file() and not docs_minutes.is_symlink():
                canon_path = (
                    archived_folder / meeting_archive.CANON_NAME
                    if archived_folder is not None
                    else None
                )
                src_minutes = (
                    canon_path
                    if canon_path is not None and canon_path.is_file() and not canon_path.is_symlink()
                    else mpath
                )
                if src_minutes.is_file() and not src_minutes.is_symlink():
                    try:
                        safe_write.copy_if_changed(src_minutes, docs_minutes)
                    except OSError as e:
                        warnings.append(
                            f"копия минуток в Документации не обновилась: {e.strerror or type(e).__name__}"
                        )

        try:
            MeetingStatusStore(_root()).refresh_names(live)
        except Exception as e:  # noqa: BLE001 — статус вспомогателен
            warnings.append(f"признак имён в статусе не пересчитан: {e}")

    return {
        "mapping": mapping,
        "utterances_updated": heads,
        "minutes_updated": minutes_updated,
        "archive_updated": archive_updated,
        "stale_artifacts": current["stale_artifacts"],
        "warnings": warnings,
    }


def main(argv: list[str] | None = None) -> None:
    charoite_paths.harden_umask()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "target",
        help="штамп встречи (2026-08-03_1130 или с секундами) либо путь к файлу стенограммы в transcripts/",
    )
    ap.add_argument("--graph", help="путь к папке графа (по умолчанию из config.yaml / SUFLER_GRAPH_DIR)")
    ap.add_argument(
        "--list-json",
        action="store_true",
        help="вывести JSON-список спикеров стенограммы и выйти без изменений",
    )
    ap.add_argument(
        "--map",
        dest="maps",
        action="append",
        default=[],
        metavar="OLD=NEW",
        help="замена спикера «Старое=Новое» (можно указывать несколько раз)",
    )
    ap.add_argument(
        "--plan-json",
        action="store_true",
        help="вывести JSON-план с токеном проверки без записи на диск",
    )
    ap.add_argument(
        "--expected-plan",
        help="64-hex токен плана из --plan-json для защиты от гонки перед --yes",
    )
    ap.add_argument(
        "--yes",
        action="store_true",
        help="применить переименование; без него печатается план и ничего не трогается",
    )
    ap.add_argument(
        "--json",
        action="store_true",
        help="вывести итог применения в JSON",
    )
    args = ap.parse_args(argv)

    cfg = load_user_or_example(_root())
    graph = _resolve_graph(cfg, args.graph)
    tdir = _transcripts_dir(cfg)
    live, key = resolve_transcript(args.target, tdir, graph)

    if args.list_json:
        try:
            speech = live.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            raise SystemExit(f"не удалось прочитать {live.name}: {e}") from None
        payload = {
            "transcript": live.name,
            "meeting_key": key,
            "speakers": _speaker_inventory(speech),
            "busy_reason": _busy_reason(live, cfg),
            "has_debrief_binding": debrief_pipeline.binding_path(live).is_file(),
            "owner_name": str((cfg.get("sufler") or {}).get("user_name") or "").strip(),
        }
        print(json.dumps(payload, ensure_ascii=False))
        return

    if not args.maps:
        raise SystemExit("укажите --list-json или хотя бы одну замену --map «Старое=Новое»")
    pairs = _parse_map_args(args.maps)

    if not args.yes:
        plan_data = build_plan(live, key, graph, pairs, cfg)
        if args.plan_json:
            print(json.dumps(plan_data, ensure_ascii=False))
        else:
            print(plan_data["text"])
            print("\nЭто был план. Применить: --yes")
        return

    result = apply_plan(live, key, graph, pairs, cfg, expected_plan=args.expected_plan)
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return
    summary = ", ".join(f"{k} → {v}" for k, v in result["mapping"].items())
    print(f"готово: {summary} (реплик: {result['utterances_updated']})")
    for w in result["warnings"]:
        print(f"предупреждение: {w}")


if __name__ == "__main__":
    main()
