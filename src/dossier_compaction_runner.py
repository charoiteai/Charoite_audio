"""Opt-in nightly orchestration for Wave 4b threshold dossier compaction.

Keeps local-model synthesis strictly outside the graph lock and acquires the
lock only for the atomic CAS commit via `dossier_compaction.compact_dossier_file`,
which refuses if the dossier changed concurrently on disk.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date
import hashlib
import time

from charoite_graph import dossier, dossier_compaction, safe_write
import dossier_incremental
import live_gate

COMPACT_PREDICT = 1200
LOCK_WAIT = 5 * 60


def compact_dossier_summary(
    theme: str,
    old_entries: Sequence[str],
    prev_archive: Sequence[str],
    *,
    cutoff_date: str,
    required_links: Sequence[str],
    c: dict,
) -> str:
    """Synthesize a concise archival summary for aged chronology bullets via the local model seam."""
    system, prompt = dossier_compaction.build_compaction_prompt(
        theme,
        old_entries,
        prev_archive,
        cutoff_date=cutoff_date,
        required_links=required_links,
    )
    stage_c = dossier_incremental._stage_config(c, len(system), prompt, COMPACT_PREDICT)
    return dossier_incremental.local_complete(
        prompt,
        stage_c,
        system=system,
        temperature=0,
        num_predict=COMPACT_PREDICT,
        think=False,
    ).strip()


def _remaining_budget(budget_s: float | None, started: float, now_s: float) -> float | None:
    if budget_s is None:
        return None
    return max(0.0, budget_s - (now_s - started))


def compact_graph_dossiers(
    g,
    c: dict,
    *,
    root,
    budget_s: float | None,
    started: float,
    graph_snapshot,
    clock=time.monotonic,
    wall_clock=time.time,
) -> tuple[int, int]:
    """Run threshold compaction for qualifying dossiers in one graph after nightly updates."""
    compacted = 0
    refused = 0
    ref_day = date.fromisoformat(g.today)
    backup_dir = g.folder / dossier.BACKUP_DIR / f"{g.stamp}-compact"
    for theme in sorted(g.cl):
        rest = _remaining_budget(budget_s, started, clock())
        if rest is not None and rest <= 0.0:
            break
        gate = {} if rest is None else {"default": rest}
        if not live_gate.night_window_open(root, what="compaction досье", clock=wall_clock, **gate):
            break
        path = g.folder / f"{theme}.md"
        if not path.is_file():
            continue
        snap = safe_write.stat_snapshot(path)
        loaded = g.reads.current(path)
        if loaded.state != "ok":
            continue
        if dossier.revision(loaded.text) or dossier.labeled_body(loaded.text):
            continue
        decision = dossier_compaction.should_compact(loaded.text, today=ref_day)
        if not decision.needed:
            continue
        orig_sha = hashlib.sha256(loaded.text.encode("utf-8")).hexdigest()
        next_ver = dossier_compaction.next_compaction_version(loaded.text)

        try:
            with dossier_incremental.budget_guard(
                lambda: None if (rem := _remaining_budget(budget_s, started, clock())) is None or rem > 0.0 else "бюджет compaction вышел",
                remaining_s=lambda: _remaining_budget(budget_s, started, clock()),
            ):
                summary = compact_dossier_summary(
                    theme,
                    decision.old_entries,
                    decision.prev_archive,
                    cutoff_date=decision.cutoff_date,
                    required_links=decision.required_links,
                    c=c,
                )
        except dossier_incremental.BudgetExhausted:
            break
        except Exception as exc:  # noqa: BLE001
            refused += 1
            print(f"  ⏸ {g.graph.name} · {theme}: compaction отложена ({type(exc).__name__}: {exc})")
            continue

        wait_s = _remaining_budget(budget_s, started, clock())
        lock_wait = live_gate.night_wait_cap(
            LOCK_WAIT if wait_s is None else min(LOCK_WAIT, wait_s),
            now=wall_clock,
        )
        try:
            with graph_snapshot(g.graph, lock_wait) as captured:
                if captured is None:
                    refused += 1
                    print(f"  ⏸ {g.graph.name} · {theme}: compaction пропущена — граф занят")
                    continue
                res = dossier_compaction.compact_dossier_file(
                    path,
                    summary,
                    cutoff_date=decision.cutoff_date,
                    version=next_ver,
                    old_entries=decision.old_entries,
                    backup_dir=backup_dir,
                    expected_snapshot=snap,
                    expected_sha256=orig_sha,
                )
            g.reads.reload(path)
            compacted += 1
            print(
                f"  🗜 {g.graph.name} · {theme}: compaction v{res.version} "
                f"({res.compacted_count} стр., {res.chars_before}→{res.chars_after} симв.)"
            )
        except (dossier_compaction.CompactionRefused, OSError) as exc:
            refused += 1
            print(f"  ⏸ {g.graph.name} · {theme}: compaction отклонена ({exc})")
    return compacted, refused
