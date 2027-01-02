#!/usr/bin/env python3
"""Утренний бриф: готовый контекст дня в графе — ДО первого вопроса.

Sleep-time-подход: ночью (после Tier3-ревизии) собрать из ГОТОВЫХ строк
графа файл `_Сегодня.md` — что решили на последних встречах, какие
поручения и открытые вопросы висят, какие ядра живые, что Tier3 пометил
на сведение. Утром весь рабочий контекст восстанавливается за минуту
чтения, без единого вопроса и без LLM (нечему галлюцинировать, стоимость
нулевая).

Берётся ПОСЛЕДНИЙ день со встречами (после выходных бриф не пустой),
ядра — обновлённые за двое суток от этого дня.

    .venv/bin/python scripts/morning_brief.py                # все графы vault
    .venv/bin/python scripts/morning_brief.py --graph /путь  # один граф
"""
from __future__ import annotations

import argparse
from contextvars import ContextVar
import datetime as dt
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
import graphs  # noqa: E402
import meeting_archive  # noqa: E402
import night_cloud  # noqa: E402
import nli  # noqa: E402
from charoite_graph import owner_profile  # noqa: E402
from charoite_graph import proactive  # noqa: E402
from charoite_graph import proactive_ops  # noqa: E402
from charoite_graph import redirects  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
from charoite_graph import temporal_ledger  # noqa: E402
from charoite_paths import harden_umask, log_path, resolve_root  # noqa: E402


def proactive_shadow_enabled(cfg: dict | None) -> bool:
    """Strict opt-in gate for Wave 5 shadow proactive triggers (no implicit truthy coercion)."""
    sufler = cfg.get("sufler") if isinstance(cfg, dict) else None
    return isinstance(sufler, dict) and sufler.get("proactive_shadow") is True


def curiosity_in_brief_enabled(cfg: dict | None) -> bool:
    """Strict opt-in gate for rendering 0-3 Curiosity Loop questions inside `_Сегодня.md`."""
    sufler = cfg.get("sufler") if isinstance(cfg, dict) else None
    return (
        isinstance(sufler, dict)
        and sufler.get("proactive_shadow") is True
        and sufler.get("curiosity_in_brief") is True
    )


def sect(text: str, title: str) -> list[str]:
    """Пункты '- ...' из секции '## title' саммари."""
    m = re.search(rf"## {re.escape(title)}\n(.*?)(?=\n## |\n---|\Z)", text, re.S)
    if not m:
        return []
    return [ln.strip() for ln in m.group(1).splitlines() if ln.strip().startswith("- ")]


def sect_any(text: str, key: str) -> list[str]:
    """Секция саммари на любом из языков архива (ru/en/zh + исторические).

    Саммари пишется на языке конфига, а бриф читал только русские заголовки:
    при `sufler.language: en` (или для старых en/zh встреч после смены языка)
    он терял суть, решения, поручения и вопросы (аудит 17.08). Разбор — по
    всем написаниям сразу, как это делает сам архив (`section_names`).
    """
    for name in meeting_archive.section_names(key):
        found = sect(text, name)
        if found:
            return found
    return []


def _graph_health(graph: pathlib.Path, max_age_h: int = 36) -> list[str]:
    """Строки брифа из logs/graph_doctor.json — свежего и про этот граф."""
    path = resolve_root(__file__) / "logs" / "graph_doctor.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        made = dt.datetime.fromisoformat(data.get("generated", ""))
        graphs_ = data["graphs"]
        rep = graphs_.get(str(graph)) or graphs_.get(str(graph.resolve())) or graphs_[graph.name]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if dt.datetime.now() - made > dt.timedelta(hours=max_age_h):
        return []
    if rep.get("incomplete"):
        warnings = rep.get("warnings") or ["чтение графа неполное"]
        return [f"- ⚠️ отчёт {made:%d.%m %H:%M}: {w}" for w in warnings]
    out = [f"- отчёт {made:%d.%m %H:%M}: узлов {rep.get('nodes', 0)}, ссылок {rep.get('links', 0)}, "
           f"битых {rep.get('broken', 0)}, сирот {rep.get('orphans', 0)}, "
           f"меток диаризации среди Люди {rep.get('placeholders', 0)}, "
           f"дублей {rep.get('dup_real', 0)}, вне MOC {rep.get('moc_missing', 0)}"]
    out += [f"- ⚠️ {w}" for w in rep.get("warnings", [])]
    return out


#: Исход попытки двери night_cloud → слова для брифа.
_NIGHT_OUTCOMES = {
    "attestation": "аттестация провайдера НЕ прошла",
    "unavailable": "провайдер недоступен",
    "rejected": "ответ не принят",
    "deadline": "ночь кончилась раньше ответа",
    "refused": "провайдер не принят политикой",
    "delivered": "ответ получен, но отчёт не подтверждён",
}
#: Метка впереди часов больше чем на сутки — не «часы ушли назад», а сбой:
#: такая запись не стареет никогда и показывалась бы каждое утро (out3 S-M2).
_FUTURE_H = 24


def _fresh(age: float | None, window_h: float) -> bool:
    return age is not None and -_FUTURE_H <= age <= window_h


def _age_h(stamp, now: dt.datetime) -> float | None:
    """Давность метки двери в часах; нет метки или битая — None (не показываем)."""
    try:
        at = dt.datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.astimezone()
    return (now - at).total_seconds() / 3600


def _night_cloud(graph: pathlib.Path, now: dt.datetime | None = None,
                 max_age_h: int = 36, change_age_h: int = 72) -> list[str]:
    """Строки об аттестации ночного провайдера — только из файла состояния двери.

    Текст отчёта пишет модель, и заголовок «Аттестация» в нём подделывается
    (in3 S-I5, №792); файл состояния пишет сама дверь. Строка — только когда
    есть что сказать: свежая попытка не принята или отпечаток роутера сменился.
    Свежесть — по метке времени, не по календарной дате: ночь через полночь
    и бриф наутро видят ту же попытку (out1 S-I5, DS-I4). Смена отпечатка и
    провал аттестации живут `change_age_h` — пропущенный бриф одного утра и
    следующая попытка их не стирают (out1 H-M2, opus I2).
    """
    # запись уже в форме двери: свободного текста в ней нет (решение главной по out5)
    entry = night_cloud.read_entry(resolve_root(__file__) / "logs" / "night_cloud_state.json",
                                   str(graph.expanduser().resolve()))
    now = now or dt.datetime.now().astimezone()
    out = []
    attempt = entry.get("last_attempt", {})
    age = _age_h(attempt.get("at"), now)
    # давность меньше нуля — часы ушли назад, а не «старая попытка»: показываем (out2 DS-M5)
    shown = _fresh(age, max_age_h) and not attempt.get("accepted")
    if shown:
        # ушёл ли запрос и почему, бриф не говорит: факт и текст — в строке ночного шага
        what = _NIGHT_OUTCOMES.get(attempt.get("outcome"), "исход не записан")
        detail = [f"HTTP {attempt['http_status']}"] if attempt.get("http_status") else []
        if attempt.get("finish_reason") not in (None, "stop"):
            detail.append(f"finish_reason={attempt['finish_reason']}")
        out.append(f"- ⚠️ ночная ревизия ядер ({attempt.get('provider', '?')}) не отработала: "
                   f"{what}" + (f" ({', '.join(detail)})" if detail else ""))
    failure = entry.get("last_attestation_failure", {})
    # та же попытка уже сказана строкой выше — второй раз не повторяем
    same = shown and attempt.get("outcome") == "attestation" and attempt.get("at") == failure.get("at")
    if _fresh(_age_h(failure.get("at"), now), change_age_h) and not same:
        out.append(f"- ⚠️ аттестация ночного провайдера не прошла {failure.get('date') or '?'} "
                   f"(релиз {failure.get('release') or '?'}, отпечаток {failure.get('fingerprint', '')[:16] or '?'})"
                   " — возможна подмена; подробности в логе ночи за эту дату")
    change = entry.get("fingerprint_change", {})
    age = _age_h(change.get("at"), now)
    if _fresh(age, change_age_h):
        out.append(f"- отпечаток роутера Tinfoil сменился: релиз {change.get('from_release') or '?'} "
                   f"({change.get('from') or '?'}) → {change.get('to_release') or '?'} "
                   f"({change.get('to') or '?'})")
    return out


def _bench_alert(graph: pathlib.Path, max_age_h: int = 36) -> list[str]:
    """Строки брифа из logs/memory_bench_alert.json — тревога ночного бенча памяти
    (№629 ч. 2) про этот граф. Номера и категории вопросов, не тексты. Два состояния:
    `alert` — просадка против базы; не стареет: снимает её только прогон, который
    сравнил и просадки не нашёл, или `--accept`, а оборванные ночи `ts` не двигают —
    тогда строка несёт время последнего замера. `unmeasured` — сторож не взведён
    (база не принята или сравнимых вопросов мало), немым он быть не должен; старше
    `max_age_h` не показывается."""
    path = log_path(resolve_root(__file__), "memory_bench_alert")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        items = list(data.values())
    except (OSError, ValueError, AttributeError):
        return []

    def yes_no(v) -> str:
        return "неизвестно" if v is None else "да" if v else "нет"

    out = []
    now = dt.datetime.now()
    for a in items:
        try:
            made = dt.datetime.fromisoformat(a["ts"])
            if a.get("graph_dir") not in (str(graph), str(graph.resolve())):
                continue
            stale = now - made > dt.timedelta(hours=max_age_h)
            who = f"{a['profile']}/{a['mode']}" if a.get("mode") else a["profile"]
            if a.get("dossiers") is False:
                who += " без досье"     # тревога прогона без оси досье; старая запись без поля — как прежде
            if a.get("state") == "unmeasured":
                if not stale:
                    out.append(f"- ⚠️ бенч памяти ({who}): сторож не взведён — {a['why']}")
                continue
            qs = ", ".join(f"№{q['n']} {q['cat']}" + (f" ({q['why']})" if q.get("why") else "")
                           for q in a["regressed"])
            line = (f"- ⚠️ бенч памяти ({who}): было {a['was']}, стало {a['now']}; ✓→✗ {qs}; "
                    f"HEAD изменился: {yes_no(a['head_changed'])}, "
                    f"граф изменился: {yes_no(a['graph_changed'])}")
            if a.get("dirty"):
                line += "; прогон на незакоммиченном коде"
            if a.get("unmeasured"):
                line += f"; последний прогон не сравним: {a['unmeasured']}"
            if stale:
                hours = int((now - made).total_seconds() // 3600)
                line += f"; последний замер {made:%d.%m %H:%M} — {hours} ч назад"
            if a.get("run"):
                line += f"; итог {a['run']}"
            out.append(line)
        except (KeyError, TypeError, ValueError):
            continue
    return out


def _dossier_quarantine_alert(graph: pathlib.Path) -> list[str]:
    """Число тем в активном карантине отказов ночного досье (без имён тем, №1137)."""
    n = graphs.active_dossier_quarantine_count(resolve_root(__file__), graph)
    if n <= 0:
        return []
    return [f"- ⚠️ досье в карантине: {n} — повторные отказы на текущих источниках "
            "(пересобрать: nightly_dossier.py --full)"]


_BRIEF_PROJ_CACHE: ContextVar[list | None] = ContextVar("morning_brief_proj_cache", default=None)


def build_brief(graph: pathlib.Path, *, fast: bool = False) -> str | None:
    archive = graph / "Встречи-архив"
    cores_dir = graph / "Ядра"
    if not archive.is_dir():
        return None

    # последний день со встречами: папки «YYYY-MM-DD — Название»
    days: dict[str, list[pathlib.Path]] = {}
    for d in archive.iterdir():
        m = re.match(r"(\d{4}-\d{2}-\d{2})(?:[_ ]\d{2}-?\d{2})? — ", d.name)
        if d.is_dir() and m:
            days.setdefault(m.group(1), []).append(d)
    if not days:
        return None
    last_day = max(days)
    meetings = sorted(days[last_day], key=lambda p: p.name)

    lines = [
        "---",
        "type: бриф",
        f"дата: {dt.date.today().isoformat()}",
        "tags: [бриф, авто]",
        "---",
        "",
        f"# Сегодня — контекст дня (по встречам {last_day})",
        "",
    ]

    decided, tasks, open_q = [], [], []
    lines.append("## Последние встречи")
    for mdir in meetings:
        title = mdir.name.split(" — ", 1)[1]
        summary = mdir / "Саммари.md"
        gist = ""
        if summary.exists():
            try:
                text = summary.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                text = ""            # битое или исчезнувшее саммари — без пунктов, но бриф выходит (аудит 13.09, DS M4)
            gist = meeting_archive.summary_gist(text) or ""
            decided += [f"{ln}  ·  {title}" for ln in sect_any(text, "decisions")]
            tasks += [f"{ln}  ·  {title}" for ln in sect_any(text, "tasks")]
            open_q += [f"{ln}  ·  {title}" for ln in sect_any(text, "questions")]
        link = f"[[Встречи-архив/{mdir.name}/Саммари|{title}]]"
        lines.append(f"- {link}" + (f" — {gist}" if gist else ""))
    lines.append("")

    for title, items in (("Решили", decided), ("Поручения", tasks),
                         ("Открыто", open_q)):
        if items:
            lines += [f"## {title}"] + items + [""]

    # живые ядра: статус обновлялся в последние 2 суток от дня встреч
    to_merge: list[str] = []
    if cores_dir.is_dir():
        cutoff = (dt.date.fromisoformat(last_day) - dt.timedelta(days=1)).isoformat()
        alive = []
        for p in sorted(cores_dir.glob("*.md")):
            if p.name.startswith("_"):
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue             # одно битое ядро не валит весь бриф (аудит 13.09, DS M4)
            if redirects.is_merged(text):
                continue
            sm = re.search(r"## Статус\n(.+)", text)
            status = sm.group(1).strip() if sm else ""
            dm = re.search(r"обновлено (\d{4}-\d{2}-\d{2})", status)
            if dm and dm.group(1) >= cutoff:
                clean = re.sub(r"_\(.*?\)_", "", status).strip()
                alive.append(f"- [[Ядра/{p.stem}|{p.stem}]] — {clean}")
            if "возможный дубль" in text:
                to_merge.append(p.stem)
        if alive:
            lines += ["## Живые ядра"] + alive + [""]
        if to_merge:
            lines += ["## Tier3 просит свести вручную"] + [
                f"- [[Ядра/{n}|{n}]]" for n in sorted(set(to_merge))] + [""]

    # здоровье графа — из ночного graph_doctor (детерминированный линт):
    # только свежий отчёт (до 36 часов) и только по этому графу.
    health = _graph_health(graph) + _bench_alert(graph) + _dossier_quarantine_alert(graph)
    if health:
        lines += ["## Здоровье графа (ночной doctor)"] + health + [""]
    attest = _night_cloud(graph)
    if attest:
        lines += ["## Аттестация ночного провайдера"] + attest + [""]

    # ночная ревизия Opus: три риска — в самый верх брифа, хвосты — в конец.
    # Берём свежий отчёт (сегодня либо вчера), старый молча пропускаем.
    for shift in (0, 1):
        day = (dt.date.today() - dt.timedelta(days=shift)).isoformat()
        rev = graph / f"Служебное_ночная_ревизия_{day}.md"
        if rev.exists():
            rt = rev.read_text(encoding="utf-8")
            def night_sect(name: str) -> list[str]:
                m = re.search(rf"^#+\s*(?:\d+\.\s*)?{name}.*?$\n(.*?)(?=^#+\s|\Z)",
                              rt, re.M | re.S | re.I)
                return [ln for ln in m.group(1).strip().splitlines() if ln.strip()] if m else []
            risks = night_sect("Три (?:главных )?риска")
            tails = night_sect("Потерянные хвосты")
            # вчерашний отчёт подписан датой: сегодняшней ревизии нет, и брифу
            # не годится выдавать прошлую ночь за эту (№792)
            link = f"[[{rev.stem}|полный отчёт{' за ' + day if shift else ''}]]"
            if risks:
                # вставляем сразу после «# Сегодня …» и пустой строки
                pos = lines.index("", lines.index("# Сегодня — контекст дня (по встречам " + last_day + ")"))
                lines[pos:pos] = ["", "## Три риска недели (ночная ревизия)"] + risks + [link, ""]
            if tails:
                lines += ["## Потерянные хвосты (ночная ревизия)"] + tails + [link, ""]
            break

    if not fast:
        proj = None
        proj_out = _BRIEF_PROJ_CACHE.get()

        def _get_proj():
            nonlocal proj
            if proj is None:
                proj = graphs.open_projection(graph, sync=True, min_sync_interval_s=30.0)
                if proj_out is not None:
                    proj_out.append(proj)
            return proj

        # Локальная NLI-сверка противоречий активных решений (только review, без автозамещения).
        conflicts = []
        try:
            if nli.is_available():
                conflicts = temporal_ledger.find_decision_conflicts(
                    _get_proj(), contradict_scorer=nli.contradict_prob,
                )
                if conflicts:
                    lines += ["## Возможные противоречия решений (на проверку)"]
                    for c in conflicts:
                        lines.append(
                            f"- ({c.score:.2f}) «{c.old_entry.text[:100]}» ({c.old_entry.source}) "
                            f"↔ «{c.new_entry.text[:100]}» ({c.new_entry.source})"
                        )
                    lines.append("")
        except Exception as exc:  # noqa: BLE001 — optional diagnostic layer never blocks the morning brief
            print(f"  [nli-conflicts skipped: {type(exc).__name__}]")

        # Wave 5 opt-in shadow proactive engine + Curiosity Loop (никогда не ломает утренний бриф).
        try:
            cfg = graphs.load_config()
            if proactive_shadow_enabled(cfg):
                ops = proactive_ops.open_ops_store(resolve_root(__file__) / "data")
                profile = owner_profile.read_owner_profile(graph)
                if profile.errors:
                    print(
                        f"morning_brief: owner profile ignored ({'; '.join(profile.errors)})",
                        file=sys.stderr,
                    )
                gid = temporal_ledger.graph_identity_hash(graph)
                proactive.run_morning_console(
                    _get_proj(), graph_id=gid, ops=ops, profile=profile, shadow_only=True,
                )
                deliver_curiosity = curiosity_in_brief_enabled(cfg)
                q_run = proactive.curiosity_questions(
                    _get_proj(),
                    graph_id=gid,
                    ops=ops,
                    profile=profile,
                    conflicts=conflicts,
                    merge_candidates=sorted(set(to_merge)),
                    shadow_only=not deliver_curiosity,
                )
                if deliver_curiosity and q_run.admitted:
                    lines += proactive.render_curiosity_markdown(q_run.admitted)
        except Exception as exc:  # noqa: BLE001 — optional shadow layer never blocks the morning brief
            print(f"  [proactive-shadow skipped: {type(exc).__name__}]")

    return "\n".join(lines)


def main() -> None:
    harden_umask()   # бриф дня собран из встреч — только владельцу (№385)
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--graph", type=pathlib.Path, default=None,
                    help="один граф (default: все графы vault с Встречи-архив)")
    ap.add_argument("--fast", action="store_true",
                    help="быстрый проход без проекции, NLI-сверки и проактивного контура (для раннего брифа ночи)")
    args = ap.parse_args()

    found = [args.graph.expanduser()] if args.graph else graphs.all_graphs("Встречи-архив")
    if not found:
        # второй шаг ночной джобы: «графов нет» — не авария, а сообщение.
        # Раньше здесь был iterdir() по несуществующей iCloud-папке, то есть
        # traceback и красный прогон у всех, кто держит Obsidian не там
        print(f"нет графов с папкой «Встречи-архив» — искал в {graphs.where()}")
        return
    for g in found:
        proj_cache: list = []
        tok = _BRIEF_PROJ_CACHE.set(proj_cache)
        try:
            brief = build_brief(g, fast=True) if args.fast else build_brief(g)
        finally:
            _BRIEF_PROJ_CACHE.reset(tok)
        if brief is None:
            print(f"{g.name}: встреч нет — пропуск")
            continue
        out = g / "_Сегодня.md"
        safe_write.write_text(out, brief + "\n")   # обрыв не оставит обрезанный бриф (аудит 13.09, GLM M3)
        print(f"{g.name}: бриф записан ({out})")
        if args.fast:
            continue
        # Sleep-time предсборка под старт демона (связана с датой и graph_id).
        try:
            cfg = graphs.load_config()
            primary = graphs.graph_dir(cfg)
            if ((cfg.get("sufler") or {}).get("daily_graph_prep") is True
                    and primary is not None and g.resolve() == primary.resolve()):
                proj = proj_cache[0] if proj_cache else graphs.open_projection(g, sync=True, min_sync_interval_s=30.0)
                prep_path = resolve_root(__file__) / "data" / "meeting_prep_today.md"
                gid = temporal_ledger.graph_identity_hash(g)
                prep_doc = temporal_ledger.compile_meeting_prep_doc(
                    proj,
                    graph_id=gid,
                    today=dt.date.today().isoformat(),
                )
                if prep_path.is_symlink() or prep_path.parent.is_symlink():
                    raise ValueError("unsafe prep path")
                prep_path.parent.mkdir(parents=True, exist_ok=True)
                # Invalidate yesterday's or previously generated content atomically.
                safe_write.write_text(prep_path, prep_doc, mode=0o600)
        except Exception as exc:  # noqa: BLE001 — optional prep never breaks morning_brief
            print(f"{g.name}: предсборка дня пропущена ({type(exc).__name__})")


if __name__ == "__main__":
    main()
