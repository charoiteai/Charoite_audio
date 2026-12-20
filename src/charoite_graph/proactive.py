"""Wave 5 proactive engine: salience/decay, Curiosity Loop (0-3 questions), and shadow triggers.

Reads `GraphProjection` through a single Wave-3/Wave-4-compatible adapter (`normalize_candidate`)
without mutating any Markdown files or auto-confirming facts. All attention-gate decisions and
shadow-mode telemetry are stored in the isolated local `ProactiveOpsStore` outside the vault.

Key invariants:
- `salience` affects ranking and surfacing ONLY; it never modifies fact truth or `status`.
- Silence, timeout, repeated runs, or even `useful` feedback NEVER confirm or close a fact.
- Curiosity Loop returns 0..3 questions (zero is valid and preferred over artificial noise).
- All 3 proactive triggers (`morning_console`, `pre_meeting_brief`, `post_stop_debrief`) default
  to `shadow_only=True`.

Модуль — член пакета `charoite_graph`: импортирует только stdlib и членов пакета.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import dataclasses
import datetime as dt
import hashlib
import math

from charoite_graph import graph_projection, owner_profile, proactive_ops
from charoite_graph.text_norm import fold

DECISION_HALF_LIFE_DAYS = 30.0
OPEN_LOOP_HALF_LIFE_DAYS = 45.0
OPEN_LOOP_FLOOR = 0.25
OWNER_CONFIRMED_BOOST = 0.20
BLOCKER_BOOST = 0.15
DISPUTED_BOOST = 0.12
NOISE_PENALTY = 0.35

DEFAULT_STALE_LOOP_DAYS = 7
MAX_CURIOSITY_QUESTIONS = 3

_ACTIVE_STATUSES: frozenset[str] = frozenset({"active", "open", "disputed"})
_OPEN_LOOP_KINDS: frozenset[str] = frozenset({"open_loop", "blocker"})


@dataclasses.dataclass(frozen=True)
class ProactiveCandidate:
    """Normalized projection candidate (compatible with both Wave 3 and Wave 4 rows)."""
    stable_fact_id: str
    rel: str
    kind: str
    status: str
    origin: str
    owner_confirmed: bool
    text: str
    valid_from: str
    owner: str = ""
    in_archive: bool = False


@dataclasses.dataclass(frozen=True)
class ProactiveItem:
    """One surfaced (or shadow-admitted) proactive item or curiosity question."""
    trigger_kind: str
    item_key: str
    stable_fact_id: str
    category: str
    prompt: str
    source_rel: str
    salience: float
    outcome: str
    reason: str
    shadow_only: bool


@dataclasses.dataclass(frozen=True)
class TriggerRun:
    """Summary of one proactive trigger run (shadow or delivered)."""
    trigger_kind: str
    shadow_only: bool
    admitted: tuple[ProactiveItem, ...]
    suppressed_count: int
    suppressed_by_reason: dict[str, int]


def _canonical_fact_text(text: str) -> str:
    s = (text or "").strip()
    if s.startswith("~~") and s.endswith("~~") and len(s) > 4 and "~~" not in s[2:-2]:
        s = s[2:-2].strip()
    return " ".join(fold(s).split())


def make_stable_fact_key(rel: str, kind: str, text: str, valid_from: str = "") -> str:
    """Deterministic content-addressed fact key matching Wave 4 `owner_ledger.make_fact_id`."""
    clean_rel = (rel or "").strip().replace("\\", "/")
    clean_kind = fold((kind or "").strip())
    norm_text = _canonical_fact_text(text)
    clean_date = (valid_from or "").strip()
    payload = f"{clean_rel}\0{clean_kind}\0{norm_text}\0{clean_date}".encode("utf-8")
    return "f_" + hashlib.sha256(payload).hexdigest()[:16]


def make_item_key(trigger_kind: str, stable_id: str) -> str:
    """Opaque stable operational key (no raw text) for cooldown, snooze, and feedback."""
    tk = fold((trigger_kind or "").strip())
    sid = (stable_id or "").strip()
    payload = f"{tk}\0{sid}".encode("utf-8")
    return "p_" + hashlib.sha256(payload).hexdigest()[:16]


def _row_get(row: Mapping[str, object], key: str, default: object = "") -> object:
    """Read field safely from either a dict or a `sqlite3.Row` (which lacks `.get()`)."""
    if isinstance(row, dict):
        return row.get(key, default)
    keys = row.keys() if hasattr(row, "keys") else ()
    return row[key] if key in keys else default


def normalize_candidate(
    row: Mapping[str, object],
    *,
    default_kind: str = "decision",
) -> ProactiveCandidate:
    """Single compatibility adapter normalizing Wave 3 and Wave 4 projection rows."""
    rel = str(_row_get(row, "rel", "") or "").strip()
    kind = fold(str(_row_get(row, "kind", default_kind) or default_kind).strip())
    text = str(_row_get(row, "text", "") or "").strip()
    valid_from = str(_row_get(row, "valid_from", "") or "").strip()
    eff_status = _row_get(row, "effective_status", None)
    raw_status = _row_get(row, "status", "")
    status = fold(str(eff_status if eff_status not in (None, "") else raw_status).strip())
    origin_raw = _row_get(row, "origin", None)
    origin = fold(str(origin_raw).strip()) if origin_raw not in (None, "") else "unknown"
    owner_confirmed = origin == "owner_confirmed"
    # Always compute the canonical content-addressed key so identity stays 100% stable across Wave 3 -> Wave 4.
    stable_fact_id = make_stable_fact_key(rel, kind, text, valid_from)
    owner = str(_row_get(row, "owner", "") or "").strip()
    in_archive = bool(_row_get(row, "in_archive", False))
    return ProactiveCandidate(
        stable_fact_id=stable_fact_id,
        rel=rel,
        kind=kind,
        status=status,
        origin=origin,
        owner_confirmed=owner_confirmed,
        text=text,
        valid_from=valid_from,
        owner=owner,
        in_archive=in_archive,
    )


def _age_days(valid_from: str, today: dt.date) -> float:
    raw = (valid_from or "").strip()
    if not raw:
        return 14.0
    try:
        d = dt.date.fromisoformat(raw[:10])
    except ValueError:
        return 14.0
    return float(max(0, (today - d).days))


def compute_salience(
    candidate: ProactiveCandidate,
    *,
    now: dt.datetime,
    profile: owner_profile.OwnerProfile | None = None,
    feedback_signal: str = "",
) -> tuple[float, bool]:
    """Compute `(salience, ignored_by_profile)` for ranking/gating without mutating fact truth."""
    if candidate.status not in _ACTIVE_STATUSES or not candidate.text:
        return 0.0, False
    if candidate.origin == "dossier_derived":
        return 0.0, False

    today = now.date()
    age = _age_days(candidate.valid_from, today)
    if candidate.kind in _OPEN_LOOP_KINDS:
        base = max(OPEN_LOOP_FLOOR, math.pow(0.5, age / OPEN_LOOP_HALF_LIFE_DAYS))
    else:
        base = math.pow(0.5, age / DECISION_HALF_LIFE_DAYS)

    boost, is_ignored = owner_profile.profile_boost(candidate.text, candidate.rel, profile)
    if is_ignored:
        return 0.0, True

    score = base + boost
    if candidate.kind == "blocker":
        score += BLOCKER_BOOST
    if candidate.status == "disputed":
        score += DISPUTED_BOOST
    if candidate.owner_confirmed:
        score += OWNER_CONFIRMED_BOOST
    if fold(feedback_signal) == "noise":
        score -= NOISE_PENALTY
    return round(max(0.0, min(1.0, score)), 4), False


def _evaluate_batch(
    ranked: Sequence[tuple[float, bool, str, str, str, str]],
    *,
    trigger_kind: str,
    graph_id: str,
    ops: proactive_ops.ProactiveOpsStore,
    now_utc: dt.datetime,
    shadow_only: bool,
    daily_budget: int,
    cooldown_hours: float,
    min_salience: float,
) -> TriggerRun:
    admitted: list[ProactiveItem] = []
    suppressed_by_reason: dict[str, int] = {}
    suppressed_count = 0
    for salience, is_ignored, stable_id, category, prompt, source_rel in ranked:
        item_key = make_item_key(trigger_kind, stable_id)
        decision = ops.evaluate_and_record(
            graph_id=graph_id,
            trigger_kind=trigger_kind,
            item_key=item_key,
            salience=salience,
            now_utc=now_utc,
            shadow_only=shadow_only,
            daily_budget=daily_budget,
            cooldown_hours=cooldown_hours,
            min_salience=min_salience,
            ignored_by_profile=is_ignored,
        )
        if decision.outcome in ("would_deliver", "delivered"):
            admitted.append(ProactiveItem(
                trigger_kind=trigger_kind,
                item_key=item_key,
                stable_fact_id=stable_id,
                category=category,
                prompt=prompt,
                source_rel=source_rel,
                salience=salience,
                outcome=decision.outcome,
                reason=decision.reason,
                shadow_only=decision.shadow_only,
            ))
        else:
            suppressed_count += 1
            suppressed_by_reason[decision.reason] = suppressed_by_reason.get(decision.reason, 0) + 1
    return TriggerRun(
        trigger_kind=trigger_kind,
        shadow_only=bool(shadow_only),
        admitted=tuple(admitted),
        suppressed_count=suppressed_count,
        suppressed_by_reason=suppressed_by_reason,
    )


def curiosity_questions(
    projection: graph_projection.GraphProjection,
    *,
    graph_id: str,
    ops: proactive_ops.ProactiveOpsStore,
    profile: owner_profile.OwnerProfile | None = None,
    now_utc: dt.datetime | None = None,
    conflicts: Sequence[object] = (),
    merge_candidates: Sequence[str] = (),
    stale_days: int = DEFAULT_STALE_LOOP_DAYS,
    max_questions: int = MAX_CURIOSITY_QUESTIONS,
    shadow_only: bool = True,
    cooldown_hours: float = 48.0,
) -> TriggerRun:
    """Select 0..3 high-signal morning clarification questions; silence NEVER confirms anything.

    Priority:
      1. Stale open loops / blockers older than `stale_days`.
      2. Explicit decision conflicts supplied by `temporal_ledger.find_decision_conflicts`.
      3. Explicit duplicate core names marked by Tier3.
    """
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    budget = max(0, min(MAX_CURIOSITY_QUESTIONS, int(max_questions)))
    if budget == 0:
        return TriggerRun(
            trigger_kind="curiosity_question",
            shadow_only=bool(shadow_only),
            admitted=(),
            suppressed_count=0,
            suppressed_by_reason={},
        )

    fb_map = ops.latest_feedback_map(graph_id)
    today = now.date()
    candidates: list[tuple[int, float, bool, str, str, str, str]] = []

    # 1. Stale open loops & blockers (strictly open/active, excluding dossier-derived summaries)
    for row in projection.open_loops(status="open", include_archive=False, limit=500):
        cand = normalize_candidate(row, default_kind="open_loop")
        if cand.status not in ("open", "active") or cand.origin == "dossier_derived":
            continue
        age = _age_days(cand.valid_from, today)
        if age < max(1, int(stale_days)):
            continue
        ik = make_item_key("curiosity_question", cand.stable_fact_id)
        sig = (fb_map.get(ik) or {}).get("signal", "")
        sal, ignored = compute_salience(cand, now=now, profile=profile, feedback_signal=sig)
        date_txt = cand.valid_from or "давно"
        prompt = f"Открыто с {date_txt}: «{cand.text[:140]}» — закрыть или ещё актуально?"
        candidates.append((1, sal, ignored, cand.stable_fact_id, "stale_open_loop", prompt, cand.rel))

    # 2. Explicit decision conflicts (never fabricated from FTS overlap)
    for item in conflicts:
        old_e = getattr(item, "old_entry", None)
        new_e = getattr(item, "new_entry", None)
        if old_e is None or new_e is None:
            continue
        old_id = make_stable_fact_key(old_e.source, "decision", old_e.text, old_e.valid_from)
        new_id = make_stable_fact_key(new_e.source, "decision", new_e.text, new_e.valid_from)
        pair_id = f"c_{old_id}_{new_id}"
        _, ignored_old = owner_profile.profile_boost(old_e.text, old_e.source, profile)
        _, ignored_new = owner_profile.profile_boost(new_e.text, new_e.source, profile)
        score = min(1.0, max(0.55, float(getattr(item, "score", 0.75))))
        prompt = (
            f"Возможный конфликт решений: «{old_e.text[:90]}» ({old_e.source}) "
            f"↔ «{new_e.text[:90]}» ({new_e.source}) — какое действует?"
        )
        candidates.append((2, round(score, 4), ignored_old or ignored_new, pair_id,
                           "decision_conflict", prompt, old_e.source))

    # 3. Explicit Tier3 duplicate core candidates
    core_prefix = f"{projection.schema.core_folders[0]}/" if projection.schema.core_folders else ""
    for raw_name in merge_candidates:
        name = " ".join((raw_name or "").split())
        if not name:
            continue
        merge_id = "m_" + hashlib.sha256(fold(name).encode("utf-8")).hexdigest()[:16]
        core_rel = f"{core_prefix}{name}.md"
        boost, ignored = owner_profile.profile_boost(name, core_rel, profile)
        sal = round(min(1.0, 0.50 + boost), 4)
        prompt = f"Ядро «{name}» помечено как возможный дубль — свести или оставить отдельно?"
        candidates.append((3, sal, ignored, merge_id, "merge_candidate", prompt, core_rel))

    candidates.sort(key=lambda c: (c[0], -c[1], c[3]))
    ranked = [(c[1], c[2], c[3], c[4], c[5], c[6]) for c in candidates]
    return _evaluate_batch(
        ranked,
        trigger_kind="curiosity_question",
        graph_id=graph_id,
        ops=ops,
        now_utc=now,
        shadow_only=shadow_only,
        daily_budget=budget,
        cooldown_hours=cooldown_hours,
        min_salience=0.25,
    )


def run_morning_console(
    projection: graph_projection.GraphProjection,
    *,
    graph_id: str,
    ops: proactive_ops.ProactiveOpsStore,
    profile: owner_profile.OwnerProfile | None = None,
    now_utc: dt.datetime | None = None,
    shadow_only: bool = True,
    daily_budget: int = 5,
    cooldown_hours: float = 24.0,
) -> TriggerRun:
    """Trigger 1 (Morning Console): highest-salience active obligations and recent decisions."""
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    fb_map = ops.latest_feedback_map(graph_id)
    raw_items: list[tuple[float, bool, str, str, str, str]] = []

    for row in projection.open_loops(status="open", include_archive=False, limit=30):
        cand = normalize_candidate(row, default_kind="open_loop")
        ik = make_item_key("morning_console", cand.stable_fact_id)
        sig = (fb_map.get(ik) or {}).get("signal", "")
        sal, ignored = compute_salience(cand, now=now, profile=profile, feedback_signal=sig)
        if sal > 0.0 or ignored:
            raw_items.append((sal, ignored, cand.stable_fact_id, cand.kind, cand.text, cand.rel))

    for row in projection.decisions(status="active", include_archive=False, limit=25):
        cand = normalize_candidate(row, default_kind="decision")
        ik = make_item_key("morning_console", cand.stable_fact_id)
        sig = (fb_map.get(ik) or {}).get("signal", "")
        sal, ignored = compute_salience(cand, now=now, profile=profile, feedback_signal=sig)
        if sal > 0.0 or ignored:
            raw_items.append((sal, ignored, cand.stable_fact_id, "decision", cand.text, cand.rel))

    raw_items.sort(key=lambda it: (-it[0], it[2]))
    return _evaluate_batch(
        raw_items,
        trigger_kind="morning_console",
        graph_id=graph_id,
        ops=ops,
        now_utc=now,
        shadow_only=shadow_only,
        daily_budget=daily_budget,
        cooldown_hours=cooldown_hours,
        min_salience=0.25,
    )


def run_pre_meeting_brief(
    projection: graph_projection.GraphProjection,
    *,
    graph_id: str,
    ops: proactive_ops.ProactiveOpsStore,
    profile: owner_profile.OwnerProfile | None = None,
    now_utc: dt.datetime | None = None,
    meeting_title: str = "",
    participants: Sequence[str] = (),
    shadow_only: bool = True,
    daily_budget: int = 5,
    cooldown_hours: float = 6.0,
) -> TriggerRun:
    """Trigger 2 (Pre-meeting 15m auto-brief): open loops & decisions matching topic or participants."""
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    topic = " ".join((meeting_title or "").split())
    people = [" ".join((p or "").split()) for p in participants if (p or "").strip()]
    if not topic and not people:
        return TriggerRun("pre_meeting_brief", bool(shadow_only), (), 0, {})

    fb_map = ops.latest_feedback_map(graph_id)
    seen_ids: set[str] = set()
    raw_items: list[tuple[float, bool, str, str, str, str]] = []

    def _collect(rows: Sequence[Mapping[str, object]], default_kind: str, bonus: float) -> None:
        for row in rows:
            cand = normalize_candidate(row, default_kind=default_kind)
            if cand.stable_fact_id in seen_ids:
                continue
            seen_ids.add(cand.stable_fact_id)
            ik = make_item_key("pre_meeting_brief", cand.stable_fact_id)
            sig = (fb_map.get(ik) or {}).get("signal", "")
            sal, ignored = compute_salience(cand, now=now, profile=profile, feedback_signal=sig)
            if sal > 0.0:
                sal = round(min(1.0, sal + bonus), 4)
            if sal > 0.0 or ignored:
                raw_items.append((sal, ignored, cand.stable_fact_id, cand.kind, cand.text, cand.rel))

    if topic:
        _collect(projection.open_loops(topic=topic, status="open", include_archive=False, limit=15), "open_loop", 0.15)
        _collect(projection.decisions(topic=topic, status="active", include_archive=False, limit=15), "decision", 0.10)
    for person in people:
        _collect(projection.open_loops(person=person, status="open", include_archive=False, limit=10), "open_loop", 0.15)

    raw_items.sort(key=lambda it: (-it[0], it[2]))
    return _evaluate_batch(
        raw_items,
        trigger_kind="pre_meeting_brief",
        graph_id=graph_id,
        ops=ops,
        now_utc=now,
        shadow_only=shadow_only,
        daily_budget=daily_budget,
        cooldown_hours=cooldown_hours,
        min_salience=0.25,
    )


def run_post_stop_debrief(
    projection: graph_projection.GraphProjection,
    *,
    graph_id: str,
    ops: proactive_ops.ProactiveOpsStore,
    meeting_rel: str,
    profile: owner_profile.OwnerProfile | None = None,
    now_utc: dt.datetime | None = None,
    shadow_only: bool = True,
    daily_budget: int = 5,
    cooldown_hours: float = 12.0,
) -> TriggerRun:
    """Trigger 3 (Post-Stop debrief): newly extracted decisions and open loops from one meeting."""
    now = now_utc or dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=dt.timezone.utc)
    wanted = (meeting_rel or "").strip()
    if not wanted:
        return TriggerRun("post_stop_debrief", bool(shadow_only), (), 0, {})
    card = projection.node_card(wanted, include_archive=True)
    if card is None:
        return TriggerRun("post_stop_debrief", bool(shadow_only), (), 0, {})

    fb_map = ops.latest_feedback_map(graph_id)
    raw_items: list[tuple[float, bool, str, str, str, str]] = []
    for fact in card.get("facts", ()):
        row = {**fact, "rel": card["rel"]}
        cand = normalize_candidate(row, default_kind=str(fact.get("kind") or "decision"))
        ik = make_item_key("post_stop_debrief", cand.stable_fact_id)
        sig = (fb_map.get(ik) or {}).get("signal", "")
        sal, ignored = compute_salience(cand, now=now, profile=profile, feedback_signal=sig)
        if sal > 0.0 or ignored:
            raw_items.append((sal, ignored, cand.stable_fact_id, cand.kind, cand.text, cand.rel))

    raw_items.sort(key=lambda it: (-it[0], it[2]))
    return _evaluate_batch(
        raw_items,
        trigger_kind="post_stop_debrief",
        graph_id=graph_id,
        ops=ops,
        now_utc=now,
        shadow_only=shadow_only,
        daily_budget=daily_budget,
        cooldown_hours=cooldown_hours,
        min_salience=0.20,
    )


def render_curiosity_markdown(items: Sequence[ProactiveItem]) -> list[str]:
    """Render 0..3 curiosity questions for `_Сегодня.md` (explicitly noting silence confirms nothing)."""
    if not items:
        return []
    out = [
        "## Вопросы к владельцу (Curiosity Loop)",
        "> Пропуск вопроса ничего не подтверждает и не меняет факты в графе.",
    ]
    for it in items:
        out.append(f"- [{it.item_key}] {it.prompt} ({it.source_rel})")
    out.append("")
    return out
