#!/usr/bin/env python3
"""Ночная сборка досье по темам графа.

    .venv/bin/python scripts/nightly_dossier.py               # текущий граф, инкрементально
    .venv/bin/python scripts/nightly_dossier.py --full        # пересобрать всё
    .venv/bin/python scripts/nightly_dossier.py --all-graphs  # все графы vault
    .venv/bin/python scripts/nightly_dossier.py --dry         # показать план, не писать
    .venv/bin/python scripts/nightly_dossier.py --budget-s 600  # бюджет шага в секундах
    .venv/bin/python scripts/nightly_dossier.py --find "запрос"  # проверить, что найдётся

Инкрементальность: у каждого досье в frontmatter лежит отпечаток состава
(список источников + их mtime). Совпал — тема не менялась, модель не зовём.

Все графы — одна очередь: по одной теме из каждого графа с работой раньше
вторых тем, внутри графа — несобранные, потом давно собранные. Шаг держит
бюджет по времени (`--budget-s`, по умолчанию 40 минут, у `--full` без него —
без бюджета) и под ночным потолком оставляет время шагам после себя
(`live_gate.step_left`); остаток очереди — следующей ночью (у `--full` темы
без изменений — следующим ручным `--full`), индекс каждого графа при этом полный.

Запускается из nightly.sh ПОСЛЕ tier3 — чтобы досье собирались по уже
причёсанным ядрам, без дублей.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import pathlib
import signal
import sys
import time
from datetime import date, datetime

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

import charoite_paths  # noqa: E402
import file_locks  # noqa: E402,F401 — compatibility integration seam
from charoite_graph import dossier, dossier_compaction, frontmatter, graph_names  # noqa: E402
import dossier_compaction_runner  # noqa: E402
import dossier_incremental  # noqa: E402
import dossier_telemetry as telemetry  # noqa: E402
from charoite_schema import CHAROITE  # noqa: E402
import graphs  # noqa: E402
import live_gate  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
from charoite_paths import code_root, resolve_root  # noqa: E402
from config_loader import load_user_or_example  # noqa: E402

# Код и данные — разные корни: CHAROITE_ROOT переносит ДАННЫЕ, а `src/`
# всегда лежит рядом с этим файлом. См. src/charoite_paths.py.
CODE = code_root(__file__)


def _root() -> pathlib.Path:
    """Корень данных — спрашиваем канон на вызове, а не запоминаем на импорте."""
    return resolve_root(__file__)


def cfg() -> dict:
    return load_user_or_example(_root()) or {}


def default_graph(c: dict) -> pathlib.Path:
    return graphs.graph_dir(c) or pathlib.Path.cwd()


def all_graphs() -> list[pathlib.Path]:
    """Графы всех vault-ов, а не только iCloud: настроенный graph_dir вне
    iCloud (`~/Documents/Charoite/Work` из примера конфига) раньше молча
    оставался без досье — шаг ночи «ok», собрано 0 (аудит 17.08). Единая
    точка — src/graphs.py, как у tier3 и брифа."""
    return graphs.all_graphs("Ядра")


def _index_entry_from_disk(theme: str, members: list[str], loaded: dossier.DossierLoad,
                           fp: str, today: str) -> dict:
    """Запись индекса для темы, которую этот прогон не пересобирал: досье
    на диске живо — в индексе оно должно остаться (отпечаток — фактический)."""
    return {
        "тема": theme, "файл": f"{CHAROITE.dossier_dir}/{theme}.md",
        "источников": len(members),
        "собрано": _собрано(loaded) or today,
        "отпечаток": dossier.read_fingerprint(loaded) or fp,
        "ключи": dossier.keywords(theme + " " + " ".join(members)),
    }


class _DossierReads:
    """Один снимок на путь за прогон, один лог и учёт повреждённых путей."""

    def __init__(self):
        self.loaded: dict[pathlib.Path, dossier.DossierLoad] = {}
        self.versions: dict[pathlib.Path, safe_write.Snapshot | None] = {}
        self.damaged: set[pathlib.Path] = set()

    def load(self, path: pathlib.Path) -> dossier.DossierLoad:
        if path not in self.loaded:
            self.versions[path] = safe_write.stat_snapshot(path)
            loaded = dossier.load_dossier(path)
            self.loaded[path] = loaded
            if loaded.state == "damaged" and path not in self.damaged:
                self.damaged.add(path)
                print(f"  ⚠️ битое досье: {path} — UTF-8 прочитан с заменой")
        return self.loaded[path]

    def current(self, path: pathlib.Path) -> dossier.DossierLoad:
        """Под замком: повторно читаем лишь изменившийся файл, включая delete/recreate."""
        seen = safe_write.stat_snapshot(path)
        if path not in self.loaded or seen is None or seen != self.versions.get(path):
            self.loaded.pop(path, None)
            return self.load(path)
        return self.loaded[path]

    def reload(self, path: pathlib.Path) -> dossier.DossierLoad:
        """Свежий снимок пути, если файл правили после скана."""
        self.loaded.pop(path, None)
        self.damaged.discard(path)
        return self.load(path)


def _manual_for_rebuild(theme: str, loaded: dossier.DossierLoad) -> tuple[bool, str | None, int]:
    """Решение ДО модели: можно ли сохранить единственный авторский текст.

    Третий элемент — отказ для сводки; повреждение не означает отказ модели.
    """
    if why := loaded.refusal("rebuild"):
        print(f"  ✗ {theme}: {why} — не трогаю")
        return False, None, int(loaded.state == "unreadable")
    section = next((s for s in loaded.parsed.sections if s.title == "Правки автора"), None)
    if section is None:
        return True, None, 0
    # The admitted complete shape makes the author section terminal. Keep its
    # exact normalized payload; compatibility projections may trim or collapse it.
    return True, (loaded.text or "")[section.content:], 0


def generate(theme: str, members: list[str], files: dict, c: dict,
             temperature: float | None = None, fell_back: list | None = None) -> str:
    """Сводка локальной моделью. Думать не просим: на структурной задаче
    рассуждение съедает бюджет генерации и документ выходит беднее.
    `fell_back` получает флаг стрима «облако не ответило, отвечал запас»:
    метка `вход:` такому телу не годится (финальный Opus №842, M1)."""
    prompt = dossier.build_prompt(theme, members, files, schema=CHAROITE)
    if temperature is None:
        temperature = dossier.GEN_TEMPERATURES[0]
    call = dossier.gen_call()
    stage_c = dossier_incremental._stage_config(c, len(call["system"]), prompt, call["num_predict"])
    return dossier_incremental.local_complete(prompt, stage_c, temperature=temperature,
                                              fell_back=fell_back, **call)


def _generator_window(c: dict, default_ctx: int) -> int | list:
    configured = (c.get("llm") or {}).get("num_ctx")
    if isinstance(configured, bool):
        raise ValueError("boolean context window")
    parsed = default_ctx if configured is None else int(configured)
    if (parsed and parsed < dossier_incremental.MIN_AUTO_CONTEXT) or parsed > dossier_incremental.MAX_AUDIT_CONTEXT:
        return parsed
    steps = [step for step in (dossier_incremental.MIN_AUTO_CONTEXT,
                               dossier_incremental.MID_AUTO_CONTEXT,
                               dossier_incremental.HIGH_AUTO_CONTEXT,
                               dossier_incremental.MAX_AUDIT_CONTEXT)
             if step >= parsed]
    return [steps, dossier_incremental.ADMISSION_CHARS_PER_TOKEN, dossier_incremental.CONTEXT_RESERVE]


def generator_label(c: dict) -> str:
    """`вход:` генератора этой ночи (№842) — модель та, что ответит на деле
    (`LLM.effective_model`, как у ключа кэша сводок), и политика окна у Ollama:
    mlx-server и облако его в вызов не берут (out2 Sonnet I1; облако без тумблера
    `LLM` сам переводит в `ollama`); ответ облачного запаса метка не видит —
    его тело `_build` пишет без метки. Конфиг без модели — `""`: метки нет; любой сбой — `""` и
    строка: метка прогон не роняет (out1 M2), о конфиге скажет `generate`."""
    model = (c.get("llm") or {}).get("model")
    if not model:
        return ""
    sys.path.insert(0, str(CODE / "src"))
    try:
        from llm import LLM  # noqa: PLC0415
        llm = LLM(dossier_incremental.local_config(c))
        window = _generator_window(c, llm.num_ctx) if llm.engine == "ollama" else None
        return dossier.generator_input(llm.effective_model(model), window)
    except Exception as e:  # noqa: BLE001
        print(f"  ⚠️ вход генератора не посчитан ({type(e).__name__}: {e}) — досье без метки `вход:`")
        return ""


def _quarantine_signature(action: str, c: dict, gen: str) -> str:
    """Контракт входа ветки (`add` / `rebuild`) для карантина, без падения на минимальном конфиге."""
    if action != "add" and gen:
        return gen
    model = (c.get("llm") or {}).get("model")
    if not model:
        return ""
    try:
        local = dossier_incremental.local_config(c)
        window = _generator_window(local, dossier_incremental.MIN_AUTO_CONTEXT)
        if action == "add":
            return dossier_incremental.incremental_input(str(model), window)
        return dossier.generator_input(str(model), window)
    except Exception:  # noqa: BLE001
        return ""


def _topic_input_key(action: str, members: list[str], files: dict,
                     loaded: dossier.DossierLoad, decision: dossier.Plan, sig: str) -> str:
    """Хеш входов темы (содержимое источников, байты досье, план, контракт ветки)."""
    if not sig:
        return ""
    member_hashes = [(m, files[m].get("sha256", "")) for m in sorted(members)]
    loaded_hash = hashlib.sha256(loaded.raw).hexdigest() if loaded.raw is not None else ""
    payload = json.dumps([action, sig, loaded_hash, member_hashes, sorted(decision.new)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def is_mass_refusal(attempts: int, refusals: int) -> bool:
    """Порог массового отказа для кода возврата 2 и гейта системных сбоев карантина."""
    return refusals >= max(3, attempts // 10)


LOCK_WAIT = 5 * 60          # дольше держит только зависший сосед


@contextlib.contextmanager
def _graph_lock(graph: pathlib.Path, wait: float = LOCK_WAIT):
    with graphs.mutation_lock(graph, _root(), wait) as taken:
        yield taken


# Бюджет шага по времени вместо потолка в штуках (№621): 12 тем за ночь на
# все графы разом уходили большому графу, а пять малых стояли без свежих
# досье с июля. Секунды, а не темы: ночь меряется часами. 2400 — 40 минут
# окна, по соглашению с индексом поиска (`MEMORY_INDEX_BUDGET` в nightly.sh).
DEFAULT_BUDGET_S = 2400
# Оценка темы, пока этот прогон не собрал ни одной: замер 18.10 — 37,6 с.
NEED_START_S = 40.0

# Шов часов: бюджет тесты судят подменённым временем, а не сном (как в mutate_check)
clock = time.monotonic
wall_clock = time.time   # потолок ночи — unix-время; тесты подменяют его отдельно от clock

# Классы кандидата: досье нет / отпечаток разошёлся / без изменений (только --full)
NEW, CHANGED, SAME = 1, 2, 3
_CLASS_WORD = {NEW: "новое", CHANGED: "изменилось", SAME: "без изменений"}


class _GraphRun:
    """Один граф за прогон: снимок источников, индекс и счётчики причин.

    Индекс — карта досье всех тем графа, а не только тех, что посетил
    прогон: темы сверх лимита, с отказом и не успевшие за ночь раньше
    выпадали из _index/_ИНДЕКС (аудит 17.08). Поэтому `entries` заполняется
    со скана записями с диска, а собранная тема заменяет свою запись. Досье
    темы, выпавшей из кластеров, в индекс не идёт — файл остаётся на диске
    (n841-out2 Haiku M1, out3 Sonnet M1).
    """

    def __init__(self, graph: pathlib.Path, files: dict, cl: dict, today: str, stamp: str,
                 gen: str = ""):
        self.graph, self.folder = graph, graph / CHAROITE.dossier_dir
        self.gen = gen            # `вход:` генератора этой ночи (№842)
        self.snapshot = dossier.GraphSnapshot(files, {}, {})
        self.addresses = None
        self.files, self.cl, self.today, self.stamp = files, cl, today, stamp
        self.reads = _DossierReads()
        self.entries: dict[str, dict] = {}
        self.pending = 0          # кандидатов графа ещё в очереди
        self.busy = False         # сосед держал замок дольше LOCK_WAIT
        self.indexed = False
        self.index_failed = False
        self.built = self.skipped = self.отказы = 0
        # Раздельно, иначе ночь с занятым графом выглядит как «всё без
        # изменений» (круг-2 по PR #438, DS Minor 9).
        self.unchanged = self.over_limit = self.locked = self.late = 0
        self.budget_stopped = 0   # попыток с моделью, оборванных по бюджету с нулевым коммитом
        self.changed = self.broken_manual = 0
        self.labeled = 0          # метка в теле при тех же источниках — эту ночь не трогаем
        self.revised = 0          # тело правила облачная ревизия (`ревизия:` в шапке) — не пересобираем
        self.quarantined = 0      # в карантине после повторных отказов на тех же входах (№1137)
        # без изменений, но тело собрано другим генератором / до метки `вход:` —
        # подмножество `unchanged`, их пересоберёт только `--full` (№842)
        self.other_input = self.no_input = 0
        self.graph_key = ""
        self.quarantine_entries: dict[str, dict] = {}
        self.quarantine_sigs: dict[str, str] = {}
        self.quarantine_clears: set[str] = set()
        self.quarantine_failures: dict[str, tuple[str, str, str]] = {}

    def keep(self, theme: str, members: list[str], loaded: dossier.DossierLoad, fp: str) -> None:
        """Неприменённая пересборка оставляет прежнее досье в индексе."""
        if loaded.state != "missing":
            self.entries[theme] = _index_entry_from_disk(theme, members, loaded, fp, self.today)

    def write_index(self, dry: bool) -> None:
        """Одна публикация из актуального графа под общим замком.

        Генерация остаётся снаружи; entries со скана не вправе вернуть
        удалённую тему или метаданные заменённого файла после «Забыть».
        """
        if self.indexed:
            return
        self.indexed = True
        try:
            if not dry and (self.entries or self.folder.is_dir()):
                with _graph_snapshot(self.graph, 0) as captured:
                    if captured is None:
                        print(f"  ⏸ {self.graph.name}: индекс не опубликован — замок графа недоступен")
                        self.index_failed = True
                        return
                    try:
                        dossier.rebuild_index(captured.graph, schema=CHAROITE, read=self.reads.current)
                    except OSError as e:
                        print(f"  ✗ {self.graph.name}: индекс не обновлён ({e})")
                        self.index_failed = True
        except BaseException:
            # Covers both g.done() and final cleanup; one flag per graph/run.
            self.index_failed = True
            raise

    def done(self, dry: bool) -> None:
        self.pending -= 1
        if self.pending == 0:
            self.write_index(dry)

    def result(self) -> dict:
        return {"граф": self.graph.name, "тем": len(self.cl), "собрано": self.built,
                "пропущено": self.skipped, "отказы": self.отказы, "битые": len(self.reads.damaged),
                "без_изменений": self.unchanged, "сверх_лимита": self.over_limit,
                "занят": self.locked, "не_успели": self.late,
                "правки_повреждены": self.broken_manual, "досье_изменилось": self.changed,
                "метка_в_теле": self.labeled,
                "ревизия": self.revised,
                "карантин": self.quarantined,
                "индекс_не_обновлён": self.index_failed,
                "другой_вход": self.other_input, "без_входа": self.no_input}

    def report(self) -> None:
        if self.skipped:
            print(f"  {self.graph.name}: пропущено {self.skipped}: без изменений {self.unchanged}, "
                  f"сверх лимита {self.over_limit}, граф занят {self.locked}, "
                  f"не успели за ночь {self.late}, правки автора повреждены {self.broken_manual}, "
                  f"досье изменилось {self.changed}, метка в теле {self.labeled}, "
                  f"ревизия {self.revised}, карантин {self.quarantined}")
        if self.gen and (self.other_input or self.no_input):
            print(f"  {self.graph.name}: без изменений, но собраны другим генератором {self.other_input}, "
                  f"без метки `вход:` {self.no_input} — ночь их не пересобирает (метка, не триггер)")


class Candidate:
    """Тема к сборке. Не dataclass: тесты грузят скрипт без записи в
    sys.modules, а dataclass ищет там свой модуль для строковых аннотаций."""

    def __init__(self, g: _GraphRun, theme: str, members: list[str], fp: str, cls: int,
                 собрано: str, loaded: dossier.DossierLoad, mtime: safe_write.Snapshot | None):
        self.g, self.theme, self.members, self.fp = g, theme, members, fp
        self.cls, self.собрано, self.loaded, self.mtime = cls, собрано, loaded, mtime


def _graph_snapshot(graph: pathlib.Path, wait: float = LOCK_WAIT):
    return graphs.mutation_snapshot(graph, _root(), wait)


def _scan(graph: pathlib.Path, full: bool, today: str, stamp: str,
          gen: str = "", *, quarantine_entries: dict[str, dict] | None = None,
          quarantine_sigs: dict[str, str] | None = None,
          now: float | None = None) -> tuple[_GraphRun, list[Candidate]]:
    addresses = graphs.mutation_addresses(graph, root=_root())
    snapshot = dossier.scan_snapshot(graph, schema=CHAROITE, strict=True)
    addresses.revalidate()
    files, backlinks = snapshot.files, snapshot.backlinks
    cl = dossier.clusters(files, backlinks, schema=CHAROITE) if files else {}
    g = _GraphRun(graph, files, cl, today, stamp, gen)
    g.snapshot, g.addresses, g.full = snapshot, addresses, full
    g.graph_key = graphs.quarantine_graph_key(addresses.graph)
    g.quarantine_entries = {} if quarantine_entries is None else quarantine_entries
    g.quarantine_sigs = {} if quarantine_sigs is None else quarantine_sigs
    now_ts = wall_clock() if now is None else now
    found = []
    active_inputs: dict[str, str] = {}
    for theme, members in cl.items():
        path = g.folder / f"{theme}.md"
        fp = dossier.fingerprint(members, files)
        loaded = g.reads.load(path)
        g.keep(theme, members, loaded, fp)
        decision = dossier.plan(loaded, members, snapshot, schema=CHAROITE,
                                on_disk=False, force=full)
        if decision.action in ("skip", "hold"):
            _record_plan(g, theme, loaded, decision)
            continue
        if not full and g.quarantine_entries:
            sig = g.quarantine_sigs.get(decision.action, "")
            ik = _topic_input_key(decision.action, members, files, loaded, decision, sig)
            tk = graphs.quarantine_topic_key(g.graph_key, theme)
            active_inputs[tk] = ik
            if graphs.is_dossier_quarantined(g.quarantine_entries, tk, ik, now=now_ts):
                g.skipped += 1
                g.quarantined += 1
                print(f"  ⏭ {g.graph.name} · {theme}: карантин — повторные отказы на тех же источниках (снять: --full)")
                continue
        cls = NEW if decision.reason == "new" else SAME if decision.reason == "forced" else CHANGED
        found.append(Candidate(g, theme, members, fp, cls, _собрано(loaded), loaded, safe_write.stat_snapshot(path)))
    if not full and g.quarantine_entries:
        g.quarantine_clears |= graphs.reconcile_graph_quarantine(
            g.quarantine_entries, g.graph_key, active_inputs)
    g.pending = len(found)
    return g, found


def _record_plan(g: _GraphRun, theme: str, loaded: dossier.DossierLoad,
                 decision: dossier.Plan) -> None:
    revised = dossier.revision(loaded.text)
    if revised:
        _skip_held(g, theme, revised, dossier.in_sync(loaded, dossier.fingerprint(g.cl.get(theme, []), g.files)))
    else:
        g.skipped += 1
    if decision.action == "skip" and not revised:
        if dossier.labeled_body(loaded.text):
            g.labeled += 1
            print(f"  ⏭ {g.graph.name} · {theme}: метка в теле — ночь не трогает")
        else:
            g.unchanged += 1
            _count_input(g, loaded)
    elif decision.action == "hold":
        g.отказы += int(decision.reason == "unreadable")
        g.broken_manual += int(decision.reason in ("unparsed", "no_composition"))
        if decision.reason == "rebuild_no_coverage":
            print(f"  ⏸ {g.graph.name} · {theme}: пересборка не вместит ни одной встречи в бюджет; "
                  f"ушли {list(decision.gone)} — не трогаю")
        elif decision.reason == "rebuild_loss":
            print(f"  {g.graph.name} · {theme} — в промпт не помещаются ранее учтённые встречи. "
                  f"Сохраняю досье. Ушли {list(decision.gone)}")
        elif decision.reason == "rebuild_stalled":
            print(f"  ⏸ {g.graph.name} · {theme}: пересборка не добавит новых встреч сверх состава (отложено {len(decision.new)}) — не трогаю")
        else:
            reason = "прежнее досье не прочитано" if decision.reason == "unreadable" else decision.reason
            print(f"  ⏸ {g.graph.name} · {theme}: {reason}; ушли {list(decision.gone)} — не трогаю")


def _count_input(g: _GraphRun, loaded: dossier.DossierLoad) -> None:
    """Тема без изменений: каким генератором собрано тело. Только счёт — смена
    генератора тему не пересобирает (№842, n843-in2 критика 2)."""
    if not g.gen:
        return
    was = dossier.read_input(loaded)
    if not was:
        g.no_input += 1
    elif was != g.gen:
        g.other_input += 1


def _skip_held(g: _GraphRun, theme: str, rev: str, same: bool) -> None:
    """Пропуск темы с ревизией в теле. Строка лога — только когда тема
    отстаёт от графа (вход n841-in1 DS M3)."""
    g.skipped += 1
    g.revised += 1
    if not same:
        print(f"  ⏭ {g.graph.name} · {theme}: ревизия {rev} — ночь не трогает; "
              "источники сменились (пересобрать — убрать строку `ревизия:` из шапки)")


def _graph_key(c: Candidate) -> tuple:
    """Порядок внутри графа: несобранные, потом давно собранные, потом крупные.
    Прежняя сортировка только по размеру отдавала все слоты ночи большим
    «несвежим» кластерам, а новые маленькие темы стояли в хвосте (аудит 26.08)."""
    return (c.cls, c.собрано, -len(c.members), c.theme.casefold(), c.theme)


def queue_order(candidates: list[Candidate]) -> list[Candidate]:
    """Одна очередь на все графы: по одной теме из каждого графа с работой
    раньше вторых тем. Круг — позиция темы в своём графе по `_graph_key`, и он
    старше класса: при классе впереди все новые темы большого графа шли бы
    раньше любой темы малого (вход in3 №621, DS C1 — первая тема малого графа
    на позиции 600)."""
    groups: dict[int, list[Candidate]] = {}
    for c in candidates:
        groups.setdefault(id(c.g), []).append(c)
    keyed = []
    for group in groups.values():
        for rnd, c in enumerate(sorted(group, key=_graph_key)):
            # круг и граф различают любые две темы: хвост ключа графа не нужен
            keyed.append(((rnd, c.cls, c.собрано, -len(c.members),
                           c.g.graph.name.casefold(), str(c.g.graph)), c))
    return [c for _, c in sorted(keyed, key=lambda kc: kc[0])]


def _input_refusal(g: _GraphRun, theme: str, members: list[str], loaded: dossier.DossierLoad,
                   decision: dossier.Plan, captured) -> str | None:
    """A visible refusal reason, or None, under the captured graph lock."""
    if g.addresses is not None:
        g.addresses.revalidate()
        if captured != g.addresses:
            return "изменились адреса графа"
    captured.revalidate()
    fresh = dossier.scan_snapshot(captured.graph, schema=CHAROITE, strict=True, warn_damaged=False)
    current = dossier.clusters(fresh.files, fresh.backlinks, schema=CHAROITE)
    if set(current.get(theme, [])) != set(members):
        return "изменился набор источников темы"
    if (fresh.redirects, fresh.stubs) != (g.snapshot.redirects, g.snapshot.stubs):
        return "изменились перенаправления графа"
    for name in members:
        # Cluster members belong to each captured files map; the fresh
        # membership was checked above before accessing either snapshot.
        before, after = g.files[name], fresh.files[name]
        for key in ("rel", "kind", "text", "mtime", "sha256", "identity", "physical"):
            if before.get(key) != after.get(key):
                return "источник изменён или заменён"
        if captured.bind(before["path"]).resolve() != after["path"].resolve():
            return "изменился путь источника"
    if dossier.plan(loaded, members, fresh, schema=CHAROITE, on_disk=True,
                    force=g.full) != decision:
        return "изменился план обновления"
    return None


def _append_result(loaded: dossier.DossierLoad, body: str | None, accepted: list[str],
                   rejected: list[str], g: _GraphRun, fp: str, *,
                   partial: bool = False) -> str:
    """Change only the body, append source citations, then stamp committed inputs."""
    if accepted and (not isinstance(body, str) or not body.strip()):
        telemetry.detail(telemetry.Detail.RENDER_INVALID)
        raise dossier_incremental.Refused("invalid rendered append", detail=telemetry.Detail.RENDER_INVALID)
    text = loaded.replace_body(body) if body is not None else loaded.raw.decode("utf-8")
    if accepted:
        parsed = dossier.DossierLoad("ok", text).parsed
        manual = next(s for s in parsed.sections if s.title == "Правки автора")
        # Normalize for span editing, then restore the original newline style.
        normalized = dossier.DossierLoad("ok", text).text
        groups: dict[str, list[str]] = {}
        for name in accepted:
            groups.setdefault(g.files[name]["kind"], []).append(name)
        citations = "".join(f"- **{kind}:** " + " · ".join(f"[[{n}]]" for n in sorted(names)) + "\n"
                            for kind, names in sorted(groups.items()))
        text = (normalized[:manual.start].rstrip() + "\n" + citations + "\n" + normalized[manual.start:])
        text = text.replace("\n", loaded.newline)
        composed = dossier.composition(loaded.text, schema=CHAROITE) or []
        canonical = {dossier._canon(name, g.snapshot) for name in composed} | set(accepted)
        text = dossier.with_composition(text, sorted(canonical))
        text = frontmatter.with_field(text, "собрано", g.today)
        # При частичном коммите прежний отпечаток сохраняется: полный `fp` пометил бы
        # недособранное досье как `in_sync`, позволив ревизии заморозить его в hold.
        if not partial:
            text = frontmatter.with_field(text, "отпечаток", fp)
        text = frontmatter.with_field(text, "источников", str(len({graph_names.link_target_stem(m[1])
                                     for m in dossier.LINK_RE.finditer(dossier.split_dossier(text)[2] or "")})))
    # Existing rejection entries expire when the body context changes. Preserve
    # their old versions so they are re-evaluated next time, rather than claiming
    # they were judged against the newly generated body.
    versions = dossier.rejection_versions(loaded.text or "")
    old_rejected = {dossier._canon(dossier.member_name(n), g.snapshot)
                    for n in frontmatter.list_field(loaded.text or "", dossier.REJECTED_FIELD)}
    all_rejected = (old_rejected | set(rejected)) - set(accepted)
    for name in rejected:
        versions[name] = dossier.rejection_version(loaded.text or "", name, g.files[name])
    text = frontmatter.set_list_field(text, dossier.REJECTED_FIELD, sorted(all_rejected))
    text = frontmatter.set_list_field(text, dossier.REJECTION_VERSIONS_FIELD,
                                     [f"{versions[n]}:{n}" for n in sorted(all_rejected) if n in versions])
    candidate = dossier.DossierLoad("ok", text)
    if not candidate.parsed.complete or candidate.refusal("review"):
        telemetry.detail(telemetry.Detail.RENDER_INVALID)
        raise dossier_incremental.Refused(
            candidate.parsed.reason or "invalid rendered append",
            detail=telemetry.Detail.RENDER_INVALID,
        )
    before_manual = next(s for s in loaded.parsed.sections if s.title == "Правки автора")
    after_manual = next(s for s in candidate.parsed.sections if s.title == "Правки автора")
    if (loaded.text or "")[before_manual.content:] != candidate.text[after_manual.content:]:
        telemetry.detail(telemetry.Detail.RENDER_INVALID)
        raise dossier_incremental.Refused("author payload changed", detail=telemetry.Detail.RENDER_INVALID)
    return text


_SPLITTABLE_DETAILS = frozenset({
    telemetry.Detail.SOURCE_UNATTRIBUTED,
    telemetry.Detail.JSON_MALFORMED,
    telemetry.Detail.JSON_SCHEMA,
    telemetry.Detail.SEMANTIC_QUOTE_RETRY_REJECTED,
    telemetry.Detail.SEMANTIC_CONSERVED_FALSE,
    telemetry.Detail.SEMANTIC_CORRECTIONS_INVALID,
    telemetry.Detail.SEMANTIC_SUPPORTED_FALSE,
    telemetry.Detail.SEMANTIC_UNCERTAIN,
    telemetry.Detail.SEMANTIC_REJECTED,
    telemetry.Detail.CLAIM_QUOTE_MISSING,
    telemetry.Detail.CLAIM_QUOTE_AMBIGUOUS,
    telemetry.Detail.CLAIM_UNCOVERED,
    telemetry.Detail.CLAIM_SOURCE_MISSING,
    telemetry.Detail.CLAIM_NOT_SUPPORTED,
    telemetry.Detail.CLAIM_NOT_RELEVANT,
    telemetry.Detail.AUDIT_SUPPORT_REJECTED,
    telemetry.Detail.AUDIT_TOPIC_REJECTED,
})


# Превентивное разбиение multi-source батча в `_append_sequential` (№1202):
# пачка крупнее 24k знаков (тело досье + новые источники) при заметном вкладе
# новых источников (> 4k) на локальных моделях с длинным prefill рискует
# пробить DOC_STREAM_TIMEOUT (300 с) до первого токена.
BATCH_SPLIT_CHARS = 24_000
MIN_SPLIT_SOURCES_CHARS = 4_000


def _should_presplit(loaded: dossier.DossierLoad, accepted: list[str], files: dict) -> bool:
    """Резать multi-source пачку до append, если велики и общий вход, и вклад новых источников."""
    sources_chars = sum(len(files[name].get("text") or "") for name in accepted)
    return (len(accepted) > 1
            and sources_chars > MIN_SPLIT_SOURCES_CHARS
            and len(loaded.parsed.body) + sources_chars > BATCH_SPLIT_CHARS)


# Базовый ориентир бюджета одной темы (№1306) и потолок при наличии очереди (№1811):
# при достаточном шаге тяжёлая тема получает больше 600 с (ориентир до 1800 с при 5400 с
# и очереди, и до всего остатка шага на последней теме), не расширяя предел шага, ночи и хвоста.
TOPIC_BUDGET_S = 600.0
TOPIC_BUDGET_MAX_S = 1800.0
TOPIC_QUEUE_SHARE_DIVISOR = 3
# Резерв внутри бюджета темы на фазу append после source_relevance: при длинной очереди
# новых источников не даёт source_relevance (включая повторы) сжечь бюджет темы в ноль.
RELEVANCE_APPEND_RESERVE_S = 240.0
# Пороги дорогого отбора: если один source_relevance (включая повторы) или суммарный отбор
# уже дороги, после первого принятого источника сужаем порцию до одного принятого источника,
# чтобы дать закончить его проверку и сохранить partial без потери работы.
EXPENSIVE_RELEVANCE_S = 90.0
EXPENSIVE_RELEVANCE_TOTAL_S = 180.0
APPEND_RESERVE_MULTIPLIER = 3.0
NIGHTLY_RUN_ID_ENV = "CHAROITE_NIGHTLY_RUN_ID"


def _topic_budget_s(step_rem: float | None, remaining_topics: int) -> float | None:
    """Адаптивный предел одной темы по остатку шага и размеру очереди."""
    if step_rem is None:
        return None
    rem = max(0.0, step_rem)
    if remaining_topics <= 1:
        return rem
    share = rem / min(remaining_topics, TOPIC_QUEUE_SHARE_DIVISOR)
    return min(rem, max(TOPIC_BUDGET_S, min(TOPIC_BUDGET_MAX_S, share)))


def _append_reserve_s(max_rel_s: float) -> float:
    """Резерв бюджета темы на append/audit после отбора источников."""
    return max(RELEVANCE_APPEND_RESERVE_S, max_rel_s * APPEND_RESERVE_MULTIPLIER)


class _MeetingStarted(dossier_incremental.BudgetExhausted):
    """Yield the model like a deadline, but do not report a timeout or quarantine."""


def _relevance_guard(budget_check, remaining_s, reserve_s: float):
    """Limit every request (including retries) once we have something to append."""
    def remaining() -> float | None:
        left = remaining_s()
        return None if left is None else max(0.0, left - reserve_s)

    def check() -> str | None:
        stop = budget_check() if budget_check is not None else None
        if stop:
            return stop
        left = remaining_s()
        if left is not None and left <= reserve_s:
            return f"резерв бюджета темы на добавку (осталось {left:.0f} с)"
        return None

    return dossier_incremental.budget_guard(check, remaining_s=remaining)


def _append_sequential(theme: str, loaded: dossier.DossierLoad, accepted: list[str],
                       files: dict, c: dict, *,
                       committed: list[str] | None = None,
                       stop_exc: list[Exception] | None = None,
                       batch_audit: bool | None = None) -> str:
    """Fallback when a multi-source batch hits context budget, attribution, JSON, or semantic limits: step one at a time.

    When `committed` is provided, preserves the verified prefix ONLY on operational `BudgetExhausted`
    (validation `Refused` rolls back cleanly so failed audits/conservation are never silently committed).
    """
    current = loaded
    body = ""
    extra = {"batch_audit": batch_audit} if batch_audit is not None else {}
    for idx, name in enumerate(accepted):
        telemetry.begin_attempt()
        if idx:
            step_text = loaded.replace_body(body)
            current = dossier.DossierLoad("ok", step_text, raw=step_text.encode("utf-8"))
        try:
            body = dossier_incremental.append(theme, current, [name], files, c, **extra)
        except dossier_incremental.BudgetExhausted as exc:
            if committed:
                if stop_exc is not None:
                    stop_exc.append(exc)
                return body
            raise
        if committed is not None:
            committed.append(name)
    return body


_QUARANTINABLE_DETAILS: frozenset[telemetry.Detail] = frozenset({
    telemetry.Detail.RELEVANCE_INCOMPLETE,
    telemetry.Detail.RELEVANCE_UNCERTAIN,
    telemetry.Detail.RELEVANCE_QUOTE_EMPTY,
    telemetry.Detail.RELEVANCE_QUOTE_MISSING,
    telemetry.Detail.LEDGER_MALFORMED,
    telemetry.Detail.LEDGER_SOURCE,
    telemetry.Detail.LEDGER_PLACEMENT,
    telemetry.Detail.SECTIONS_INVALID,
    telemetry.Detail.SPEAKER_LABELS,
    telemetry.Detail.LINKS_LOST,
    telemetry.Detail.SOURCE_UNATTRIBUTED,
    telemetry.Detail.CONSERVATION_LOST,
    telemetry.Detail.MARKUP_CHANGED,
    telemetry.Detail.SEMANTIC_REJECTED,
    telemetry.Detail.SEMANTIC_QUOTE_RETRY_REJECTED,
    telemetry.Detail.SEMANTIC_CONSERVED_FALSE,
    telemetry.Detail.SEMANTIC_CORRECTIONS_INVALID,
    telemetry.Detail.SEMANTIC_SUPPORTED_FALSE,
    telemetry.Detail.SEMANTIC_UNCERTAIN,
    telemetry.Detail.CLAIM_NOT_RELEVANT,
    telemetry.Detail.CLAIM_NOT_SUPPORTED,
    telemetry.Detail.CLAIM_MALFORMED,
    telemetry.Detail.CLAIM_QUOTE_MISSING,
    telemetry.Detail.CLAIM_QUOTE_AMBIGUOUS,
    telemetry.Detail.CLAIM_SPAN_MISSING,
    telemetry.Detail.CLAIM_UNCOVERED,
    telemetry.Detail.CLAIM_SOURCE_MISSING,
    telemetry.Detail.AUDIT_SUPPORT_REJECTED,
    telemetry.Detail.AUDIT_TOPIC_REJECTED,
    telemetry.Detail.RENDER_INVALID,
    telemetry.Detail.FORMAT_REFUSED,
})


def _refusal_detail(exc: dossier_incremental.Refused) -> telemetry.Detail | None:
    """Закрытый код отказа напрямую из Refused, без обратного чтения dossier_telemetry."""
    if exc.detail is not None:
        return exc.detail
    if exc.reason == telemetry.Reason.CONTEXT:
        return telemetry.Detail.CONTEXT_BUDGET
    return telemetry.detail_for_message(str(exc))


def _build(cand: Candidate, c: dict, lock_wait=lambda: LOCK_WAIT, *,
           budget_check=None, remaining_s=None) -> float | None:
    """Собрать одну тему. Возвращает секунды генерации — цену темы для
    `need`, без ожидания замка; None — модель не звали. Собрана ли тема —
    счётчик `g.built` (флаг рядом с ним мутанты #819 не видели); `lock_wait` —
    сколько ждать замок, считается в момент записи, после генерации."""
    g, theme, members, fp = cand.g, cand.theme, cand.members, cand.fp
    path = g.folder / f"{theme}.md"
    loaded = cand.loaded
    if safe_write.stat_snapshot(path) != cand.mtime:
        # Досье правили после скана (автор в Obsidian): снимок устарел, иначе
        # сверка после генерации выбросит её как «изменилось за время
        # генерации» (вход in3 №621, DS M2).
        loaded = g.reads.reload(path)
        g.keep(theme, members, loaded, fp)
    decision = dossier.plan(loaded, members, g.snapshot, schema=CHAROITE,
                            on_disk=False, force=g.full)
    if decision.action in ("skip", "hold"):
        g.keep(theme, members, loaded, fp)
        with telemetry.stage(telemetry.Stage.SCAN):
            telemetry.refusal(telemetry.Reason.INPUT)
        _record_plan(g, theme, loaded, decision)
        return None
    topic_key = graphs.quarantine_topic_key(g.graph_key, theme) if g.graph_key else ""
    sig = g.quarantine_sigs.get(decision.action, "")
    input_key = _topic_input_key(decision.action, members, g.files, loaded, decision, sig)
    if not g.full and topic_key and g.quarantine_entries:
        stored = g.quarantine_entries.get(topic_key)
        if stored and stored.get("input_key") == input_key:
            g.quarantine_clears.discard(topic_key)
        if graphs.is_dossier_quarantined(g.quarantine_entries, topic_key, input_key, now=wall_clock()):
            g.skipped += 1
            g.quarantined += 1
            print(f"  ⏭ {g.graph.name} · {theme}: карантин — повторные отказы на тех же источниках (снять: --full)")
            return None
    if decision.action == "add":
        why = loaded.refusal("edit")
        allowed, author_payload, failures = not why, None, int(bool(why))
    else:
        allowed, author_payload, failures = _manual_for_rebuild(theme, loaded)
    if not allowed:
        with telemetry.stage(telemetry.Stage.SCAN):
            telemetry.refusal(telemetry.Reason.INPUT)
        g.отказы += failures
        if failures == 0:
            # Отказ из-за повреждённых «Правок автора» — это пропуск темы,
            # а не молчание модели: тема уйдёт на следующую ночь.
            g.skipped += 1
            g.broken_manual += 1
        return None
    g0 = clock()
    body = ""
    fell_back: list = []
    entry_members = members
    partial_progress: tuple[int, int, Exception] | None = None
    if decision.action == "add":
        with dossier_incremental.budget_guard(budget_check, remaining_s=remaining_s), \
             dossier_incremental.batch_audit_mode(True):
            relevance_stop: dossier_incremental.BudgetExhausted | None = None
            relevance_budget_exhausted = False
            try:
                accepted, rejected = [], []
                max_rel_s = 0.0
                rel_total_s = 0.0
                # Judge sources independently. A costly pass stops after the first
                # useful batch. Unchecked sources stay pending, never rejected.
                for idx, name in enumerate(decision.new):
                    rem = None if remaining_s is None else remaining_s()
                    has_budget = rem is not None
                    reserve_s = _append_reserve_s(max_rel_s)
                    if accepted and has_budget and rem <= reserve_s:
                        relevance_stop = dossier_incremental.BudgetExhausted(
                            f"резерв бюджета темы на добавку (осталось {rem:.0f} с)",
                            reason=telemetry.Reason.INTERRUPTED,
                        )
                        break
                    reserve_guard_active = bool(accepted and has_budget)
                    rel_guard = (_relevance_guard(budget_check, remaining_s, reserve_s)
                                 if reserve_guard_active else contextlib.nullcontext())
                    rel_t0 = clock()
                    try:
                        with rel_guard, telemetry.stage(telemetry.Stage.SOURCE_RELEVANCE):
                            relevant = dossier_incremental.source_relevance(theme, loaded, name, g.files[name], c)
                            if type(relevant) is not bool:
                                raise dossier_incremental.Refused(
                                    "source relevance did not return a literal boolean",
                                    detail=telemetry.Detail.RELEVANCE_INCOMPLETE,
                                )
                    except dossier_incremental.BudgetExhausted as exc:
                        outer_stopped = isinstance(exc, _MeetingStarted) or (
                            budget_check is not None and bool(budget_check())
                        )
                        outer_rem = None if remaining_s is None else remaining_s()
                        if (reserve_guard_active and not outer_stopped and outer_rem is not None
                                and outer_rem >= dossier_incremental.MIN_CALL_WINDOW_S):
                            relevance_stop = exc
                            break
                        if rejected:
                            relevance_stop = exc
                            relevance_budget_exhausted = True
                            break
                        raise
                    rel_elapsed = max(0.0, clock() - rel_t0)
                    max_rel_s = max(max_rel_s, rel_elapsed)
                    rel_total_s += rel_elapsed
                    (accepted if relevant else rejected).append(name)
                    expensive_relevance = has_budget and (
                        max_rel_s >= EXPENSIVE_RELEVANCE_S or rel_total_s >= EXPENSIVE_RELEVANCE_TOTAL_S
                    )
                    if expensive_relevance and accepted and idx + 1 < len(decision.new):
                        relevance_stop = dossier_incremental.BudgetExhausted(
                            f"дорогой отбор источников ({rel_total_s:.0f} с) — сужаем порцию до {len(accepted)}",
                            reason=telemetry.Reason.INTERRUPTED,
                        )
                        break
                committed_accepted = [] if relevance_budget_exhausted else accepted
                if committed_accepted:
                    telemetry.begin_attempt()
                    try:
                        split = (
                            (len(committed_accepted) > 1 and expensive_relevance)
                            or _should_presplit(loaded, committed_accepted, g.files)
                        )
                        if not split:
                            try:
                                body = dossier_incremental.append(theme, loaded, committed_accepted, g.files, c)
                            except dossier_incremental.BudgetExhausted:
                                raise
                            except dossier_incremental.Refused as exc:
                                split = len(committed_accepted) > 1 and (
                                    exc.reason == telemetry.Reason.CONTEXT
                                    or _refusal_detail(exc) in _SPLITTABLE_DETAILS
                                )
                                if not split:
                                    raise
                        if split:
                            src_batch = committed_accepted
                            committed_accepted = []
                            tail_stop: list[Exception] = []
                            body = _append_sequential(theme, loaded, src_batch, g.files, c,
                                                      committed=committed_accepted, stop_exc=tail_stop)
                            # Only budget exhaustion can return a prefix. Validation failures propagate.
                            if tail_stop:
                                total_n = len(decision.new) if relevance_stop is not None else len(src_batch)
                                partial_progress = (len(committed_accepted), total_n, tail_stop[0])
                    except dossier_incremental.BudgetExhausted as exc:
                        if rejected:
                            committed_accepted = []
                            body = ""
                            partial_progress = (len(rejected), len(decision.new), exc)
                        else:
                            raise
                if not partial_progress and relevance_stop is not None:
                    done_n = len(committed_accepted) if committed_accepted else len(rejected)
                    partial_progress = (done_n, len(decision.new), relevance_stop)
                with telemetry.stage(telemetry.Stage.APPEND_COMMIT):
                    text = _append_result(loaded, body if committed_accepted else None,
                                          committed_accepted, rejected, g, fp, partial=bool(partial_progress))
                    if partial_progress:
                        composed = dossier.composition(text, schema=CHAROITE)
                        if not composed:
                            raise dossier_incremental.Refused("missing partial dossier composition",
                                                               detail=telemetry.Detail.RENDER_INVALID)
                        entry_members = composed
            except _MeetingStarted:
                raise
            except dossier_incremental.BudgetExhausted as e:
                print(f"  ⏹ {theme}: остановлено по бюджету ({e}) — без карантина, продолжим позже")
                g.skipped += 1
                g.late += 1
                g.budget_stopped += 1
                return clock() - g0
            except Exception as e:  # noqa: BLE001
                with _commit_section():
                    g.отказы += 1
                    if isinstance(e, dossier_incremental.Refused):
                        q_detail = _refusal_detail(e)
                        if relevance_stop is None and q_detail in _QUARANTINABLE_DETAILS and topic_key and input_key:
                            g.quarantine_failures[topic_key] = (g.graph_key, input_key, q_detail.value)
                if isinstance(e, dossier_incremental.Refused):
                    if e.detail is not None:
                        telemetry.detail(e.detail)
                    telemetry.record_refusal_message(str(e))
                telemetry.request_refusal(telemetry.Reason.VALIDATION if isinstance(e, dossier_incremental.Refused)
                                          else telemetry.exception_reason(e))
                print(f"  ✗ {theme}: добавка не принята ({type(e).__name__}: {e}) — источники остаются для повтора")
                return clock() - g0
    else:
        supplied = dossier.prompt_members(members, g.files, schema=CHAROITE)
        last_rebuild_detail: telemetry.Detail | None = None
        budget_stopped = False
        called_model = False
        with dossier_incremental.budget_guard(budget_check, remaining_s=remaining_s):
            for temperature in dossier.GEN_TEMPERATURES:
                if budget_check is not None:
                    stop = budget_check()
                    if stop:
                        print(f"  ⏹ {theme}: пересборка остановлена по бюджету ({stop}) — без карантина")
                        g.skipped += 1
                        g.late += 1
                        budget_stopped = True
                        break
                telemetry.begin_attempt()
                last_rebuild_detail = None
                try:
                    with telemetry.stage(telemetry.Stage.REBUILD):
                        called_model = True
                        raw_body = generate(theme, supplied, g.files, c, temperature=temperature, fell_back=fell_back)
                        body = "" if dossier.DossierLoad("ok", raw_body).parsed.protected else graph_names.unlabel_speakers(
                            dossier.trim_to_format(raw_body))
                except _MeetingStarted:
                    raise
                except dossier_incremental.BudgetExhausted as e:
                    print(f"  ⏹ {theme}: пересборка остановлена по бюджету ({e}) — без карантина")
                    g.skipped += 1
                    g.late += 1
                    budget_stopped = True
                    body = ""
                    break
                except Exception as e:  # noqa: BLE001
                    if isinstance(e, dossier_incremental.Refused):
                        q_detail = _refusal_detail(e)
                        if q_detail in _QUARANTINABLE_DETAILS:
                            last_rebuild_detail = q_detail
                        telemetry.request_refusal(e.reason or telemetry.Reason.VALIDATION)
                    else:
                        telemetry.request_refusal(telemetry.exception_reason(e))
                    print(f"  ⚠️ {theme}: сборка не завершена ({type(e).__name__}: {e})")
                    body = ""
                    break
                # Refuse protected output instead of hiding injected sections.
                if dossier.DossierLoad("ok", body).parsed.protected:
                    body = ""
                # Validate the fully rendered candidate, including preserved author
                # text, within the existing two-attempt malformed-output budget.
                gen = "" if fell_back and fell_back[-1] else g.gen
                text = dossier.render(theme, body, supplied, g.files, fp, g.today, gen,
                                      author_payload=author_payload)
                text = dossier.with_composition(text, [n for n in supplied if CHAROITE.is_meeting_folder(g.files[n]["kind"])])
                candidate = dossier.DossierLoad("ok", text)
                if dossier.looks_valid(body) and candidate.parsed.complete and not candidate.refusal("rebuild"):
                    break
                if raw_body:
                    last_rebuild_detail = telemetry.Detail.FORMAT_REFUSED
                with telemetry.stage(telemetry.Stage.REBUILD):
                    telemetry.refusal(telemetry.Reason.FORMAT if raw_body else telemetry.Reason.EMPTY)
                    telemetry.detail(telemetry.Detail.FORMAT_REFUSED if raw_body else telemetry.Detail.EMPTY_REPLY)
                print(f"  … {theme}: ответ не по формату (температура {temperature})")
                body = ""
        if budget_stopped:
            if called_model:
                g.budget_stopped += 1
            return (clock() - g0) if called_model else None
    if not body and decision.action != "add":
        # Брак дважды подряд — тот же отказ, что и исключение: тема
        # осталась без разбора. Раньше он не считался, ночь при
        # «Принято, что дальше?» на всех темах выходила с кодом 0 и
        # статусом «ok» (аудит 17.08). Прежнее досье в индексе остаётся.
        with _commit_section():
            g.отказы += 1
            if last_rebuild_detail in _QUARANTINABLE_DETAILS and topic_key and input_key:
                g.quarantine_failures[topic_key] = (g.graph_key, input_key, last_rebuild_detail.value)
        return clock() - g0
    gen_s = clock() - g0

    copy = None
    wait = lock_wait()
    with _graph_snapshot(g.graph, wait) as captured:
        if captured is None:
            # Занятость — свойство графа на прогон, а не темы: без отметки
            # каждая его тема ждала бы замок пять минут после генерации, и
            # бюджет ушёл бы на ожидание (вход in3 №621, Haiku C1, Sonnet I3).
            print(f"  ⏸ {g.graph.name}: замок графа не взят за {wait:.0f} с "
                  "— его темы уйдут на следующую ночь")
            # Ожидание в ноль — это вышедшая ночь или бюджет, а не сосед:
            # хвост с верной причиной отдаст _drive (выход out3 №621).
            g.busy = wait > 0
            g.skipped += 1
            g.locked += 1
            return gen_s
        path = captured.bind(path)
        folder = captured.bind(g.folder)
        # Снимок — до сверочного чтения: правка автора между сверкой и
        # replace не затирается, запись идёт через гейт `expect` (выход out2
        # №621, DS C1; окно было и в базе).
        snap = safe_write.stat_snapshot(path)
        # Второе чтение только сверяет и ничего не решает — решение 3 («одно чтение на тему») держится на снимке `loaded`, а в `битые` попадает только `reads`.
        fresh = dossier.load_dossier(path)
        if fresh.state != loaded.state or fresh.raw != loaded.raw:
            print(f"  ⏸ {theme}: досье изменилось за время генерации — "
                  "тема уйдёт на следующую ночь")
            g.skipped += 1
            g.changed += 1
            g.keep(theme, members, fresh, fp)
            return gen_s
        try:
            input_refusal = _input_refusal(g, theme, members, loaded, decision, captured)
        except (OSError, ValueError):
            input_refusal = "не удалось повторно проверить источники"
        if input_refusal is not None:
            # Источник удалён или поправлен после скана («забыть встречу» посреди ночи):
            # тело собрано по снимку с текстом ушедшей встречи и записалось бы с отпечатком
            # несуществующего состава. Сверка — под замком, который берёт и «забыть»
            # (круг n841-opus-fix DS I2)
            print(f"  ⏸ {theme}: источники изменились за время генерации — "
                  f"тема уйдёт на следующую ночь ({input_refusal})")
            g.skipped += 1
            g.changed += 1
            g.keep(theme, members, fresh, fp)
            return gen_s
        if snap is None and fresh.state != "missing":
            # stat не прочёл файл, который читается: без снимка гейт слеп,
            # и «не сосчитать» стало бы «файла нет» (выход out3 №621, DS I1).
            print(f"  ⏸ {theme}: досье не дало снимок перед записью — тема уйдёт на следующую ночь")
            g.skipped += 1
            g.changed += 1
            g.keep(theme, members, fresh, fp)
            return gen_s
        # копия прежнего досье: пересборка сохраняла только «Правки автора» и
        # стирала тело с редактурой облачной ревизии без единой копии
        # (аудит 13.09, GLM C1); тот же .backup/, что у ревизии. Не вышла
        # копия — тему не перезаписываем, остальные не теряем (DS I2 / GLM I1 по #561)
        try:
            copy = dossier.backup(folder, g.stamp, path)
        except OSError as e:
            g.отказы += 1
            with telemetry.stage(telemetry.Stage.APPEND_COMMIT if decision.action == "add" else telemetry.Stage.REBUILD):
                telemetry.refusal(telemetry.Reason.IO)
            print(f"  ✗ {theme}: копия прежнего досье не сделана ({e}) — не перезаписываю")
            return gen_s
        stored_fp = dossier.read_fingerprint(loaded) if partial_progress else fp
        body_for_keys = body if body else loaded.parsed.body
        entry = {
            "тема": theme, "файл": f"{CHAROITE.dossier_dir}/{theme}.md",
            "источников": len(entry_members), "собрано": g.today, "отпечаток": stored_fp,
            "ключи": dossier.keywords(theme + " " + " ".join(entry_members) + " " + body_for_keys),
        }
        try:
            input_refusal = _input_refusal(g, theme, members, loaded, decision, captured)
        except (OSError, ValueError):
            input_refusal = "не удалось повторно проверить источники"
        if input_refusal is not None:
            print(f"  ⏸ {theme}: источники или адрес графа изменились перед записью — повторю позже ({input_refusal})")
            g.skipped += 1
            g.changed += 1
            return gen_s
        with _commit_section():
            written = safe_write.write_text(path, text, expect=snap, expect_absent=snap is None)
            if written:
                g.built += 1
                if topic_key:
                    g.quarantine_clears.add(topic_key)
                    g.quarantine_failures.pop(topic_key, None)
                g.entries[theme] = entry
                if partial_progress:
                    g.late += 1
        if not written:
            print(f"  ⏸ {theme}: досье изменилось перед записью — тема уйдёт на следующую ночь")
            g.skipped += 1
            g.changed += 1
            g.keep(theme, members, dossier.load_dossier(path), fp)
            return gen_s
    if partial_progress:
        completed, total, stop = partial_progress
        print(f"  ◐ {theme}: частичный прогресс {completed}/{total} источников "
              f"({stop}) — без карантина, остаток на следующую ночь")
    if copy is not None:
        print(f"  копия прежнего досье: {CHAROITE.dossier_dir}/.backup/{g.stamp}/")
    print(f"  ✓ {g.graph.name} · {theme}: {len(entry_members)} источников, {len(body_for_keys)} зн., {gen_s:.0f}с")
    return gen_s


def _tail(queue: list[Candidate], reason: str, dry: bool, full: bool) -> None:
    """Остаток очереди — на завтра. Записи с диска у этих тем уже в индексе:
    голый break отдавал write_index посещённый префикс, и _index/_ИНДЕКС
    терял темы — регресс бага 17.08 (круг по PR #363, GLM)."""
    # темы без изменений берёт только --full: у них «завтра» — следующий ручной --full (выход out2 №749, DS M4; №809)
    later = ", без изменений — в следующую полную пересборку" if full else ""
    print(f"  ⏹ {reason} — остальные темы завтра{later}")
    for cand in queue:
        cand.g.skipped += 1          # сводка не врёт про хвост (круг-2, DS)
        cand.g.late += 1
        cand.g.done(dry)


def _rest(budget: float | None, started: float) -> float | None:
    """Остаток шага: свой бюджет по `clock`, резерв хвоста ночи по стене."""
    return live_gate.step_left(budget, started, clock(), wall=wall_clock)


def _short(budget: float | None, started: float, need: float) -> bool:
    rest = _rest(budget, started)
    return rest is not None and rest < need


def _why_short(budget: float | None, started: float) -> str:
    """Что кончилось: свой бюджет шага или ночь до резерва хвоста — в логе
    разное (выход out1 №749, DS I2: «бюджет вышел» при обрезке ночью врал)."""
    own = None if budget is None else budget - (clock() - started)
    night = live_gate.night_left(wall=wall_clock)
    if night is not None and (own is None or night < own):
        return "до конца ночи — только время шагов после досье"
    return "бюджет шага досье вышел"


def _drive(queue: list[Candidate], c: dict, *, full: bool, dry: bool,
           limit: int | None, budget_s: float | None, started: float,
           on_attempt=None) -> int:
    """Вернуть число попыток обработки тем для порога массовых отказов.

    Включает подготовку запроса, даже если поток не открылся. Входы в
    потоковый адаптер считаются отдельно в adapter_stream_entries.
    """
    c_telemetry = telemetry.current() or telemetry.Collector()
    attempts = 0
    built = 0                 # --limit — потолок прогона, а не графа (аудит 26.08, Codex)
    spent_total = 0.0         # время завершённых генераций, включая отказы
    spent_count = 0
    budget = budget_s   # решён в main: --full без бюджета — None (№749)
    # pending includes this graph's current topic until done(). A lock failure
    # retires all its remaining topics from the budget calculation at once.
    active_remaining = sum(not item.g.busy for item in queue)
    for i, cand in enumerate(queue):
        g = cand.g
        if dry:
            print(f"  [план] {g.graph.name} · {cand.theme}: {len(cand.members)} источников"
                  f" ({_CLASS_WORD[cand.cls]})")
            g.built += 1
            g.done(dry)
            continue
        if g.busy:
            g.skipped += 1
            g.locked += 1
            g.done(dry)
            continue
        if not full and limit is not None and built >= limit:
            g.skipped += 1
            g.over_limit += 1
            g.done(dry)
            continue
        need = min(spent_total / spent_count, TOPIC_BUDGET_S) if spent_count else NEED_START_S
        if _short(budget, started, need):
            _tail(queue[i:], _why_short(budget, started), dry, full)
            break
        # Утренняя встреча посреди хвоста ночи: пока суфлёр слушает, модель
        # его — досье подождёт, но не дольше остатка шага. Окно — одна
        # дверь у владельца гейта, потолок ночи внутри.
        rest = _rest(budget, started)
        gate = {} if rest is None else {"default": rest}
        root = _root()
        if not live_gate.night_window_open(root, what="досье", clock=wall_clock, **gate):
            _tail(queue[i:], "время ночного прогона вышло", dry, full)
            break
        if _short(budget, started, need):
            _tail(queue[i:], _why_short(budget, started) + ", пока ждали конца встречи", dry, full)
            break
        # Замок ждёт не дольше остатка шага: пять минут соседа на последней
        # теме перебирали бы бюджет на всё ожидание (выход out1 №621, Sonnet I2).
        def lock_wait() -> float:
            # и потолок ночи — у его владельца (выход out2 №621, Sonnet I1)
            rest = _rest(budget, started)
            return live_gate.night_wait_cap(
                LOCK_WAIT if rest is None else min(LOCK_WAIT, rest), now=wall_clock)
        topic_started = clock()
        remaining_topics = active_remaining
        if not full and limit is not None:
            remaining_topics = min(remaining_topics, limit - built)
        topic_limit = (
            None if budget is None
            else _topic_budget_s(_rest(budget, started), remaining_topics)
        )

        def topic_remaining_s() -> float | None:
            step_rem = _rest(budget, started)
            if topic_limit is None:
                return step_rem
            # A finite step always has a deadline, even without a night window.
            topic_rem = max(0.0, topic_limit - (clock() - topic_started))
            return topic_rem if step_rem is None else min(step_rem, topic_rem)

        def topic_budget_check() -> str | None:
            # A long topic can outlast the idle window. Check at each model
            # admission and stream boundary, including relevance retries.
            if live_gate.daemon_alive(root):
                telemetry.refusal(telemetry.Reason.INTERRUPTED)
                raise _MeetingStarted("началась встреча", reason=telemetry.Reason.INTERRUPTED)
            step_left = _rest(budget, started)
            if step_left is not None and step_left <= 0:
                return _why_short(budget, started)
            if topic_limit is not None and (clock() - topic_started) >= topic_limit:
                return f"бюджет темы досье вышел ({topic_limit:.0f} с)"
            return None

        refused, before, late_before, bs_before = g.отказы, g.built, g.late, g.budget_stopped
        gen_s: float | None = None
        requests_before = c_telemetry.requests
        with c_telemetry.topic():
            try:
                gen_s = _build(cand, c, lock_wait, budget_check=topic_budget_check, remaining_s=topic_remaining_s)
            except _MeetingStarted:
                g.skipped += 1
                g.late += 1
                print(f"  ⏹ {cand.theme}: началась встреча — уступаю модель, продолжим позже")
            finally:
                # A deferred SIGTERM can arrive after replace or during reporting.
                # Count what reached disk even if this topic did not return normally.
                committed = g.built - before
                attempted = (
                    gen_s is not None or g.отказы > refused or committed > 0
                    or c_telemetry.requests > requests_before
                )
                if attempted:
                    attempts += 1
                    if on_attempt is not None:
                        on_attempt()
                c_telemetry.complete_topic(
                    attempted=attempted, committed=committed, refused=g.отказы - refused,
                    partial=committed if g.late > late_before else 0,
                    budget_stopped=g.budget_stopped - bs_before,
                )
        # Partial work and timeouts do not predict a complete generation.
        # The step still pays the full elapsed cost through _rest().
        if gen_s is not None and g.late == late_before:
            spent_total += gen_s
            spent_count += 1
        built += g.built - before
        active_remaining -= g.pending if g.busy else 1
        g.done(dry)
    return attempts


class RunResult:
    """Итог прогона: графы, попытки с моделью, графы с упавшим сканом."""

    def __init__(self):
        self.graphs: list[_GraphRun] = []
        self.attempts = 0
        self.scan_failed: list[str] = []
        self.telemetry = telemetry.Collector(nightly_run_id=os.environ.get(NIGHTLY_RUN_ID_ENV))


def _write_telemetry_sidecar(root: pathlib.Path, snap: dict) -> None:
    target = charoite_paths.log_path(root, "dossier_telemetry")
    payload = json.dumps({"generated": datetime.now().isoformat(timespec="seconds"), **snap},
                         ensure_ascii=False, indent=2) + "\n"
    try:
        charoite_paths.secure_dir(target.parent)
        safe_write.write_text(target, payload, mode=0o600)
    except OSError as exc:
        with contextlib.suppress(OSError):
            target.unlink(missing_ok=True)
        print(f"dossier_telemetry_sidecar_failed: {type(exc).__name__}", file=sys.stderr)


def run_all(paths: list[pathlib.Path], c: dict, *, full: bool, dry: bool,
            limit: int | None = None, budget_s: float | None = None,
            started: float | None = None, on_telemetry=None) -> "RunResult":
    """Все графы одной очередью: скан всех, порядок `queue_order`, сборка до
    бюджета. Индекс каждого графа пишется, даже если прогон оборвался."""
    started = clock() if started is None else started
    today = date.today().isoformat()
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")   # штамп копий .backup/, с секундами как у ревизии
    out = RunResult()
    with out.telemetry.activate(on_emit=on_telemetry):
        gen = generator_label(c)
        run_now = wall_clock()
        quarantine_sigs = {
            "add": _quarantine_signature("add", c, gen),
            "rebuild": _quarantine_signature("rebuild", c, gen),
        }
        quarantine_entries = {} if full else graphs.read_dossier_quarantine(_root(), now=run_now)
        candidates: list[Candidate] = []
        original_error = False
        interrupted = False

        def _count_attempt() -> None:
            out.attempts += 1

        try:
            for path in paths:
                # Граф — единица отказа: прежний цикл по графам успевал собрать
                # графы до сломанного, а общий скан без этой границы отменял бы
                # работу всех (выход out1 №621, Sonnet I1, DS I1).
                try:
                    g, found = _scan(path, full, today, stamp, gen,
                                     quarantine_entries=quarantine_entries,
                                     quarantine_sigs=quarantine_sigs, now=run_now)
                except Exception as e:  # noqa: BLE001
                    print(f"⚠️ скан {path.name} не удался ({type(e).__name__}: {e}) — граф пропущен")
                    out.scan_failed.append(path.name)
                    continue
                out.telemetry.scanned(topics=len(g.cl), refused=g.отказы, quarantined=g.quarantined)
                out.graphs.append(g)
                candidates += found
                print(f"скан {path.name}: тем {len(g.cl)}, к сборке {len(found)}")
            out.attempts = _drive(queue_order(candidates), c, full=full, dry=dry, limit=limit,
                                  budget_s=budget_s, started=started, on_attempt=_count_attempt)
            if not dry and dossier_compaction.compaction_enabled(c):
                for g in out.graphs:
                    dossier_compaction_runner.compact_graph_dossiers(
                        g, c, root=_root(), budget_s=budget_s, started=started,
                        graph_snapshot=_graph_snapshot, clock=clock, wall_clock=wall_clock,
                    )
        except SystemExit as exc:
            original_error = True
            interrupted = exc.code == 143
            raise
        except BaseException:
            original_error = True
            raise
        finally:
            # Исключение или SIGTERM посреди очереди не оставляет графы со старым
            # индексом (вход in3 №621, Sonnet I2, DS I2).
            try:
                for g in out.graphs:
                    try:
                        g.write_index(dry)
                    except BaseException:
                        g.index_failed = True
                        if not original_error:
                            raise
            finally:
                try:
                    if not dry:
                        clears: set[str] = set()
                        for g in out.graphs:
                            clears |= g.quarantine_clears
                        total_refusals = sum(g.отказы for g in out.graphs)
                        quarantinable_refusals = sum(len(g.quarantine_failures) for g in out.graphs)
                        non_quarantinable_refusals = max(0, total_refusals - quarantinable_refusals)
                        failures: dict[str, tuple[str, str, str]] = {}
                        if (not full and (not original_error or interrupted)
                                and not any(g.index_failed for g in out.graphs)
                                and not is_mass_refusal(out.attempts, non_quarantinable_refusals)):
                            for g in out.graphs:
                                failures.update(g.quarantine_failures)
                        graphs.commit_dossier_quarantine(_root(), clears, failures, now=wall_clock())
                finally:
                    out.telemetry.scan_failed = len(out.scan_failed)
                    out.telemetry.index_failed = sum(g.index_failed for g in out.graphs)
                    out.telemetry.quarantined_topics = sum(g.quarantined for g in out.graphs)
    return out


def run(graph: pathlib.Path, c: dict, full: bool, dry: bool, limit: int | None,
        budget_s: float | None = None) -> dict:
    """Один граф — та же очередь из одного графа."""
    result = run_all([graph], c, full=full, dry=dry, limit=limit, budget_s=budget_s)
    if not result.graphs:
        raise RuntimeError(f"скан графа {graph} не удался")
    g = result.graphs[0]
    g.report()
    return g.result()


def _собрано(source: pathlib.Path | dossier.DossierLoad) -> str:
    import re
    loaded = dossier.load_dossier(source) if isinstance(source, pathlib.Path) else source
    m = re.search(r"^собрано:\s*(\S+)", (loaded.text or "")[:400], re.M)
    try:
        return date.fromisoformat(m.group(1)).isoformat() if m else ""
    except ValueError:
        return ""


def resolve_budget(budget_s: float | None, full: bool) -> float | None:
    """Бюджет прогона — одно место, `_drive` о `--full` не знает.

    Не задан: `--full` — без бюджета (ручная пересборка «всего»), иначе
    умолчание. Ноль, минус, nan и inf — не «ничего не делать» и не «вечно»,
    а забытое значение (выход out3 №621), и с `--full` тоже. Резерв хвоста
    ночи сюда не входит: его `_drive` проверяет по стене на каждой теме
    (`live_gate.step_left`).
    """
    if budget_s is None:
        return None if full else DEFAULT_BUDGET_S
    if not (math.isfinite(budget_s) and budget_s > 0):   # и nan, inf (выход out1, Haiku M2)
        return DEFAULT_BUDGET_S
    return budget_s


# The CLI handles SIGTERM on the main thread. Only defer it while publishing
# one result, never during inference, lock acquisition or reporting.
_deferred_term: list[bool] = []


@contextlib.contextmanager
def _commit_section():
    _deferred_term.append(False)
    try:
        yield
    finally:
        requested = _deferred_term.pop()
    if requested:
        raise SystemExit(143)


def _terminate(signum, frame):  # noqa: ARG001
    """SIGTERM потолка ночи — в SystemExit, чтобы `finally` прогона дописал
    индексы графов (вход in3 №621, Sonnet I2)."""
    if _deferred_term:
        _deferred_term[-1] = True
        return
    raise SystemExit(143)


def main() -> int:
    charoite_paths.harden_umask()   # досье по темам встреч — только владельцу (№385)
    started = clock()   # бюджет — со старта, скан всех графов внутри него (вход in3, DS I3)
    ap = argparse.ArgumentParser(description="Ночная сборка досье по темам графа")
    ap.add_argument("--graph", help="путь к графу")
    ap.add_argument("--all-graphs", action="store_true", help="все графы vault")
    ap.add_argument("--full", action="store_true",
                    help="пересобрать все темы (без --budget-s — без бюджета)")
    ap.add_argument("--dry", action="store_true", help="показать план, не писать")
    ap.add_argument("--budget-s", type=float, default=None,
                    help=f"бюджет шага в секундах (по умолчанию {DEFAULT_BUDGET_S}); "
                         "остаток очереди — на завтра")
    ap.add_argument("--limit", type=int, default=None, help="ручной потолок тем за прогон")
    ap.add_argument("--find", help="проверить, что найдётся по запросу")
    args = ap.parse_args()
    args.budget_s = resolve_budget(args.budget_s, args.full)
    c = cfg()

    if args.find:
        graph = pathlib.Path(args.graph).expanduser() if args.graph else default_graph(c)
        hits = dossier.lookup(graph / CHAROITE.dossier_dir, args.find)
        if not hits:
            print("досье не найдено — поиск пойдёт по графу")
            return 0
        for h in hits:
            print(f"{h['счёт']:>5}  {h['тема']}  ({h['источников']} источников, {h['собрано']})")
            print(f"       {h['файл']}")
        return 0

    graph_paths = all_graphs() if args.all_graphs else [
        pathlib.Path(args.graph).expanduser() if args.graph else default_graph(c)]
    present = []
    for g in graph_paths:
        if g.is_dir():
            present.append(g)
        else:
            print(f"{g}: нет такой папки")
            if args.graph and not args.all_graphs:
                return 1

    signal.signal(signal.SIGTERM, _terminate)
    sidecar = None if args.dry else (lambda snap: _write_telemetry_sidecar(_root(), snap))
    result = run_all(present, c, full=args.full, dry=args.dry, limit=args.limit,
                     budget_s=args.budget_s, started=started, on_telemetry=sidecar)
    total = отказов = 0
    for g in result.graphs:
        r = g.result()
        print(f"=== {r['граф']}: тем: {r['тем']}, собрано: {r['собрано']}, пропущено: {r['пропущено']}, битые: {r['битые']}"
              + (f", отказов сборки: {r['отказы']}" if r["отказы"] else ""))
        g.report()
        total += r["собрано"]
        отказов += r["отказы"]

    print(f"итого собрано досье: {total}")
    попыток = result.attempts
    if отказов:
        print(f"отказов сборки: {отказов} из {попыток} попыток")
    # Повторяющиеся отказы сборки — это не успех.
    #
    # 12.08 локальный сервер лёг посреди прогона: 258 тем ушли без разбора,
    # а шаг закончился нулём — и статус ночи получился «ok». Досье не
    # собрались, граф черствел, и заметить это можно было только вручную
    # читая лог. Единичный отказ случается и на живой модели, поэтому порог,
    # а не «любой отказ». Знаменатель — попытки, а не темы: бюджет пускает
    # 40–80 попыток из ~950 тем, и порог по темам не срабатывал бы вовсе
    # (вход in3 №621, Sonnet I1).
    if result.scan_failed:   # до порога: код 2 не прячет пропавший граф (выход out2 №621)
        print(f"⚠️ скан не удался: {', '.join(result.scan_failed)}")
    if is_mass_refusal(попыток, отказов):
        return 4 if result.scan_failed else 2   # 4 — и то и другое (выход out3 №621)
    if result.scan_failed or any(g.index_failed for g in result.graphs):
        return 1
    budget_stopped = sum(g.budget_stopped for g in result.graphs)
    if total == 0 and budget_stopped and is_mass_refusal(попыток, отказов + budget_stopped):
        print(f"⏹ ни одно досье не собрано: {budget_stopped} из {попыток} попыток остановлено по бюджету")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
