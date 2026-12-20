"""Командная строка пакета: `charoite-graph index|search <папка>` без приложения.

Третий вход пакета (№323 PR 2): человек с колесом ищет по своей папке заметок —
граф ссылок и русская морфология, векторы — если задан адрес модели. Путей из
окружения вход не берёт: путь папки — `resolve()` (`~` раскрывает оболочка), каталог
кэша — только флагом `--data-dir`, ширина справки — константой, а не `COLUMNS`
(входные круги 1–3 по №323). Из окружения берутся только язык сообщений argparse
(`LANGUAGE`/`LC_*`/`LANG` через gettext), прокси `urllib` для адреса вне этой машины и своей сети,
а на Linux — резолвер glibc для имени без точки или из домашних доменов (`HOSTALIASES`, `LOCALDOMAIN`,
`RES_OPTIONS`); адрес на этой машине и открытый http в свою сеть дверь открывает напрямую
(№525, №522). Проба, которая
меряет сам факт чтения окружения, — №378 (финальный круг Opus по №323 PR 2, C1). Индекс здесь строится мимо двери приложения
`graphs.open_search` законно: это второй владелец шва `GraphSearch` в
`ENV_SEAMS`, и схема у пакета своя — `PLAIN`.

Коды выхода — свои у этого входа (таблица приложения `exit_codes` пакету
недоступна):

* 0 — ответ дан (статус поиска — в выводе, а не в коде);
* 1 — `index`: векторы собраны не для всех заметок (причина — в stderr);
* 2 — аргументы: не каталог, не хватает флага, адрес модели отклонён политикой (`address_policy`);
* 3 — индекс пуст: в папке нет прочитанных заметок.

Кэш векторов хранит пути и векторы заметок: вход ставит процессу маску 0o077 на
время работы и возвращает прежнюю — всё, что создаст запись, достаётся только
владельцу; созданное раньше библиотечным вызовом по чужой маске вход не перекрашивает
(явные режимы и `chmod` при открытии — №535). Транспорт двери — `net.open_url`: адрес на этой машине — мимо прокси и без редиректа наружу, остальные — по правилам прокси `urllib` (№525).
"""
from __future__ import annotations

import argparse
import datetime as dt
import functools
import json
import os
import pathlib
import sys
import threading

from charoite_graph import address_policy, embed_door, graph_projection, owner_ledger
from charoite_graph.graph_search import GraphSearch

EXIT_OK = 0
EXIT_LEFT = 1
EXIT_USAGE = 2
EXIT_EMPTY = 3

#: Ширина справки — константа: `HelpFormatter` без неё читает `COLUMNS` (M1 входа 2).
HELP_WIDTH = 88
#: Срок вектора запроса: холодная модель на первом вопросе грузится дольше 6 с поиска демона.
QUERY_TIMEOUT_S = 30.0
#: Имя векторизатора-отказа: подписывать кэш им нечем — без адреса кэш не читается и не пишется.
NO_MODEL = "нет-модели"
REFUSED = "адрес модели не задан (--model-url) — ищу по словам"
PRIVATE_UMASK = 0o077
#: Маска — состояние процесса: два `main` из потоков одного процесса без замка
#: вернули бы друг другу чужую прежнюю маску (выходной круг 1 по №323 PR 2, I2).
_UMASK_LOCK = threading.Lock()


def _no_color(version: tuple[int, ...]) -> dict:
    """argparse с 3.14 красит справку по NO_COLOR/FORCE_COLOR/TERM — чтение окружения;
    параметра `color` до 3.14 нет, и передать его значило бы TypeError."""
    return {"color": False} if version >= (3, 14) else {}


def _parser() -> argparse.ArgumentParser:
    fmt = functools.partial(argparse.HelpFormatter, width=HELP_WIDTH)
    extra = _no_color(sys.version_info)
    ap = argparse.ArgumentParser(prog="charoite-graph", formatter_class=fmt,
                                 description="Поиск по графу ссылок папки markdown.", **extra)
    sub = ap.add_subparsers(dest="command", required=True)
    index = sub.add_parser("index", formatter_class=fmt, help="собрать векторы заметок в --data-dir", **extra)
    search = sub.add_parser("search", formatter_class=fmt, help="найти по запросу", **extra)
    for p in (index, search):
        p.add_argument("folder", help="папка заметок (markdown)")
        _common(p)
    search.add_argument("query", help="запрос")
    search.add_argument("--limit", type=int, default=4, help="сколько фрагментов показать (4)")
    search.add_argument("--json", action="store_true", help="ответ словарём JSON")

    facts = sub.add_parser(
        "facts",
        formatter_class=fmt,
        help="показать решения и открытые нити с их fact_id",
        **extra,
    )
    facts.add_argument("folder", help="папка заметок (markdown)")
    facts.add_argument("--data-dir", required=True, help="каталог кэша SQLite-проекции")
    facts.add_argument("--kind", choices=("all", "decision", "open_loop"), default="all",
                       help="какие факты показать (all)")
    facts.add_argument("--topic", default="", help="фильтр по теме или пути")
    facts.add_argument("--status", default="all", help="фильтр по статусу (all)")
    facts.add_argument("--include-archive", action="store_true", help="включать архивные заметки")
    facts.add_argument("--include-rejected", action="store_true", help="включать отклонённые факты")
    facts.add_argument("--limit", type=int, default=30, help="сколько фактов показать (30)")
    facts.add_argument("--ledger-rel", default=owner_ledger.DEFAULT_LEDGER_REL,
                       help="относительный путь журнала решений владельца")
    facts.add_argument("--json", action="store_true", help="ответ словарём JSON")

    decide = sub.add_parser(
        "decide",
        formatter_class=fmt,
        help="записать или отозвать семантическое решение владельца по fact_id",
        **extra,
    )
    decide.add_argument("folder", help="папка заметок (markdown)")
    decide.add_argument("action", choices=sorted(owner_ledger.VALID_ACTIONS),
                        help="действие владельца")
    decide.add_argument("fact_id", help="стабильный идентификатор факта (f_...)")
    decide.add_argument("--by-source", default="", help="ссылка на источник-основание")
    decide.add_argument("--by-fact", default="", help="fact_id заменяющего или уточняющего факта")
    decide.add_argument("--reason", default="", help="причина решения")
    decide.add_argument("--quote", default="", help="цитата факта")
    decide.add_argument("--acted-at", default="", help="метка времени ISO-8601 (по умолчанию текущее UTC)")
    decide.add_argument("--ledger-rel", default=owner_ledger.DEFAULT_LEDGER_REL,
                        help="относительный путь журнала решений владельца")
    decide.add_argument("--data-dir", help="каталог кэша SQLite-проекции для немедленной пересинхронизации")
    decide.add_argument("--json", action="store_true", help="ответ словарём JSON")
    return ap


def _common(p: argparse.ArgumentParser) -> None:
    """Флаги векторизатора — одни на все команды."""
    p.add_argument("--model-url", help="адрес сервера эмбеддингов Ollama (/api/embed), например http://127.0.0.1:11434")
    p.add_argument("--model", help="имя модели эмбеддингов; подписывает кэш векторов")
    p.add_argument("--data-dir", help="каталог кэша векторов; нужен вместе с --model-url")
    p.add_argument("--allow-remote", action="store_true",
                   help="разрешить адрес модели не на этой машине (открытый http — только в своей сети)")


def _parse(argv: list[str] | None) -> tuple[argparse.Namespace | None, int]:
    """Единственное место, где argparse может выйти: его `SystemExit` — код возврата."""
    ap = _parser()
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return None, e.code if isinstance(e.code, int) else EXIT_USAGE
    problem = None
    if args.command in ("index", "search"):
        if args.model_url and not (args.model and args.data_dir):
            problem = "--model-url требует --model и --data-dir"
        elif (args.model or args.data_dir or args.allow_remote) and not args.model_url:
            problem = "--model, --data-dir и --allow-remote имеют смысл только вместе с --model-url"
        elif args.command == "index" and not args.model_url:
            problem = "index собирает векторы — нужен --model-url"
    if problem:
        print(f"charoite-graph: {problem}", file=sys.stderr)
        return None, EXIT_USAGE
    return args, EXIT_OK


def embedder_from_args(args: argparse.Namespace):
    """Векторизатор из флагов: фабрика пакета по адресу или дверь-отказ без него.

    Адрес судит политика пакета (`address_policy`): не эта машина — только с
    `--allow-remote`; отказ — `AddressRefused`, а `main` превращает его в код 2.
    """
    if args.model_url:
        return embed_door.ollama_embedder(args.model, url=args.model_url, allow_remote=args.allow_remote)
    return embed_door.embedder("", NO_MODEL, refused=REFUSED)


def _open(args: argparse.Namespace, embedder) -> GraphSearch | None:
    """Индекс папки, обойдённый и с векторами из кэша; None — индекс пуст (строка в stderr)."""
    folder = pathlib.Path(args.folder).resolve()
    data_dir = pathlib.Path(args.data_dir).resolve() if args.data_dir else None
    gs = GraphSearch(folder, embedder=embedder, data_dir=data_dir)
    gs.refresh(force=True)
    gs.load_vectors()
    if not gs.ready:
        print(f"charoite-graph: индекс пуст — в {folder} нет прочитанных заметок .md", file=sys.stderr)
        return None
    return gs


def _index(gs: GraphSearch) -> int:
    done = gs.embed_pending()
    left = len(gs.pending_vectors())
    gaps = gs.coverage_gaps()      # охват — как у search: «ожидают 0» не значит «прочитано всё» (M3 выхода 1)
    print(f"векторы: {done} файлов, ожидают {left}" + (f" (вне индекса: {', '.join(gaps)})" if gaps else ""))
    if left:
        print(f"charoite-graph: {gs.note or 'векторы собраны не все'}", file=sys.stderr)
        return EXIT_LEFT
    return EXIT_OK


def _search(gs: GraphSearch, args: argparse.Namespace) -> int:
    result = gs.search(args.query, limit=args.limit, embed_timeout=QUERY_TIMEOUT_S)
    print(json.dumps(result.as_dict(), ensure_ascii=False) if args.json else result.text)
    return EXIT_OK


def _facts(args: argparse.Namespace) -> int:
    raw_folder = pathlib.Path(args.folder)
    raw_data = pathlib.Path(args.data_dir)
    if raw_folder.is_symlink():
        print(f"charoite-graph: символическая ссылка не допускается: {args.folder}", file=sys.stderr)
        return EXIT_USAGE
    if raw_data.is_symlink():
        print(f"charoite-graph: символическая ссылка не допускается: {args.data_dir}", file=sys.stderr)
        return EXIT_USAGE
    folder = raw_folder.resolve()
    data_dir = raw_data.resolve()
    try:
        canon_ledger = owner_ledger.canonical_ledger_rel(args.ledger_rel)
        owner_ledger.ledger_path(folder, rel_path=canon_ledger)
        proj = graph_projection.open_projection(
            folder,
            data_dir,
            include_archive=True,
            ledger_rel=canon_ledger,
            sync=False,
        )
        sync_stats = proj.sync(min_interval_s=0.0)
    except (ValueError, OSError) as exc:
        print(f"charoite-graph: {exc}", file=sys.stderr)
        return EXIT_USAGE
    if sync_stats.walk_errors:
        print(
            f"charoite-graph: обход графа неполон (ошибок чтения: {sync_stats.walk_errors})",
            file=sys.stderr,
        )
        return EXIT_LEFT
    items: list[dict] = []
    if args.kind in ("all", "decision"):
        for d in proj.decisions(
            topic=args.topic,
            status=args.status,
            include_archive=bool(args.include_archive),
            include_rejected=bool(args.include_rejected),
            limit=args.limit,
        ):
            items.append({"kind": "decision", **d})
    if args.kind in ("all", "open_loop"):
        items.extend(proj.open_loops(
            topic=args.topic,
            status=args.status,
            include_archive=bool(args.include_archive),
            include_rejected=bool(args.include_rejected),
            limit=args.limit,
        ))
    if args.kind == "all":
        items.sort(key=lambda it: (it.get("valid_from", ""), it.get("rel", ""), it.get("fact_id", "")), reverse=True)
    items = items[:max(0, args.limit)]
    if args.json:
        print(json.dumps({
            "facts": items,
            "stats": proj.stats(),
            "ledger_errors": sync_stats.ledger_errors,
        }, ensure_ascii=False))
        return EXIT_OK
    if sync_stats.ledger_errors:
        print(
            f"charoite-graph: предупреждение: ошибок в журнале решений владельца: {sync_stats.ledger_errors}",
            file=sys.stderr,
        )
    if not items:
        print("Фактов по заданному фильтру не найдено.")
        return EXIT_OK
    for it in items:
        mark = " ✓" if it.get("origin") == "owner_confirmed" else ""
        date_part = f"{it['valid_from']} · " if it.get("valid_from") else ""
        sup = f" -> {it['superseded_by']}" if it.get("superseded_by") else ""
        print(f"- [{it['fact_id']}] [{it['kind']}/{it['status']}{mark}] {date_part}{it['text']}{sup} ({it['rel']})")
    return EXIT_OK


def _decide(args: argparse.Namespace) -> int:
    raw_folder = pathlib.Path(args.folder)
    if raw_folder.is_symlink():
        print(f"charoite-graph: символическая ссылка не допускается: {args.folder}", file=sys.stderr)
        return EXIT_USAGE
    if args.data_dir and pathlib.Path(args.data_dir).is_symlink():
        print(f"charoite-graph: символическая ссылка не допускается: {args.data_dir}", file=sys.stderr)
        return EXIT_USAGE
    folder = raw_folder.resolve()
    acted_at = args.acted_at.strip() or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    act = owner_ledger.OwnerAct(
        acted_at=acted_at,
        action=args.action,
        target_fact_id=args.fact_id,
        by_fact_id=args.by_fact,
        by_source=args.by_source,
        reason=args.reason,
        quote=args.quote,
    )
    try:
        validated = owner_ledger.validate_owner_act(act)
        canon_ledger = owner_ledger.canonical_ledger_rel(args.ledger_rel)
        owner_ledger.ledger_path(folder, rel_path=canon_ledger)
        if args.data_dir:
            proj = graph_projection.open_projection(
                folder,
                pathlib.Path(args.data_dir).resolve(),
                include_archive=True,
                ledger_rel=canon_ledger,
                sync=True,
            )
            ledger_file = proj.apply_owner_act(validated)
            projected = proj.fact_by_id(validated.target_fact_id)
        else:
            ledger_file = owner_ledger.append_owner_act(folder, validated, rel_path=canon_ledger)
            projected = None
    except ValueError as exc:
        print(f"charoite-graph: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except (RuntimeError, OSError) as exc:
        print(f"charoite-graph: {exc}", file=sys.stderr)
        return EXIT_LEFT
    if args.json:
        print(json.dumps({
            "ledger": str(ledger_file),
            "act": {
                "acted_at": validated.acted_at,
                "action": validated.action,
                "target_fact_id": validated.target_fact_id,
                "by_fact_id": validated.by_fact_id,
                "by_source": validated.by_source,
                "reason": validated.reason,
                "quote": validated.quote,
            },
            "fact": projected,
        }, ensure_ascii=False))
        return EXIT_OK
    status_note = f" -> статус: {projected['status']} ({projected['origin']})" if projected else ""
    print(f"Записано: {validated.action} {validated.target_fact_id}{status_note} ({ledger_file})")
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    args, code = _parse(argv)
    if args is None:
        return code
    if not pathlib.Path(args.folder).resolve().is_dir():
        print(f"charoite-graph: не каталог: {args.folder}", file=sys.stderr)
        return EXIT_USAGE
    if args.command in ("facts", "decide"):
        with _UMASK_LOCK:
            previous = os.umask(PRIVATE_UMASK)
            try:
                return _facts(args) if args.command == "facts" else _decide(args)
            finally:
                os.umask(previous)
    try:
        # адрес и имя модели проверяет дверь при сборке: кривой адрес — ошибка аргументов,
        # код 2, а не трассировка с кодом 1, который у index значит «собрано не всё» (I1 выхода 1)
        embedder = embedder_from_args(args)
    except address_policy.AddressRefused as e:      # совет — флагом этого входа, а не словом библиотеки
        hint = {"remote": " — разрешите флагом --allow-remote",
                "cleartext": " (флаг --allow-remote этого не снимает)"}.get(e.kind, "")
        print(f"charoite-graph: {e}{hint}", file=sys.stderr)
        return EXIT_USAGE
    except ValueError as e:
        print(f"charoite-graph: {e}", file=sys.stderr)
        return EXIT_USAGE
    with _UMASK_LOCK:
        previous = os.umask(PRIVATE_UMASK)
        try:
            gs = _open(args, embedder)
            if gs is None:
                return EXIT_EMPTY
            return _index(gs) if args.command == "index" else _search(gs, args)
        finally:
            os.umask(previous)
