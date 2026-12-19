"""Память по графу для демона: один способ спросить «что мы знаем по теме».

До №250 это был клиент отдельного сервера памяти (:8100): три контура демона
ждали HTTP (мгновенный ответ 2,5 с, дежавю 8 с, глубокий контур 6 с) и без
сервера деградировали до узлов графа по стемам. Замер 16.09 на рабочем графе:
сервер отвечал 2,6–22 с на запрос — в бюджет мгновенного ответа он не
укладывался почти никогда. Теперь память живёт в процессе демона
(src/charoite_graph/graph_search.py): индекс файлов графа прогревается на старте (секунды),
запрос стоит десятки миллисекунд лексики плюс один вектор запроса, если
Ollama свободна. Сеть и второй сервер не нужны.

Таймауты и обработка сбоя остаются НА ВЫЗЫВАЮЩЕМ, как и раньше: непрогретый
индекс — исключение, и деградация у каждого контура своя (узлы графа /
молчание / пустая память) — это семантика контуров, не памяти.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
import pathlib
import re
import sys
import threading
from typing import NamedTuple

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from charoite_graph import graph_search  # noqa: E402
import graphs  # noqa: E402
import llm  # noqa: E402

MemoryNotReady = graph_search.NotReady          # индекс прогревается — попробовать позже
MemoryUnavailable = graph_search.Unavailable    # граф не настроен — памяти не будет
Verdict = graph_search.Verdict                  # состояние выдачи: confident / weak / unverified / empty

# Политика «что честно сказать» — одна таблица на все контуры демона: шапка
# блока в промпте, оговорка в строку промпта, слово в статус нити, когда подать
# нечего. Полная по членам Verdict — новый статус без строки здесь падает
# KeyError в тесте, а не молча берёт дефолт. До круга 4 по #577 каждый контур
# толковал Verdict своим if/elif с рукописными оговорками: один забыл EMPTY,
# другой резал фрагменты капом, третий терял досье (DS r4 I1–I3, критика 2).
LEAD = {
    Verdict.CONFIDENT: "Из графа и документов (vault):",
    Verdict.WEAK: ("Из графа и документов (vault) — СОВПАДЕНИЯ СЛАБЫЕ "
                   "по прочитанной части:"),
    Verdict.UNVERIFIED: ("Из графа и документов (vault) — подобрано по словам, семантикой "
                         "НЕ ПРОВЕРЕНО: опирайся, только если фрагмент явно о том же:"),
    Verdict.EMPTY: "",
}
ABSENCE = {
    Verdict.CONFIDENT: "",
    Verdict.WEAK: "почти ничего",
    Verdict.UNVERIFIED: "не проверено семантикой",
    Verdict.EMPTY: "пусто",
}
NODES_SHARE = 0.4      # доля бюджета блока памяти на узлы графа, когда есть и фрагменты, а выдача не уверенная


def scope_note(result: graph_search.Result) -> str:
    """Чего поиск не читал — хвостом к ответу, когда ответ отрицательный.

    Индекс памяти намеренно исключает архив встреч и копии стенограмм: без
    этого холодный обход не укладывается в секунды. Молчать об этом нельзя:
    замер 17.09 — 11 506 файлов вне индекса против 3 283 в нём, и 1 945 файлов
    архива несут строки решений. До этой правки таблицы говорили обратное
    («скорее всего в архиве ответа нет»), то есть ответ утверждал проверку
    того, что не открывалось (DS C1 / GLM C1, входной круг по №295).

    Оговорка про ФРАГМЕНТЫ, а не про ответ целиком: сводки по темам собирает
    обход ВСЕГО графа, архив включительно (`dossier.scan`), и сказать «архив не
    читался» при досье в выдаче значило бы соврать в обратную сторону (DS C2).
    Глушить оговорку по наличию досье нельзя: замер 17.09 — на 30 типовых
    запросах досье нашлись в 29 неуверенных ответах, и оговорка молчала бы
    в 29 случаях из 30."""
    if result.status is Verdict.CONFIDENT:
        return ""
    # слова об охвате — из одного форматтера с фасадом выдачи: файл, который не
    # открылся, и служебный указатель вне индекса тоже остались за индексом, и
    # молчать о них значит снова выдать непрочитанное за проверенное (DS I2,
    # круг 2 по №295; DS I2 / GLM I2 по №296). «Отдельные фрагменты» — тот же
    # термин, что в разделителе выдачи: сводка по теме собрана по всему графу
    # и под эту оговорку не попадает (GLM I2)
    gaps = graph_search.coverage_gaps(result)
    return "отдельные фрагменты графа искались без: " + ", ".join(gaps) if gaps else ""


def absence_note(result: graph_search.Result) -> str:
    """Слово в статус нити, когда подать нечего: «пусто» — только по проверенной
    выдаче, непроверенная так не называется (DS C1 r4, тот же класс, что GLM C1
    r3); причина «не проверено» — из поля результата, а не из таблицы (GLM M2 r5)."""
    note = ABSENCE[result.status]
    if result.reason:
        note = f"{note} ({result.reason})"
    scope = scope_note(result)
    return f"{note}; {scope}" if scope else note


def absence_only(result: graph_search.Result) -> bool:
    """Подавать нечего: остаётся сказать слово отсутствия, а не звать модель.

    Политика по вердикту живёт здесь, рядом с таблицами: контур спрашивает, а
    не решает сам. Сводка по теме в выдаче — уже свидетельство, и слабый ответ
    с ней уходит в пересказ, а не в «почти ничего» (GLM, круг 2 по №295)."""
    if result.empty:
        return True
    return result.status is not Verdict.UNVERIFIED and not result.dossiers


class Packed(NamedTuple):
    """Блок памяти как запись, а не строка. `text` — то, что уходит в промпт
    (не длиннее бюджета: разделитель узлов — внутри него, №855); остальные поля — его же части, чтобы
    никто не разбирал строку шапки: `lead` — шапка с оговоркой, `nodes` — вошедший
    текст узлов (без своей строки-заголовка), `body` — вошедшие фрагменты выдачи,
    `cut` — фрагменты выдачи, которые бюджет срезал целиком или частью. Бенч ищет
    факты в `body` и `nodes`: слова шапки фактом не засчитываются (DS C2 r3)."""
    text: str
    lead: str = ""
    nodes: str = ""
    body: str = ""
    cut: tuple[str, ...] = ()


NODES_HEAD = "Из узлов графа проекта:\n"
NODES_SEP = "\n\n"


def fragment_share(budget: int, status: Verdict, *, with_nodes: bool) -> int:
    """Сколько знаков блока гарантировано фрагментам выдачи (шапка с ними): без
    узлов — весь бюджет; с узлами — бюджет без разделителя и, при неуверенной
    выдаче, без доли узлов. Одно место доли узлов: `_memory_block` берёт её
    отсюда, тест сверяет с упаковкой (входной круг по №855: долю знал только упаковщик)."""
    if not with_nodes:
        return budget
    return budget - len(NODES_SEP) - (0 if status is Verdict.CONFIDENT else int(budget * NODES_SHARE))


def _memory_block(result: graph_search.Result | None, *, nodes: str = "", budget: int) -> Packed:
    """Память в промпт одним блоком: узлы графа и фрагменты архива делят бюджет
    по долям (остаток одного уходит другому), шапка и оговорка — из таблицы по
    статусу; при EMPTY фрагментов нет, при непрогретой памяти (None) — только
    узлы. Раньше узлы шли первыми под общий кап и съедали архив целиком (DS I1
    r4). При уверенной выдаче главные — фрагменты: узлам достаётся остаток, не
    доля (GLM M3 r5). Пусто — `Packed("")`.

    Приватная: потребители зовут `pack(profile, …)`, бюджет — из профиля. Обход
    стережёт `ENV_SEAMS` раскладки (№629 ч. 2)."""
    frags = "" if result is None or result.status is Verdict.EMPTY else result.fragments
    nodes_part = f"{NODES_HEAD}{nodes}" if nodes.strip() else ""
    # шапку и оговорку считаем ТОЛЬКО когда есть что подавать: при непрогретой
    # памяти result — None, и обращение к статусу здесь роняло бы блок узлов
    frag_part, lead = "", ""
    if frags:
        lead, scope = LEAD[result.status], scope_note(result)
        if lead and scope:
            lead = f"{lead[:-1]} ({scope}):" if lead.endswith(":") else f"{lead} ({scope})"
        frag_part = f"{lead}\n{frags}"
    if nodes_part and frag_part:
        # разделитель — внутри бюджета: прежде текст выходил длиннее на два знака (Haiku m1 по №855)
        f_budget = fragment_share(budget, result.status, with_nodes=True)
        n_budget = budget - len(NODES_SEP) - f_budget
        n_take = min(len(nodes_part), n_budget + max(0, f_budget - len(frag_part)))
        sep = NODES_SEP if n_take else ""     # узлы не вошли — блок без пустой строки в начале
        f_take = min(len(frag_part), budget - len(sep) - n_take)
        text = nodes_part[:n_take] + sep + frag_part[:f_take]
    else:
        n_take = min(len(nodes_part), budget) if nodes_part else 0
        f_take = 0 if nodes_part else min(len(frag_part), budget)
        text = (nodes_part or frag_part)[:budget]
    body = frags[:max(0, f_take - len(lead) - 1)] if frag_part else ""
    items = (result.dossiers + result.blocks) if frags else []
    cut, at = [], 0
    for item in items:
        if at + len(item) > len(body):
            cut.append(item)
        at += len(item) + 2          # разделитель фрагментов — «\n\n» (Result.fragments)
    return Packed(text, lead[:f_take], nodes_part[len(NODES_HEAD):n_take], body, tuple(cut))


_shared: dict[str, graph_search.GraphSearch] = {}
_shared_lock = threading.Lock()


def shared(cfg: dict, graph_dir: pathlib.Path | None = None, *,
           embedder: graph_search.Embedder) -> graph_search.GraphSearch | None:
    """Один индекс на процесс, граф и модель; None — граф не настроен.

    Модель — часть ключа, потому что она часть содержимого: под её именем
    подписаны и векторы в памяти, и кэш на диске. Пока ключом был только путь,
    второй позвавший молча получал индекс, собранный чужим векторизатором, и
    передать свой уже не мог — параметр оказывался совещательным.

    Способность приходит параметром: индекс не имеет права знать, откуда
    берутся модели, — за этим и стоит гейт раскладки. Здесь, а не в модуле
    поиска: конфиг, граф установки и каталог кэша — окружение приложения, а
    модуль графа его не читает (№365).
    """
    gdir = graph_dir or graphs.graph_dir(cfg)
    if gdir is None:
        return None
    # ключ — по пути после resolve(), как и имя файла кэша: два написания одного
    # графа давали два индекса над одним манифестом. resolve() — до замка: это
    # обращение к диску на пути подсказки (входной круг 2 по №323 PR 2, M2)
    key = f"{pathlib.Path(gdir).resolve()}\n{embedder.model}"
    with _shared_lock:
        gs = _shared.get(key)
        if gs is None:
            gs = _shared[key] = graphs.open_search(gdir, embedder)
        return gs


def warm(cfg: dict, *, graph: pathlib.Path | None = None,
         embedder: graph_search.Embedder | None = None) -> graph_search.GraphSearch | None:
    """Прогрев на старте демона: обход графа и векторы блоков из кэша. None —
    граф не настроен. Вызывать из фонового потока: холодный обход рабочего
    графа — секунды, первый вопрос владельца их ждать не должен. Бенч греет тот
    же общий индекс, что потом спросит `search` (граф и векторизатор — те же)."""
    mem = shared(cfg, graph, embedder=embedder if embedder is not None else llm.embedder(cfg))
    if mem is None:
        return None
    mem.refresh(force=True)
    mem.load_vectors()
    return mem


def _vault_search(cfg: dict, query: str, *, limit: int, snippet_chars: int,
                  timeout: float, dossiers: bool = True, dossier_limit: int = 2,
                  dossier_chars: int | None = None, graph: pathlib.Path | None = None,
                  embedder: graph_search.Embedder | None = None,
                  ppr: bool = False) -> graph_search.Result:
    """Выдача по ГРАФУ ПРОЕКТА как значение: `status` (Verdict) — уверенно /
    слабо / не проверено семантикой / пусто, `fragments` — досье и фрагменты без
    шапок и маркеров для промпта, `text` — тот же вид, что отдавал сервер памяти,
    для человека. Состояние — полем, а не префиксом строки: досье перед «⚠» и
    «Ничего не найдено» без семантики ломали разбор строки у трёх контуров
    (круг 3 по #577, DS C1 / GLM C1). Непрогретый индекс — MemoryNotReady,
    ненастроенный граф — MemoryUnavailable (оба RuntimeError): вызывающий
    деградирует по-своему и различает «подождать» и «не будет» (GLM M8 по #577).
    `timeout` — потолок на вектор запроса: половина бюджета вызывающего, чтобы
    лексика успела в любом случае.

    Приватная: потребители зовут `search(profile, …)`, числа — из профиля.
    Граф и векторизатор параметрами — для бенча и демо (`cfg` пустой)."""
    mem = shared(cfg, graph, embedder=embedder if embedder is not None else llm.embedder(cfg))
    if mem is None:
        raise MemoryUnavailable("граф не настроен — памяти по нему нет")
    extra = {"ppr": True} if ppr else {}
    result = mem.search(query, limit=limit, snippet_chars=snippet_chars, dossiers=dossiers,
                        dossier_limit=dossier_limit, dossier_chars=dossier_chars,
                        embed_timeout=max(0.5, min(6.0, timeout / 2)), **extra)
    if not result.ready:
        raise MemoryNotReady("память по графу ещё прогревается")
    return result


# ----------------------------------------------------------------- профили
#
# Профиль потребителя — единственный источник чисел поиска, бюджета, модели и
# промпта памяти (№629 ч. 2, входные круги r1–r3). До него числа жили копиями
# в трёх местах демона и в бенче, и бенч мерил не тот путь, которым идёт
# владелец. Демон и бенч ходят только через `search` + `pack` и сборщики ниже.


class Synth(NamedTuple):
    """Синтез профиля: роль модели у `LLM` (`small` или `model`), потолок ответа,
    системный промпт (`None` — профиль его не задаёт, и system передаёт
    вызывающий; ответ на вопрос панели получает роль без памяти, `gen_answer`,
    а если его собственный поиск бросил исключение — общий `llm.system` демона;
    system профиля, если задан, побеждает) и маркер воздержания, который промпт
    велит ставить при ответе не из памяти."""
    role: str
    num_predict: int | None = None
    system: str | None = None
    abstain: str = ""


class Profile(NamedTuple):
    """Потребитель памяти: сколько файлов и знаков фрагмента брать, сколько ждать
    (половина — на вектор запроса), бюджет блока, необязательный синтез и ось
    досье: `dossiers=False` выключает сводки тем из выдачи и вердикта (бенч меряет
    их вклад). Умолчание `True` — значение `EXPAND` и `LIVE`: их вход — тема, и
    сводка темы отвечает на неё первой; у `ANSWER` — `False` по замеру. Ось —
    аргумент вызова, не состояние общего индекса. `dossier_limit` и
    `dossier_chars` — полоса досье: сколько тем и потолок одного блока «📁» с
    шапкой; умолчания — числа движка (`None` — тело `snippet_chars * 3`), профиль
    с досье задаёт их сам — так требует тест полос."""
    name: str
    limit: int
    snippet_chars: int
    timeout: float
    budget: int
    synth: Synth | None = None
    dossiers: bool = True
    dossier_limit: int = 2
    dossier_chars: int | None = None
    ppr: bool = False


_RU_DEICTIC_RE = re.compile(
    r"(?<!\w)(?:это|этом|этому|этой|этих|этот|эта|эти|там|тут|здесь|"
    r"него|неё|нее|них|оно|такой|"
    r"текущий|текущая|текущее|текущие|текущего|текущей|текущем|текущую|текущих|текущим|текущими|"
    r"прошлый|прошлая|прошлое|прошлые|прошлого|прошлой|прошлом|прошлую|прошлых|прошлым|прошлыми)(?!\w)",
    re.IGNORECASE,
)
_EN_DEICTIC_RE = re.compile(
    r"(?<!\w)(?:this|that|it|them|here|there)(?!\w)",
    re.IGNORECASE,
)
_NEUTRAL_SPEAKER_RE = re.compile(
    r"^(?:собеседник|спикер|участник|speaker|participant|unknown)\b",
    re.IGNORECASE,
)


def _strip_deictics(text: str) -> tuple[bool, str]:
    """Return `(found, stripped_text)` while never treating uppercase acronyms like `IT` as deictics."""
    found = False

    def _ru_sub(_m: re.Match[str]) -> str:
        nonlocal found
        found = True
        return " "

    def _en_sub(m: re.Match[str]) -> str:
        nonlocal found
        tok = m.group(0)
        if tok.isupper():
            return tok
        found = True
        return " "

    out = _RU_DEICTIC_RE.sub(_ru_sub, text)
    out = _EN_DEICTIC_RE.sub(_en_sub, out)
    return found, " ".join(out.split()).strip(" ?!.,;:")


def anchor_query(query: str, *, topic: str = "",
                 speakers: Sequence[str] | Callable[[], Sequence[str]] = ()) -> str:
    """Anchor explicitly anaphoric live questions to the current meeting context.

    Triggers only when a deictic reference (`это`, `там`, `него`, `this`, `that`, ...)
    is present, so short exact queries like «PostgreSQL», «IT» or a vendor name are never
    polluted by the current meeting topic.
    """
    base = (query or "").strip()
    if not base:
        return ""
    has_deictic, cleaned = _strip_deictics(base)
    if not has_deictic:
        return base
    base_low = graph_search.norm_text(cleaned or base)
    extras: list[str] = []
    clean_topic = " ".join((topic or "").split())
    if clean_topic:
        topic_words = [w for w in clean_topic.split() if len(w) >= 3][:3]
        topic_piece = " ".join(topic_words)
        if topic_piece and graph_search.norm_text(topic_piece) not in base_low:
            extras.append(topic_piece)
    if not extras:
        named_speakers: list[str] = []
        seen_sp: set[str] = set()
        for raw_sp in speakers() if callable(speakers) else speakers:
            sp = " ".join((raw_sp or "").split())
            if not sp or _NEUTRAL_SPEAKER_RE.match(sp):
                continue
            key = graph_search.norm_text(sp)
            if key in seen_sp or key in base_low:
                continue
            seen_sp.add(key)
            named_speakers.append(sp)
            if len(named_speakers) >= 2:
                break
        if named_speakers:
            extras.append(" ".join(named_speakers))
    if not extras:
        return base
    head = cleaned or base
    return f"{head} {' '.join(extras)}".strip()


EXPAND_SYSTEM = ("Ты сжимаешь память прошлых встреч в короткие факты. "
                 "Отвечай только строками фактов.")
# Ось досье выключена по замеру 06.10 на 37 вопросах владельца (seed 0): с досье
# ответ находит 8, без досье — 16. Все потери с досье — «срезано бюджетом»: сводки
# тем первыми съедали блок прежнего бюджета, 2000 знаков (замер при бюджете 2000).
# Один вопрос находится только досье. Вернуть досье ответу — отдельной секцией
# упаковщика, когда она будет (№641).
# Бюджет 3000 (замер 06.10 на тех же 37 вопросах): нужный факт попадает в блок в 22
# вопросах против 16 при 2000, ответ верен в 16 против 12, первый токен дольше на
# 0,47 с. Наибольший одиночный фрагмент профиля помещается в бюджет целиком — тест
# инварианта бюджета.
ANSWER = Profile("answer", limit=4, snippet_chars=600, timeout=2.5, budget=3000,
                 synth=Synth("small", num_predict=220, abstain="(из общих знаний)"),
                 dossiers=False)
# Полоса досье EXPAND и LIVE — одна тема, блок до 450 знаков (замер 30.10 на тех же 37
# вопросах, только выдача): две сводки по 3·snippet (~2120 знаков у expand, ~1525 у live)
# шли первыми и срезали блоки — expand 12 против 20 без досье (✓→✗ 10, все «срезано
# бюджетом»), live 16 против 17. Факт сводки стоит рано (12 из 16 — до знака 450);
# симуляция упаковки на замеренных длинах: одна тема с телом от 380 до 500 знаков — expand
# 20, live 20, четыре вопроса live, которые находит только сводка, на месте. 450 — наибольший
# блок, при котором и на неуверенной выдаче с узлами первое окно лучшего фрагмента остаётся
# в блоке (тест полос; 550 не держал его на 49 знаков у expand и 89 у live) (№855).
EXPAND = Profile("expand", limit=3, snippet_chars=700, timeout=8, budget=3000,
                 synth=Synth("small", system=EXPAND_SYSTEM), dossier_limit=1, dossier_chars=450)
LIVE = Profile("live", limit=4, snippet_chars=500, timeout=6, budget=2600,
               dossier_limit=1, dossier_chars=450)
PROFILES: dict[str, Profile] = {p.name: p for p in (ANSWER, LIVE, EXPAND)}


def search(profile: Profile, query: str, *, cfg: dict | None = None,
           graph: pathlib.Path | None = None,
           embedder: graph_search.Embedder | None = None) -> graph_search.Result:
    """Выдача по профилю потребителя. Бросает `MemoryNotReady` и
    `MemoryUnavailable`, как раньше `vault_search`. Демон даёт `cfg`; бенч и
    демо — `graph` и `embedder` (векторизатор — часть ключа общего индекса, без
    него ключа нет)."""
    if cfg is None and graph is None:
        # Источник не задан — пустой конфиг дал бы «граф не настроен», и демон, который
        # глотает ошибки памяти, молча ответил бы без неё (круг 629p2 r1, Sonnet I1)
        raise ValueError("search: ни cfg (демон), ни graph (бенч, демо) — источника памяти нет")
    if graph is not None and embedder is None:
        raise ValueError("search: граф задан без векторизатора — у общего индекса "
                         "нет ключа (модель — часть ключа, см. shared)")
    return _vault_search(cfg or {}, query, limit=profile.limit,
                         snippet_chars=profile.snippet_chars, timeout=profile.timeout,
                         dossiers=profile.dossiers, dossier_limit=profile.dossier_limit,
                         dossier_chars=profile.dossier_chars, graph=graph, embedder=embedder,
                         ppr=profile.ppr or ((cfg or {}).get("sufler") or {}).get("graph_ppr") is True)


def pack(profile: Profile, result: graph_search.Result | None, *, nodes: str = "") -> Packed:
    """Блок памяти с бюджетом профиля. `result=None` — память не прогрета,
    в блоке только узлы."""
    return _memory_block(result, nodes=nodes, budget=profile.budget)


def stream_kwargs(profile: Profile, llm_obj) -> dict:
    """kwargs `llm.stream` по синтезу профиля: модель всегда, потолок и системный
    промпт — только заданные (демон их не передавал — `None` значит «как раньше»)."""
    syn = profile.synth
    if syn is None:
        raise ValueError(f"у профиля {profile.name} нет синтеза")
    out: dict = {"model": getattr(llm_obj, syn.role)}
    if syn.num_predict is not None:
        out["num_predict"] = syn.num_predict
    if syn.system is not None:
        out["system"] = syn.system
    return out


def answer_prompt(question: str, block: str, transcript_tail: str) -> str:
    """Промпт ответа на вопрос посреди встречи: живая стенограмма — первый
    источник, память — второй, общие знания — с маркером воздержания профиля."""
    extra = "\n\n" + block if block else ""
    return (f"=== ИСТОЧНИК 1: живая стенограмма ТЕКУЩЕЙ встречи (хвост) ===\n"
            f"{transcript_tail}\n"
            f"{'=== ИСТОЧНИК 2: память прошлых встреч и документы ===' + extra if extra else ''}\n\n"
            f"Вопрос пользователя: {question}\n"
            "Приоритет источников СТРОГО: 1) сначала ищи ответ в ТЕКУЩЕЙ "
            "стенограмме — если он там есть, отвечай только по ней; 2) нет в "
            "стенограмме — возьми из памяти и документов; 3) нет нигде — "
            f"ответь из общих знаний с пометкой «{ANSWER.synth.abstain}». "
            "Кратко, по-русски, не выдумывай.")


def expand_prompt(title: str, block: str) -> str:
    """Промпт раскрытия темы: выдержки памяти → 2–3 факта строками."""
    return (f"Выдержки по теме «{title}» из памяти прошлых встреч:\n\n{block}\n\n"
            "Выпиши 2-3 самых важных факта прошлых встреч по этой теме: "
            "решение, статус, кто ведёт — с датой, если она видна. "
            "По строке на факт, без вступлений и нумерации.")


def live_system(system_base: str, block: str) -> str:
    """Системный промпт живого контекста: роль без памяти плюс блок по теме."""
    return (system_base +
            "\n\nПамять прошлых встреч (подобрано по теме идущей "
            "встречи; договорённости и решения оттуда можно "
            "упоминать как прошлые):\n" + block)
