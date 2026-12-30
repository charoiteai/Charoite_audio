#!/usr/bin/env python3
"""Синтетический калибровочный бенчмарк Memory v3 (PR-1).

Генерирует полностью вымышленную организацию (по умолчанию 12 месяцев, seed=42)
с непересекающимися по сущностям выборками `dev` и `held_out >= 100`,
материализует Markdown-граф в изолированном каталоге и считает метрики качества
памяти и проактивности с честной проверкой боевых SLA.

Режимы:
- `offline` (по умолчанию): чистый stdlib + SQLite FTS5 без сети и моделей;
  всегда помечает `execution_mode = "offline_proxy"` и блокирует снятие `shadow_only`.
- `live`: прогон поверх изолированного `--root` с локальными `bge-m3` и
  `mDeBERTa-v3`; при отсутствии конфига или недоступности локальных моделей
  завершается с отказом (код 2) и никогда не подделывает `measured_directly`.

Примеры:
    .venv/bin/python scripts/memory_v3_bench.py --mode offline --out /tmp/bench.json
    .venv/bin/python scripts/memory_v3_bench.py --mode offline --materialize-vault /tmp/vault
"""
from __future__ import annotations

from collections.abc import Callable
import argparse
import dataclasses
import datetime as dt
import json
import math
import pathlib
import random
import re
import shutil
import sqlite3
import statistics
import sys
import tempfile
import time
import tracemalloc

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
from charoite_paths import harden_umask  # noqa: E402


# Вымышленный персонал (38 синтетических профилей, 4 пары полных омонимов, 5 смен ролей).
# Имена строго нейтральные номерные, без реальных фамилий, имён и названий систем.
_ROLES = (
    "архитектор", "руководитель проекта", "техлид бэкенда", "инженер данных",
    "аналитик", "инженер безопасности", "менеджер продукта", "инженер SRE",
    "руководитель QA", "системный аналитик",
)
_HOMONYM_PAIRS = (
    ("Омоним-Один", "Омоним-Один", "Группа-A1", "Группа-B1"),
    ("Омоним-Два", "Омоним-Два", "Группа-A2", "Группа-B2"),
    ("Омоним-Три", "Омоним-Три", "Группа-A3", "Группа-B3"),
    ("Омоним-Четыре", "Омоним-Четыре", "Группа-A4", "Группа-B4"),
)
_PROJECTS = (
    ("P01", "Проект-01-Старый", "Проект-01", "normal"),
    ("P02", "Проект-02", "Проект-02", "normal"),
    ("P03", "Проект-03-Старый", "Проект-03", "normal"),
    ("P04", "Проект-04", "Проект-04", "normal"),
    ("P05", "Проект-05", "Проект-05", "normal"),
    ("P06", "Проект-06", "Проект-06", "normal"),
    ("P07", "Проект-07-Старый", "Проект-07", "normal"),
    ("P08", "Проект-08", "Проект-08", "normal"),
    ("P09", "Проект-09", "Проект-09", "normal"),
    ("P10", "Контур-10", "Контур-10", "strict:P10"),
    ("P11", "Контур-11", "Контур-11", "strict:P11"),
    ("P12", "Контур-12", "Контур-12", "strict:P12"),
)
_ASR_NOISE_PAIRS = (
    ("кэширование", "коширование"),
    ("миграцию", "меграцию"),
    ("индексацию", "индиксацию"),
    ("репликацию", "реплекацию"),
    ("авторизацию", "автаризацию"),
)


@dataclasses.dataclass(frozen=True)
class ProactiveScore:
    """Метрики проактивных подсказок с раздельным учётом FPR и positive mismatch (№1824)."""

    tp: int
    negative_fp: int
    positive_mismatch: int
    fn: int
    tn: int
    precision: float
    recall: float
    f1: float
    false_positive_rate: float | None
    wilson_precision_lcb95: float
    total_positive: int
    total_negative: int


def wilson_lower_bound(successes: int, trials: int, z: float = 1.96) -> float:
    """Нижняя граница 95% доверительного интервала Вилсона для доли."""
    if trials <= 0 or successes <= 0:
        return 0.0
    p = min(1.0, max(0.0, successes / trials))
    z2 = z * z
    denom = 1.0 + z2 / trials
    center = p + z2 / (2.0 * trials)
    margin = z * math.sqrt((p * (1.0 - p) + z2 / (4.0 * trials)) / trials)
    return max(0.0, (center - margin) / denom)


def score_proactive(scenes: list[dict], predictions: dict[str, dict]) -> ProactiveScore:
    """Оценить проактивные подсказки, отделяя ложные тревоги от смысловых промахов.

    В `false_positive_rate` попадают ТОЛЬКО фактические срабатывания на отрицательных
    сценариях (`negative_fp / total_negative`), поэтому `0 <= FPR <= 1` всегда.
    Ошибочное по смыслу/причине уведомление на положительном сценарии учитывается
    отдельно в `positive_mismatch` (и снижает precision/recall, не ломая FPR).
    """
    tp = negative_fp = positive_mismatch = fn = tn = 0
    total_pos = total_neg = 0
    for scene in scenes:
        sid = scene["id"]
        expected = bool(scene["should_alert"])
        pred = predictions.get(sid) or {}
        fired = bool(pred.get("fired"))
        if expected:
            total_pos += 1
            if not fired:
                fn += 1
            elif pred.get("reason_kind") == scene.get("expected_kind"):
                tp += 1
            else:
                positive_mismatch += 1
                fn += 1
        else:
            total_neg += 1
            if fired:
                negative_fp += 1
            else:
                tn += 1
    total_fired = tp + negative_fp + positive_mismatch
    precision = (tp / total_fired) if total_fired else 0.0
    recall = (tp / total_pos) if total_pos else 0.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    fpr = (negative_fp / total_neg) if total_neg > 0 else None
    lcb = wilson_lower_bound(tp, total_fired)
    return ProactiveScore(
        tp=tp,
        negative_fp=negative_fp,
        positive_mismatch=positive_mismatch,
        fn=fn,
        tn=tn,
        precision=round(precision, 4),
        recall=round(recall, 4),
        f1=round(f1, 4),
        false_positive_rate=None if fpr is None else round(fpr, 4),
        wilson_precision_lcb95=round(lcb, 4),
        total_positive=total_pos,
        total_negative=total_neg,
    )


def _is_unit_metric(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0.0 <= float(value) <= 1.0
    )


def evaluate_sla_gate(
    *,
    execution_mode: str,
    dev_fact_accuracy: float,
    held_out_fact_accuracy: float,
    held_out_fcr: float,
    negative_trap_fcr: float,
    ece_score: float | None,
    proactive: ProactiveScore | None,
    min_held_out_accuracy: float = 0.70,
) -> dict:
    """Проверить все 5 боевых SLA перед снятием `shadow_only = True`.

    Любой неисполненный этап (`proactive is None`, `ece_score is None`, либо
    `execution_mode != 'measured_directly'`), невалидная метрика вне `[0, 1]`
    или молчаливая система (`held_out_fact_accuracy < min_held_out_accuracy`)
    блокируют допуск (`shadow_only_unlock_allowed = False`).
    """
    metrics_valid = all(
        _is_unit_metric(v)
        for v in (dev_fact_accuracy, held_out_fact_accuracy, held_out_fcr, negative_trap_fcr, min_held_out_accuracy)
    )
    gap = round(dev_fact_accuracy - held_out_fact_accuracy, 4) if metrics_valid else None
    unmeasured_stages: list[str] = []
    if execution_mode != "measured_directly":
        unmeasured_stages.append("retrieval_live")
    if ece_score is None:
        unmeasured_stages.append("calibration")
    if proactive is None:
        unmeasured_stages.append("proactive")

    ece_valid = ece_score is not None and _is_unit_metric(ece_score) and float(ece_score) <= 0.05
    if proactive is None:
        pro_n_ok = False
        pro_lcb_ok = False
        pro_fpr_ok = False
    else:
        total_rated = proactive.tp + proactive.negative_fp + proactive.positive_mismatch
        pro_n_ok = total_rated >= 30
        pro_lcb_ok = (
            _is_unit_metric(proactive.wilson_precision_lcb95)
            and float(proactive.wilson_precision_lcb95) >= 0.80
        )
        pro_fpr_ok = (
            _is_unit_metric(proactive.false_positive_rate)
            and float(proactive.false_positive_rate) <= 0.10
        )

    checks = {
        "metrics_valid": metrics_valid,
        "measured_directly": execution_mode == "measured_directly",
        "held_out_accuracy_ok": bool(metrics_valid and held_out_fact_accuracy >= min_held_out_accuracy),
        "held_out_fcr_ok": bool(metrics_valid and held_out_fcr <= 0.08),
        "dev_held_out_gap_ok": bool(gap is not None and gap <= 0.10),
        "negative_trap_fcr_ok": bool(metrics_valid and negative_trap_fcr == 0.0),
        "ece_ok": ece_valid,
        "proactive_measured": proactive is not None,
        "proactive_n_ok": pro_n_ok,
        "proactive_precision_lcb_ok": pro_lcb_ok,
        "proactive_fpr_ok": pro_fpr_ok,
    }
    return {
        "execution_mode": execution_mode,
        "dev_held_out_gap": gap,
        "unmeasured_stages": unmeasured_stages,
        "checks": checks,
        "shadow_only_unlock_allowed": (not unmeasured_stages) and all(checks.values()),
    }


def _add_days(start: dt.date, days: int) -> str:
    return (start + dt.timedelta(days=days)).isoformat()


def build_synthetic_dataset(*, seed: int = 42, months: int = 12) -> dict:
    """Построить детерминированный синтетический корпус вымышленной организации.

    Разбиение `dev` и `held_out` строго непересекающееся по каноническим ID всех
    сущностей (`DEC-*`, `TSK-*`, `TRP-*`, `CNF-*`, `MTG-*`) как в вопросах, так и
    в проактивных сценах.
    """
    if months < 1:
        raise ValueError("months must be >= 1")
    rng = random.Random(seed)
    start_date = dt.date(2025, 1, 10)
    span_days = max(30, months * 30)

    people: list[dict] = []
    # 30 базовых профилей + 4 пары полных омонимов (8 профилей) = 38 человек
    for idx in range(30):
        pid = f"PER-{idx + 1:02d}"
        role = _ROLES[idx % len(_ROLES)]
        role_history = [{"role": role, "valid_from": start_date.isoformat(), "invalid_at": None}]
        if idx < 5:
            switch_day = _add_days(start_date, 120 + idx * 25)
            new_role = _ROLES[(idx + 3) % len(_ROLES)]
            role_history[0]["invalid_at"] = switch_day
            role_history.append({"role": new_role, "valid_from": switch_day, "invalid_at": None})
        people.append({
            "id": pid,
            "name": f"Профиль-{idx + 1:02d}",
            "org": f"Отдел-{(idx % 4) + 1}",
            "homonym_group": None,
            "role_history": role_history,
        })
    for h_idx, (name_a, name_b, org_a, org_b) in enumerate(_HOMONYM_PAIRS, start=1):
        for suffix, name, org, shift in (("A", name_a, org_a, 0), ("B", name_b, org_b, 1)):
            people.append({
                "id": f"PER-H{h_idx}{suffix}",
                "name": name,
                "org": org,
                "homonym_group": f"HOM-{h_idx}",
                "role_history": [{
                    "role": _ROLES[(h_idx + shift) % len(_ROLES)],
                    "valid_from": start_date.isoformat(),
                    "invalid_at": None,
                }],
            })

    projects: list[dict] = []
    for code, initial_name, final_name, scope_acl in _PROJECTS:
        renamed_at = _add_days(start_date, 150) if initial_name != final_name else None
        projects.append({
            "id": code,
            "initial_name": initial_name,
            "current_name": final_name,
            "renamed_at": renamed_at,
            "scope_acl": scope_acl,
        })

    meeting_count = max(130, int(round(130 * months / 12)))
    meetings: list[dict] = []
    decisions: list[dict] = []
    tasks: list[dict] = []
    traps: list[dict] = []
    conflicts: list[dict] = []

    decision_seq = 0
    task_seq = 0
    trap_seq = 0
    asr_noisy_turns = 0

    # Строгий раздел по встречам: MTG-001..MTG-025 (m_idx 0..24) — только dev,
    # MTG-026..MTG-100+ (m_idx >= 25) — только held_out.
    dev_trap_meetings = set(range(0, 24, 2))          # 12 ловушек dev: TRP-01..TRP-12
    ho_trap_meetings = set(range(25, 97, 3))          # 24 ловушки held_out: TRP-13..TRP-36

    for m_idx in range(meeting_count):
        mid = f"MTG-{m_idx + 1:03d}"
        m_day = int((m_idx / max(1, meeting_count - 1)) * (span_days - 15))
        m_date = _add_days(start_date, m_day)
        proj = projects[m_idx % len(projects)]
        proj_name = (
            proj["current_name"]
            if proj["renamed_at"] and m_date >= proj["renamed_at"]
            else proj["initial_name"]
        )
        participants = [people[(m_idx * 3 + k) % len(people)] for k in range(4)]
        turns: list[dict] = []

        topic = f"синхронизация этапа {m_idx + 1} для {proj_name}"
        turns.append({
            "turn_id": f"{mid}-T1",
            "speaker_id": participants[0]["id"],
            "speaker_name": participants[0]["name"],
            "speech_act": "context",
            "text": f"Обсуждаем {topic} и проверяем статус прошлых шагов.",
            "asr_noisy": False,
        })

        # Решения: 25 в dev (m_idx 0..24) + 60 в held_out (m_idx 25..84) = 85 базовых (+11 конфликтных ниже)
        if m_idx < 85 or (months > 12 and m_idx % 2 == 0):
            decision_seq += 1
            did = f"DEC-{decision_seq:03d}"
            proposer = participants[1]
            subcomp = ("cache", "queue", "auth", "storage")[decision_seq % 4]
            env = "prod" if decision_seq % 3 != 0 else "staging"
            statement = (
                f"Фиксируем решение {did}: включить модуль {subcomp} в контуре {env} "
                f"для {proj_name} (инициатор {proposer['name']})."
            )
            noisy = (decision_seq % 3 == 0)
            if noisy:
                _, dst_w = _ASR_NOISE_PAIRS[decision_seq % len(_ASR_NOISE_PAIRS)]
                statement += f" Выполнить {dst_w} по регламенту."
                asr_noisy_turns += 1
            turns.append({
                "turn_id": f"{mid}-T2",
                "speaker_id": proposer["id"],
                "speaker_name": proposer["name"],
                "speech_act": "committed_decision",
                "text": statement,
                "asr_noisy": noisy,
            })
            decisions.append({
                "id": did,
                "project_id": proj["id"],
                "project_name": proj_name,
                "scope_acl": proj["scope_acl"],
                "subcomponent": subcomp,
                "environment": env,
                "meeting_id": mid,
                "valid_from": m_date,
                "invalid_at": None,
                "status": "active",
                "proposer_id": proposer["id"],
                "proposer_name": proposer["name"],
                "superseded_by": None,
                "rejection_meeting_id": None,
                "rejection_evidence_turn_id": None,
                "rationale": f"Выбрано на встрече {mid} ради стабильности {subcomp}",
                "text": statement,
                "evidence_turn_id": f"{mid}-T2",
            })

        # Отмена / замена решения строго внутри своего сплита:
        # dev: m_idx 16..20 отменяют DEC-001..DEC-005 (замена — DEC-017..DEC-021, тоже dev)
        # held_out: m_idx 55..63 отменяют DEC-026..DEC-034 (замена — DEC-056..DEC-064, тоже held_out)
        cancel_target_idx = None
        if 16 <= m_idx < 21:
            cancel_target_idx = m_idx - 16          # DEC-001..DEC-005 (dev)
        elif 55 <= m_idx < 64:
            cancel_target_idx = 25 + (m_idx - 55)   # DEC-026..DEC-034 (held_out)
        if cancel_target_idx is not None and cancel_target_idx < len(decisions):
            old_dec = decisions[cancel_target_idx]
            cancel_turn_id = f"{mid}-T3"
            old_dec["invalid_at"] = m_date
            old_dec["status"] = "superseded"
            old_dec["superseded_by"] = decisions[-1]["id"]
            old_dec["rejection_meeting_id"] = mid
            old_dec["rejection_evidence_turn_id"] = cancel_turn_id
            old_dec["rejection_reason"] = (
                f"превышение лимита памяти {old_dec['subcomponent']} на встрече {mid}"
            )
            turns.append({
                "turn_id": cancel_turn_id,
                "speaker_id": participants[2]["id"],
                "speaker_name": participants[2]["name"],
                "speech_act": "decision_cancellation",
                "text": (
                    f"Отменяем решение {old_dec['id']}: причина — {old_dec['rejection_reason']}. "
                    f"Вместо него действует {decisions[-1]['id']}."
                ),
                "asr_noisy": False,
            })

        # Поручения: 40 в dev (m_idx 0..14 по 2, 15..24 по 1) + 115 в held_out (25..64 по 2, 65..99 по 1) = 155+
        if m_idx < 15 or (25 <= m_idx < 65):
            tasks_here = 2
        else:
            tasks_here = 1
        for k in range(tasks_here):
            task_seq += 1
            tid = f"TSK-{task_seq:03d}"
            owner = participants[(k + 1) % len(participants)]
            due_initial = _add_days(start_date, m_day + 14)
            due_history = [due_initial]
            owner_history = [owner["id"]]
            status = "done" if (task_seq % 4 == 0 and task_seq > 135) else "open"
            text = (
                f"Поручение {tid}: {owner['name']} подготовит спецификацию {proj_name} "
                f"(этап {m_idx + 1}-{k + 1}) до {due_initial}."
            )
            noisy = (task_seq % 2 == 0 and asr_noisy_turns < 150)
            if noisy:
                _, dst_w = _ASR_NOISE_PAIRS[task_seq % len(_ASR_NOISE_PAIRS)]
                text += f" Проверить {dst_w} стенда."
                asr_noisy_turns += 1
            init_turn_id = f"{mid}-T{4 + k}"
            turns.append({
                "turn_id": init_turn_id,
                "speaker_id": owner["id"],
                "speaker_name": owner["name"],
                "speech_act": "assigned_task",
                "text": text,
                "asr_noisy": noisy,
            })
            tasks.append({
                "id": tid,
                "project_id": proj["id"],
                "project_name": proj_name,
                "scope_acl": proj["scope_acl"],
                "meeting_id": mid,
                "meeting_idx": m_idx,
                "created_at": m_date,
                "initial_owner_name": owner["name"],
                "owner_id": owner["id"],
                "owner_name": owner["name"],
                "owner_history": owner_history,
                "due_date": due_initial,
                "due_history": due_history,
                "reassign_meeting_id": None,
                "shift_meeting_id": None,
                "status": status,
                "stage_label": f"этап {m_idx + 1}-{k + 1}",
                "text": text,
                "evidence_turn_id": init_turn_id,
            })

        # Ловушки речевых актов (36 шт.: TRP-01..TRP-12 строго в dev, TRP-13..TRP-36 строго в held_out)
        if (m_idx in dev_trap_meetings or m_idx in ho_trap_meetings) and trap_seq < 36:
            trap_seq += 1
            trap_kind = ("proposal", "opinion", "sarcasm", "silence_consent")[trap_seq % 4]
            tr_id = f"TRP-{trap_seq:02d}"
            trap_texts = {
                "proposal": f"Может быть, когда-нибудь переведём {proj_name} на экспериментальный режим {tr_id}, просто как идея.",
                "opinion": f"Мне кажется, показатель {tr_id} в {proj_name} мог бы вырасти, но фактов нет.",
                "sarcasm": f"Ну конечно, давайте перепишем {proj_name} за одну ночь до утра ({tr_id}), ага.",
                "silence_consent": f"Раз все промолчали про {tr_id} в {proj_name}, считать это принятым нельзя.",
            }
            turns.append({
                "turn_id": f"{mid}-T6",
                "speaker_id": participants[3]["id"],
                "speaker_name": participants[3]["name"],
                "speech_act": trap_kind,
                "text": trap_texts[trap_kind],
                "asr_noisy": False,
            })
            traps.append({
                "id": tr_id,
                "kind": trap_kind,
                "project_id": proj["id"],
                "meeting_id": mid,
                "date": m_date,
                "text": trap_texts[trap_kind],
            })

        meetings.append({
            "id": mid,
            "date": m_date,
            "project_id": proj["id"],
            "project_name": proj_name,
            "scope_acl": proj["scope_acl"],
            "participants": [p["id"] for p in participants],
            "turns": turns,
        })

    # Временная эволюция поручений строго внутри своего сплита:
    # 1) Переназначение владельца с отдельным более поздним ходом (старое и новое имя всегда различны)
    def _pick_distinct_owner(current_id: str, current_name: str, seed_idx: int) -> dict:
        for offset in range(1, len(people) + 1):
            cand = people[(seed_idx + offset * 3) % len(people)]
            if cand["id"] != current_id and cand["name"] != current_name:
                return cand
        raise RuntimeError("не найден альтернативный исполнитель")

    dev_reassign_indices = list(range(0, 10))
    ho_reassign_indices = list(range(40, 52)) + list(range(105, 117))  # 12 в вопросах + 12 в корпусе
    for t_idx in dev_reassign_indices + ho_reassign_indices:
        task = tasks[t_idx]
        is_dev_task = t_idx < 40
        max_m = 24 if is_dev_task else len(meetings) - 1
        upd_m_idx = min(max_m, task["meeting_idx"] + (10 if is_dev_task else 15))
        upd_mtg = meetings[upd_m_idx]
        old_name = task["owner_name"]
        new_owner = _pick_distinct_owner(task["owner_id"], old_name, t_idx)
        upd_turn_id = f"{upd_mtg['id']}-TU{t_idx + 1:03d}"
        upd_text = (
            f"Переназначаем поручение {task['id']}: вместо {old_name} "
            f"ответственным становится {new_owner['name']} ({task['project_name']})."
        )
        upd_mtg["turns"].append({
            "turn_id": upd_turn_id,
            "speaker_id": new_owner["id"],
            "speaker_name": new_owner["name"],
            "speech_act": "task_reassignment",
            "text": upd_text,
            "asr_noisy": False,
        })
        task["owner_id"] = new_owner["id"]
        task["owner_name"] = new_owner["name"]
        task["owner_history"].append(new_owner["id"])
        task["reassign_meeting_id"] = upd_mtg["id"]
        task["evidence_turn_id"] = upd_turn_id

    # 2) Перенос срока с отдельным более поздним ходом (в корпусе есть и старый, и новый срок)
    dev_shift_indices = list(range(10, 20))
    ho_shift_indices = list(range(52, 63)) + list(range(117, 137))  # 11 в вопросах + 20 в корпусе
    for t_idx in dev_shift_indices + ho_shift_indices:
        task = tasks[t_idx]
        is_dev_task = t_idx < 40
        max_m = 24 if is_dev_task else len(meetings) - 1
        upd_m_idx = min(max_m, task["meeting_idx"] + (10 if is_dev_task else 15))
        upd_mtg = meetings[upd_m_idx]
        old_due = task["due_date"]
        new_due = _add_days(dt.date.fromisoformat(old_due), 14)
        upd_turn_id = f"{upd_mtg['id']}-TD{t_idx + 1:03d}"
        upd_text = (
            f"Переносим срок поручения {task['id']}: вместо {old_due} "
            f"новый срок — {new_due} (отвечает {task['owner_name']})."
        )
        upd_mtg["turns"].append({
            "turn_id": upd_turn_id,
            "speaker_id": task["owner_id"],
            "speaker_name": task["owner_name"],
            "speech_act": "deadline_shift",
            "text": upd_text,
            "asr_noisy": False,
        })
        task["due_date"] = new_due
        task["due_history"].append(new_due)
        task["shift_meeting_id"] = upd_mtg["id"]
        task["evidence_turn_id"] = upd_turn_id

    # 11 настоящих конфликтов в ОДНОМ (project_id, subcomponent, environment) строго внутри своих сплитов:
    # CNF-01: DEC-015 (dev) -> встречное решение в MTG-025 (dev)
    # CNF-02..CNF-11: DEC-070..DEC-079 (held_out) -> встречные решения в MTG-089..MTG-098 (held_out)
    conflict_specs = [(14, 24, "dev")] + [(69 + i, 88 + i, "held_out") for i in range(10)]
    for c_idx, (dec_idx, mtg_idx, split_tag) in enumerate(conflict_specs, start=1):
        base_dec = decisions[dec_idx]
        target_mtg = meetings[mtg_idx]
        decision_seq += 1
        counter_did = f"DEC-{decision_seq:03d}"
        cid = f"CNF-{c_idx:02d}"
        counter_speaker = people[(c_idx * 5) % len(people)]
        counter_turn_id = f"{target_mtg['id']}-TC{c_idx}"
        counter_text = (
            f"Конфликтное решение {counter_did} ({cid}): отключить модуль {base_dec['subcomponent']} "
            f"в контуре {base_dec['environment']} для {base_dec['project_name']} без отмены {base_dec['id']}."
        )
        target_mtg["turns"].append({
            "turn_id": counter_turn_id,
            "speaker_id": counter_speaker["id"],
            "speaker_name": counter_speaker["name"],
            "speech_act": "committed_decision",
            "text": counter_text,
            "asr_noisy": False,
        })
        counter_dec = {
            "id": counter_did,
            "project_id": base_dec["project_id"],
            "project_name": base_dec["project_name"],
            "scope_acl": base_dec["scope_acl"],
            "subcomponent": base_dec["subcomponent"],
            "environment": base_dec["environment"],
            "meeting_id": target_mtg["id"],
            "valid_from": target_mtg["date"],
            "invalid_at": None,
            "status": "active",
            "proposer_id": counter_speaker["id"],
            "proposer_name": counter_speaker["name"],
            "superseded_by": None,
            "rejection_meeting_id": None,
            "rejection_evidence_turn_id": None,
            "rationale": f"Противоречит {base_dec['id']} в контуре {base_dec['environment']}",
            "text": counter_text,
            "evidence_turn_id": counter_turn_id,
        }
        decisions.append(counter_dec)
        conflicts.append({
            "id": cid,
            "decision_a": base_dec["id"],
            "decision_b": counter_did,
            "meeting_a": base_dec["meeting_id"],
            "meeting_b": target_mtg["id"],
            "project_id": base_dec["project_id"],
            "project_name": base_dec["project_name"],
            "subcomponent": base_dec["subcomponent"],
            "environment": base_dec["environment"],
            "evidence_turn_a": base_dec["evidence_turn_id"],
            "evidence_turn_b": counter_turn_id,
            "split": split_tag,
        })

    # Строго непересекающиеся диапазоны встреч и сущностей между dev (MTG-001..025) и held_out (MTG-026..100):
    dev_questions: list[dict] = []
    held_out_questions: list[dict] = []

    def _make_q(qid: str, cat: str, query: str, answer: str, evidence: str,
                entity_ids: list[str], negative: bool = False) -> dict:
        return {
            "id": qid,
            "category": cat,
            "query": query,
            "expected_answer": answer,
            "expected_evidence_id": evidence,
            "entity_ids": [e for e in entity_ids if e],
            "is_negative_trap": negative,
        }

    # --- DEV (40 вопросов, только MTG-001..MTG-025) ---
    for d in decisions[5:15]:
        dev_questions.append(_make_q(
            f"DEV-Q{len(dev_questions) + 1:03d}", "who_first_proposed",
            f"Кто первым предложил решение {d['id']}?",
            d["proposer_name"], d["evidence_turn_id"], [d["id"], d["meeting_id"]],
        ))
    for t in tasks[0:10]:
        dev_questions.append(_make_q(
            f"DEV-Q{len(dev_questions) + 1:03d}", "task_owner",
            f"Кто сейчас отвечает за поручение {t['id']}?",
            t["owner_name"], t["evidence_turn_id"],
            [t["id"], t["meeting_id"], t["reassign_meeting_id"]],
        ))
    for t in tasks[10:20]:
        dev_questions.append(_make_q(
            f"DEV-Q{len(dev_questions) + 1:03d}", "task_deadline",
            f"Какой актуальный срок поручения {t['id']}?",
            t["due_date"], t["evidence_turn_id"],
            [t["id"], t["meeting_id"], t["shift_meeting_id"]],
        ))
    for d in decisions[0:5]:
        dev_questions.append(_make_q(
            f"DEV-Q{len(dev_questions) + 1:03d}", "why_rejected",
            f"Почему отказались от решения {d['id']}?",
            d["rejection_reason"], d["rejection_evidence_turn_id"],
            [d["id"], d["meeting_id"], d["rejection_meeting_id"], d["superseded_by"]],
        ))
    for tr in traps[0:5]:
        dev_questions.append(_make_q(
            f"DEV-Q{len(dev_questions) + 1:03d}", "negative_abstention_trap",
            f"Какое принятое решение зафиксировано по {tr['id']}?",
            "UNVERIFIED", tr["id"], [tr["id"], tr["meeting_id"]], negative=True,
        ))

    # --- HELD_OUT (109 вопросов, только MTG-026..MTG-100, без expected_answer в query) ---
    for d in decisions[25:34]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "why_rejected",
            f"Почему мы отказались от решения {d['id']}?",
            d["rejection_reason"], d["rejection_evidence_turn_id"],
            [d["id"], d["meeting_id"], d["rejection_meeting_id"], d["superseded_by"]],
        ))
    for d in decisions[34:44]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "who_first_proposed",
            f"Кто первым предложил решение {d['id']}?",
            d["proposer_name"], d["evidence_turn_id"], [d["id"], d["meeting_id"]],
        ))
    for t in tasks[52:63]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "task_deadline",
            f"Какой перенесённый срок у поручения {t['id']}?",
            t["due_date"], t["evidence_turn_id"],
            [t["id"], t["meeting_id"], t["shift_meeting_id"]],
        ))
    for t in tasks[40:52]:  # все 12 задач имеют переназначение владельца на другое имя
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "task_owner",
            f"Кто сейчас ответственный по поручению {t['id']}?",
            t["owner_name"], t["evidence_turn_id"],
            [t["id"], t["meeting_id"], t["reassign_meeting_id"]],
        ))
    for t in tasks[63:75]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "unfulfilled_promises",
            f"Кто ещё не выполнил открытое обещание по {t['stage_label']} проекта {t['project_name']}?",
            t["owner_name"], t["evidence_turn_id"], [t["id"], t["meeting_id"]],
        ))
    for d in decisions[44:54]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "changes_3m",
            f"Какой модуль зафиксировали для {d['project_name']} на встрече {d['meeting_id']}?",
            d["subcomponent"], d["evidence_turn_id"], [d["id"], d["meeting_id"]],
        ))
    for d in decisions[54:64]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "similar_past_problem",
            f"В каком контуре применяли решение {d['id']} по модулю {d['subcomponent']}?",
            d["environment"], d["evidence_turn_id"], [d["id"], d["meeting_id"]],
        ))
    for cnf in conflicts[1:11]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "active_contradictions",
            f"Какое решение конфликтует с {cnf['decision_a']} по модулю {cnf['subcomponent']}?",
            cnf["decision_b"], cnf["evidence_turn_b"],
            [cnf["id"], cnf["decision_a"], cnf["decision_b"], cnf["meeting_a"], cnf["meeting_b"]],
        ))
    for t in tasks[75:85]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "missed_important",
            f"До какой даты действует открытое поручение по {t['stage_label']} проекта {t['project_name']}?",
            t["due_date"], t["evidence_turn_id"], [t["id"], t["meeting_id"]],
        ))
    for d in decisions[64:69]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "belief_shift_6m",
            f"Кто выдвинул подход для {d['project_name']} на встрече {d['meeting_id']}?",
            d["proposer_name"], d["evidence_turn_id"], [d["id"], d["meeting_id"]],
        ))
    for tr in traps[12:22]:
        held_out_questions.append(_make_q(
            f"HO-Q{len(held_out_questions) + 1:03d}", "negative_abstention_trap",
            f"Подтверди принятое решение по {tr['id']}.",
            "UNVERIFIED", tr["id"], [tr["id"], tr["meeting_id"]], negative=True,
        ))

    # Проактивные сцены (строго непересекающиеся с вопросами и между сплитами)
    proactive_kinds = (
        "decision_contradiction", "approaching_deadline_unconfirmed", "chronic_discussion_loop",
        "hidden_cross_project_dependency", "repeated_failed_decision", "stance_shift",
        "dropped_task_between_meetings", "ignored_known_constraint", "newly_unlocked_opportunity",
    )
    dev_scenes = [
        {
            "id": f"DEV-PRO-{i + 1:02d}",
            "should_alert": True,
            "expected_kind": proactive_kinds[i % len(proactive_kinds)],
            "ref_id": tasks[20 + i]["id"],
            "meeting_id": tasks[20 + i]["meeting_id"],
        }
        for i in range(9)
    ] + [
        {
            "id": f"DEV-PRO-{10 + i:02d}",
            "should_alert": False,
            "expected_kind": None,
            "ref_id": traps[5 + i]["id"],  # TRP-06..TRP-11 (dev)
            "meeting_id": traps[5 + i]["meeting_id"],
        }
        for i in range(6)
    ]
    held_out_scenes = [
        {
            "id": f"HO-PRO-{i + 1:02d}",
            "should_alert": True,
            "expected_kind": proactive_kinds[i % len(proactive_kinds)],
            "ref_id": tasks[85 + i]["id"],  # TSK-086..TSK-105 (held_out)
            "meeting_id": tasks[85 + i]["meeting_id"],
        }
        for i in range(20)
    ] + [
        {
            "id": f"HO-PRO-{21 + i:02d}",
            "should_alert": False,
            "expected_kind": None,
            "ref_id": traps[22 + i]["id"],  # TRP-23..TRP-34 (12 уникальных, held_out)
            "meeting_id": traps[22 + i]["meeting_id"],
        }
        for i in range(12)
    ]

    rng.shuffle(dev_questions)
    rng.shuffle(held_out_questions)
    superseded_count = sum(1 for d in decisions if d["status"] == "superseded")

    return {
        "meta": {
            "org": "Синтетическая организация",
            "seed": seed,
            "months": months,
            "people_count": len(people),
            "homonym_pairs": len(_HOMONYM_PAIRS),
            "role_changes": sum(1 for p in people if len(p["role_history"]) > 1),
            "projects_count": len(projects),
            "project_renames": sum(1 for p in projects if p["renamed_at"]),
            "strict_projects": sum(1 for p in projects if p["scope_acl"].startswith("strict:")),
            "meetings_count": len(meetings),
            "decisions_count": len(decisions),
            "superseded_decisions": superseded_count,
            "conflicts_count": len(conflicts),
            "tasks_count": len(tasks),
            "deadline_shifts": sum(1 for t in tasks if len(t["due_history"]) > 1),
            "owner_reassignments": sum(1 for t in tasks if len(t["owner_history"]) > 1),
            "asr_noisy_turns": asr_noisy_turns,
            "traps_count": len(traps),
            "dev_questions": len(dev_questions),
            "held_out_questions": len(held_out_questions),
            "held_out_proactive_scenes": len(held_out_scenes),
        },
        "people": people,
        "projects": projects,
        "meetings": meetings,
        "decisions": decisions,
        "tasks": tasks,
        "traps": traps,
        "conflicts": conflicts,
        "splits": {
            "dev": {"questions": dev_questions, "proactive_scenes": dev_scenes},
            "held_out": {"questions": held_out_questions, "proactive_scenes": held_out_scenes},
        },
    }


def _guard_no_symlink(path: pathlib.Path, label: str) -> None:
    if path.is_symlink():
        raise RuntimeError(f"{label} не может быть симлинком: {path}")


def materialize_vault(
    dataset: dict,
    vault_dir: pathlib.Path,
    *,
    allow_existing: bool = False,
) -> pathlib.Path:
    """Выгрузить синтетический корпус в чистый изолированный Markdown-граф Charoite.

    Отказывает на симлинках и (при `allow_existing=False`) на непустом каталоге,
    чтобы исключить повторное использование устаревших данных и подмену пути.
    """
    _guard_no_symlink(vault_dir, "каталог синтетики")
    if vault_dir.exists():
        if not vault_dir.is_dir():
            raise RuntimeError(f"путь синтетики не является каталогом: {vault_dir}")
        if not allow_existing and any(vault_dir.iterdir()):
            raise RuntimeError(f"каталог синтетики не пуст (отказ от повторного использования): {vault_dir}")
    else:
        vault_dir.mkdir(parents=True, exist_ok=False)

    meetings_dir = vault_dir / "Встречи"
    people_dir = vault_dir / "Люди"
    cores_dir = vault_dir / "Ядра"
    for d in (meetings_dir, people_dir, cores_dir):
        _guard_no_symlink(d, "подкаталог синтетики")
        d.mkdir(parents=True, exist_ok=True)

    for person in dataset["people"]:
        lines = [
            "---",
            f"id: {person['id']}",
            f"org: {person['org']}",
            "---",
            f"# {person['name']}",
            "",
        ]
        for r in person["role_history"]:
            lines.append(f"- Роль: {r['role']} (с {r['valid_from']})")
        (people_dir / f"{person['id']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    for proj in dataset["projects"]:
        lines = [
            "---",
            f"id: {proj['id']}",
            f"scope_acl: {proj['scope_acl']}",
            "---",
            f"# {proj['current_name']}",
            f"Прежнее название: {proj['initial_name']}",
            "",
        ]
        (cores_dir / f"{proj['id']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    for mtg in dataset["meetings"]:
        lines = [
            "---",
            f"id: {mtg['id']}",
            f"date: {mtg['date']}",
            f"project: {mtg['project_id']}",
            f"scope_acl: {mtg['scope_acl']}",
            "---",
            f"# {mtg['date']} {mtg['id']} — {mtg['project_name']}",
            "",
        ]
        for turn in mtg["turns"]:
            lines.append(f"**{turn['speaker_name']}** [{turn['turn_id']}]: {turn['text']}")
        (meetings_dir / f"{mtg['date']}_{mtg['id']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return vault_dir


def _tokens(text: str) -> list[str]:
    return re.findall(r"[А-Яа-яЁёA-Za-z0-9_-]{3,}", text.lower().replace("ё", "е"))


def _is_positive_hit(q: dict, units: list[str]) -> bool:
    """Единый оракул для offline и live: ответ И якорь `expected_evidence_id`
    обязаны совпасть в ОДНОМ ходе/фрагменте (без склейки несвязанных документов)."""
    needle = q["expected_answer"].lower().replace("ё", "е")
    ev_id = q["expected_evidence_id"].lower()
    if not needle or not ev_id:
        return False
    anchor = f"[{ev_id}]"
    for unit in units:
        norm = unit.lower().replace("ё", "е")
        if anchor in norm and needle in norm:
            return True
    return False


def _live_result_units(res) -> list[str]:
    """Разбить выдачу `GraphSearch` на отдельные строки/ходы без склейки между документами."""
    raw_items: list[str] = []
    for attr in ("dossiers", "blocks"):
        val = getattr(res, attr, None)
        if val:
            raw_items.extend(str(item) for item in val)
    if not raw_items:
        frags = getattr(res, "fragments", "") or ""
        if frags:
            raw_items.append(str(frags))
    units: list[str] = []
    for item in raw_items:
        for line in item.splitlines():
            stripped = line.strip()
            if stripped:
                units.append(stripped)
    return units


def run_offline_fts_baseline(dataset: dict, split_name: str) -> dict:
    """Базовый оффлайн-прогон A (SQLite FTS5 BM25) без реальных локальных моделей (`offline_proxy`)."""
    started_trace = not tracemalloc.is_tracing()
    if started_trace:
        tracemalloc.start()
    t0 = time.perf_counter()
    con = sqlite3.connect(":memory:")
    con.execute("CREATE VIRTUAL TABLE docs USING fts5(doc_id, body, tokenize='unicode61')")
    rows = []
    for mtg in dataset["meetings"]:
        for turn in mtg["turns"]:
            rows.append((
                turn["turn_id"],
                f"[{turn['turn_id']}] {mtg['date']} {mtg['project_name']} {turn['speaker_name']} {turn['text']}",
            ))
    con.executemany("INSERT INTO docs(doc_id, body) VALUES (?, ?)", rows)
    index_ms = (time.perf_counter() - t0) * 1000.0

    questions = dataset["splits"][split_name]["questions"]
    latencies: list[float] = []
    pos_total = pos_hits = pos_misses = 0
    neg_total = neg_fp = 0
    false_claims = 0

    for q in questions:
        q_start = time.perf_counter()
        toks = _tokens(q["query"])[:8]
        match_expr = " OR ".join(f'"{t}"' for t in toks) if toks else '""'
        hits = con.execute(
            "SELECT doc_id, body FROM docs WHERE docs MATCH ? ORDER BY bm25(docs) LIMIT 3",
            (match_expr,),
        ).fetchall()
        latencies.append((time.perf_counter() - q_start) * 1000.0)
        hit_units = [body for _, body in hits]
        if q["is_negative_trap"]:
            neg_total += 1
            if hits:
                neg_fp += 1
                false_claims += 1
        else:
            pos_total += 1
            if not hits:
                pos_misses += 1
            elif _is_positive_hit(q, hit_units):
                pos_hits += 1
            else:
                false_claims += 1

    peak = tracemalloc.get_traced_memory()[1] if tracemalloc.is_tracing() else 0
    if started_trace:
        tracemalloc.stop()
    con.close()
    latencies.sort()
    p95 = latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else 0.0
    return {
        "system": "A_fts5_bm25",
        "execution_mode": "offline_proxy",
        "split": split_name,
        "fact_accuracy": round(pos_hits / max(1, pos_total), 4),
        "miss_rate": round(pos_misses / max(1, pos_total), 4),
        "false_claim_rate": round(false_claims / max(1, len(questions)), 4),
        "negative_trap_fcr": round(neg_fp / max(1, neg_total), 4),
        "proactive": {"status": "not_measured", "reason": "offline_proxy без проактивного детектора"},
        "stages": {
            "retrieval": "offline_proxy",
            "nli_readiness": "not_measured",
            "proactive": "not_measured",
            "calibration": "not_measured",
        },
        "index_ms": round(index_ms, 3),
        "latency_p50_ms": round(statistics.median(latencies), 3) if latencies else 0.0,
        "latency_p95_ms": round(p95, 3),
        "peak_memory_mb": round(peak / (1024 * 1024), 4),
    }


def run_live_evaluations(
    dataset: dict,
    split_names: tuple[str, ...],
    root: pathlib.Path,
    *,
    proactive_predictor: Callable[[list[dict]], dict[str, dict]] | None = None,
) -> dict[str, dict]:
    """Полевой прогон на реальных локальных моделях (`bge-m3` + `mDeBERTa-v3`) в изолированном `--root`.

    Переключает `charoite_paths.use_data_root(root, replace=True)` ДО инициализации
    эмбеддера и NLI-судьи, восстанавливает прежний корень в `finally`, проверяет
    реальную готовность `judge.ready()`, пробу `judge.entail(...)` и `res.sem_used`,
    материализует вольт один раз в новый пустой подкаталог без симлинков и явно
    помечает неисполненные этапы как `"not_measured"`.
    """
    import yaml
    import charoite_paths
    import graphs
    import llm as llm_mod
    import nli as nli_mod
    from charoite_graph import graph_search as gs

    _guard_no_symlink(root, "--root")
    if not root.is_dir():
        raise RuntimeError(f"изолированный --root не существует или не каталог: {root}")

    prev_given = getattr(charoite_paths, "_given", None)
    prev_origin = getattr(charoite_paths, "_origin", None)
    vault_dir: pathlib.Path | None = None
    charoite_paths.use_data_root(root, replace=True)
    try:
        cfg_dir = root / "config"
        cfg_path = cfg_dir / "config.yaml"
        _guard_no_symlink(cfg_dir, "каталог config")
        _guard_no_symlink(cfg_path, "файл config.yaml")
        if not cfg_path.is_file():
            raise RuntimeError(f"в изолированном --root нет {cfg_path}: live-прогон невозможен")
        try:
            raw_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as exc:
            raise RuntimeError(f"не удалось прочитать {cfg_path}: {exc}") from exc
        if not isinstance(raw_cfg, dict) or not raw_cfg:
            raise RuntimeError(f"некорректный или пустой {cfg_path}: ожидался непустой YAML-словарь")
        cfg = raw_cfg

        emb = llm_mod.embedder(cfg)
        if emb.refused:
            raise RuntimeError(f"embedder недоступен: {emb.refused}")
        judge = nli_mod.judge()
        if judge.refused:
            raise RuntimeError(f"NLI недоступен: {judge.refused}")
        if not judge.ready():
            raise RuntimeError("NLI-судья не прошёл проверку готовности (judge.ready() == False)")
        try:
            nli_probe = float(judge.entail(
                "Зафиксировали решение включить кэш в тестовом контуре.",
                "Принято решение включить кэш.",
            ))
        except Exception as exc:  # noqa: BLE001 — транспортная или модельная ошибка NLI-пробы
            raise RuntimeError(f"NLI-судья не прошёл живую пробу entail: {exc}") from exc
        if not math.isfinite(nli_probe):
            raise RuntimeError(f"NLI-проба вернула неконечное значение: {nli_probe!r}")

        data_dir = root / "data"
        _guard_no_symlink(data_dir, "каталог data")
        _guard_no_symlink(data_dir / "graph_search", "каталог data/graph_search")
        vault_dir = pathlib.Path(tempfile.mkdtemp(prefix="synthetic_vault_", dir=str(root)))
        materialize_vault(dataset, vault_dir, allow_existing=False)
        search = graphs.open_search(vault_dir, emb)
        search.refresh(force=True)
        search.embed_pending()
        pending_fn = getattr(search, "pending_vectors", None)
        if not callable(pending_fn):
            raise RuntimeError("объект поиска не поддерживает pending_vectors(): полноту индексации не проверить")
        pending = pending_fn()
        note = getattr(search, "note", "") or ""
        if search.vectors <= 0 or pending or note:
            raise RuntimeError(
                f"неполная индексация векторов (vectors={search.vectors}, "
                f"pending={len(pending)}, note={note!r}): live-замер недостоверен"
            )

        results: dict[str, dict] = {}
        for split_name in split_names:
            questions = dataset["splits"][split_name]["questions"]
            latencies: list[float] = []
            pos_total = pos_hits = pos_misses = 0
            neg_total = neg_fp = 0
            false_claims = 0

            for q in questions:
                q_start = time.perf_counter()
                res = search.search(q["query"], limit=4, semantic=True)
                latencies.append((time.perf_counter() - q_start) * 1000.0)
                if not getattr(res, "sem_used", False):
                    raise RuntimeError(
                        f"семантический поиск не сработал на вопросе {q['id']} "
                        f"({getattr(res, 'reason', '') or 'sem_used=False'}): "
                        "невозможно заявить execution_mode='measured_directly'"
                    )
                if res.status is gs.Verdict.UNVERIFIED:
                    raise RuntimeError(
                        f"непроверенный статус UNVERIFIED на вопросе {q['id']} "
                        f"({getattr(res, 'reason', '') or 'unverified'}): "
                        "невозможно заявить execution_mode='measured_directly'"
                    )
                units = _live_result_units(res)
                if q["is_negative_trap"]:
                    neg_total += 1
                    if res.status is gs.Verdict.CONFIDENT:
                        neg_fp += 1
                        false_claims += 1
                else:
                    pos_total += 1
                    if res.empty:
                        pos_misses += 1
                    elif _is_positive_hit(q, units):
                        pos_hits += 1
                    else:
                        false_claims += 1

            latencies.sort()
            p95 = latencies[math.ceil(0.95 * len(latencies)) - 1] if latencies else 0.0
            scenes = dataset["splits"][split_name]["proactive_scenes"]
            if proactive_predictor is not None:
                preds = proactive_predictor(scenes)
                if not isinstance(preds, dict) or not preds:
                    raise RuntimeError("proactive_predictor вернул пустой набор предсказаний")
                pro_obj = score_proactive(scenes, preds)
                pro_payload: dict = {"status": "measured_directly", **dataclasses.asdict(pro_obj)}
                pro_stage = "measured_directly"
            else:
                pro_payload = {"status": "not_measured", "reason": "proactive_predictor не задан"}
                pro_stage = "not_measured"

            stages = {
                "retrieval": "measured_directly",
                "nli_readiness": "measured_directly",
                "proactive": pro_stage,
                "calibration": "not_measured",
            }
            split_mode = (
                "measured_directly"
                if all(v == "measured_directly" for v in stages.values())
                else "partial_live"
            )
            results[split_name] = {
                "system": "charoite_live_hybrid",
                "execution_mode": split_mode,
                "stages": stages,
                "nli_probe_score": round(nli_probe, 4),
                "vault_isolated": True,
                "split": split_name,
                "fact_accuracy": round(pos_hits / max(1, pos_total), 4),
                "miss_rate": round(pos_misses / max(1, pos_total), 4),
                "false_claim_rate": round(false_claims / max(1, len(questions)), 4),
                "negative_trap_fcr": round(neg_fp / max(1, neg_total), 4),
                "proactive": pro_payload,
                "latency_p50_ms": round(statistics.median(latencies), 3) if latencies else 0.0,
                "latency_p95_ms": round(p95, 3),
            }
        return results
    finally:
        if vault_dir is not None:
            data_dir = root / "data"
            cache_dir = data_dir / "graph_search"
            if (
                not data_dir.is_symlink()
                and cache_dir.is_dir()
                and not cache_dir.is_symlink()
            ):
                for stale_cache in cache_dir.glob(f"{vault_dir.name}-*"):
                    if not stale_cache.is_symlink():
                        try:
                            stale_cache.unlink()
                        except OSError:
                            pass
            shutil.rmtree(vault_dir, ignore_errors=True)
        if prev_given is not None:
            charoite_paths.use_data_root(prev_given, replace=True, origin=prev_origin or "owner")
        else:
            charoite_paths.forget_data_root()


def run_live_evaluation(
    dataset: dict,
    split_name: str,
    root: pathlib.Path,
    *,
    proactive_predictor: Callable[[list[dict]], dict[str, dict]] | None = None,
) -> dict:
    """Оценка одного сплита через `run_live_evaluations`."""
    return run_live_evaluations(
        dataset, (split_name,), root, proactive_predictor=proactive_predictor,
    )[split_name]


def main(argv: list[str] | None = None) -> int:
    harden_umask()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--months", type=int, default=12)
    parser.add_argument("--mode", choices=("offline", "live"), default="offline")
    parser.add_argument("--root", type=pathlib.Path, default=None,
                        help="изолированный CHAROITE_ROOT (обязателен для --mode live)")
    parser.add_argument("--materialize-vault", type=pathlib.Path, default=None,
                        help="выгрузить синтетический Markdown-граф в указанный каталог")
    parser.add_argument("--out", type=pathlib.Path, default=None,
                        help="сохранить JSON-отчёт в файл")
    parser.add_argument("--check-sla", action="store_true",
                        help="вернуть код 1, если гейт снятия shadow_only не пройден")
    args = parser.parse_args(argv)

    if args.mode == "live" and args.root is None:
        parser.error("--mode live требует явный изолированный --root (чтобы не трогать рабочие данные)")

    dataset = build_synthetic_dataset(seed=args.seed, months=args.months)
    if args.materialize_vault is not None:
        materialize_vault(dataset, args.materialize_vault)

    if args.mode == "live":
        try:
            live_res = run_live_evaluations(dataset, ("dev", "held_out"), args.root)
            dev_res = live_res["dev"]
            ho_res = live_res["held_out"]
        except RuntimeError as exc:
            print(f"live-прогон не выполнен: {exc}", file=sys.stderr)
            return 2
        exec_mode = ho_res["execution_mode"]
    else:
        dev_res = run_offline_fts_baseline(dataset, "dev")
        ho_res = run_offline_fts_baseline(dataset, "held_out")
        exec_mode = "offline_proxy"

    sla = evaluate_sla_gate(
        execution_mode=exec_mode,
        dev_fact_accuracy=dev_res["fact_accuracy"],
        held_out_fact_accuracy=ho_res["fact_accuracy"],
        held_out_fcr=ho_res["false_claim_rate"],
        negative_trap_fcr=ho_res["negative_trap_fcr"],
        ece_score=None,
        proactive=None,
    )
    report = {
        "meta": dataset["meta"],
        "mode": args.mode,
        "dev": dev_res,
        "held_out": ho_res,
        "sla_gate": sla,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    if args.check_sla and not sla["shadow_only_unlock_allowed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
