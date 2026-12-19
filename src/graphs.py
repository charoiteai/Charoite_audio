"""Где лежат графы и дверь окружения приложения к слою графа — для дневного и ночного контура.

`open_search` и `revise_cores` собирают то, чего модули графа не знают сами: каталог кэша
векторов и ночное окно живой встречи (№365).

Vault — это папка НАД графом: `sufler.graph_dir` указывает на ~/Vault/Работа,
а ночью надо обойти и ~/Vault/Личное. Смотрим туда и в стандартный
iCloud-Obsidian: одного захардкоженного пути мало для машины, где Obsidian
живёт не в iCloud, — а раньше ровно его отсутствие валило первый шаг ночной
джобы. «Обходить нечего» — пустой список, а не авария.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import contextlib
import pathlib
import re
import sys
import time

import once
import charoite_paths
from charoite_paths import resolve_root

ICLOUD = pathlib.Path.home() / "Library/Mobile Documents/iCloud~md~obsidian/Documents"


def data_root() -> pathlib.Path:
    """Где лежат данные человека — спрашиваем канон, своего ответа нет.

    Хозяин корня — точка входа, которая его назвала (`charoite_paths.use_data_root`),
    а хранит его канон путей: корень один на процесс и спрашивают его все
    слои. Пока сеттер стоял здесь, в графовом модуле, процесс мог разъехаться
    сам с собой — граф читал названный корень, а слой моделей выводил свой из
    положения файла, и расхождение было немым (круг 1 по коду №327, DS C2).

    Порядок ответа канона: названный корень → `CHAROITE_ROOT` → положение
    файла. Последнее верно, только пока модуль лежит в дереве репозитория; из
    установленного пакета оно дало бы `site-packages`, то есть дефолты вместо
    настроек человека.
    """
    return resolve_root(__file__)


def search_cache_dir() -> pathlib.Path:
    """Каталог кэша векторов поиска по графу — одно место на всех, кто строит индекс.

    Индекс поиска корня данных не знает: каталог кэша ему передают
    (`GraphSearch(data_dir=…)`). Писатели векторов (разбор встречи, ночь, бенч) и
    читатель (демон) обязаны собрать один и тот же путь, иначе демон не увидит ни
    одного вектора, а ночь напишет «всё собрано» (Opus I5 входного круга №365)."""
    return data_root() / "data"


def open_search(graph: pathlib.Path, embedder):
    """Индекс поиска по графу для приложения — единственный конструктор с окружением.

    Модуль графа окружения не знает: каталог кэша векторов ему передают, и писатели
    векторов (разбор встречи, ночь, бенч) с читателем (демон) обязаны передать один и
    тот же. Пять мест вызова держали пять копий выражения, и ни одну не закреплял тест
    (Opus I1 круга 1 по коду №365). Копия теперь одна — здесь; `GraphSearch(` мимо этой
    функции сторож раскладки не пропускает (`ENV_SEAMS` в scripts/layout_map.py)."""
    from charoite_graph import graph_search
    from charoite_schema import CHAROITE
    # схема хранилища — значение владельца; пакет берёт её параметром (№422)
    return graph_search.GraphSearch(graph, embedder=embedder, data_dir=search_cache_dir(),
                                    schema=CHAROITE)


def open_projection(graph: pathlib.Path, *, sync: bool = True,
                    min_sync_interval_s: float = 0.0):
    """Rebuildable SQLite projection over the graph folder under `data/` cache.

    Always indexes the full graph (`include_archive=True`) into one shared SQLite
    cache per graph directory; archive visibility is strictly controlled at query time.
    """
    from charoite_graph import graph_projection
    from charoite_schema import CHAROITE
    cache_dir = search_cache_dir() / "graph_projection"
    if cache_dir.is_symlink() or cache_dir.parent.is_symlink():
        raise ValueError("unsafe projection cache path")
    return graph_projection.open_projection(
        graph, cache_dir, schema=CHAROITE, include_archive=True, sync=sync,
        min_sync_interval_s=min_sync_interval_s,
    )


def revise_cores(graph: pathlib.Path, **kw) -> dict:
    """Ревизия ядер с ночным окном приложения — одна дверь для дневного и ночного пути.

    Окно — ожидание живой встречи с потолком и конец ночи (`live_gate.night_window_open`)
    — вшито здесь, своё передать нельзя: `may_continue` в `kw` даёт TypeError. Пока окно
    собирал каждый вызывающий, дневной путь не проверял ни один тест, а `except Exception`
    вокруг него превращал недостающий параметр в строку лога (Opus C1 круга 1 по коду
    №365). `tier3.revise(` мимо этой функции сторож раскладки не пропускает."""
    import live_gate
    import tier3
    return tier3.revise(graph, may_continue=lambda: live_gate.night_window_open(data_root(), what="ревизия ядер"),
                        **kw)


def config_path() -> pathlib.Path:
    """Конфиг живёт в корне ДАННЫХ, а не рядом с кодом.

    В бандловой установке код лежит в read-only `.app`, и чтение «рядом с
    собой» давало пустой словарь — то есть дефолты вместо настроек человека:
    ночная ревизия ядер так не видела бы выключатель профиля (ревью 19.08,
    второй круг DeepSeek). Функция, а не константа: корень теперь известен не
    на импорте, а когда его задал вызывающий.
    """
    return data_root() / "config" / "config.yaml"


def load_config() -> dict:
    """config.yaml целиком; {} — файла нет, он битый или корень не назван (пути
    fail-closed). Контракт «всегда словарь» прежний; битый файл и неназванный
    корень оставляют строку в stderr, отсутствие файла — нормальное состояние
    свежей установки — молчит (№405, DS I2/I3 круга 2)."""
    try:
        import yaml
    except ImportError:
        return {}
    try:
        path = config_path()
    except RuntimeError as e:          # корень данных не назван
        once.say(("config", "корень не назван"),
                 f"config: корень данных не назван — беру умолчания ({e})")
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, RecursionError, yaml.YAMLError) as e:   # глубокая вложенность — тоже битый файл
        # в ключе — и текст ошибки: две разные поломки одного файла (поправили и
        # сломали иначе) — два события, как было до общего реестра (круг 1 по #652, DS I3)
        once.say(("config", f"не читается: {path}: {type(e).__name__}: {e}"),
                 f"config: {path} не читается — беру умолчания ({type(e).__name__}: {e})")
        return {}
    return data if isinstance(data, dict) else {}


# Относительный graph_dir считается от корня данных — так же, как это делает
# приложение (`AppSettings.resolvePath(_:relativeTo: charoiteRoot)`).
# Два имени одной переменной: приложение исторически читало CHAROITE_GRAPH_DIR
# (скрины и тесты на демо-графе), Python — SUFLER_GRAPH_DIR. Демон получает
# окружение приложения, поэтому обе стороны обязаны понимать оба имени с
# одним приоритетом — иначе UI показывал бы один граф, а демон писал в
# другой (круг-1 по PR #385, DeepSeek).
ENV_GRAPH = "SUFLER_GRAPH_DIR"
ENV_GRAPH_NAMES = ("CHAROITE_GRAPH_DIR", "SUFLER_GRAPH_DIR")


def resolve(raw, root: pathlib.Path | None = None) -> pathlib.Path | None:
    """Строка из конфига → путь графа. None — пусто.

    `~` раскрывается; относительный путь считается от корня данных, а не от
    текущего каталога процесса. До этого 24 места в Python читали ключ сами:
    документированный `graph_dir: demo/graph` работал у демона (приложение
    запускает его из корня данных) и ломался у ночных скриптов и launchd —
    граф писался в одно место, а искался в другом (аудит DeepSeek 16.08,
    карточка №36).
    """
    s = str(raw or "").strip()
    if not s:
        return None
    p = pathlib.Path(s).expanduser()
    if not p.is_absolute():
        p = (root or data_root()) / p
    return p


def env_override() -> str | None:
    """Значение CHAROITE_GRAPH_DIR / SUFLER_GRAPH_DIR; пробельное = не задано."""
    for name in ENV_GRAPH_NAMES:
        raw = os.environ.get(name, "")
        if raw.strip():
            return raw
    return None


def graph_dir(cfg: dict | None = None, *, env: bool = True) -> pathlib.Path | None:
    """Единственная точка ответа «где граф».

    Порядок: CHAROITE_GRAPH_DIR / SUFLER_GRAPH_DIR → `sufler.graph_dir` из
    переданного конфига (или config.yaml, если конфиг не передан) → None.
    Переменная перекрывает конфиг: тестовый прогон любого инструмента не
    должен дотягиваться до рабочего графа (аудит 04.08 — rename_meeting
    делал ровно это).
    """
    if env:
        raw = env_override()
        if raw is not None:
            return resolve(raw)
    if cfg is None:
        cfg = load_config()
    if not isinstance(cfg, dict):
        cfg = {}
    return resolve((cfg.get("sufler") or {}).get("graph_dir"))


def mutation_addresses(graph: pathlib.Path, *, root: pathlib.Path | None = None,
                       cfg: dict | None = None) -> charoite_paths.GraphAddresses:
    """Supply known config/env evidence to the strict, config-free paths owner."""
    try:
        configured = graph_dir(cfg)
    except (ValueError, RuntimeError, TypeError, AttributeError):
        configured = None
    return charoite_paths.graph_addresses(graph, root=root,
                                         aliases=() if configured is None else (configured,))


def mutation_snapshot(graph: pathlib.Path, root: pathlib.Path, wait: float, *,
                      cfg: dict | None = None, **kwargs):
    """Yield the exact captured address group after locking and revalidation."""
    try:
        group = mutation_addresses(graph, root=root, cfg=cfg)
    except (OSError, ValueError) as e:
        kwargs.get("log", print)(f"graph identity unavailable: {e}")
        return contextlib.nullcontext(None)

    @contextlib.contextmanager
    def held():
        with charoite_paths.graph_lock_group(group, wait, **kwargs) as taken:
            if taken:
                try:
                    fresh = mutation_addresses(graph, root=root, cfg=cfg)
                    if fresh != group:
                        raise OSError("graph address group changed")
                except (OSError, ValueError) as e:
                    kwargs.get("log", print)(f"graph identity unavailable: {e}")
                    yield None
                    return
            yield group if taken else None

    return held()


def mutation_lock(graph: pathlib.Path, root: pathlib.Path, wait: float, *,
                  cfg: dict | None = None, **kwargs):
    """Compatible bool view; capture still happens when the CM is created."""
    captured = mutation_snapshot(graph, root, wait, cfg=cfg, **kwargs)

    @contextlib.contextmanager
    def held():
        with captured as group:
            yield group is not None

    return held()


def configured_graph() -> pathlib.Path | None:
    """sufler.graph_dir из конфига (или SUFLER_GRAPH_DIR). None — не настроен."""
    return graph_dir()


def roots() -> list[pathlib.Path]:
    """Папки, в которых лежат графы.

    CHAROITE_GRAPH_DIR / SUFLER_GRAPH_DIR сужает обход до vault этого графа
    (папки над ним): iCloud-каталог с переменной не читается. Иначе тестовый
    прогон с подменённым графом всё равно дотягивался до рабочих графов:
    forget_meeting.plan(graph=None) читал 14 651 файл из iCloud за один
    тест, а под нагрузкой 07.09 это стало 120-секундным таймаутом (№197).
    С непустой переменной graph_dir() всегда отдаёт путь, поэтому gd здесь
    не None.
    """
    if env_override() is not None:
        return [graph_dir().parent]
    gd = configured_graph()
    return ([gd.parent] if gd else []) + [ICLOUD]


def _listdir_patient(root: pathlib.Path, attempts: int = 3, pause: float = 0.5) -> list[pathlib.Path]:
    """Листинг корня с повтором: iCloud-каталог отвечал EINTR посреди ночи
    (17.08), и один сигнал ронял весь ночной шаг (аудит GLM/DS 05.09).
    Устойчивый отказ — пропуск корня вслух, не падение."""
    for i in range(attempts):
        try:
            return sorted(root.iterdir())
        except OSError as e:
            if i + 1 == attempts:
                print(f"graphs: каталог {root} не прочитался ({e}) — пропуск", file=sys.stderr)
                return []
            time.sleep(pause)
    return []


def all_graphs(marker: str) -> list[pathlib.Path]:
    """Графы vault, у которых есть подпапка marker («Ядра», «Встречи-архив»).

    Маркер разный, потому что скриптам нужно разное: ревизии — папка ядер,
    брифу — архив встреч. Граф из двух vault-ов подряд не дублируется.
    """
    out: list[pathlib.Path] = []
    seen: set[pathlib.Path] = set()
    for root in roots():
        if not root.is_dir():
            continue
        for d in _listdir_patient(root):
            if d.name.startswith("."):
                continue      # скрытое — не граф (снимки, .obsidian, .trash)
            if d.is_dir() and (d / marker).is_dir() and d not in seen:
                seen.add(d)
                out.append(d)
    return out


def where() -> str:
    """Человеческий ответ на «а где ты вообще искал»."""
    return " и ".join(str(r) for r in roots())


# ─────────────────────────── карантин отказов досье (№1137) ───────────────────────────

QUARANTINE_THRESHOLD = 2
QUARANTINE_TTL_S = 7 * 86400
QUARANTINE_CLOCK_SKEW_S = 60
QUARANTINE_LOCK_ATTEMPTS = 50
QUARANTINE_LOCK_PAUSE_S = 0.1
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_REASON_CODE_RE = re.compile(r"^[a-z0-9_]{1,64}$")


def quarantine_graph_key(graph: pathlib.Path) -> str:
    """Канонический SHA-256 ключ графа: един для nightly_dossier и morning_brief.

    Использует physical_graph (канонический регистр на APFS и развёрнутые симлинки),
    с фолбэком на expanduser().resolve() только если каталога на диске ещё/уже нет.
    """
    expanded = graph.expanduser()
    try:
        phys, _ = charoite_paths.physical_graph(expanded)
    except FileNotFoundError:
        phys = expanded.resolve()
    return hashlib.sha256(str(phys).encode("utf-8")).hexdigest()


def quarantine_topic_key(graph_key: str, theme: str) -> str:
    """Content-free SHA-256 ключ пары (граф, тема) без открытых имён в logs/."""
    raw = json.dumps([graph_key, theme]).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _valid_quarantine_entry(item: object, now: float) -> dict | None:
    if not isinstance(item, dict):
        return None
    gk = item.get("graph_key")
    ik = item.get("input_key")
    count = item.get("count")
    updated = item.get("updated_at")
    expires = item.get("expires_at")
    reason = item.get("reason")
    if not (isinstance(gk, str) and _HEX64_RE.match(gk)):
        return None
    if not (isinstance(ik, str) and ik):
        return None
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        return None
    if (isinstance(updated, bool) or not isinstance(updated, (int, float))
            or not math.isfinite(updated) or updated <= 0
            or updated > now + QUARANTINE_CLOCK_SKEW_S):
        return None
    if (isinstance(expires, bool) or not isinstance(expires, (int, float))
            or not math.isfinite(expires)):
        return None
    if not (isinstance(reason, str) and _REASON_CODE_RE.match(reason)):
        return None
    clamped_updated = min(float(updated), now)
    clamped_expires = min(float(expires), clamped_updated + QUARANTINE_TTL_S)
    if clamped_expires <= now:
        return None
    return {
        "graph_key": gk,
        "input_key": ik,
        "count": count,
        "updated_at": clamped_updated,
        "expires_at": clamped_expires,
        "reason": reason,
    }


def read_dossier_quarantine(root: pathlib.Path, *, now: float | None = None,
                            strict_io: bool = False) -> dict[str, dict]:
    """Читает валидные непросроченные записи карантина; битый JSON → {}."""
    now_ts = time.time() if now is None else float(now)
    path = charoite_paths.log_path(root, "dossier_quarantine")
    try:
        raw_text = path.read_text(encoding="utf-8")
    except (FileNotFoundError, UnicodeDecodeError):
        return {}
    except OSError:
        if strict_io:
            raise
        return {}
    try:
        data = json.loads(raw_text)
    except ValueError:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict] = {}
    for tk, entry in data.items():
        if not (isinstance(tk, str) and _HEX64_RE.match(tk)):
            continue
        clean = _valid_quarantine_entry(entry, now_ts)
        if clean is not None:
            out[tk] = clean
    return out


def is_dossier_quarantined(entries: dict[str, dict], topic_key: str, input_key: str,
                           *, now: float | None = None) -> bool:
    """True, только если тема набрала порог отказов на том же input_key и срок не истёк."""
    if not input_key:
        return False
    entry = entries.get(topic_key)
    if not isinstance(entry, dict):
        return False
    now_ts = time.time() if now is None else float(now)
    clean = _valid_quarantine_entry(entry, now_ts)
    if clean is None:
        return False
    return clean["input_key"] == input_key and clean["count"] >= QUARANTINE_THRESHOLD


def active_dossier_quarantine_count(root: pathlib.Path, graph: pathlib.Path,
                                    *, now: float | None = None) -> int:
    """Число активных (count >= порога и не просроченных) карантинных тем для графа."""
    try:
        gk = quarantine_graph_key(graph)
        entries = read_dossier_quarantine(root, now=now, strict_io=False)
    except OSError:
        return 0
    return sum(1 for e in entries.values()
               if e["graph_key"] == gk and e["count"] >= QUARANTINE_THRESHOLD)


def reconcile_graph_quarantine(entries: dict[str, dict], graph_key: str,
                               active_inputs: dict[str, str]) -> set[str]:
    """Ключи карантина графа, ставшие неактуальными: тема исчезла/skip/hold или сменился input_key."""
    stale: set[str] = set()
    for tk, entry in entries.items():
        if entry.get("graph_key") != graph_key:
            continue
        if tk not in active_inputs:
            stale.add(tk)
        elif active_inputs[tk] and entry.get("input_key") != active_inputs[tk]:
            stale.add(tk)
    return stale


def commit_dossier_quarantine(root: pathlib.Path, clears: set[str],
                              failures: dict[str, tuple[str, str, str]],
                              *, now: float | None = None) -> bool:
    """Атомарное слияние дельт карантина под выделенным замком и прунинг истёкших записей."""
    data_path = charoite_paths.log_path(root, "dossier_quarantine")
    if not failures and not data_path.exists():
        return True
    if not clears and not failures:
        return True
    now_ts = time.time() if now is None else float(now)
    lock_path = charoite_paths.log_path(root, "dossier_quarantine_lock")
    import file_locks
    from charoite_graph import safe_write
    try:
        charoite_paths.secure_dir(lock_path.parent)
        with lock_path.open("a", encoding="utf-8") as lf:
            if not file_locks.acquire_exclusive(
                lf, attempts=QUARANTINE_LOCK_ATTEMPTS, pause=QUARANTINE_LOCK_PAUSE_S
            ):
                return False
            state = read_dossier_quarantine(root, now=now_ts, strict_io=True)
            for tk in clears:
                state.pop(tk, None)
            for tk, (gk, ik, reason) in failures.items():
                if not (_HEX64_RE.match(tk) and _HEX64_RE.match(gk) and ik and _REASON_CODE_RE.match(reason)):
                    continue
                prev = state.get(tk)
                count = (prev["count"] + 1) if (prev and prev["input_key"] == ik) else 1
                state[tk] = {
                    "graph_key": gk,
                    "input_key": ik,
                    "count": count,
                    "updated_at": now_ts,
                    "expires_at": now_ts + QUARANTINE_TTL_S,
                    "reason": reason,
                }
            payload = json.dumps(state) + "\n"
            safe_write.write_text(data_path, payload, mode=0o600)
            return True
    except OSError:
        return False
