#!/usr/bin/env python3
"""Замер решающего гейта (src/decision_gate.py): сколько пустых вызовов модели
он снял бы и сколько настоящих вопросов потерял.

Гейт в каскаде молчит за модель только там, где уверен, поэтому решают две
цифры на каждый порог уверенности τ:

* «снято» — доля реплик без вопроса, которые гейт уверенно отсёк (сэкономленные
  вызовы модели и облака);
* «потеряно» — доля настоящих вопросов, которые он уверенно отсёк бы (ответ,
  которого человек не получит). Цена ошибки несимметрична: потеря вопроса хуже
  лишнего вызова.

Три режима:

    # 1. кандидаты из своих стенограмм — то, что сегодня видит ⚡ (разметить руками)
    .venv/bin/python scripts/gate_bench.py harvest ~/Charoite/transcripts --out gate.jsonl

    # 2. размеченный набор: структурный фильтр против NLI zero-shot / обученной головы
    .venv/bin/python scripts/gate_bench.py eval gate.jsonl --backend structural,nli

    # 3. тень с живых встреч (sufler.decision_gate_shadow: true): исход ⚡ как метка
    .venv/bin/python scripts/gate_bench.py shadow logs/daemon.err.log

Формат размеченного набора — JSONL, строка на реплику:
{"text": "Когда релиз?", "label": "ask"} — label: ask | skip.
В тени метка слабая: отказ модели («вопроса не вижу») считается skip, ответ —
ask. Это не истина, а ровно та цена, которую гейт призван снять.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import pathlib
import re
import statistics
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
import channel_labels  # noqa: E402
import decision_gate as dg  # noqa: E402
import meeting_stamp  # noqa: E402
import nli  # noqa: E402
import question_filter  # noqa: E402
import transcript  # noqa: E402
from charoite_paths import harden_umask  # noqa: E402

DEFAULT_THRESHOLDS = (0.6, 0.7, 0.8, 0.9, 0.95)
BACKENDS = ("structural", "nli", "head")


@dataclasses.dataclass(frozen=True)
class Row:
    """Одна реплика замера: истина, вердикт, уверенность, задержка."""

    gold: str
    label: str
    confidence: float
    ms: float = 0.0


def _share(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


def ece(rows: list[Row], bins: int = 10) -> float | None:
    """Ожидаемая ошибка калибровки: насколько уверенность врёт о точности.

    Для каскада это главное свойство: порог τ имеет смысл, только если «0.9»
    действительно значит «прав девять раз из десяти». Для NLI `confidence` —
    поддержка, не калибровка: ECE там меряет не то.
    """
    if not rows:
        return None
    buckets: dict[int, list[Row]] = {}
    for r in rows:
        # корзина [k/bins, (k+1)/bins); уверенность 1.0 — в последнюю
        buckets.setdefault(min(bins - 1, int(r.confidence * bins)), []).append(r)
    total = 0.0
    for inside in buckets.values():
        acc = sum(r.gold == r.label for r in inside) / len(inside)
        conf = sum(r.confidence for r in inside) / len(inside)
        total += len(inside) / len(rows) * abs(acc - conf)
    return total


def summary(rows: list[Row]) -> dict:
    """Сводка без порога: точность, удержание вопросов, отсев пустого, ECE, задержка."""
    asks = [r for r in rows if r.gold == "ask"]
    skips = [r for r in rows if r.gold == "skip"]
    times = sorted(r.ms for r in rows if r.ms > 0)
    return {
        "n": len(rows),
        "accuracy": _share(sum(r.gold == r.label for r in rows), len(rows)),
        "ask_kept": _share(sum(r.label == "ask" for r in asks), len(asks)),
        "skip_caught": _share(sum(r.label == "skip" for r in skips), len(skips)),
        "ece": ece(rows),
        "p50_ms": statistics.median(times) if times else None,
        # ближайший ранг: 95-й перцентиль из n замеров — ceil(0.95·n)-й по порядку
        "p95_ms": times[math.ceil(0.95 * len(times)) - 1] if times else None,
    }


def sweep(rows: list[Row], thresholds=DEFAULT_THRESHOLDS) -> list[dict]:
    """Каскад по порогам: гейт отсекает, только если уверен в skip не меньше τ.

    Решение гейта, которое что-то меняет в продукте, одно — «отсечь». Уверенный
    «ask» ведёт к тому же вызову модели, что и эскалация, поэтому в долю решений
    он не входит: прежняя колонка «решено сам» считала его вместе с отсечением
    и завышала роль гейта (выходной круг 1 по #651, DS M1).
    """
    asks = sum(r.gold == "ask" for r in rows)
    skips = sum(r.gold == "skip" for r in rows)
    out = []
    for tau in thresholds:
        cut = [r for r in rows if dg.cascade(_verdict(r), tau) == "skip"]
        out.append({
            "tau": tau,
            "cut": _share(len(cut), len(rows)),
            "cut_precision": _share(sum(r.gold == "skip" for r in cut), len(cut)),
            "saved": _share(sum(r.gold == "skip" for r in cut), skips),
            "lost": _share(sum(r.gold == "ask" for r in cut), asks),
        })
    return out


def _clamp_prob(p: float) -> float:
    val = float(p)
    if not math.isfinite(val):
        raise ValueError(f"вероятность должна быть конечным числом, а не {p!r}")
    return min(1.0 - 1e-6, max(1e-6, val))


def _scale_prob(p: float, temperature: float) -> float:
    if not (math.isfinite(temperature) and temperature > 0.0):
        raise ValueError(f"температура калибровки должна быть > 0, а не {temperature!r}")
    cp = _clamp_prob(p)
    logit = math.log(cp / (1.0 - cp)) / temperature
    if logit >= 0.0:
        z = math.exp(-logit)
        return 1.0 / (1.0 + z)
    z = math.exp(logit)
    return z / (1.0 + z)


def apply_temperature(rows: list[Row], temperature: float) -> list[Row]:
    """Перекалибровать уверенность строк скалярной температурой T > 0."""
    return [
        Row(r.gold, r.label, _scale_prob(r.confidence, temperature), r.ms)
        for r in rows
    ]


def calibrate_temperature(rows: list[Row], *, t_min: float = 0.1, t_max: float = 10.0) -> float:
    """Подобрать скалярную температуру T > 0 по минимальному NLL на dev-выборке.

    Уверенность строки трактуется как вероятность верности предсказанного `label`
    (`y = 1`, если `r.gold == r.label`, иначе `0`). Калибровка не меняет метку,
    но исправляет завышенную или заниженную уверенность до порога ECE <= 0.05.
    """
    if not (math.isfinite(t_min) and math.isfinite(t_max) and 0.0 < t_min < t_max):
        raise ValueError(f"некорректный диапазон температур: [{t_min}, {t_max}]")
    if not rows:
        return 1.0
    targets = [1.0 if r.gold == r.label else 0.0 for r in rows]
    logits = [math.log(_clamp_prob(r.confidence) / (1.0 - _clamp_prob(r.confidence))) for r in rows]

    def nll(temp: float) -> float:
        total = 0.0
        for y, lg in zip(targets, logits):
            z = lg / temp
            if z >= 0.0:
                p = 1.0 / (1.0 + math.exp(-z))
            else:
                ez = math.exp(z)
                p = ez / (1.0 + ez)
            p = _clamp_prob(p)
            total -= y * math.log(p) + (1.0 - y) * math.log(1.0 - p)
        return total / len(targets)

    # Грубая логарифмическая сетка + локальное уточнение золотым сечением
    steps = 60
    log_lo, log_hi = math.log(t_min), math.log(t_max)
    grid = [math.exp(log_lo + (log_hi - log_lo) * i / steps) for i in range(steps + 1)]
    best_idx = min(range(len(grid)), key=lambda i: nll(grid[i]))
    lo = grid[max(0, best_idx - 1)]
    hi = grid[min(len(grid) - 1, best_idx + 1)]
    phi = (math.sqrt(5.0) - 1.0) / 2.0
    for _ in range(32):
        c = hi - phi * (hi - lo)
        d = lo + phi * (hi - lo)
        if nll(c) < nll(d):
            hi = d
        else:
            lo = c
    return float(min(t_max, max(t_min, round((lo + hi) / 2.0, 6))))


def _require_unit_bound(value: float, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} должен быть конечным числом в [0, 1], а не {value!r}")
    val = float(value)
    if not (math.isfinite(val) and 0.0 <= val <= 1.0):
        raise ValueError(f"{name} должен быть конечным числом в [0, 1], а не {value!r}")
    return val


def _norm_split_text(text: str) -> str:
    return " ".join(str(text or "").casefold().split())


def _validate_dev_split(dev_path: pathlib.Path, data_path: pathlib.Path,
                        dev_items: list[dict], eval_items: list[dict]) -> str | None:
    """Проверить, что `--dev` и контрольная выборка не совпадают по файлу и текстам."""
    if dev_path.resolve() == data_path.resolve():
        return "--dev не может указывать на тот же файл, что и контрольная выборка"
    dev_texts = {_norm_split_text(i["text"]) for i in dev_items}
    eval_texts = {_norm_split_text(i["text"]) for i in eval_items}
    overlap = dev_texts & eval_texts
    if overlap:
        return (f"--dev и контрольная выборка пересекаются по {len(overlap)} репликам — "
                "out-of-sample проверка SLA недействительна")
    return None


def check_calibration_sla(rows: list[Row], *, max_ece: float = 0.05,
                          max_lost: float = 0.01, tau: float = 0.9,
                          out_of_sample: bool = False) -> dict:
    """Проверить гейт калибровки (ECE <= max_ece, потери <= max_lost и out-of-sample)."""
    bound_ece = _require_unit_bound(max_ece, "max_ece")
    bound_lost = _require_unit_bound(max_lost, "max_lost")
    dg.cascade(None, tau)
    cur_ece = ece(rows)
    point = sweep(rows, (tau,))[0]
    lost = point["lost"]
    ece_ok = cur_ece is not None and cur_ece <= bound_ece
    lost_ok = lost is not None and lost <= bound_lost
    return {
        "ece": cur_ece,
        "max_ece": bound_ece,
        "ece_ok": ece_ok,
        "tau": tau,
        "lost": lost,
        "max_lost": bound_lost,
        "lost_ok": lost_ok,
        "out_of_sample": bool(out_of_sample),
        "passed": bool(ece_ok and lost_ok and out_of_sample),
    }


def _verdict(r: Row) -> dg.Verdict:
    return dg.Verdict(r.label, r.confidence, {}, "bench", r.ms)


def read_labeled(path: pathlib.Path) -> tuple[list[dict], int]:
    """Размеченный JSONL → строки с меткой ask/skip и число пропущенных."""
    rows, skipped = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            # файл правят руками: забытая кавычка — пропущенная строка, а не трассировка (DS M5)
            skipped += 1
            continue
        if isinstance(item, dict) and item.get("label") in dg.LABELS and str(item.get("text") or "").strip():
            rows.append(item)
        else:
            skipped += 1
    return rows, skipped


def structural_row(text: str, gold: str) -> Row:
    """Сегодняшний фильтр ⚡ как бэкенд: детерминирован, уверенность 1.0."""
    label = "ask" if question_filter.is_worth_asking(text) else "skip"
    return Row(gold, label, 1.0)


def shadow_rows(lines) -> tuple[dict[str, list[Row]], dict[str, int]]:
    """Строки тени → замер по бэкендам. Вердикта нет — счёт по причине (`busy`,
    `hung:…`, `start:…`, `error:…`): «голова не собралась» и «модель занята» —
    разные беды (DS M2). Исход «failed» (⚡ не ответила) метки не даёт: такие строки
    считаются под причиной `no-outcome`, а не выпадают бесследно (круг 2, DS M3)."""
    by_backend: dict[str, list[Row]] = {}
    missing: dict[str, int] = {}
    for line in lines:
        rec = dg.parse_shadow_line(line)
        if rec is None:
            continue
        if rec["outcome"] == "failed":
            missing["no-outcome"] = missing.get("no-outcome", 0) + 1
            continue
        if rec.get("verdict") == "none":
            reason = str(rec.get("reason") or "unknown")
            missing[reason] = missing.get(reason, 0) + 1
            continue
        gold = "skip" if rec["outcome"] == "refusal" else "ask"
        by_backend.setdefault(rec["backend"], []).append(
            Row(gold, rec["label"], rec["p"], rec["ms"]))
    return by_backend, missing


_SENTENCE = re.compile(r"(?<=[.!?…])\s+")


def harvest(directory: pathlib.Path, owner: str = "") -> list[dict]:
    """Кандидаты для разметки: фразы стенограмм, которые сегодня будят ⚡.

    Берутся только главные файлы встреч (производные `_hints`, `_minutes` и
    прочие — мимо, их отсекает `meeting_stamp.stamp_of`). Фраза — кандидат, если
    её пропускает `looks_question` и говорит не владелец: ⚡ на реплики владельца
    не срабатывает, и предикат тот же, что у демона (`ChannelLabels.is_owner_line`,
    имя владельца — как в `sufler.user_name`). Без него корпус был шире потока
    гейта (выходной круг 1 по #651, DS M6).
    """
    labels = channel_labels.ChannelLabels.from_config({"sufler": {"user_name": owner}})
    out, seen = [], set()
    # «Я» в архиве — факт записи: так подписан только микрофонный канал (стенограммы до
    # того, как имя появилось в настройках, или при имени-коллизии), а не свойство
    # сегодняшнего конфига, по которому собран `labels` (круг 2 по #651, DS I1)
    own = {channel_labels.NEUTRAL_MIC}
    for path in sorted(directory.rglob("*.md")):
        if not meeting_stamp.stamp_of(path.stem):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for block in transcript.parse_blocks(text):
            if block["speaker"] in own or labels.is_owner_line(block["speaker"]):
                continue
            body = " ".join(text[block["start"]:block["end"]].split())
            for phrase in _SENTENCE.split(body):
                phrase = phrase.strip()
                key = phrase.lower()
                if not phrase or key in seen or not question_filter.looks_question(phrase):
                    continue
                seen.add(key)
                out.append({
                    "text": phrase,
                    "label": "",
                    "structural": "ask" if question_filter.is_worth_asking(phrase) else "skip",
                    "speaker": block["speaker"],
                    "source": path.stem,
                })
    return out


def _fmt(x, pct: bool = True) -> str:
    if x is None:
        return "—"
    return f"{x * 100:.1f}%" if pct else f"{x:.0f}"


def print_report(name: str, rows: list[Row], thresholds) -> None:
    s = summary(rows)
    asks = sum(r.gold == "ask" for r in rows)
    # знаменатели долей — в шапке: «потеряно 2 %» на пяти вопросах и на пятистах —
    # разные решения о пороге (критика DS круга 2 по #651)
    print(f"\n## {name}: {s['n']} реплик (вопросов {asks}, пустых {s['n'] - asks})")
    calib = "—" if s["ece"] is None else f"{s['ece']:.3f}"
    print(f"точность {_fmt(s['accuracy'])} · вопросов удержано {_fmt(s['ask_kept'])} · "
          f"пустого отсеяно {_fmt(s['skip_caught'])} · ECE {calib} · "
          f"p50 {_fmt(s['p50_ms'], False)} мс · p95 {_fmt(s['p95_ms'], False)} мс")
    if name.startswith("structural"):
        return      # детерминированному фильтру порог не нужен
    print("   τ  | отсечено | верно отсечено | снято пустого | потеряно вопросов")
    for p in sweep(rows, thresholds):
        print(f"  {p['tau']:.2f} | {_fmt(p['cut']):>8} | {_fmt(p['cut_precision']):>14} | "
              f"{_fmt(p['saved']):>13} | {_fmt(p['lost']):>17}")


def _thresholds(raw: str) -> tuple[float, ...]:
    values = tuple(float(x) for x in raw.split(",") if x.strip())
    for v in values:
        dg.cascade(None, v)     # та же проверка порога, что у гейта: (0.5, 1]
    return values


def _backend(name: str, args) -> dg.Decider | None:
    hyps = {"ask": args.hyp_ask, "skip": args.hyp_skip}
    if name == "nli":
        judge = nli.judge()
        if judge.refused:
            print(f"nli: {judge.refused}", file=sys.stderr)
            return None
        return dg.Decider("nli-zero-shot-support", lambda t: dg.zero_shot_probs(t, judge.entail, hyps))
    head_dir = pathlib.Path(args.head_dir) if args.head_dir else dg.default_head_dir()
    if not all((head_dir / f).exists() for f in dg.HEAD_FILES):
        print(f"head: в {head_dir} нет {', '.join(dg.HEAD_FILES)}", file=sys.stderr)
        return None
    return dg.Decider(f"head:{head_dir.name}", dg.load_head(head_dir))


def cmd_eval(args) -> int:
    items, skipped = read_labeled(pathlib.Path(args.data))
    if skipped:
        print(f"пропущено строк без метки ask/skip: {skipped}", file=sys.stderr)
    if not items:
        print("размеченных строк нет — сначала harvest и разметка", file=sys.stderr)
        return 2
    thresholds = _thresholds(args.thresholds)
    reported = 0
    for name in [b.strip() for b in args.backend.split(",") if b.strip()]:
        if name not in BACKENDS:
            print(f"бэкенд {name!r} неизвестен: {', '.join(BACKENDS)}", file=sys.stderr)
            return 2
        if name == "structural":
            print_report("structural (question_filter)",
                         [structural_row(i["text"], i["label"]) for i in items], thresholds)
            reported += 1
            continue
        dec = _backend(name, args)
        if dec is None:
            continue
        # прогрев вне замера: первый вызов поднимает сессию модели, и на наборе из
        # десятка реплик p95 был бы временем загрузки, а не решения (DS M3)
        dg.decide(dec, items[0]["text"])
        rows = []
        for i in items:
            v = dg.decide(dec, i["text"])
            rows.append(Row(i["label"], v.label, v.confidence, v.ms))
        print_report(dec.name, rows, thresholds)
        if getattr(args, "calibrate", False):
            dev_path = getattr(args, "dev", "") or ""
            if dev_path:
                dev_file = pathlib.Path(dev_path)
                dev_items, dev_skipped = read_labeled(dev_file)
                if dev_skipped:
                    print(f"dev: пропущено строк без метки ask/skip: {dev_skipped}", file=sys.stderr)
                if not dev_items:
                    print("dev-выборка для калибровки пуста", file=sys.stderr)
                    return 2
                split_err = _validate_dev_split(dev_file, pathlib.Path(args.data), dev_items, items)
                if split_err:
                    print(split_err, file=sys.stderr)
                    return 2
                dev_rows = [
                    Row(i["label"], v.label, v.confidence, v.ms)
                    for i in dev_items
                    for v in (dg.decide(dec, i["text"]),)
                ]
                temp = calibrate_temperature(dev_rows)
                out_of_sample = True
            else:
                temp = calibrate_temperature(rows)
                out_of_sample = False
            cal_rows = apply_temperature(rows, temp)
            sla = check_calibration_sla(cal_rows, out_of_sample=out_of_sample)
            split_tag = "out-of-sample" if out_of_sample else "in-sample: не для гейта SLA"
            print_report(f"{dec.name} (calibrated T={temp:.4f}, {split_tag})", cal_rows, thresholds)
            print(f"SLA калибровки: ECE={sla['ece']:.4f} (порог <= {sla['max_ece']:.2f}), "
                  f"out_of_sample={out_of_sample}, passed={sla['passed']}")
        reported += 1
    if not reported:
        # ни один бэкенд не отработал — замера нет, и код это говорит (DS M4)
        print("ни один бэкенд не отработал — мерить было нечем", file=sys.stderr)
        return 2
    return 0


def cmd_shadow(args) -> int:
    lines: list[str] = []
    for p in args.logs:
        lines += pathlib.Path(p).read_text(encoding="utf-8", errors="replace").splitlines()
    by_backend, missing = shadow_rows(lines)
    if missing:
        print(f"вне замера: {sum(missing.values())} — "
              + ", ".join(f"{reason} {n}" for reason, n in sorted(missing.items())))
    if not by_backend:
        print("строк тени нет: включите sufler.decision_gate_shadow и проведите встречу",
              file=sys.stderr)
        return 2
    thresholds = _thresholds(args.thresholds)
    for backend, rows in sorted(by_backend.items()):
        print_report(f"{backend} (тень: отказ модели = skip)", rows, thresholds)
    return 0


def cmd_harvest(args) -> int:
    rows = harvest(pathlib.Path(args.dir), owner=args.owner)
    if args.limit:
        rows = rows[:args.limit]
    out = pathlib.Path(args.out)
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                   encoding="utf-8")
    print(f"{len(rows)} кандидатов → {out}; проставьте label: ask | skip")
    return 0


def cmd_calibrate(args) -> int:
    _require_unit_bound(args.max_ece, "max_ece")
    _require_unit_bound(args.max_lost, "max_lost")
    dg.cascade(None, args.tau)
    items, skipped = read_labeled(pathlib.Path(args.data))
    if skipped:
        print(f"пропущено строк без метки ask/skip: {skipped}", file=sys.stderr)
    if not items:
        print("размеченных строк нет — сначала harvest и разметка", file=sys.stderr)
        return 2
    dev_items: list[dict] = []
    if args.dev:
        dev_file = pathlib.Path(args.dev)
        dev_items, dev_skipped = read_labeled(dev_file)
        if dev_skipped:
            print(f"dev: пропущено строк без метки ask/skip: {dev_skipped}", file=sys.stderr)
        if not dev_items:
            print("размеченных строк в --dev нет", file=sys.stderr)
            return 2
        split_err = _validate_dev_split(dev_file, pathlib.Path(args.data), dev_items, items)
        if split_err:
            print(split_err, file=sys.stderr)
            return 2
    dec = _backend(args.backend, args)
    if dec is None:
        return 2
    dg.decide(dec, (dev_items or items)[0]["text"])
    rows = []
    for i in items:
        v = dg.decide(dec, i["text"])
        rows.append(Row(i["label"], v.label, v.confidence, v.ms))
    if dev_items:
        fit_rows = []
        for i in dev_items:
            v = dg.decide(dec, i["text"])
            fit_rows.append(Row(i["label"], v.label, v.confidence, v.ms))
        out_of_sample = True
    else:
        fit_rows = rows
        out_of_sample = False
    raw_ece = ece(rows)
    temp = calibrate_temperature(fit_rows)
    cal_rows = apply_temperature(rows, temp)
    sla = check_calibration_sla(
        cal_rows,
        max_ece=args.max_ece,
        max_lost=args.max_lost,
        tau=args.tau,
        out_of_sample=out_of_sample,
    )
    payload = {
        "backend": dec.name,
        "n": len(rows),
        "dev_n": len(fit_rows),
        "evaluation_split": "out_of_sample" if out_of_sample else "in_sample",
        "raw_ece": raw_ece,
        "temperature": temp,
        "calibrated_ece": sla["ece"],
        "sla": sla,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if (not args.check_sla or sla["passed"]) else 1


def main(argv: list[str] | None = None) -> int:
    harden_umask()   # harvest пишет реплики встреч в файл — только владельцу (№385)
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    ev = sub.add_parser("eval", help="размеченный JSONL: бэкенды и каскад по порогам")
    ev.add_argument("data")
    ev.add_argument("--backend", default="structural,nli",
                    help=f"через запятую: {', '.join(BACKENDS)}")
    ev.add_argument("--head-dir", default="", help="каталог обученной головы (по умолчанию models/decision/question_gate)")
    ev.add_argument("--hyp-ask", default=dg.HYPOTHESES["ask"])
    ev.add_argument("--hyp-skip", default=dg.HYPOTHESES["skip"])
    ev.add_argument("--thresholds", default=",".join(map(str, DEFAULT_THRESHOLDS)))
    ev.add_argument("--calibrate", action="store_true",
                    help="подобрать температуру T > 0 и вывести отчёт до/после калибровки ECE")
    ev.add_argument("--dev", default="",
                    help="отдельный dev JSONL для подбора T (для out-of-sample проверки SLA)")
    ev.set_defaults(fn=cmd_eval)

    cal = sub.add_parser("calibrate", help="температурная калибровка NLI/головы до порога ECE <= 0.05")
    cal.add_argument("data", help="контрольный JSONL (held_out) для оценки ECE и SLA")
    cal.add_argument("--dev", default="",
                     help="отдельный dev JSONL для подбора T; без него оценка in_sample и SLA не проходит")
    cal.add_argument("--backend", choices=("nli", "head"), default="nli",
                     help="бэкенд (для сырого nli без калибровки поддержка не равна калиброванной вероятности)")
    cal.add_argument("--head-dir", default="")
    cal.add_argument("--hyp-ask", default=dg.HYPOTHESES["ask"])
    cal.add_argument("--hyp-skip", default=dg.HYPOTHESES["skip"])
    cal.add_argument("--max-ece", type=float, default=0.05)
    cal.add_argument("--max-lost", type=float, default=0.01)
    cal.add_argument("--tau", type=float, default=0.9)
    cal.add_argument("--check-sla", action="store_true",
                     help="вернуть код 1, если после калибровки SLA не выполнен")
    cal.set_defaults(fn=cmd_calibrate)

    sh = sub.add_parser("shadow", help="строки тени из err-лога демона")
    sh.add_argument("logs", nargs="+")
    sh.add_argument("--thresholds", default=",".join(map(str, DEFAULT_THRESHOLDS)))
    sh.set_defaults(fn=cmd_shadow)

    hv = sub.add_parser("harvest", help="кандидаты для разметки из стенограмм")
    hv.add_argument("dir")
    hv.add_argument("--out", required=True)
    hv.add_argument("--limit", type=int, default=0)
    hv.add_argument("--owner", default="",
                    help="имя владельца, как в sufler.user_name: его реплики (и метка «Я») в выборку не идут")
    hv.set_defaults(fn=cmd_harvest)

    args = ap.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
