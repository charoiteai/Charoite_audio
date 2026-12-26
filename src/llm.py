"""Клиент модели: ЕДИНСТВЕННАЯ точка разговора с LLM-сервером.

Весь чат-транспорт живёт здесь: стриминг подсказок и не-стриминговые
документы (complete). Векторы ходят через дверь `embed_door`: этот слой
передаёт ей адрес, имя и способ отправки, а пачки, бюджет всего вызова и
разбор ответа — там. Модули конвейера не собирают HTTP-запросы сами — иначе
смена сервера превращается в правку тринадцати файлов, а модель из конфига
подменяется захардкоженной (аудит 14.08: Саммари и заметки месяц звали
старую модель).

Движка два, выбирает llm.engine в конфиге (см. privacy.llm_engine):

  ollama      — умолчание, Ollama API (/api/chat, NDJSON-стрим);
  mlx-server  — OpenAI-совместимый mlx_lm.server (/v1/chat/completions, SSE).
                Зачем: у него кэш префикса (LRUPromptCache/fetch_nearest_cache),
                и растущая нить встречи получает префилл 0.3с вместо 30с
                (замер 14.08, 88×). Ограничения честно: строгого JSON-режима
                (format:"json") у него нет — complete(json_format=True) там
                полагается на промпт и разбор текста; сервер обслуживает ОДНУ
                модель, с которой запущен, поэтому small/fallback-лестница
                схлопывается в неё же (семантика CHAROITE_ONE_MODEL).

Эмбеддинги движка не выбирают: bge-m3 живёт на Ollama при любом engine —
mlx_lm.server эмбеддингов не отдаёт.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator

import requests

import charoite_paths
import live_gate
import charoite_graph.embed_door as embed_door   # без ребра на узел пакета (слой graph)
import model_lease
import model_ledger
import once
import privacy
import threads
from charoite_graph.model_seam import (DEFAULT_EMBED_MODEL, NO_MODEL, Embedder,  # noqa: F401 — реэкспорт канона
                        SeamTransportError, embed_model_name)

# «Модель занята» — не сбой, а очередь без очереди. Ollama 0.32 с MLX-раннером
# на занятой модели отвечает 503 за ~250 мс вместо того, чтобы поставить
# запрос в очередь (факт 18.08: подсказки живой встречи 45 минут подряд
# падали, пока фон держал тяжёлую модель). Такие ответы повторяем с растущей
# паузой в пределах бюджета вызывающего — живой контур ждёт недолго
# (BUSY_WAIT_LIVE), фоновый может и подольше.
BUSY_STATUSES = frozenset({429, 502, 503})


def is_busy_status(status: int) -> bool:
    """Статус ответа сервера — «занято, повтори позже»: одно правило на дверь, пробу
    здоровья и строгий JSON. Читатели спрашивают функцию, а не держат копию множества:
    правило читается на вызове (№454)."""
    return status in BUSY_STATUSES


# Вид отказа двери — закрытый словарь (№454). Вид ставит место отказа, а не
# читатель по числу или тексту: дверь сама делает 503 из «облако недоступно», и по
# статусу его не отличить от очереди сервера (входной круг 1, DS C1).
#   queue       — сервер ответил занятостью, бюджет ожидания кончился;
#   unavailable — облако отказало, локального запаса нет (синтетический 503);
#   http        — сервер ответил не-200 вне занятости;
#   broken      — ответ пришёл (200), но негодный: оборван, пустой, с полем error;
#   unreachable — транспорт: соединение не установилось (у `requests`, не у двери);
#   timeout     — транспорт: сервер не ответил вовремя;
#   other       — всё прочее, в том числе не модель вовсе (диск, звук).
FAILURE_KINDS = ("queue", "unavailable", "http", "broken", "unreachable", "timeout", "other")


def status_kind(status: int) -> str:
    """Вид отказа по статусу ответа — там, где статус и есть причина."""
    if is_busy_status(status):
        return "queue"
    return "broken" if status == 200 else "http"


#: Виды, после которых работу стоит повторить позже, а не чинить настройку: очередь
#: сервера и недоступное облако. Читатели спрашивают `is_retry_later`, а не держат
#: свой кортеж видов (выходной круг 1 по №454, критика решения).
RETRY_LATER_KINDS = frozenset({"queue", "unavailable"})


def is_retry_later(e: BaseException) -> bool:
    """Отказ из тех, что проходят сами: повторить позже, а не звать человека к настройке."""
    return failure_kind(e) in RETRY_LATER_KINDS


def failure_kind(e: BaseException) -> str:
    """Вид любого исключения, дошедшего от двери, — по типу, без текста. Отказ
    соединения по таймауту (`ConnectTimeout`) — «не отвечает»: он и
    `ConnectionError`, и `Timeout`, и соединения не было."""
    if isinstance(e, LLMHTTPError):
        return e.kind
    if isinstance(e, requests.ConnectionError):
        return "unreachable"
    if isinstance(e, requests.Timeout):
        return "timeout"
    return "other"


BUSY_WAIT_LIVE = 30.0
BUSY_BACKOFF = (1.0, 2.0, 4.0, 8.0, 15.0)
FIT_PART_BUSY_WAIT = 5.0   # сводка одной части длинных минуток (под hint_lock)
LOCAL_FEED_BUSY_WAIT = 2.0
_OPEN_STREAM_DEFAULT_TIMEOUT = 300

# Сводки частей длинной встречи (№265). MCP-минутки строят новый LLM на каждый
# вызов, и повтор после упавшей главной генерации заново платил за все части —
# поэтому кэш на модуле, а не на экземпляре. Ключ — речь и всё, от чего зависит
# сводка: сменилось что-то одно — пересчёт. Держим мало и недолго: это текст
# встречи в памяти процесса, на диск он не пишется.
FIT_CACHE_SIZE = 4
FIT_CACHE_TTL = 30 * 60.0
FIT_CACHE_SWEEP = 60.0     # как часто уборщик заглядывает, пока кэш не пуст
FIT_PROMPT_VERSION = 1     # поднять при правке промпта summary(): старые сводки уже не те
_fit_cache: OrderedDict[tuple, tuple[float, str]] = OrderedDict()
_fit_cache_lock = threading.Lock()
_fit_sweeper: threading.Timer | None = None
# Стенные часы, не monotonic: monotonic на macOS и Linux стоит, пока ноутбук
# спит, и «30 минут» растягивались бы на ночь со спящей крышкой. Часы,
# ушедшие назад, запись не продлевают — она считается истёкшей.
def _fit_clock() -> float:
    """Часы модуля — один шов на кэш свёртки и реестр «строгого JSON нет».

    Тесты подменяют эти часы, а не весь time. Стенные часы: шаг вперёд (NTP,
    пробуждение) раньше времени старит запись реестра — это один лишний отказ
    501 за 5 мс, а не ошибка; шаг назад запись тоже старит, а не продлевает.
    """
    return time.time()


def _fit_expired(now: float, stamp: float) -> bool:
    return not 0 <= now - stamp < FIT_CACHE_TTL


def _fit_cache_sweep_locked(now: float) -> None:
    for key in [k for k, (stamp, _) in _fit_cache.items() if _fit_expired(now, stamp)]:
        del _fit_cache[key]


def _fit_cache_sweep() -> None:
    """Уборка по таймеру: истёкшая сводка уходит из памяти и без новых вызовов —
    иначе текст встречи висел бы в простаивающем MCP-сервере до его выхода."""
    global _fit_sweeper
    with _fit_cache_lock:
        # убирает только свой таймер: отменённый clear-ом, но уже сработавший
        # и ждавший замка, иначе обнулил бы чужой и завёл вторую цепочку
        if _fit_sweeper is not threading.current_thread():
            return
        now = _fit_clock()
        _fit_cache_sweep_locked(now)
        _fit_sweeper = None
        if _fit_cache:
            _fit_arm_sweeper_locked(now)


def _fit_arm_sweeper_locked(now: float) -> None:
    global _fit_sweeper
    if _fit_sweeper is not None:
        return
    # До ближайшего срока, но не дольше шага: таймер идёт по monotonic и после
    # сна проснулся бы поздно — с шагом отстаём от срока не больше минуты.
    due = min(stamp for stamp, _ in _fit_cache.values()) + FIT_CACHE_TTL - now
    _fit_sweeper = threads.timer(min(FIT_CACHE_SWEEP, due), _fit_cache_sweep,
                                 name="fit-cache-sweep", role="process",
                                 detached="уборщик кэша свёрток зовётся концом срока, а не выходом")


def _fit_cache_get(key: tuple) -> str | None:
    """Свёртка из кэша; None — нет или истёк срок (истёкшие тогда уходят все)."""
    now = _fit_clock()
    with _fit_cache_lock:
        _fit_cache_sweep_locked(now)
        hit = _fit_cache.get(key)
        if hit is None:
            return None
        _fit_cache.move_to_end(key)          # LRU: прочитанное вытесняется последним
        return hit[1]


def _fit_cache_put(key: tuple, text: str) -> None:
    now = _fit_clock()
    with _fit_cache_lock:
        _fit_cache_sweep_locked(now)
        _fit_cache.pop(key, None)            # повторная запись — снова самая свежая
        _fit_cache[key] = (now, text)
        while len(_fit_cache) > FIT_CACHE_SIZE:
            _fit_cache.popitem(last=False)
        _fit_arm_sweeper_locked(now)


def _fit_speech_id(transcript: str) -> str:
    """Первое поле ключа кэша: по нему же forget_fit находит записи речи."""
    return hashlib.sha256(transcript.encode("utf-8")).hexdigest()


def forget_fit(transcript: str) -> None:
    """Сбросить сводки этой речи при любой модели и настройке: минутки
    выданы, повтор не нужен — держать текст встречи в памяти незачем."""
    sid = _fit_speech_id(transcript)
    with _fit_cache_lock:
        for key in [k for k in _fit_cache if k[0] == sid]:
            del _fit_cache[key]


def _fit_cache_clear() -> None:
    global _fit_sweeper
    with _fit_cache_lock:
        _fit_cache.clear()
        if _fit_sweeper is not None:
            _fit_sweeper.cancel()
            _fit_sweeper = None


# Дверь строгого JSON: сервер отвечает на запрос с format отказом, а клиент
# решает по СТАТУСУ и ТЕЛУ, что это значит. Фраза — признак «грамматики нет»,
# а не один код: сборка вправе ответить 501, 400 или чем угодно ещё.
STRUCTURED_OUTPUT_PHRASE = "structured output is unavailable"

#: Исходы двери: yes — строгий JSON есть; no — сервер назвал причину его
#: отсутствия; unknown — по ответу решить нельзя (занятость, 404, пустое
#: тело, HTML, отказ без фразы).
STRICT_YES = "yes"
STRICT_NO = "no"
STRICT_UNKNOWN = "unknown"

#: Окно печатаемой причины — в сообщении исключения, строке stderr и докторе.
#: Вердикт при этом читает ПОЛНЫЙ текст: фраза может стоять за окном.
REASON_WINDOW = 500

# Строгий JSON (format:"json") есть не у каждой сборки сервера: Ollama,
# собранная без библиотеки грамматики, отвечает на запрос с format ошибкой
# «structured output is unavailable» (501, а у другой сборки — 400 с тем же
# текстом). Тогда модель отвечает как умеет, а вызывающий разбирает текст
# (parse_json_block). Реестр помнит пару (адрес сервера, реально ушедшая
# модель) → причину сервера дословно: он живёт на модуле, потому что LLM
# строят на каждый вызов, и второй вызов иначе снова платил бы заведомо
# провальный запрос. Одна строка в stderr на процесс на пару живёт в общем
# реестре `once` (пространство `strict_json`): журнал встречи не должен тонуть
# в повторах.
_strict_json: dict[tuple[str, str], str] = {}
_strict_json_at: dict[tuple[str, str], float] = {}
_strict_json_lock = threading.Lock()
#: Сколько секунд верим записи «строгого JSON нет». Это факт о сборке сервера,
#: а не о процессе: библиотеку грамматики могут положить, сборку — сменить, и
#: долгоживущий процесс (демон, MCP) не должен до перезапуска слепо обходиться
#: без format. Цена перепроверки — один отказ 501 за 5 мс раз в десять минут
#: (выходной круг 1 по №419, DS I2). Часы — те же, что у кэша свёртки
#: (`_fit_clock`, один часовой шов модуля); ушедшие назад запись не продлевают.
STRICT_JSON_RECHECK_S = 600.0


def _strict_json_known(key: tuple[str, str]) -> str | None:
    """Причина, если пара (адрес, модель) недавно провалила строгий JSON; иначе None."""
    with _strict_json_lock:
        at = _strict_json_at.get(key)
        if at is not None and not 0 <= _fit_clock() - at < STRICT_JSON_RECHECK_S:
            _strict_json.pop(key, None)
            _strict_json_at.pop(key, None)
        return _strict_json.get(key)


def _strict_json_record(key: tuple[str, str], reason: str) -> None:
    """Запомнить, что у этой пары строгого JSON нет (причина — дословно)."""
    with _strict_json_lock:
        _strict_json[key] = reason
        _strict_json_at[key] = _fit_clock()


def _strict_json_restored(key: tuple[str, str]) -> None:
    """Сервер принял format — пара снова умеет строгий JSON.

    Забывается и строка «уже сказали»: если грамматика пропадёт опять, это
    новый эпизод, и владелец должен увидеть его в журнале (выходной круг 2
    по №419, DS M3). Пока сервер сломан, строка не повторяется.
    """
    with _strict_json_lock:
        _strict_json.pop(key, None)
        _strict_json_at.pop(key, None)
        once.forget(("strict_json", key))


def _strict_json_announce(key: tuple[str, str], model: str, base: str, reason: str) -> None:
    """Строка в stderr — один раз за процесс на пару (адрес, модель).

    Тонкая обёртка над общим реестром `once`: решение «первый ли раз» и печать
    живут там, под своим замком. Текст строки — `strict_json_sentence`, один на
    stderr и доктора; что в нём говорится, решает только она.
    """
    once.say(("strict_json", key), "llm: " + strict_json_sentence(model, base, reason))


def _strict_json_clear() -> None:
    """Сброс реестра строгого JSON — для тестов, рядом с _fit_cache_clear()."""
    with _strict_json_lock:
        _strict_json.clear()
        _strict_json_at.clear()
        once.reset("strict_json")


def _response_reason(text: str) -> str:
    """Причина отказа: поле error объекта JSON, иначе сырой текст."""
    try:
        body = json.loads(text)
    except (ValueError, TypeError):
        return text
    if isinstance(body, dict) and body.get("error"):
        return str(body["error"])
    return text


def strict_json_verdict(status: int, text: str) -> tuple[str, str]:
    """Вердикт двери строгого JSON по статусу и ПОЛНОМУ телу ответа.

    Возвращает (исход, причина). Причина — поле error объекта JSON, иначе
    сырой текст, обрезанный `REASON_WINDOW`. Классифицируется весь текст:
    фраза `STRUCTURED_OUTPUT_PHRASE` может стоять далеко за окном печати.

    200 с объектом без error — yes; 200 с error и фразой — no, без фразы —
    unknown; всё прочее на 200 (пусто, HTML, не объект) — unknown.
    Не-200 вне `BUSY_STATUSES` ищет фразу во ВСЁМ тексте (no/unknown):
    прокси перед сервером кладёт её и в соседнее поле, а не только в error
    (выходной круг 1 по №420 A, DS M2). Занятость (429/502/503) — всегда
    unknown: это очередь, не грамматика. На 200 судит только поле error:
    остальное там — ответ модели, и эхо фразы в нём не отказ.
    """
    text = text or ""
    reason = _response_reason(text)
    if status == 200:
        try:
            body = json.loads(text)
        except (ValueError, TypeError):
            return STRICT_UNKNOWN, reason[:REASON_WINDOW]
        if not isinstance(body, dict):
            return STRICT_UNKNOWN, reason[:REASON_WINDOW]
        if not body.get("error"):
            return STRICT_YES, reason[:REASON_WINDOW]
        verdict = (STRICT_NO if STRUCTURED_OUTPUT_PHRASE in str(body["error"]).lower()
                   else STRICT_UNKNOWN)
        return verdict, reason[:REASON_WINDOW]
    if is_busy_status(status):
        return STRICT_UNKNOWN, reason[:REASON_WINDOW]
    verdict = STRICT_NO if STRUCTURED_OUTPUT_PHRASE in text.lower() else STRICT_UNKNOWN
    return verdict, reason[:REASON_WINDOW]


def strict_json_sentence(model: str, base: str, reason: str) -> str:
    """Строка о двери строгого JSON — одна на stderr и доктора.

    Без «похоже, сборка без грамматики»: это не замерено (№438), а догадка в
    строке о поломке — половина ложного диагноза. Говорим, чего лишаются
    ответы, а не советуем пересобирать сервер.
    """
    return (f"строгий JSON недоступен у {model} на {base} — "
            f"сервер: «{reason}»; ответы идут на промпте, без грамматики — "
            f"часть разбора и имён может не дойти")


def strict_json_probe_body(model: str, keep_alive: str) -> dict:
    """Тело пробы строгого JSON: дешёвый запрос с format, без стрима.

    Срок — обязательный: проба тоже последний писатель срока модели (№725).
    """
    return {
        "model": model,
        "messages": [{"role": "user", "content": "ok"}],
        "stream": False,
        "format": "json",
        "think": False,
        "keep_alive": keep_alive,
        "options": {"num_predict": 1},
    }


class LLMHTTPError(RuntimeError):
    """Сервер ответил, но не результатом: HTTP-статус ≠ 200 или поле error.

    Отдельный класс, а не голый None: вызывающему коду нужны и статус
    (404 → «модель установлена?»), и текст ошибки — сообщения пользователю
    в mcp_server и graph_updater различают эти случаи. Вид отказа (`kind`,
    словарь `FAILURE_KINDS`) — из статуса, если место отказа не назвало его само.
    """

    def __init__(self, status: int, detail: str = "", body: str | None = None, *,
                 kind: str | None = None):
        # Два значения, а не одно: detail — причина для людей в прежних
        # пределах (читатели печатают его как есть), body — полный текст
        # ответа для двери строгого JSON, где фраза может стоять за окном
        # печати. Одно поле на обе роли довело всё тело до печати графа
        # (выходной круг 1 по №420 A, DS I1).
        super().__init__(f"HTTP {status}: {_response_reason(detail)[:REASON_WINDOW]}")
        self.status = status
        self.detail = detail
        self.body = detail if body is None else body
        kind = status_kind(status) if kind is None else kind
        if kind not in FAILURE_KINDS:
            raise ValueError(f"вид отказа {kind!r} вне словаря {FAILURE_KINDS}")
        self.kind = kind


def parse_json_block(text: str) -> dict | None:
    """Первый JSON-объект из ответа модели.

    Модели заворачивают JSON в прозу и ```-заборы даже при прямом запрете.
    Разбор — от каждой «{» по порядку через raw_decode: жадный «{.*}» брал
    диапазон от первой скобки до последней, и «{"a":1}\nПримечание: {"b":2}»
    не разбирался вовсе (аудит 13.09, GLM M1). None — разобрать нечего.
    """
    text = text or ""
    dec = json.JSONDecoder()

    def first_object(s: str) -> dict | None:
        for m in re.finditer(r"\{", s):
            try:
                data, _ = dec.raw_decode(s, m.start())
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                return data
        return None

    # ```json-забор — явный ответ: пример из прозы перед ним не должен победить
    # (круг-1 по #562, DS M8)
    fence = re.search(r"```(?:json)?[ \t]*\n(.*?)```", text, re.S)
    if fence:
        found = first_object(fence.group(1))
        if found is not None:
            return found
    return first_object(text)



# Дефолтные веса для mlx-server: тот же MoE, что боевой ollama-тег, только
# именем HF-репозитория — mlx_lm.server грузит модели из huggingface-кэша.
DEFAULT_MLX_MODEL = "mlx-community/Qwen3.6-35B-A3B-OptiQ-4bit"

#: Где лежит ключ облачного шлюза. В конфиг его класть нельзя: config.yaml
#: попадает в бэкапы, в скриншоты и в чужие руки, а ключ — это деньги и
#: доступ. Отдельный файл с правами 600, как токен GitHub у релизов.
DEFAULT_CLOUD_KEY_FILE = "~/.config/charoite/llm_key"

#: Сколько ждём недоступный шлюз, прежде чем ответить локальной моделью.
CLOUD_BUSY_WAIT = 5.0
#: Таймаут САМОГО запроса к шлюзу (connect, read). Бюджет ретраев выше не
#: помогает против шлюза, который принял соединение и молчит: один запрос с
#: дефолтными 300 с держал бы живую подсказку пять минут (круг-2 DS, I2).
CLOUD_TIMEOUT = (5.0, 45.0)
#: Стрим локальной модели: connect и read-таймаут МЕЖДУ байтами. Прежние 300 с
#: держали hint_lock пять минут на молчащей генерации — все контуры подсказок
#: стояли, ручная отвечала «занято» (аудит 13.09, DS I2 / GLM I1; №53). Токены
#: и строки thinking сбрасывают таймер, так что долгая, но живая генерация
#: под потолок не попадает.
STREAM_TIMEOUT = (10.0, 120.0)
#: Документы (протокол, минутки): префилл 25-тысячезначного куска на холодной
#: модели или медленной машине молчит дольше двух минут — им прежний потолок
#: (DS r1 критика / GLM r1 M5 по #558).
DOC_STREAM_TIMEOUT = (10.0, 300.0)
#: Кадры этого модуля журнал вызовов пропускает, ища потребителя по стеку (№807).
_LEDGER_SKIP = frozenset({__name__})


class _LedgerScope:
    """with-блок одного не-стрим POST: исход — по исключению блока (№807). Класс, а
    не `@contextlib.contextmanager`: тело генератора идёт под кадром `contextlib`,
    и журнал назвал бы потребителем его (выход n807-out1, DS C1, опыт:
    `untagged:contextlib._GeneratorContextManager.__enter__`)."""

    def __init__(self, call: model_ledger.Call) -> None:
        self.call = call

    def __enter__(self) -> model_ledger.Call:
        return self.call

    def __exit__(self, tp, e, tb) -> bool:
        self.call.finish("ok" if e is None else _ledger_outcome(e))
        return False


def _ledger_outcome(e: BaseException) -> str:
    """Исход для журнала вызовов: журнал не вправе подменить исключение вызова
    своим (подменённый в тестах `requests` без `Timeout` и т. п.).

    Таймаут чтения посреди стрима `requests` отдаёт как `ConnectionError` с
    `ReadTimeoutError` urllib3 внутри — для журнала это `timeout`, а не «сервер
    недоступен» (финальный Opus, M2). Только здесь: `failure_kind` решает ещё
    повторы и фразы демона — его правка отдельно (№823)."""
    try:
        if isinstance(e, requests.ConnectionError) and any(
                type(a).__name__ == "ReadTimeoutError" for a in e.args):
            return "timeout"
        return failure_kind(e)
    except Exception:  # noqa: BLE001
        return "other"

# Оговорка о неполной записи — факт о ЗАПИСИ, не речь: блок снаружи тегов
# стенограммы, ПОСЛЕ свёртки `_fit` и любой обрезки (иначе уедет в сводку
# части или отброшенную середину), с правилом «не цитировать как сказанное»
# (№317). Формулировки промпта живут здесь, рядом с остальными; данные (текст
# оговорки) отдаёт channel_trace (Important DS входного круга).
RECORDING_BLOCK = {
    "ru": ("<о_записи>\n{note}\n</о_записи>\n"
           "Это факт о записи, не речь участников: не цитируй его как сказанное; "
           "молчание пропавшего канала не толкуй как согласие или отсутствие возражений.\n\n"),
    "en": ("<recording>\n{note}\n</recording>\n"
           "This is a fact about the recording, not a participant's words: never quote it as speech; "
           "do not read the silence of a lost channel as agreement or absence of objections.\n\n"),
    "zh": ("<recording>\n{note}\n</recording>\n"
           "这是关于录音本身的事实，不是参会者的发言：不要把它当作有人说过的话引用；"
           "丢失通道的沉默不能理解为同意或没有异议。\n\n"),
}
BOOKMARKS_BLOCK = {
    "ru": ("<ручные_метки>\n{marks}\n</ручные_метки>\n"
           "Владелец вручную отметил эти моменты во время встречи — обязательно отрази их суть "
           "в решениях, поручениях или рисках, если они подтверждены стенограммой.\n\n"),
    "en": ("<bookmarks>\n{marks}\n</bookmarks>\n"
           "The owner manually bookmarked these moments during the meeting — be sure to capture them "
           "in Decisions, Action items, or Risks when supported by the transcript.\n\n"),
    "zh": ("<bookmarks>\n{marks}\n</bookmarks>\n"
           "主人在会议中手动标记了这些关键节点——如果逐字稿中有对应内容，请务必在决定、行动项或风险中体现。\n\n"),
}
#: Сколько ждём ПЕРВЫЙ токен, прежде чем считать шлюз молчащим.
CLOUD_FIRST_TOKEN = 30.0
#: Во сколько раз терпеливее к шлюзу, который шлёт keepalive: он
#: думает над промптом, а не завис.
ACTIVE_FACTOR = 4.0


def cloud_key(cfg: dict) -> str:
    """Ключ облачного шлюза из файла. Пусто — значит его нет.

    Ключ НИКОГДА не логируется и не попадает в сообщения об ошибках: путь
    к файлу назвать можно, содержимое — нет.
    """
    raw = str((cfg.get("llm") or {}).get("cloud_key_file") or DEFAULT_CLOUD_KEY_FILE)
    path = pathlib.Path(raw).expanduser()
    try:
        key = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if sys.platform != "win32":
        try:
            mode = path.stat().st_mode & 0o077
        except OSError:
            mode = 0
        if mode:
            # Не отказ: ключ уже лежит на диске, и молчаливо не работать хуже.
            # Но сказать вслух обязаны — доки обещают 600 (круг-1 DS, Minor).
            print(f"llm: {path} доступен не только владельцу (chmod 600 рекомендуется)",
                  file=sys.stderr, flush=True)
    return key


# Явный потолок ответа для mlx-server, когда вызывающий не задал num_predict.
# У Ollama отсутствие num_predict означает «без потолка», а mlx_lm.server
# молча применяет СВОЙ дефолт из аргументов запуска (обычно 512) — живой тред
# и разбор графа резались бы на полуслове, внешне неотличимо от короткого
# ответа модели.
MLX_MAX_TOKENS_DEFAULT = 4096


#: Сколько Ollama держит модель эмбеддингов в памяти после запроса. Контуры
#: встречи спрашивают её десятки раз за час: без резидентности каждый вопрос
#: владельца после паузы платил бы загрузку 1.2 ГБ внутри своего таймаута, а
#: таймаут короткий — семантика просто не успевала бы.
EMBED_KEEP_ALIVE = "30m"

#: Сколько Ollama держит чат-модель после запроса. Срок ставит последний
#: запрос к модели, а запрос без ключа наследует прошлый срок (опыт 17.10,
#: №725): 90 минут подсказок встречи продлевались каждым вызовом разбора, и
#: 35b висела полтора часа после конца встречи. Поэтому ключ — в каждом теле.
LIVE_KEEP_ALIVE = "90m"
BACKGROUND_KEEP_ALIVE = "10m"   # не 0: ночной цикл гонит встречи подряд
#: Шаг переутверждения срока владельцем встречи — втрое короче фонового срока:
#: два пропуска подряд (сервер занят, сеть) модель ещё не выгружают.
HOLD_EVERY_S = 180.0
#: Ключи `sufler.*`, по которым встреча зовёт модель мимо `llm.*` (тезисы,
#: разметка реплик). Тик срока держит их наравне с лестницей `llm.*`; новый
#: ключ модели встречи — сюда, сторож `test_hold_knows_every_sufler_model_key`.
MEETING_MODEL_KEYS = ("think_model", "markup_model", "feed_model")
#: Ключи `sufler.*_model`, которые не модели встречи: эмбеддер держит свой срок
#: (`EMBED_KEEP_ALIVE`), 90m ему не нужны.
NOT_MEETING_MODEL_KEYS = ("embed_model",)
#: Потолок каждого запроса сдачи на стопе (`/api/ps` и срок по моделям подряд).
#: Резидентная модель с контекстом сервера отвечает за 10–20 мс и во время
#: чужой генерации, и во время загрузки другой модели; `/api/ps` при загрузке
#: 35b — до 10 мс (опыт 17.10: Ollama 0.34.4, NUM_PARALLEL по умолчанию, одна
#: резидентная qwen3:4b). Не мерено: несколько резидентных моделей подряд и
#: модель, выгруженная между `/api/ps` и запросом, — тогда запрос грузит её
#: (окно в `_hold_tick`). Поток сдачи — демон, выход процесса он не держит.
HAND_BACK_TIMEOUT_S = 5.0


def chat_keep_alive(root: pathlib.Path | None, base_url: str) -> str:
    """Срок удержания чат-модели — по встрече в момент запроса, а не по роли процесса.

    Фоновый вызов, пришедший во время встречи, поставил бы короткий срок
    поверх 90 минут демона, и пауза речи длиннее срока выгрузила бы модель
    посреди встречи (№725, вход 2, DS C1). Демон держит свой лок сам и видит
    себя живым (`daemon_alive` — flock второго описателя). Проверка — 27 мкс.

    Короткий срок — только когда судить есть по чему: сервер на этой машине и
    корень данных назван (`root` не None). Чужой сервер обслуживает и чужие
    встречи, а молча выведенный корень может не совпасть с корнем, где лежит
    лок встречи, — там 90 минут, как у подсказок до №725 (выход 1, три головы).
    """
    if root is None or not privacy.is_loopback_url(base_url):
        return LIVE_KEEP_ALIVE
    return LIVE_KEEP_ALIVE if live_gate.daemon_alive(root) else BACKGROUND_KEEP_ALIVE


def named_root() -> pathlib.Path | None:
    """Корень данных для `chat_keep_alive`: названный или None, если только угадан от кода."""
    return charoite_paths.resolve_root(__file__) if charoite_paths.root_is_named() else None


def _requests_post(url: str, payload: dict, timeout: float) -> tuple[int, str]:
    """Транспорт двери векторов на `requests`: `(код, тело)`.

    `requests.post` читается при вызове, а не берётся значением: тесты
    подменяют атрибут модуля, и обёртка обязана видеть подмену. Тело — байты
    ответа, декодированные как UTF-8 с заменой: 503 приходит не-JSON.
    """
    r = requests.post(url, json=payload, timeout=timeout, **privacy.proxies_for(url))
    return r.status_code, r.content.decode("utf-8", "replace")


def embedder(cfg: dict, *, model: str | None = None,
             keep_alive: str | None = EMBED_KEEP_ALIVE) -> Embedder:
    """Собрать векторизатор для того, кому нельзя знать про Ollama.

    Отдаёт пару «функция и имя»: имя нужно получателю, чтобы подписать кэш, а
    считать он всё равно не умеет. Обе половины родом из одного вызова, поэтому
    подписать чужие векторы привычным именем нечем.

    Пустой конфиг — не «возьми дефолты», а «моделей нет»: так индексатор без
    `config.yaml` и демо-прогон бенча остаются в лексике вместо того, чтобы
    стучаться на localhost пачками. Эту гарантию раньше держал гард внутри
    поиска; теперь она у того, кто вообще знает про сервер.
    """
    if not cfg:
        if model is not None:
            raise ValueError(
                "модель названа, а конфига нет: считать её негде — "
                "пустой конфиг значит «моделей нет»")
        return Embedder(lambda texts, timeout: [], NO_MODEL)
    name = embed_model_name(cfg, model)

    # Спрашиваем политику сразу, при сборке: адрес нужен уже здесь, а отказ
    # виден владельцу, не дожидаясь первого вектора. На пустом кэше поиск за
    # встречу не спросит ни одного — отказ так и остался бы неназванным
    # (круг 2, DS I5).
    try:
        base = privacy.llm_base_url(cfg)
    except privacy.PrivacyRefused as exc:
        return embed_door.embedder("", name, keep_alive=keep_alive, refused=str(exc), notices=once)
    return embed_door.embedder(base, name, keep_alive=keep_alive, post=_requests_post, notices=once)


class LLM:
    def __init__(self, cfg: dict, *, keep_alive: str | None = None):
        l = cfg["llm"]
        # Срок удержания чат-модели: явный — только у процесса без лока демона,
        # который всё же держит встречу (v1 `main.py`); иначе — по встрече.
        self._keep_alive = keep_alive
        self._cfg = cfg          # для оживления вставшей модели в complete()
        self.engine = privacy.llm_engine(cfg)
        # У каждого движка свой адрес: у Ollama — llm.base_url (:11434),
        # у mlx_lm.server — llm.mlx_base_url (:8080). Оба под одной
        # privacy-дисциплиной loopback/allow_remote.
        # Облачный движок пускает не allow_remote, а свой тумблер: он
        # отправляет наружу ВЕСЬ поток, а не отдельный кусок по случаю.
        # Рубильник сильнее конфига — под ним падаем обратно на локальную
        # модель, чтобы «запустить офлайн» оставалось одной переменной.
        self.cloud_ready = False
        if self.engine == "cloud":
            if privacy.cloud_engine_enabled(cfg):
                self.cloud_model = str(l.get("cloud_model") or "")
                self._key = cloud_key(cfg)
                if not self.cloud_model:
                    raise RuntimeError(
                        "llm.engine = cloud, но llm.cloud_model не задан")
                if not self._key:
                    raise RuntimeError(
                        "llm.engine = cloud, но ключ не найден: положите его в "
                        f"{(l.get('cloud_key_file') or DEFAULT_CLOUD_KEY_FILE)} "
                        "(права 600)")
                self.cloud_ready = True
            else:
                print("llm.engine = cloud, но sufler.cloud_engine не включён "
                      "(или взведён рубильник) — работаю на локальной модели",
                      file=sys.stderr, flush=True)
                self.engine = "ollama"
        # Та же функция, что демон спрашивает до загрузки весов: развилка
        # адреса живёт в одном месте, иначе отказ на старте и отказ в
        # конструкторе разъедутся.
        self.base = privacy.chat_model_url(cfg)
        self.mlx_model = str(l.get("mlx_model") or DEFAULT_MLX_MODEL)
        self.model = l["model"]
        self.small = l.get("small_model", self.model)
        self.fallback = l.get("fallback_model", self.small)
        # Ночью — одна модель на всё.
        #
        # Днём мелкие задачи уходят на маленькую модель, и это правильно: они
        # быстрее и не занимают большую. Ночью же шаги идут подряд, большая и
        # маленькая чередуются, и на занятой памяти сервер начинает выгружать
        # одну ради другой: 12.08 за один прогон модель грузилась 41 раз,
        # запросы висели по 2-6 минут, а потом сервер лёг совсем. Держать в
        # памяти одну — дешевле, чем экономить на её размере: у 35B-A3B
        # активны те же 3B, что и у маленькой.
        if os.environ.get("CHAROITE_ONE_MODEL"):
            self.small = self.model
            self.fallback = self.model
        # Локальный запас на случай, когда облачного шлюза нет: без него
        # пропавшая сеть означает встречу без подсказок вовсе.
        fb = l.get("cloud_fallback_local")
        if fb is None:
            fb = True
        elif not isinstance(fb, bool):
            # строгий булев, как у тумблеров privacy: «false» в кавычках из YAML —
            # не False, и молча считать его истиной нельзя (аудит 13.09, DS M5)
            print(f"llm: cloud_fallback_local = {fb!r} — ожидается true/false, "
                  "считаю true", file=sys.stderr, flush=True)
            fb = True
        self.fallback_local = fb
        # Поднимает любой уход с облака на локальный запас (стрим и complete):
        # _fit не кладёт такую сводку в кэш под облачным ключом.
        self._fell_back_local = False
        # На что падаем, когда шлюза нет. Жёсткий «ollama» бил мимо у тех, чей
        # локальный движок — mlx_lm.server: в Ollama у них из чат-моделей никого,
        # она держит только bge-m3 (круг-1, обе головы).
        self.fallback_engine = str(l.get("cloud_fallback_engine") or "").strip().lower()
        if self.fallback_engine not in ("ollama", "mlx-server"):
            self.fallback_engine = "mlx-server" if l.get("mlx_model") else "ollama"
        self.temperature = float(l.get("temperature", 0.4))
        # num_ctx ЯВНО: без него Ollama грузит модель с контекстом из Modelfile
        # (qwen3.6 — 262144), KV-кэш раздувается и генерации медленнее в разы
        # (20.07: подсказка не укладывалась в 90с на «тёплой» модели)
        self.num_ctx = int(l.get("num_ctx", 8192))
        self.system = cfg["sufler"]["role"]
        # свой шаблон минуток: разделы/формат под команду, не наш дефолт
        self.minutes_template = str(cfg["sufler"].get("minutes_template", "")).strip()
        # язык генерируемых документов (минутки/саммари/мгновенный ответ):
        # ru (дефолт) | en. Роль подсказок задаёт сам пользователь в sufler.role.
        self.lang = str(cfg["sufler"].get("language", "ru")).strip().lower()

    def _ollama_metadata(self, endpoint: str) -> tuple[int, object]:
        """Read and close one metadata response without acquiring a model lease.

        This is the only GET transport seam for Ollama: the closed endpoint
        list excludes generation and model-registry mutations. Both metadata
        readers use the same timeout, loopback proxy policy and cleanup.
        """
        if endpoint not in {"tags", "version"}:
            raise ValueError("unsupported Ollama metadata endpoint")
        url = f"{self.base}/api/{endpoint}"
        response = requests.get(url, timeout=3, **privacy.proxies_for(url))
        try:
            return response.status_code, response.json()
        finally:
            response.close()

    def _models_available(self) -> set[str]:
        """Имена скачанных моделей; «сервера нет» и «моделей нет» — оба `set()`.

        Различать их незачем: `resolve_model` в обоих случаях берёт модель из
        конфига, и об ошибке скажет сама Ollama. Глотается только сеть: не-JSON
        тело `requests` отдаёт своим `JSONDecodeError`, а он тоже
        `RequestException`. Прежний `except Exception` глотал и отказ сторожа
        тестов, и ошибку в самом разборе — тесты шли по «сервер лежит», не зная
        об этом (№397). Форма ответа проверяется явно, а не падением на `m["name"]`.
        """
        try:
            _, body = self._ollama_metadata("tags")
        except requests.RequestException:
            return set()
        models = body.get("models") if isinstance(body, dict) else None
        if not isinstance(models, list) or not all(
                isinstance(m, dict) and isinstance(m.get("name"), str) for m in models):
            return set()
        return {m["name"] for m in models}

    def document_model(self) -> str:
        """Модель для документов — назначенная конфигом, без тихой лестницы.

        `resolve_model()` подставляет fallback или small, если основная не
        скачана: для живой подсказки это верно (лучше слабый ответ сейчас, чем
        никакого), для минуток — нет. Документ, написанный четырёхмиллиардной
        моделью вместо назначенной, выглядит так же и ничем не помечен; пусть
        лучше ollama ответит 404, а инструмент скажет владельцу «проверьте
        настройку модели» (круг 6 по коду №329, DS I1).

        На mlx-server имя своё: сервер обслуживает одну модель, с которой
        запущен, и ollama-тег ему ничего не говорит.
        """
        return self.mlx_model if self.engine == "mlx-server" else self.model

    def resolve_model(self) -> str:
        """Основная, если скачана; иначе fallback (чтобы прототип работал сразу).

        На mlx-server лестницы нет: сервер обслуживает одну модель, с которой
        запущен, — возвращаем её имя (HF-репо), не спрашивая /api/tags.
        """
        if self.engine == "mlx-server":
            return self.mlx_model
        have = self._models_available()
        for m in (self.model, self.fallback, self.small):
            if m in have:
                return m
        return self.model  # пусть ollama сам скажет об ошибке

    def effective_model(self, model: str) -> str:
        """Кто на деле ответит на `stream(model=model)`: mlx-server игнорирует
        `model=` и гонит свою `mlx_model`, облако — `cloud_model` по своему адресу,
        иначе — сама `model`. Одно выражение на ключ кэша сводок (`_fit`) и запись
        бенча памяти (№629 ч. 2): имя из конфига на mlx-server и в облаке — не та
        модель, что отвечала. Уход облака на локальный запас здесь не виден — его
        видит только сам стрим (`_fell_back_local`)."""
        if self.engine == "mlx-server":
            return self.mlx_model
        return self.cloud_model if self.cloud_ready else model

    @staticmethod
    def validate_local_model_tag(requested: object) -> str:
        """Validate a local Ollama model reference and return its base tag without selector."""
        if not isinstance(requested, str) or not requested or any(c.isspace() or not c.isprintable() for c in requested):
            raise privacy.PrivacyRefused("invalid local Ollama model reference")
        selectors = list(re.finditer(r":(local|cloud)(?=:|$)", requested, re.IGNORECASE))
        if any(match[1].lower() == "cloud" for match in selectors):
            raise privacy.PrivacyRefused("cloud model references are not allowed for local generation")
        if selectors and (len(selectors) != 1 or selectors[0].end() != len(requested)):
            raise privacy.PrivacyRefused("nested model selectors are not allowed")
        base = requested[:selectors[0].start()] if selectors else requested
        if not base or base.lower().endswith("-cloud"):
            raise privacy.PrivacyRefused("legacy cloud model references are not allowed for local generation")
        return base

    def require_local_ollama_model(self, model: str | None = None) -> str:
        """Force local manifest selection on a trusted compatible Ollama server.

        Ollama >= 0.34.4 checks an explicit :local selector against the actual
        manifest before remote routing on every chat request, including after a
        retag. Version metadata is capability evidence for a trusted server,
        not authentication of a malicious loopback proxy. No model is modified.
        """
        if self.engine != "ollama" or self.cloud_ready or not privacy.is_loopback_url(self.base):
            raise privacy.PrivacyRefused("local model selection requires loopback Ollama")
        requested = self.resolve_model() if model is None else model
        base = self.validate_local_model_tag(requested)
        reference = base + ":local"
        if getattr(self, "_verified_ollama_local_base", None) == self.base:
            return reference
        try:
            status, body = self._ollama_metadata("version")
        except ValueError as exc:
            raise RuntimeError("Ollama local model contract: invalid /api/version JSON") from exc
        if status != 200:
            raise RuntimeError(f"Ollama local model contract: /api/version returned HTTP {status}")
        if not isinstance(body, dict) or body.get("error"):
            raise RuntimeError("Ollama local model contract: unexpected /api/version response")
        version = body.get("version")
        # Build metadata is stable SemVer; prereleases and unknown formats
        # do not establish the local-selector/no-truncation contract.
        stable = re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
                              r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?", version) if isinstance(version, str) else None
        if stable is None or tuple(map(int, stable.groups())) < (0, 34, 4):
            raise RuntimeError("Ollama local model contract requires a stable server version >= 0.34.4")
        self._verified_ollama_local_base = self.base
        return reference

    def stream(self, prompt: str, model: str | None = None, system: str | None = None,
               think: bool = False, num_predict: int | None = None,
               temperature: float | None = None,
               busy_wait: float = BUSY_WAIT_LIVE,
               timeout: tuple[float, float] = STREAM_TIMEOUT,
               _method: str = "stream", *, truncate: bool | None = None,
               shift: bool | None = None,
               output_schema: dict | None = None,
               strict: bool = False) -> Iterator[str]:
        for name, value in (("truncate", truncate), ("shift", shift)):
            if value is not None and type(value) is not bool:
                raise ValueError(f"{name} must be a boolean or None")
        if (truncate is not None or shift is not None) and (self.engine != "ollama" or self.cloud_ready):
            raise privacy.PrivacyRefused("truncate/shift request flags require Ollama")
        if output_schema is not None:
            if self.engine != "ollama" or self.cloud_ready or not privacy.is_loopback_url(self.base):
                raise privacy.PrivacyRefused("output_schema requires local Ollama")
            if not isinstance(output_schema, dict) or not output_schema:
                raise ValueError("output_schema must be a non-empty JSON schema object")
        # `_method` — имя обёртки для журнала вызовов (№807): к первому next()
        # её кадра на стеке уже нет.
        #
        # think=False КРИТИЧЕН для live-контуров: дефолтный thinking у gemma4
        # молча съедает ~10с до первого слова (замер 17.07: TTFT 10.4с → 0.5с).
        # think=True в живом контуре не используется (deep_loop удалён 26.08).
        #
        # ЛОВУШКА (замер 22.07): в Ollama num_predict ОДИН на рассуждение и ответ
        # (у Gemini это раздельные thinkingBudget/maxOutputTokens). qwen3.6 на
        # задаче «разложи по шаблону» думает на 12 тыс. знаков и съедает бюджет
        # целиком: минутки при think=True вышли ПУСТЫМИ (0 знаков) на бюджетах
        # 500 и 1600, а при 4000 — 83с против 10с и документ вдвое беднее.
        # Для документов рассуждение не включать; при think=True num_predict
        # либо не задавать вовсе (deep_loop удалён), либо давать с запасом ×8.
        messages = [
            {"role": "system", "content": system or self.system},
            {"role": "user", "content": prompt},
        ]
        if self.engine == "mlx-server":
            if model and model != self.mlx_model:
                # Запрошенная модель на mlx-server не транслируется — это
                # больше не молча (круг-2 DS), но и не потоп: одна строка на
                # пару моделей за процесс, иначе err-лог с потолком 2 МБ
                # вытесняет реальные диагностики (круг-3 DS I1). Пара живёт в
                # общем реестре `once`, а не в объекте: LLM строят на вызов.
                once.say(("mlx", (model, self.mlx_model)),
                         f"llm: mlx-server игнорирует model={model} — "
                         f"гонит {self.mlx_model}")
            yield from self._stream_mlx(messages, think=think,
                                        num_predict=num_predict,
                                        temperature=temperature,
                                        busy_wait=busy_wait, timeout=timeout,
                                        method=_method, strict=strict)
            return
        if self.cloud_ready:
            yield from self._stream_cloud(messages, num_predict=num_predict,
                                          temperature=temperature,
                                          busy_wait=busy_wait, timeout=timeout,
                                          method=_method, strict=strict)
            return
        if strict:
            truncate = shift = False
        options: dict = {
            "temperature": self.temperature if temperature is None else temperature,
            "num_ctx": self.num_ctx,
        }
        if num_predict:
            options["num_predict"] = num_predict
        sent = model or self.resolve_model()
        self.validate_local_model_tag(sent)
        strict_key = (self.base, sent)
        payload = {
            "model": sent,
            "messages": messages,
            "stream": True,
            "think": think,
            "keep_alive": self._chat_keep_alive(),
            "options": options,
        }
        if truncate is not None:
            payload["truncate"] = truncate
        if shift is not None:
            payload["shift"] = shift
        if output_schema is not None and _strict_json_known(strict_key) is None:
            payload["format"] = output_schema

        yield from self._iter_strict_stream(
            f"{self.base}/api/chat", payload, strict_key=strict_key, selected=sent,
            busy_wait=busy_wait, timeout=timeout, method=_method,
            iter_fn=lambda r: self._iter_ollama_stream(r, require_natural_stop=output_schema is not None or shift is False),
        )

    def _iter_ollama_stream(self, r, *, require_natural_stop: bool) -> Iterator[str]:
        done = False
        for line in r.iter_lines():
            if not line:
                continue
            data = self._json_line(r, line)
            if data.get("error"):
                # ошибка ПОСРЕДИ 200-стрима приходит строкой {"error": …}:
                # без этой проверки поток заканчивался «нормально» пустым,
                # и подсказка тихо не приходила (аудит 18.08)
                raise self._fail(r.status_code, str(data["error"]),
                                 body=line.decode("utf-8", "replace"))
            chunk = self._ndjson_chunk(r, data, line)
            if data.get("done"):
                done_reason = data.get("done_reason")
                if require_natural_stop and (data["done"] is not True or done_reason not in (None, "stop")):
                    raise self._fail(r.status_code, f"stream stopped ({done_reason})")
                if chunk:
                    self._ledger_first(r)
                    yield chunk
                self._ledger_note(r, data)
                done = True
                break
            if chunk:
                self._ledger_first(r)
                yield chunk
        if not done:
            # соединение закрылось без терминатора: сервер упал или сеть
            # оборвалась. Усечённый ответ не выдаём за целый — минутки
            # без хвоста встречи внешне неотличимы от готовых.
            raise self._fail(r.status_code, "стрим оборван без завершения")

    def _iter_strict_stream(
        self, url: str, payload: dict, *, strict_key: tuple[str, str], selected: str,
        busy_wait: float, timeout: tuple[float, float], method: str,
        cancel_event=None, iter_fn,
    ) -> Iterator[str]:
        sends_format = "format" in payload
        yielded = False
        try:
            with self._open_stream(url, payload, busy_wait, timeout=timeout,
                                   method=method, cancel_event=cancel_event) as response:
                for chunk in iter_fn(response):
                    yielded = True
                    yield chunk
            if sends_format:
                _strict_json_restored(strict_key)
            return
        except LLMHTTPError as e:
            verdict, reason = strict_json_verdict(e.status, e.body)
            if not sends_format or yielded or verdict != STRICT_NO:
                raise
            _strict_json_record(strict_key, reason)
            _strict_json_announce(strict_key, selected, self.base, reason)
            del payload["format"]
        with self._open_stream(url, payload, busy_wait, timeout=timeout,
                               method=method, cancel_event=cancel_event) as response:
            yield from iter_fn(response)

    def _iter_local_stream(self, response, *, allow_length: bool, label: str) -> Iterator[str]:
        valid_sse = ("stop", "length") if allow_length else ("stop",)
        valid_ndjson = ("stop", "length", None) if allow_length else ("stop",)
        missing_msg = (f"{label} stream lacks terminal reason" if allow_length
                       else f"{label} stream lacks a natural terminal reason")
        bad_sse_reason = (f"{label} unsupported terminal reason" if allow_length
                          else f"{label} stream has an unsupported terminal reason")
        bad_ndjson_reason = (f"{label} unsupported terminal reason" if allow_length
                             else f"{label} stream lacks a natural terminal reason")
        finish_reason = None
        for line in response.iter_lines():
            if not line:
                continue
            if self.engine == "mlx-server":
                if not line.startswith(b"data:"):
                    continue
                line = line[5:].strip()
                if line == b"[DONE]":
                    if finish_reason not in valid_sse:
                        raise self._fail(response.status_code, missing_msg)
                    self._ledger_note(response, {"finish_reason": finish_reason})
                    return
                data = self._json_line(response, line)
                if data.get("error"):
                    raise self._fail(response.status_code, str(data["error"]),
                                     body=line.decode("utf-8", "replace"))
                try:
                    choice = data["choices"][0]
                    chunk = choice.get("delta", {}).get("content") or ""
                    reason = choice.get("finish_reason")
                except (KeyError, IndexError, TypeError, AttributeError):
                    raise self._fail(response.status_code, f"invalid {label} SSE") from None
                if not isinstance(chunk, str):
                    raise self._fail(response.status_code, f"invalid {label} token")
                if chunk:
                    self._ledger_first(response)
                    yield chunk
                if reason is not None:
                    if not allow_length and reason == "length":
                        raise self._fail(response.status_code, f"{label} stopped at token budget")
                    if reason not in valid_sse:
                        raise self._fail(response.status_code, bad_sse_reason)
                    finish_reason = reason
            else:
                data = self._json_line(response, line)
                if data.get("error"):
                    raise self._fail(response.status_code, str(data["error"]),
                                     body=line.decode("utf-8", "replace"))
                chunk = self._ndjson_chunk(response, data, line)
                if chunk:
                    self._ledger_first(response)
                    yield chunk
                if data.get("done") is True:
                    done_reason = data.get("done_reason")
                    if not allow_length and done_reason == "length":
                        raise self._fail(response.status_code, f"{label} stopped at token budget")
                    if done_reason not in valid_ndjson:
                        raise self._fail(response.status_code, bad_ndjson_reason)
                    self._ledger_note(response, data)
                    return
        raise self._fail(response.status_code, f"{label} stream ended without completion")

    def feed(self, speech: str, context: str, *, cancel_event,
             system: str | None = None, model: str | None = None) -> Iterator[str]:
        """Local feed only: explicit model role, no cloud or large-model retry."""
        from feed_contract import feed_prompt, feed_system
        if self.cloud_ready or not privacy.is_loopback_url(self.base):
            raise ValueError("live feed requires a local model server")
        feed_model = (self._cfg.get("sufler") or {}).get("feed_model")
        selected = model or feed_model or (self.mlx_model if self.engine == "mlx-server" else self.model)
        messages = [{"role": "system", "content": system or feed_system(self.lang)},
                    {"role": "user", "content": feed_prompt(self.lang, context, speech)}]
        if self.engine == "mlx-server":
            if selected != self.mlx_model:
                raise ValueError("live feed model does not match the local MLX server")
            payload = self._mlx_payload(messages, think=False, num_predict=600,
                                        temperature=0.7, stream=True)
            payload.update(top_p=0.8, top_k=20, repetition_penalty=1.1)
            url = f"{self.base}/v1/chat/completions"
        else:
            self.validate_local_model_tag(selected)
            payload = {"model": selected, "messages": messages, "stream": True,
                       "truncate": False, "shift": False,
                       "think": False, "keep_alive": self._chat_keep_alive(),
                       "options": {"temperature": 0.7, "top_p": 0.8, "top_k": 20,
                                   "repeat_penalty": 1.1, "num_ctx": self.num_ctx, "num_predict": 600}}
            url = f"{self.base}/api/chat"
        with self._open_stream(url, payload, LOCAL_FEED_BUSY_WAIT, timeout=STREAM_TIMEOUT,
                               method="feed", cancel_event=cancel_event) as response:
            yield from self._iter_local_stream(response, allow_length=False, label="feed")

    def grounded_answer(self, prompt: str, *, system: str, cancel_event,
                        num_predict: int = 400, model: str | None = None,
                        temperature: float | None = None,
                        allow_length: bool = True, output_schema: dict | None = None) -> Iterator[str]:
        """Local grounded manual answer: cancellable loopback stream, zero cloud egress."""
        if cancel_event is None:
            raise ValueError("grounded answer requires a cancel_event")
        if (self.cloud_ready or not privacy.is_loopback_url(self.base)
                or self.engine not in ("ollama", "mlx-server")):
            raise ValueError("grounded answer requires a local model server")
        feed_model = (self._cfg.get("sufler") or {}).get("feed_model")
        selected = model or feed_model or (
            self.mlx_model if self.engine == "mlx-server" else self.model)
        temp = self.temperature if temperature is None else float(temperature)
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": prompt}]
        if output_schema is not None and (self.engine != "ollama" or not isinstance(output_schema, dict)):
            raise ValueError("grounded output schema requires an Ollama JSON schema object")
        if self.engine == "mlx-server":
            if selected != self.mlx_model:
                raise ValueError("grounded answer model does not match the local MLX server")
            payload = self._mlx_payload(messages, think=False, num_predict=num_predict,
                                        temperature=temp, stream=True)
            url = f"{self.base}/v1/chat/completions"
        else:
            selected = self.require_local_ollama_model(selected)
            payload = {"model": selected, "messages": messages, "stream": True,
                       "truncate": False, "shift": False,
                       "think": False, "keep_alive": self._chat_keep_alive(),
                       "options": {"temperature": temp, "num_ctx": self.num_ctx,
                                   "num_predict": num_predict}}
            if output_schema is not None and _strict_json_known((self.base, selected)) is None:
                payload["format"] = output_schema
            url = f"{self.base}/api/chat"
        strict_key = (self.base, selected)
        yield from self._iter_strict_stream(
            url, payload, strict_key=strict_key, selected=selected,
            busy_wait=LOCAL_FEED_BUSY_WAIT, timeout=STREAM_TIMEOUT,
            method="grounded_answer", cancel_event=cancel_event,
            iter_fn=lambda r: self._iter_local_stream(r, allow_length=allow_length, label="grounded answer"),
        )

    def _ndjson_chunk(self, r, data: dict, line: bytes) -> str:
        """Текст чанка NDJSON-строки Ollama; `message: null` — пустой чанк, иная
        форма — LLMHTTPError, как у SSE (круг-1 по #562, GLM M1)."""
        try:
            return (data.get("message") or {}).get("content") or ""
        except AttributeError:
            raise self._fail(r.status_code, f"неожиданная форма строки потока: {line[:120]!r}") from None

    def _json_line(self, r, line: bytes):
        """Строка потока → JSON, иначе LLMHTTPError по контракту стрима.

        Страница прокси или портала внутри 200-стрима роняла итератор голым
        ValueError мимо задокументированного LLMHTTPError, и обработчики живого
        контура его не ловили (аудит 13.09, DS M1/M2)."""
        try:
            data = json.loads(line)
        except ValueError:
            raise self._fail(r.status_code, f"не-JSON в потоке: {line[:120]!r}") from None
        if not isinstance(data, dict):
            raise self._fail(r.status_code, f"неожиданная форма строки потока: {line[:120]!r}")
        return data

    def _fail(self, status: int, detail: str, body: str | None = None, *,
              kind: str | None = None) -> LLMHTTPError:
        """ЕДИНСТВЕННЫЙ способ создать LLMHTTPError внутри клиента.

        Круг-1 закрыл утечку ключа «в точке, где тело становится
        исключением», но точек оказалось несколько, и круг-2 нашёл
        пропущенную: ошибка внутри 200-стрима (`data: {"error": …}`) шла
        мимо маскировки прямо в карточку подсказки и в файл `_hints.md`.
        Заплатать третье место — значит ждать четвёртого, поэтому способ
        один, и структурный тест следит, чтобы прямой `raise LLMHTTPError`
        в этом классе больше не появлялся.
        """
        return LLMHTTPError(status, self._hide_key(detail),
                            None if body is None else self._hide_key(body), kind=kind)

    def _hide_key(self, text: str) -> str:
        """Убрать ключ из текста ошибки шлюза.

        OpenAI-совместимые шлюзы возвращают его эхом: «Incorrect API key
        provided: sk-…». Тело ответа доезжает до карточки подсказки, до файла
        стенограммы и до ответа MCP-инструмента — то есть ключ оказался бы
        записан на диск и показан на экране (круг-1 DS, Critical). Маскируем
        в единственной точке, где тело превращается в исключение.
        """
        if not self.cloud_ready or not self._key:
            return text
        return text.replace(self._key, "***")

    def _auth(self) -> dict:
        """Именованные аргументы запроса: облаку — заголовок авторизации.

        Для локальных движков возвращает ПУСТОЙ словарь, а не `headers=None`:
        вызов `requests.post(url, json=…, timeout=…)` остаётся ровно таким,
        каким был, — его форму пиннят существующие тесты, подменяющие post.
        Новый словарь на каждый вызов: requests не должен получить ссылку на
        общий объект, который кто-то дополнит и запишет в лог.
        """
        if not self.cloud_ready:
            return {}
        return {"headers": {"Authorization": f"Bearer {self._key}"}}

    # ---- аренда модели: «наша генерация в полёте» как факт для llm_health ----
    # Два шва ниже — единственная дверь к локальному серверу для стримов и
    # complete (все движки, фолбэк облака на локальную, warmup). На время
    # запроса клиент держит flock-файл (model_lease): решение о перезапуске
    # сервера в llm_health перестаёт тикать константой и щадит живую работу
    # (№264; входной круг DS и GLM 18.09). Аренда живёт короче вызова: у
    # стрима — до закрытия ответа, у complete — на один POST, поэтому к
    # моменту, когда _post_with_revive позовёт ensure_alive после отказа,
    # своей аренды на диске уже нет и вопрос «свой или чужой» не возникает.
    # Мимо швов к модели ходит только дверь векторов embed_door (0,2 с, убить
    # не жалко, аренды не берёт) и проба
    # llm_health.probe (тот, кто спрашивает) — структурный тест пиннит список.
    def hold_meeting_model(self, stop: threading.Event, *, every: float = HOLD_EVERY_S) -> int:
        """Пока встреча идёт, раз в `every` секунд утверждать моделям встречи её срок.

        Срок держит сервер, и пишет его последний запрос. Фоновый запрос,
        принятый раньше вызовов встречи или повторённый на занятом сервере
        со старым телом, ложится последним с 10m; процесс с другим корнем
        данных встречи не видит вовсе; подсказки идут только на речь — пауза
        дольше 10 минут выгружала бы модель посреди встречи (№725, финальный
        Opus I1, I2, M1). Владелец встречи (демон, консоль) переписывает срок
        сам, кто бы ни писал его между тиками (`_hold_tick`). На `stop` — один
        раз фоновый срок тем же моделям, даже если ни один тик не успел: 90
        минут пишет и сам чат встречи (круг opusfix, DS C2; opusfix2, DS I5).
        Поток не ждут: сдачу, не успевшую до выхода процесса, перепишет
        следующий запрос, как до №725 (долг №572). Облачный движок держит свой
        локальный запас: туда встреча уходит, когда шлюз недоступен (DS I1).
        Сбой тика — одна строка в stderr на причину, поток живёт дальше
        (Sonnet M2, DS M2). Возвращает число принятых утверждений.
        """
        target = self
        if self.engine == "cloud":
            if not self.fallback_local:
                return 0
            target = LLM({**self._cfg, "llm": {**self._cfg["llm"], "engine": self.fallback_engine}},
                         keep_alive=self._keep_alive)
        if target.engine != "ollama" or not privacy.is_loopback_url(target.base):
            return 0
        held, failed = 0, None
        while not stop.wait(every):
            try:
                ok, errors = target._hold_tick(LIVE_KEEP_ALIVE)
                held += ok
                reason = "; ".join(errors) or None
            except Exception as e:  # noqa: BLE001 — тик не смеет гасить поток встречи
                reason = f"{type(e).__name__}: {e}"
            if reason and reason != failed:
                print(f"llm: срок модели встречи не утверждён ({reason})",
                      file=sys.stderr, flush=True)
            failed = reason
        try:
            _, errors = target._hold_tick(BACKGROUND_KEEP_ALIVE, timeout=HAND_BACK_TIMEOUT_S)
            reason = "; ".join(errors) or None
        except Exception as e:  # noqa: BLE001 — встреча кончилась, срок допишет фон
            reason = f"{type(e).__name__}: {e}"
        if reason:
            print(f"llm: срок моделей встречи не сдан ({reason})", file=sys.stderr, flush=True)
        return held

    def meeting_models(self) -> set[str]:
        """Теги моделей встречи: лестница `llm.*` и `sufler.*` из `MEETING_MODEL_KEYS`."""
        sufler = self._cfg.get("sufler") or {}
        tags = (self.model, self.fallback, self.small, *(sufler.get(k) for k in MEETING_MODEL_KEYS))
        return {m if ":" in m else f"{m}:latest" for m in tags if isinstance(m, str) and m}

    def _hold_tick(self, keep_alive: str, *, timeout: float = 30) -> tuple[int, list[str]]:
        """Один тик срока — моделям встречи, которые сервер уже держит в памяти.

        Пустой `/api/generate` модель грузит, если её нет, а с другим
        `num_ctx` (или без него) перезагружает (опыт 17.10, phi4-mini:
        контекст 8192 → 131072; круг opusfix, Sonnet C1). Поэтому тик спрашивает
        `/api/ps` и шлёт срок только резидентным моделям встречи (`model`,
        `fallback`, `small` — лестница `resolve_model` и тихие подсказки, DS C1;
        `sufler.think_model`, `sufler.markup_model` — тезисы и разметка,
        opusfix2 Sonnet I1, opusfix3 Sonnet I1; `meeting_models`) с тем контекстом,
        с которым сервер их держит: модель, загруженную фоном с 16384, тик
        держит, не перезагружая (opusfix2, Sonnet I2). Без `context_length` в
        ответе модель не трогает. С совпавшим контекстом запрос — 7 мс, без
        загрузки; между `/api/ps` и запросом модель может уйти — окно
        длится до запроса этой модели (opusfix2, Haiku C1 — принято, Minor).
        `/api/ps` не 200 или сеть — исключение; отказ по одной модели, статусом
        или сетью, остальным тик не срывает (opusfix2 DS I2, opusfix3 Sonnet
        I3). Возвращает принятые и строки отказов.
        """
        ps_url = f"{self.base}/api/ps"
        r = requests.get(ps_url, timeout=min(10, timeout), **privacy.proxies_for(ps_url))
        if r.status_code != 200:
            raise RuntimeError(f"/api/ps: HTTP {r.status_code}")
        mine = self.meeting_models()
        resident = [(m.get("name"), m.get("context_length")) for m in r.json().get("models") or []
                    if m.get("name") in mine and isinstance(m.get("context_length"), int)]
        url = f"{self.base}/api/generate"
        held, errors = 0, []
        for name, ctx in resident:
            try:
                g = requests.post(url, json={"model": name, "keep_alive": keep_alive,
                                             "options": {"num_ctx": ctx}},
                                  timeout=timeout, **privacy.proxies_for(url))
            except requests.RequestException as e:
                errors.append(f"{name}: {type(e).__name__}: {e}")
                continue
            g.close()
            if g.status_code == 200:
                held += 1
            else:
                errors.append(f"{name}: HTTP {g.status_code}")
        return held, errors

    def _chat_keep_alive(self) -> str:
        """Срок в тело Ollama-чата: явный из конструктора или по встрече сейчас."""
        if self._keep_alive:
            return self._keep_alive
        return chat_keep_alive(named_root(), self.base)

    def _root(self) -> pathlib.Path:
        """Корень данных — на вызове: аренду пишет этот процесс, а читает её
        сторож здоровья по ТЕКУЩЕМУ корню (`llm_health.busy_with_ours`).

        Поле класса вычислялось при импорте, то есть раньше, чем точка входа
        называла корень: писатель клал аренду в один каталог, читатель искал в
        другом — «наша генерация в полёте» отвечало «нет», и сторож убивал
        сервер под живой генерацией (круг 1 по коду №329, GLM C1).
        """
        return charoite_paths.resolve_root(__file__)

    def lease_dir(self) -> pathlib.Path:
        """Куда этот процесс кладёт аренды модели."""
        return model_lease.lease_dir(self._root())

    def lease_stamp(self) -> str:
        """Строка в лог старта: каталог аренд, отпечаток адреса сервера (сам
        адрес в лог не идёт) и годность каталога — писатель и читатель аренд
        в разных процессах обязаны сходиться по обоим (круг 2 DS I2/M4)."""
        import hashlib
        fp = hashlib.sha256(self.base.encode("utf-8")).hexdigest()[:8]
        корень = self._root()            # один ответ канона на всю операцию: иначе
        bad = model_lease.selfcheck(корень)     # каталог в строке и проверенный каталог
        каталог = model_lease.lease_dir(корень)  # могли бы оказаться разными (круг 2, DS I2)
        return f"{каталог} · сервер {fp}" + (f" · НЕ РАБОТАЮТ: {bad}" if bad else " · годен")

    def _lease(self, kind: str, timeout) -> model_lease.Lease:
        """Аренда на один запрос; порог зависания — из read-таймаута этого же
        запроса (тот самый, по которому транспорт сам оборвёт молчание)."""
        read = timeout[1] if isinstance(timeout, tuple) else timeout
        return model_lease.Lease(self._root(), server=self.base, engine=self.engine,
                                 kind=kind, read_timeout=read)

    def _call(self, kind: str, model: str | None, method: str) -> model_ledger.Call:
        """Строка журнала вызовов (№807) — заводится ДО первой попытки: отказ до
        ответа 200 тоже стоил времени и тоже пишется."""
        return model_ledger.Call(self._root(), engine=self.engine, model=model,
                                 kind=kind, method=method, skip=_LEDGER_SKIP)

    def _complete_call(self, model: str | None) -> "_LedgerScope":
        """Один не-стрим POST в журнале: исход — по исключению блока, тело — `note`.
        `Call` рождается здесь, в кадре транспорта: потребитель по стеку — тот, кто
        позвал `complete` (выход n807-out1, DS C1)."""
        return _LedgerScope(self._call("complete", model, "complete"))

    @staticmethod
    def _ledger_first(r) -> None:
        """Первый непустой кусок текста ответа — не первая строка протокола: ролевая
        дельта SSE и пустые чанки рассуждения его не отмечают (выход n807-out1)."""
        call = getattr(r, "call", None)
        if isinstance(call, model_ledger.Call):
            call.first()

    @staticmethod
    def _ledger_note(r, data) -> None:
        """Последняя строка стрима — в журнал вызова, если ответ его везёт (подставные
        ответы тестов — без журнала)."""
        call = getattr(r, "call", None)
        if isinstance(call, model_ledger.Call):
            call.note(data)

    @staticmethod
    def _is_payload(line: bytes) -> bool:
        """Строка стрима, которая считается прогрессом генерации: NDJSON-объект
        или SSE `data:` с непустым полем. Комментарии `: keepalive` и пустые
        `data:` — «жив и молчит», ими шлюз держал бы аренду вечно (выходной
        круг DS I1 по №264)."""
        line = line.strip()
        if not line or line.startswith(b":"):
            return False
        if line.startswith(b"data:"):
            return bool(line[5:].strip())
        return True

    class _LeasedStream:
        """Стримовый ответ с арендой: байты катят deadline, выход из with —
        снимает аренду вместе с закрытием ответа. Всё остальное — у ответа."""

        def __init__(self, r, lease: model_lease.Lease,
                     call: model_ledger.Call | None = None) -> None:
            self._r, self._lease, self.call = r, lease, call

        def __enter__(self):
            enter = getattr(self._r, "__enter__", None)
            if enter is not None:
                enter()
            return self

        def __exit__(self, exc_type=None, exc_val=None, exc_tb=None) -> None:
            from cancellable_http import CleanupIncomplete
            quarantined = False
            try:
                leave = getattr(self._r, "__exit__", None)
                if leave is not None:
                    leave(exc_type, exc_val, exc_tb)
                else:
                    self._r.close()
            except CleanupIncomplete:
                quarantined = True
                self._r.quarantine(self._lease, self.call)
                raise
            finally:
                if not quarantined:
                    try:
                        self._lease.__exit__(exc_type, exc_val, exc_tb)
                    finally:
                        self._finish(exc_val)

        def _finish(self, err: BaseException | None) -> None:
            """Строка журнала — после снятия аренды (S-I5 входа №807). Потребитель
            бросил стрим до конца (GeneratorExit, break) — «closed», не отказ."""
            if self.call is None:
                return
            if err is None or isinstance(err, GeneratorExit):
                self.call.finish("ok" if self.call.done_s is not None else "closed")
            else:
                self.call.finish(_ledger_outcome(err))

        def iter_lines(self, *a, **kw):
            for line in self._r.iter_lines(*a, **kw):
                if LLM._is_payload(line):
                    self._lease.progress()
                yield line

        def close(self) -> None:
            self.__exit__(None, None, None)

        def __getattr__(self, name: str):
            return getattr(self._r, name)

    @staticmethod
    def _wait_busy_or_cancel(delay: float, cancel_event) -> None:
        if cancel_event is not None:
            if cancel_event.wait(delay):
                from cancellable_http import StreamCancelled
                raise StreamCancelled()
        else:
            time.sleep(delay)

    def _open_stream(self, url: str, payload: dict, busy_wait: float,
                     timeout: float | tuple = _OPEN_STREAM_DEFAULT_TIMEOUT, *,
                     method: str = "stream", cancel_event=None):
        """POST со стримом; занятый сервер (503/429, отказ соединения) —
        повторяем с растущей паузой, пока не выйдем за busy_wait. Аренда
        модели берётся, когда сервер ПРИНЯЛ запрос (200) — очередь за занятым
        сервером аренду не держит: она самозалечивается ретраями, а на
        висящем сервере держала бы перезапуск навсегда. Строка журнала
        вызовов (№807) — с первой попытки: отказ до 200 пишется здесь, принятый
        стрим закрывает её сам."""
        call = self._call("stream", payload.get("model"), method)
        deadline = time.monotonic() + max(0.0, busy_wait)
        try:
            for n, delay in enumerate(BUSY_BACKOFF + (BUSY_BACKOFF[-1],) * 1000):
                try:
                    if cancel_event is None:
                        r = requests.post(url, json=payload, stream=True, timeout=timeout,
                                          **self._auth(), **privacy.proxies_for(url))
                    else:
                        if not privacy.is_loopback_url(url) or self.cloud_ready:
                            raise ValueError("cancellable feed transport requires a local server")
                        from cancellable_http import ProcessResponse
                        r = ProcessResponse(url, payload, timeout, cancel_event=cancel_event,
                                            request_kwargs={**self._auth(), **privacy.proxies_for(url)})
                except requests.ConnectionError:
                    if time.monotonic() + delay > deadline:
                        raise
                    call.busy(delay)
                    self._wait_busy_or_cancel(delay, cancel_event)
                    continue
                if is_busy_status(r.status_code) and time.monotonic() + delay <= deadline:
                    r.close()
                    call.busy(delay)
                    self._wait_busy_or_cancel(delay, cancel_event)
                    continue
                if r.status_code != 200:
                    # закрыть до raise: with-блок вызывающего сюда не дойдёт, а
                    # ответ открыт как стрим; ошибка — в контракте модуля LLMHTTPError
                    raw_body = r.text
                    detail = raw_body[:500]
                    r.close()
                    raise self._fail(r.status_code, detail, body=raw_body)
                return self._LeasedStream(r, self._lease("stream", timeout).__enter__(), call)
            raise RuntimeError("unreachable")  # pragma: no cover
        except BaseException as e:
            from cancellable_http import CleanupIncomplete
            if isinstance(e, CleanupIncomplete):
                # No response/lease existed yet when cancellation failed before headers.
                e.response.quarantine(self._lease("stream", timeout).__enter__(), call)
            else:
                call.finish(_ledger_outcome(e))
            raise

    def _mlx_payload(self, messages: list[dict], *, think: bool | None,
                     num_predict: int | None, temperature: float | None,
                     stream: bool) -> dict:
        """Тело запроса к mlx_lm.server (/v1/chat/completions).

        Модель всегда self.mlx_model: сервер обслуживает ту одну, с которой
        запущен, и переданные ollama-теги (small/fallback из вызовов) сюда
        не транслируются — лестница схлопывается осознанно (докстринг модуля).
        num_ctx не передаётся: контекст — параметр старта сервера, проблемы
        «Modelfile раздувает KV-кэш» у этого движка нет.
        """
        payload: dict = {
            "model": self.mlx_model,
            "messages": messages,
            "stream": stream,
            "temperature": self.temperature if temperature is None else temperature,
            # потолок ВСЕГДА явный: без него сервер молча применяет свой
            # дефолт из аргументов запуска, и длинный ответ режется на
            # полуслове — внешне неотличимо от короткого ответа модели
            "max_tokens": num_predict or MLX_MAX_TOKENS_DEFAULT,
        }
        if think is not None:
            # enable_thinking — kwarg chat-шаблона qwen; сервер пробрасывает
            # его через chat_template_kwargs (mlx_lm 0.31: server.py:545)
            payload["chat_template_kwargs"] = {"enable_thinking": bool(think)}
        return payload

    def stream_messages(self, messages: list[dict], *, num_predict: int | None = None,
                        temperature: float | None = None,
                        busy_wait: float = BUSY_WAIT_LIVE,
                        timeout: tuple[float, float] = STREAM_TIMEOUT,
                        _method: str = "stream_messages",
                        strict: bool = False) -> Iterator[str]:
        """Стрим по готовым messages — путь для локального запаса облака.

        stream() собирает messages из prompt+system; здесь они уже собраны,
        и пересобирать их (теряя роли) ради одного вызова незачем.
        """
        if self.cloud_ready:
            # Метод существует ради локального запаса облака; вызвать его на
            # самом облачном клиенте — значит собрать ollama-протокол и
            # отправить его шлюзу (круг-1 DS, Minor).
            yield from self._stream_cloud(messages, num_predict=num_predict,
                                          temperature=temperature, busy_wait=busy_wait,
                                          timeout=timeout, method=_method, strict=strict)
            return
        if self.engine == "mlx-server":
            yield from self._stream_mlx(messages, think=False, num_predict=num_predict,
                                        temperature=temperature, busy_wait=busy_wait,
                                        timeout=timeout, method=_method, strict=strict)
            return
        options: dict = {
            "temperature": self.temperature if temperature is None else temperature,
            "num_ctx": self.num_ctx,
        }
        if num_predict:
            options["num_predict"] = num_predict
        sent = self.resolve_model()
        self.validate_local_model_tag(sent)
        payload = {"model": sent, "messages": messages,
                   "stream": True, "think": False, "keep_alive": self._chat_keep_alive(),
                   "options": options}
        if strict:
            payload.update(truncate=False, shift=False)
        with self._open_stream(f"{self.base}/api/chat", payload, busy_wait,
                               timeout=timeout, method=_method) as r:
            yield from self._iter_ollama_stream(r, require_natural_stop=strict)

    def _cloud_payload(self, messages: list[dict], *, num_predict: int | None,
                       temperature: float | None, stream: bool) -> dict:
        """Тело запроса к облачному OpenAI-совместимому шлюзу.

        Без qwen-специфики mlx-ветки: `chat_template_kwargs` понимает
        mlx_lm.server, а чужой шлюз на неизвестное поле отвечает 400.
        Модель одна — та, что названа в конфиге: лестница «основная →
        малая» здесь не нужна, размер выбирается ценой запроса, а не
        памятью машины.
        """
        payload: dict = {
            "model": self.cloud_model,
            "messages": messages,
            "stream": stream,
            "temperature": self.temperature if temperature is None else temperature,
        }
        if num_predict:
            payload["max_tokens"] = num_predict
        return payload

    def _stream_cloud(self, messages: list[dict], *, num_predict: int | None,
                      temperature: float | None, busy_wait: float,
                      timeout: float | tuple = CLOUD_TIMEOUT,
                      method: str = "stream", strict: bool = False) -> Iterator[str]:
        """Стрим облачного шлюза с падением обратно на локальную модель.

        Фолбэк разрешён СТРОГО до первого отданного токена: подсказка,
        начатая облаком и продолженная локальной моделью, склеится в две
        разные мысли — этим уже обжигались на mid-stream ретрае (#430).
        Отсюда флаг `emitted`.

        Что считаем поводом упасть на локальную: сеть, таймаут и 5xx —
        то есть «шлюза сейчас нет». Ошибки 401/403/400 фолбэк НЕ ловит:
        неверный ключ или кривой запрос должны быть громкими, иначе месяц
        работаем локально и не знаем об этом.
        """
        emitted = False
        payload = self._cloud_payload(messages, num_predict=num_predict,
                                      temperature=temperature, stream=True)
        # Ждать шлюз столько же, сколько локальный сервер, незачем: у локального
        # «занято» проходит само, а недоступный шлюз лечится только запасом.
        # Живая подсказка не должна молчать полминуты (круг-1 DS, Minor).
        wait = min(busy_wait, CLOUD_BUSY_WAIT) if self.fallback_local else busy_wait
        # read-таймаут — от вызывающего, не меньше облачного минимума: документные
        # стримы (минутки, сводки — DOC_STREAM_TIMEOUT 300 с) резались 45 с и молча
        # уходили на локальную модель (круг-1 по #562, DS I1)
        read = timeout[1] if isinstance(timeout, tuple) else float(timeout)
        try:
            for chunk in self._sse(f"{self.base}/chat/completions", payload, wait,
                                   timeout=(CLOUD_TIMEOUT[0], max(CLOUD_TIMEOUT[1], read)),
                                   first_token=CLOUD_FIRST_TOKEN, method=method, strict=strict):
                emitted = True
                yield chunk
            return
        except LLMHTTPError as e:
            # 200 в этом исключении — не «успех»: так выглядит оборванный
            # стрим, пустое тело и HTML вместо потока (WAF, страница квоты).
            # Это главный вид «битого шлюза», и запас нужен именно здесь
            # (круг-2 GLM, I1). Отказ доступа (4xx) по-прежнему громкий.
            if emitted or (e.status != 200 and e.status < 500):
                raise
            # detail уже без ключа (_fail) — но именно он объясняет,
            # почему ушли на локальную: «Insufficient balance» иначе
            # терялся молча (круг-3 DS, I2).
            reason = f"шлюз ответил {e.status}: {e.detail[:120]}"
        except requests.RequestException as e:
            if emitted:
                raise
            reason = self._hide_key(str(e))[:150] or type(e).__name__
        except (ValueError, KeyError, IndexError, AttributeError, TypeError) as e:
            # Битый SSE, HTML вместо потока, «choices» строкой — самый частый
            # сбой чужого шлюза (прокси, rate-limiter). До первого токена это
            # такой же повод уйти на локальную, как и сеть (круг-1 DS).
            if emitted:
                raise
            reason = f"битый ответ шлюза: {type(e).__name__}"
        if not self.fallback_local:
            raise self._fail(503, f"облако недоступно ({reason}), "
                                    "локальный запас выключен", kind="unavailable")
        print(f"llm: облако недоступно ({reason}) — отвечаю локальной моделью",
              file=sys.stderr, flush=True)
        # _fit смотрит на флаг: сводку локального запаса нельзя класть в кэш
        # под облачным ключом — повтор через минуту взял бы её вместо облака
        self._fell_back_local = True
        local = LLM({**self._cfg,
                     "llm": {**self._cfg["llm"], "engine": self.fallback_engine}},
                     keep_alive=self._keep_alive)
        local_timeout = timeout if isinstance(timeout, tuple) else (CLOUD_TIMEOUT[0], float(timeout))
        yield from local.stream_messages(messages, num_predict=num_predict,
                                         temperature=temperature,
                                         busy_wait=busy_wait, timeout=local_timeout,
                                         _method=method, strict=strict)

    def _stream_mlx(self, messages: list[dict], *, think: bool | None,
                    num_predict: int | None,
                    temperature: float | None,
                    busy_wait: float = BUSY_WAIT_LIVE,
                    timeout: tuple[float, float] = STREAM_TIMEOUT,
                    method: str = "stream", strict: bool = False) -> Iterator[str]:
        payload = self._mlx_payload(messages, think=think, num_predict=num_predict,
                                    temperature=temperature, stream=True)
        # тот же потолок, что у Ollama-стрима: mlx-server держал hint_lock 300 с
        # на молчащей генерации (GLM r1 M2 по #558)
        yield from self._sse(f"{self.base}/v1/chat/completions", payload, busy_wait,
                             timeout=timeout, method=method, strict=strict)

    def _sse(self, url: str, payload: dict, busy_wait: float,
             timeout: float | tuple = 300,
             first_token: float | None = None,
             method: str = "stream", strict: bool = False) -> Iterator[str]:
        """Разбор SSE-ответа OpenAI-совместимого сервера. Общий для mlx и облака.

        `first_token` — сколько ждём ПЕРВЫЙ содержательный чанк. Проверять это
        снаружи бесполезно: строки `: keepalive` и пустые дельты уходят через
        `continue`, наружу управление не возвращается, а read-таймаут сокета
        обнуляется каждым пришедшим байтом — шлюз, который «жив и молчит»,
        держал бы подсказку и слот вечно (круг-3 DS, I1).

        Тишина и активность считаются по-разному: пока идёт keepalive, шлюз
        скорее думает над длинным промптом, и рвать его на тридцатой секунде
        значит молча подменить модель локальной (круг-3 DS, I3).
        """
        silence = first_token
        active = first_token * ACTIVE_FACTOR if first_token else None
        started = time.monotonic()
        last_byte = started
        usage: dict = {}        # `usage` и `finish_reason` шлюза — для журнала (mlx и облако без stream_options — без usage)
        with self._open_stream(url, payload, busy_wait, timeout=timeout, method=method) as r:
            # SSE: полезная нагрузка ТОЛЬКО в строках «data: …», терминатор
            # «data: [DONE]». Всё остальное пропускаем по спецификации: во
            # время префилла сервер шлёт keepalive-комментарии «: keepalive
            # 1/1» — живой smoke 15.08 упал ровно на такой строке.
            done = False
            for line in r.iter_lines():
                now = time.monotonic()
                if line:
                    last_byte = now
                if silence is not None:
                    quiet = now - last_byte
                    # «совсем молчит» и «шлёт keepalive, но не отвечает» —
                    # разные беды с разным терпением
                    limit = silence if quiet >= silence else active
                    if now - started > limit:
                        raise self._fail(200, f"шлюз не отдал ни одного токена "
                                              f"за {int(now - started)} с")
                # «data:» без пробела — тоже валидный SSE (аудит 13.09, DS M1)
                if not line or not line.startswith(b"data:"):
                    continue
                line = line[5:].lstrip(b" ")
                if not line:
                    continue        # пустое поле data: — keepalive у части шлюзов (круг-1 по #562)
                if line.strip() == b"[DONE]":
                    done = True
                    break
                data = self._json_line(r, line)
                if isinstance(data, dict) and data.get("error"):
                    raise self._fail(r.status_code, str(data["error"]))
                if isinstance(data, dict) and isinstance(data.get("usage"), dict):
                    usage["usage"] = data["usage"]
                try:
                    choice = (data.get("choices") or [{}])[0]
                    reason = choice.get("finish_reason")
                    if reason is not None:
                        usage["finish_reason"] = reason
                    chunk = (choice.get("delta") or {}).get("content") or ""
                    if not isinstance(chunk, str):
                        raise TypeError("SSE content must be str")
                except (AttributeError, TypeError, IndexError, KeyError):
                    raise self._fail(r.status_code,
                                     f"неожиданная форма SSE: {line[:120]!r}") from None
                if chunk:
                    silence = active = None      # ответ пошёл — дедлайн снят
                    self._ledger_first(r)
                    yield chunk
                if strict and reason not in (None, "stop"):
                    raise self._fail(r.status_code, f"stream stopped ({reason})")
            if not done:
                raise self._fail(r.status_code, "стрим оборван без завершения")
            if strict and usage.get("finish_reason") != "stop":
                raise self._fail(r.status_code, "stream ended without stop")
            self._ledger_note(r, usage)

    def warmup(self, model: str | None = None):
        """Гоним модель в память заранее — иначе первая подсказка ждёт ~20с загрузки."""
        try:
            # прямая цель нити: без метки стек назвал бы потребителем threading (выход n807-out2)
            with model_ledger.consumer("llm.warmup"):
                for _ in self.stream("Ответь одним словом: готов", model=model,
                                     system="Ты просто отвечаешь: готов.",
                                     _method="warmup"):
                    break
        except LLMHTTPError as e:
            # Неверный ключ шлюза молчал до первой подсказки встречи: прогрев
            # глотал всё подряд (круг-1 DS, Minor). Отказ доступа — единственное,
            # что здесь стоит сказать вслух: остальное чинится ретраями.
            if self.cloud_ready and e.status in (401, 403):
                print(f"llm: шлюз не принял ключ (HTTP {e.status}) — проверьте "
                      "llm.cloud_key_file", file=sys.stderr, flush=True)
            elif self.cloud_ready and 400 <= e.status < 500 and e.status != 429:
                # 404 — обычно неверное имя модели: молчать до первой подсказки
                # встречи так же плохо, как молчать про ключ (круг-2 DS, M5).
                print(f"llm: шлюз отказал (HTTP {e.status}) — проверьте "
                      f"llm.cloud_model и адрес", file=sys.stderr, flush=True)
        except requests.RequestException:
            pass  # ollama может быть не поднят — не валим старт; прочее — дефект, не сеть

    def complete(self, prompt: str, *, system: str | None = None,
                 model: str | None = None, think: bool | None = False,
                 json_format: bool = False, num_predict: int | None = None,
                 num_ctx: int | None = None, temperature: float | None = None,
                 timeout: float = 300, revive: bool = False,
                 busy_wait: float | None = None, strict: bool = False) -> str:
        """Не-стриминговый чат: документы, разборы, классификация.

        Возвращает текст ответа модели («» — модель промолчала).
        LLMHTTPError — сервер ответил статусом ≠ 200 или полем error;
        requests.RequestException — сеть; ValueError — тело не JSON.
        Обработка у вызывающего: у минуток, графа и заметок разная цена
        ошибки, и превращать её здесь в пустую строку — та самая тихая
        деградация (пустышка ложилась поверх готовых минуток, аудит 0.46.0).

        revive=True — одна попытка поднять вставшую посреди работы модель
        через llm_health: для длинной стенограммы между частями проходят
        минуты, и «стояла с самого начала» ловит проба ДО разбора, а этот
        флаг — падение посреди.

        num_ctx без явного значения берётся из конфига (см. __init__:
        без явного num_ctx Ollama грузит модель с контекстом из Modelfile
        и KV-кэш раздувается в разы).

        think=None — поле не передаётся вовсе, действует умолчание модели
        (у qwen3.6 это ВКЛючённое рассуждение): так исторически работают
        разбор встречи и минутки через MCP, и выключать им рассуждение —
        отдельное решение с замером, а не побочный эффект рефакторинга.

        busy_wait — сколько секунд терпеть «модель занята» (503/429, отказ
        соединения) с растущей паузой, прежде чем отдать ошибку. По умолчанию
        не дольше самого timeout и не дольше минуты; фон (разбор графа) вправе
        ждать дольше — ему некуда спешить, а живой контур ждёт мало.
        """
        if busy_wait is None:
            busy_wait = min(60.0, float(timeout))
        messages = ([{"role": "system", "content": system}] if system else []) \
                   + [{"role": "user", "content": prompt}]
        if self.cloud_ready:
            # У шлюзов есть response_format, но он у каждого свой; json_format
            # здесь, как и на mlx, держится на промпте и разборе вызывающим.
            payload = self._cloud_payload(messages, num_predict=num_predict,
                                          temperature=temperature, stream=False)
            wait = min(busy_wait, CLOUD_BUSY_WAIT) if self.fallback_local else busy_wait
            try:
                # read-таймаут — от вызывающего, не меньше облачного минимума: документные
                # вызовы (минутки timeout=600, разбор графа) резались 45 с и молча уходили
                # на локальную модель; CLOUD_TIMEOUT целиком — только для стрима подсказок
                # (аудит 13.09, DS I1)
                with self._complete_call(payload.get("model")) as call:
                    r = self._post_busy(f"{self.base}/chat/completions", payload,
                                        (CLOUD_TIMEOUT[0], max(CLOUD_TIMEOUT[1], float(timeout))),
                                        wait, call=call)
                    body = self._checked_body(r, strict=strict)
                    call.note(body)
                    msg = ((body.get("choices") or [{}])[0].get("message") or {})
                return (msg.get("content") or "").strip()
            except (LLMHTTPError, requests.RequestException, ValueError,
                    KeyError, IndexError, AttributeError, TypeError) as e:
                # Ответ атомарный — склейки двух мыслей, из-за которой в
                # стриме фолбэк запрещён после первого токена, здесь быть не
                # может. Отказ доступа не подменяем: он должен быть громким.
                if isinstance(e, LLMHTTPError) and e.status not in (200,) and e.status < 500:
                    raise
                if not self.fallback_local:
                    raise self._fail(503, f"облако недоступно ({type(e).__name__}), "
                                          "локальный запас выключен", kind="unavailable") from e
                print(f"llm: облако не ответило ({self._hide_key(str(e))[:120]}) — "
                      "считаю локальной моделью", file=sys.stderr, flush=True)
                self._fell_back_local = True     # см. __init__: сводку запаса не кэшировать
                local = LLM({**self._cfg,
                             "llm": {**self._cfg["llm"], "engine": self.fallback_engine}},
                             keep_alive=self._keep_alive)
                # model НЕ передаём: у облака имя своё (cloud_model), и
                # локальный движок с ним получил бы 404 — пусть берёт своё
                # из конфига (находка Qwen 3.8 на бенче головы 26.08).
                return local.complete(prompt, system=system, think=think,
                                      json_format=json_format, num_predict=num_predict,
                                      num_ctx=num_ctx, temperature=temperature,
                                      timeout=timeout, revive=revive,
                                      busy_wait=busy_wait, strict=strict)
        if self.engine == "mlx-server":
            # Строгого JSON-режима у mlx-server нет: json_format здесь
            # полагается на промпт и разбор текста вызывающим (докстринг
            # модуля). Перед сменой боевого движка это меряет bench_extract.
            payload = self._mlx_payload(messages, think=think,
                                        num_predict=num_predict,
                                        temperature=temperature, stream=False)
            with self._complete_call(payload.get("model")) as call:
                r = self._post_with_revive(f"{self.base}/v1/chat/completions",
                                           payload, timeout, revive, busy_wait, call=call)
                body = self._checked_body(r, strict=strict)
                call.note(body)
                msg = ((body.get("choices") or [{}])[0].get("message") or {})
            return (msg.get("content") or "").strip()
        options: dict = {
            "temperature": self.temperature if temperature is None else temperature,
            "num_ctx": num_ctx or self.num_ctx,
        }
        if num_predict:
            options["num_predict"] = num_predict
        # Имя модели вычисляем один раз: то же `sent` уходит и в тело, и в ключ
        # реестра. resolve_model() спрашивает /api/tags, и второй вызов мог бы
        # вернуть другую модель — ключ разошёлся бы с тем, что ушло на провод.
        sent = model or self.resolve_model()
        self.validate_local_model_tag(sent)
        payload = {
            "model": sent,
            "messages": messages,
            "stream": False,
            "keep_alive": self._chat_keep_alive(),
            "options": options,
        }
        if strict:
            payload.update(truncate=False, shift=False)
        if think is not None:
            payload["think"] = think
        # format кладём, только если эта пара ещё не проваливала строгий JSON:
        # у сборки без грамматики запрос с format — гарантированный отказ.
        strict_key = (self.base, sent)
        sends_format = json_format and _strict_json_known(strict_key) is None
        if sends_format:
            payload["format"] = "json"
        # строка журнала (№807) — на каждый POST: отказ строгого JSON и повтор
        # без format — две строки, обе стоили времени модели
        try:
            with self._complete_call(sent) as call:
                r = self._post_with_revive(f"{self.base}/api/chat", payload, timeout, revive,
                                           busy_wait, call=call)
                body = self._checked_body(r, strict=strict)
                call.note(body)
            if sends_format:
                _strict_json_restored(strict_key)
        except LLMHTTPError as e:
            # Строгий JSON не поддержан: запоминаем причину и повторяем ОДИН раз
            # без format. Любой другой отказ (занятость, таймаут, 404, 500 без
            # этой причины) идёт наружу, как раньше, — реестру ему не место.
            verdict, reason = strict_json_verdict(e.status, e.body)
            if not sends_format or verdict != STRICT_NO:
                raise
            _strict_json_record(strict_key, reason)
            _strict_json_announce(strict_key, sent, self.base, reason)
            del payload["format"]
            with self._complete_call(sent) as call:
                r = self._post_with_revive(f"{self.base}/api/chat", payload, timeout, revive,
                                           busy_wait, call=call)
                body = self._checked_body(r, strict=strict)
                call.note(body)
        return ((body.get("message") or {}).get("content") or "").strip()

    def _post_busy(self, url: str, payload: dict, timeout: float, busy_wait: float, *,
                   call: model_ledger.Call | None):
        """POST без стрима; «занято» (503/429) повторяем с паузой в бюджете busy_wait.

        Отказ соединения и таймаут наружу не глотаем — их различает
        _post_with_revive: там решается, поднимать ли модель.
        """
        deadline = time.monotonic() + max(0.0, busy_wait)
        # аренда — на один POST: не-стрим генерирует весь ответ внутри него;
        # паузы «занято» между попытками — без аренды
        for delay in BUSY_BACKOFF + (BUSY_BACKOFF[-1],) * 1000:
            with self._lease("complete", timeout):
                r = requests.post(url, json=payload, timeout=timeout, **self._auth(),
                                  **privacy.proxies_for(url))
            if is_busy_status(r.status_code) and time.monotonic() + delay <= deadline:
                r.close()          # соединение не держим до GC на каждой паузе (GLM M2), как в _open_stream
                if call is not None:
                    call.busy(delay)
                time.sleep(delay)
                continue
            return r
        raise RuntimeError("unreachable")  # pragma: no cover

    def _post_with_revive(self, url: str, payload: dict, timeout: float,
                          revive: bool, busy_wait: float = 0.0, *,
                          call: model_ledger.Call | None):
        """POST с одной попыткой поднять модель, вставшую посреди работы."""
        try:
            return self._post_busy(url, payload, timeout, busy_wait, call=call)
        except requests.RequestException:
            if not revive:
                raise
            import llm_health
            print("llm: запрос к модели не прошёл — пробую оживить")
            if call is not None:
                call.revived = True      # одна строка: упавшая попытка и оживление (удачное или нет) — в ней
            if not llm_health.ensure_alive(self._cfg, lambda m: print(f"llm: {m}")):
                raise
            return self._post_busy(url, payload, timeout, busy_wait, call=call)

    def _checked_body(self, r, *, strict: bool = False) -> dict:
        """Тело ответа или LLMHTTPError — общая часть всех движков.

        Не @staticmethod: тело ошибки чужого шлюза может содержать ключ
        эхом, и убрать его умеет только экземпляр (круг-1 DS, Critical).
        `detail` — причина в прежних пределах (первые 500 знаков тела или
        поле error), её печатают читатели; полный текст тела — в `body`, по
        нему дверь строгого JSON решает исход (фраза может стоять за окном).
        """
        if r.status_code != 200:
            raise self._fail(r.status_code, r.text[:500], body=r.text)
        body = r.json()
        if not isinstance(body, dict):
            raise self._fail(r.status_code, f"неожиданный ответ модели ({type(body).__name__})",
                             body=r.text)
        if body.get("error"):
            raise self._fail(r.status_code, str(body["error"]), body=r.text)
        if strict:
            if "choices" in body:
                choices = body.get("choices")
                first = choices[0] if isinstance(choices, list) and choices else None
                complete_ok = isinstance(first, dict) and first.get("finish_reason") == "stop"
            else:
                complete_ok = body.get("done") is True and body.get("done_reason") in (None, "stop")
            if not complete_ok:
                raise self._fail(r.status_code, "модель не завершила ответ")
        return body

    # Формат подсказки живёт в коде, а не в роли из конфига. Роль отвечает на
    # вопрос «кто ты и в каком контексте», формат — общий для всех и проверяем
    # тестом. Раньше он был размазан по пользовательскому config.yaml, и любая
    # правка роли молча меняла то, что человек читает во время встречи.
    HINT_FORMAT = {
        "ru": (
            "Веди конспект встречи для того, кто её слушает. Не ответ на вопрос, "
            "а нить разговора: о чём сейчас, почему это обсуждают, что было по "
            "этой теме раньше.\n\n"
            "Формат (пропускай раздел, если сказать нечего — пустых заголовков не пиши):\n"
            "● <тема сейчас, 3-5 слов>\n"
            "- <что сказали — до 2 строк, каждая до 12 слов>\n"
            "Почему: <зачем это обсуждают, что стоит за спором — одна строка>\n"
            "Было: <что по этой теме в памяти прошлых встреч, с датой — одна строка>\n"
            "Открыто: <вопрос, который висит без ответа — одна строка>\n\n"
            "Имя говорящего пиши ТОЛЬКО при передаче слова: несколько реплик одного "
            "человека подряд — имя один раз, дальше без него. Не пересказывай "
            "отчётными глаголами («утверждает», «уточняет», «упоминает») — пиши саму "
            "суть: не «Мария: Уточняет, что нужен стенд», а «нужен стенд, неделя на "
            "отработку кода».\n"
            "Пиши телеграфно, по-русски, фактами из разговора. Имена людей, систем и "
            "версий — ровно как звучали: «1.8», а не «RHEL 8». Узнаваемое название "
            "продукта, которого в разговоре не было, — выдумка, даже если оно кажется "
            "очевидным. Раздел «Было» бери ТОЛЬКО из памяти прошлых встреч выше; нет "
            "совпадений — пропусти его."
        ),
        "en": (
            "Keep a running digest for someone following the meeting. Not an answer "
            "to a question — the thread of the conversation: what is being discussed "
            "now, why, and what happened on this topic before.\n\n"
            "Format (skip a section when there is nothing to say):\n"
            "● <current topic, 3-5 words>\n"
            "- <what was said — up to 2 lines, 12 words each>\n"
            "Why: <what is behind this discussion — one line>\n"
            "Before: <what past-meeting memory says on this topic, with a date — one line>\n"
            "Open: <the question left hanging — one line>\n\n"
            "Name a speaker ONLY when the voice changes: several lines by the same "
            "person carry the name once. No reporting verbs (“states”, “clarifies”, "
            "“mentions”) — write the substance itself.\n"
            "Be terse, factual, in English. «Before» comes ONLY from the past-meeting "
            "memory above; no match — skip it."
        ),
        "zh": (
            "为正在旁听会议的人做实时纪要。不是回答问题，而是对话的脉络：现在在谈什么、"
            "为什么谈、这个话题此前有过什么。\n\n"
            "格式（没有内容的部分直接跳过）：\n"
            "● <当前话题，3-5 个词>\n"
            "- <说了什么——最多 2 行，每行不超过 12 个字>\n"
            "为什么：<讨论背后的原因——一行>\n"
            "此前：<过往会议记忆中关于该话题的内容，带日期——一行>\n"
            "待解：<悬而未决的问题——一行>\n\n"
            "发言人名字只在换人时写一次，同一人连续发言不重复名字。不用「表示」「指出」"
            "「提到」这类转述动词——直接写内容本身。\n"
            "简洁、用中文、只用对话中的事实。「此前」只能来自上方的过往会议记忆。"
        ),
    }

    # Дописывание нити. Отличие от HINT_FORMAT принципиальное: там модель
    # каждый раз пишет конспект заново, здесь — только то, чего в нити ещё нет.
    # Приём из практики прогрессивных заметок (arXiv:2510.06677): показать уже
    # собранное и попросить «только новое»; нет нового — вернуть NONE.
    THREAD_FORMAT = {
        "ru": (
            "Ниже уже собранная нить встречи и свежий кусок разговора.\n"
            "Добавь ТОЛЬКО то, чего в нити ещё нет. Ничего нового не прозвучало — "
            "ответь ровно: NONE\n\n"
            "Каждая строка начинается со знака:\n"
            "● — новая тема разговора (3-5 слов). Ставь, только если тема сменилась.\n"
            "- — что сказали: кто и что предложил, возразил, сообщил\n"
            "⚑ — решение, срок, поручение: то, за что потом спросят\n"
            "? — вопрос, оставшийся без ответа\n"
            "⏮ — что по этой теме было раньше, с датой; ТОЛЬКО из памяти прошлых "
            "встреч выше, иначе не пиши\n\n"
            "ОДНА СТРОКА — ОДНА МЫСЛЬ, до 12 слов. Это читают краем глаза во время "
            "разговора: строка в три предложения там не читается вовсе. Два факта — "
            "две строки.\n"
            "Телеграфно, по-русски, фактами из разговора. Имена людей, систем и "
            "версий — ровно как звучали: «1.8», а не «RHEL 8»: узнаваемое название "
            "продукта, которого в разговоре не было, — выдумка. Пересказывать уже "
            "записанное другими словами не нужно: это и есть повтор."
        ),
        "en": (
            "Below is the thread of the meeting so far and a fresh stretch of talk.\n"
            "Add ONLY what is not in the thread yet. Nothing new — answer exactly: NONE\n\n"
            "Every line starts with a mark:\n"
            "● — a new topic (3-5 words). Only when the topic actually changed.\n"
            "- — what was said: who proposed, objected, reported\n"
            "⚑ — a decision, a deadline, an assignment: what you will be asked about\n"
            "? — a question left unanswered\n"
            "⏮ — what happened on this topic before, with a date; ONLY from the "
            "past-meeting memory above\n\n"
            "Terse, factual, in English. Names and versions exactly as they sounded."
        ),
        "zh": (
            "以下是已整理的会议脉络和最新一段对话。\n"
            "只补充脉络中还没有的内容。没有新内容就回答：NONE\n\n"
            "每行以符号开头：\n"
            "● — 新话题（3-5 个词），仅在话题真正改变时使用\n"
            "- — 谁说了什么：提议、反对、通报\n"
            "⚑ — 决定、期限、任务\n"
            "? — 尚未回答的问题\n"
            "⏮ — 该话题此前的情况，带日期；只能来自上方的过往会议记忆\n\n"
            "简洁、用中文、只用对话中的事实。名称和版本号照原样。"
        ),
    }

    def thread(self, transcript_tail: str, so_far: str,
               model: str | None = None) -> Iterator[str]:
        """Дописать нить встречи по свежему куску разговора."""
        collected = (f"<нить>\n{so_far}\n</нить>\n\n" if so_far.strip() else "")
        return self.stream(
            collected
            + f"<свежий разговор>\n{transcript_tail}\n</свежий разговор>\n\n"
            + self.THREAD_FORMAT.get(self.lang, self.THREAD_FORMAT["en"]),
            model=model,
            _method="thread",
        )

    def hint(self, transcript_tail: str, model: str | None = None) -> Iterator[str]:
        return self.stream(
            "Свежая стенограмма встречи (последние минуты):\n\n"
            f"{transcript_tail}\n\n"
            + self.HINT_FORMAT.get(self.lang, self.HINT_FORMAT["en"]),
            model=model,
            _method="hint",
        )

    def instant(self, tail: str, model: str | None = None,
                nodes: str = "", question: str = "") -> Iterator[str]:
        """Мгновенный готовый ответ на вопрос собеседника (режим собеседования).

        По умолчанию — лёгкая модель: TTFT доли секунды и кулер не раскручивает.
        nodes — история узлов графа, упомянутых в самом вопросе: передаётся
        ЗАПРОСУ, а не через self.system — общий system делят несколько потоков,
        и узлы одного вопроса попадали бы в чужой ответ (ревью 15.08).
        question — сам вопрос ЯВНО: быстрый триггер ловит его из
        gigastt-стрима, текст которого в стенограмму не идёт, — в tail
        вопроса ещё нет, и модель отвечала по хвосту без него (аудит
        18.08, №52). Пусто — вопрос протух (fresh_question, TTL 25 с):
        тогда прежняя формулировка «последняя реплика — вопрос».
        """
        mem = ""
        if "Память прошлых встреч" in self.system:
            mem = "Память прошлых встреч" + self.system.split("Память прошлых встреч", 1)[1]
        node_block = (
            f"Из графа проекта — история узлов, упомянутых в вопросе (даты и "
            f"факты прошлых встреч, можно опираться):\n{nodes}\n\n" if nodes else "")
        ask = (
            f"Собеседник задал вопрос: «{question}». Дай на него ГОТОВЫЙ ответ "
            if question else
            "Последняя реплика собеседника — вопрос. Дай ГОТОВЫЙ ответ ")
        return self.stream(
            f"Разговор (последние реплики):\n{tail}\n\n" + node_block +
            ask + "от первого лица, "
            "2-4 предложения, по делу, без вступлений и без маркеров.",
            model=model or self.small,
            # «Уверенно» из промпта убрано сознательно: в паре с памятью прошлых
            # встреч оно на тонкой стенограмме (первая минута) рождало ответы про
            # задачи и системы, которых на ЭТОЙ встрече никто не называл, —
            # модель уверенно выдавала контекст памяти за текущую повестку.
            system=((
                "你代表主人在工作会议或面试中发言，用他的口吻回答。简短、具体，用中文。"
                "诚实优先于自信：本次会议的事实（议程、任务、名称、数字）只能来自对话内容。"
                "下方的过往会议记忆只是风格和术语的背景，不是本次会议的议程。"
                "对话中没有的信息——直接说明或给出不含具体细节的笼统回答。\n\n" + mem
            ) if self.lang == "zh" else (
                "You answer AS the owner in a work meeting or interview, in their voice. "
                "Short, concrete, in English. HONESTY OVER CONFIDENCE: facts of THIS "
                "meeting (agenda, tasks, names, numbers) come ONLY from the conversation. "
                "Past-meeting memory below is style/terminology background, NOT today's "
                "agenda. No data in the conversation — say so or answer vaguely.\n\n" + mem
            ) if self.lang == "en" else (
                "Ты отвечаешь ЗА владельца на рабочей встрече или собеседовании, его голосом. "
                "Коротко, конкретно, по-русски. ЧЕСТНОСТЬ ВАЖНЕЕ УВЕРЕННОСТИ: факты этой "
                "встречи (повестка, задачи, названия, цифры) бери ТОЛЬКО из реплик разговора. "
                "Память прошлых встреч ниже — фон для стиля и терминов, НЕ повестка текущей "
                "встречи. Нет данных в разговоре — скажи прямо или дай обтекаемую "
                "формулировку без конкретики.\n\n" + mem
            )),
            # полный ответ за ~3с вместо 5-7с: глубокую версию параллельно даёт облако
            num_predict=180,
            _method="instant",
        )

    # Единый стиль всех документов встреч: plain-md читается без рендера.
    # Правила из практик (Google md-style, meeting-minutes best practices):
    # списки вместо таблиц, жирный ключ в начале пункта, короткие блоки,
    # одинаковая структура каждый раз — читатель знает, где что искать.
    STYLE = (
        "ФОРМАТ: никаких markdown-таблиц (|…|) — они нечитаемы в plain-тексте, "
        "только списки «- …» с жирным ключом в начале пункта "
        "(например «- **Иван** — подготовить расчёт — к пятнице»). "
        "Пустая строка после каждого заголовка. Коротко, без воды."
    )
    STYLE_EN = (
        "FORMAT: no markdown tables (|…|) — unreadable as plain text; "
        "use lists «- …» with a bold key first "
        "(e.g. «- **Ivan** — prepare the estimate — by Friday»). "
        "Blank line after every heading. Terse, no filler."
    )
    STYLE_ZH = (
        "格式：禁止使用 markdown 表格（|…|）——纯文本下不可读；"
        "只用列表「- …」，每项开头加粗关键词"
        "（例如「- **伊万** — 准备预算 — 周五前」）。"
        "每个标题后空一行。简洁，不说废话。"
    )

    def summary(self, transcript: str, busy_wait: float = BUSY_WAIT_LIVE, *, strict: bool = False) -> Iterator[str]:
        if self.lang == "zh":
            return self._doc_stream(
                f"会议记录：\n\n{transcript}\n\n"
                "压缩成会议纪要：决定事项、任务用「- **谁** — 做什么 — 期限」格式、"
                "待解决问题。用列表，中文。"
                "硬性限制：不超过700字符，每项一行。",
                model=self.small,
                system="你把工作会议记录压缩成清晰的纪要。不说废话。" + self.STYLE_ZH,
                num_predict=320,
                temperature=0.0,
                busy_wait=busy_wait,
                _method="summary", strict=strict,
            )
        if self.lang == "en":
            return self._doc_stream(
                f"Meeting transcript:\n\n{transcript}\n\n"
                "Compress into a protocol: decisions, tasks as «- **Who** — what — due», "
                "open questions. Bullets, in English. "
                "HARD LIMIT: under 700 characters, one line per item.",
                model=self.small,
                system="You compress work-meeting transcripts into a crisp protocol. No filler. " + self.STYLE_EN,
                num_predict=320,
                temperature=0.0,
                busy_wait=busy_wait,
                _method="summary", strict=strict,
            )
        return self._doc_stream(
            f"Стенограмма встречи:\n\n{transcript}\n\n"
            "Сожми в протокол: решения, задачи списком «- **Кто** — что — срок», "
            "открытые вопросы. Маркерами, по-русски. "
            "ЖЁСТКИЙ ЛИМИТ: не длиннее 700 знаков, каждый пункт — одна строка.",
            model=self.small,
            system="Ты сжимаешь стенограммы рабочих встреч в чёткий протокол. Без воды. " + self.STYLE,
            num_predict=320,
            temperature=0.0,  # см. minutes(): документ — не творческая задача
            busy_wait=busy_wait,
            _method="summary", strict=strict,
        )

    def _doc_stream(self, *args, **kwargs) -> Iterator[str]:
        """Стрим документа (протокол, минутки): тот же stream(), но с потолком
        DOC_STREAM_TIMEOUT — префилл большого куска на холодной модели молчит
        дольше двух минут живого потолка (DS/GLM r1 по #558)."""
        if not kwargs.get("strict"):
            kwargs.pop("strict", None)
        kwargs.setdefault("timeout", DOC_STREAM_TIMEOUT)
        return self.stream(*args, **kwargs)

    def fit(self, transcript: str) -> str:
        """Публичный вход `_fit` для внешних сборщиков промпта (MCP-минутки):
        длинную встречу сворачивают так же, как демон (аудит 13.09, GLM I1)."""
        return self._fit(transcript)

    def _fit(self, transcript: str, *, cache: bool = True) -> str:
        """Длинную встречу сворачиваем в сводки частей, а не отдаём на обрезку.

        num_ctx 8192 — это примерно 25 000 знаков русского, то есть полчаса
        разговора. Часовая встреча не влезала вдвое, трёхчасовая вшестеро, и
        Ollama молча обрезала промпт: минутки выходили без единого решения из
        первого часа, но выглядели нормальным документом. Плюс num_predict
        делит тот же бюджет — при переполнении ответ обрывался на полуслове.
        """
        limit = max(4_000, self.num_ctx * 3 - 4_000)   # ~3 знака на токен, запас на ответ
        if len(transcript) <= limit:
            return transcript
        # В ключе — кто на деле отвечает, а не только self.small: mlx-server
        # игнорирует model= и гонит mlx_model, облако — cloud_model по своему
        # адресу. Сменили движок или сервер — прежние сводки уже чужие.
        key: tuple = ()
        if cache:      # демону (cache=False) ни ключ, ни sha256 речи не нужны
            answering = self.effective_model(self.small)
            key = (_fit_speech_id(transcript), self.engine, self.base, answering,
                   self.small, self.lang, self.num_ctx, FIT_PROMPT_VERSION)
            cached = _fit_cache_get(key)
            if cached is not None:
                return cached
        step = limit // 2
        parts = [transcript[i:i + step] for i in range(0, len(transcript), step)]
        digests = []
        failures = 0
        skipped = 0    # не подряд, а всего: дыра в нумерации — результат неполный
        self._fell_back_local = False    # поднимет _stream_cloud, если облако не ответило
        for n, part in enumerate(parts, 1):
            try:
                # бюджет на «занято» — маленький: минутки идут под hint_lock,
                # и 70 частей по 30 с ожидания держали бы весь живой контур
                # полчаса без единого токена (ревью 18.08)
                text = "".join(self.summary(part, busy_wait=FIT_PART_BUSY_WAIT)).strip()
                failures = 0
            except Exception:  # noqa: BLE001 — одна упавшая часть не роняет документ
                # как в graph_updater._extract_long: часть пропускаем, остальное
                # собираем; сводки помечены номерами — дыра видна по нумерации.
                # Две подряд — модель лежит или занята надолго: дальше не
                # мучаем ни её, ни очередь за локом — отказ наружу
                failures += 1
                if failures >= 2:
                    raise
                text = ""
            if text:
                digests.append(f"[Часть {n} из {len(parts)}]\n{text}")
            else:
                skipped += 1
        if digests:
            out = "\n\n".join(digests)
            if cache and not skipped and not self._fell_back_local:
                # кэшируем только полную свёртку той модели, что в ключе: повтор
                # должен иметь шанс закрыть дыру, а «голова и хвост» ниже — не
                # свёртка вовсе
                _fit_cache_put(key, out)
            return out
        # все сводки пустые: не резать молча голову — отдать голову и хвост,
        # где обычно и решения (конец встречи), и повестка (начало)
        half = limit // 2
        return transcript[:half] + "\n\n[… середина встречи опущена …]\n\n" + transcript[-half:]

    def recording_block(self, note: str | None) -> str:
        """Блок оговорки для промпта на языке модели; пусто, если оговорки нет.
        Словарь — на уровне модуля: подделки клиента в тестах берут этот метод
        как есть, и через `self`/`LLM` до него не дотянуться."""
        if not note:
            return ""
        return RECORDING_BLOCK.get(self.lang, RECORDING_BLOCK["ru"]).format(note=note)

    def bookmarks_block(self, bookmarks: tuple[str, ...] | list[str] = ()) -> str:
        """Блок ручных меток владельца для промпта минуток (№1244)."""
        clean = []
        for b in bookmarks:
            line = " ".join(str(b or "").replace("\0", "").split())
            line = line.replace("<", "‹").replace(">", "›")[:280].strip()
            if line:
                clean.append(line)
        if not clean:
            return ""
        marks = "\n".join(clean[:12])
        return BOOKMARKS_BLOCK.get(self.lang, BOOKMARKS_BLOCK["ru"]).format(marks=marks)

    def minutes(self, transcript: str, recording_note: str | None = None, *,
                bookmarks: tuple[str, ...] = (), strict: bool = False) -> Iterator[str]:
        """Полноценные минутки встречи (markdown, сохраняются файлом)."""
        # без кэша: он для повтора MCP-минуток (fit), а демон живёт днями, и
        # сводки его встреч держать в памяти незачем — PRIVACY обещает только MCP
        block = self.recording_block(recording_note) + self.bookmarks_block(bookmarks)
        if strict:
            from external_digest import fit_minutes
            transcript = fit_minutes(self, transcript, extra_chars=len(block) + len(self.minutes_template or ""),
                                     busy_wait=FIT_PART_BUSY_WAIT)
        else:
            transcript = self._fit(transcript, cache=False)
        if self.lang == "zh":
            return self._doc_stream(
                f"<transcript>\n{transcript}\n</transcript>\n\n" + block +
                "按以下模板用 markdown 写会议纪要：\n"
                + (self.minutes_template + "\n\n" if self.minutes_template else
                   "# 会议纪要\n"
                   "**参会人：** …\n"
                   "## 议题\n## 决定\n## 行动项\n## 待解决问题\n## 风险\n\n")
                + "规则：\n"
                "- 只用会议记录中说过的内容\n"
                "- 每项一行，每节最多3项\n"
                "- 行动项用复选框：「- [ ] **姓名** — 做什么 — 期限」\n"
                "  例：「- [ ] **德米特里** — 与财务对齐预算 — 7月25日前」\n"
                "- 行动项只分配给与会者（发言或被点名的人）；缺席者的事项写入「待解决问题」：「转交某某：…」\n"
                "- 行动项常以口语出现：「你来负责？」「你来做吧」「发给我」「那我来做」「请看一下」——这些也是行动项，不是闲聊\n"
                "- 决定的格式：「- **决定了什么** — 一行说明要点」\n"
                "- 参会人：对话中出现的名字；一个都没听到——写「主人及对方」\n"
                "- 空的部分只写一个词：「无」\n"
                "- 全文控制在900字符以内：纪要要一分钟能读完",
                system="你是会议记录员。准确、简练的中文会议纪要。" + self.STYLE_ZH,
                num_predict=420,
                temperature=0.0,
                _method="minutes", strict=strict,
            )
        if self.lang == "en":
            return self._doc_stream(
                f"<transcript>\n{transcript}\n</transcript>\n\n" + block +
                "Write meeting minutes in markdown using this template:\n"
                + (self.minutes_template + "\n\n" if self.minutes_template else
                   "# Meeting minutes\n"
                   "**Participants:** …\n"
                   "## Topics\n## Decisions\n## Action items\n## Open questions\n## Risks\n\n")
                + "Rules:\n"
                "- use only what was said in the transcript\n"
                "- one line per item, at most 3 items per section\n"
                "- action items as checkboxes: «- [ ] **Name** — what — due»\n"
                "  example: «- [ ] **Dmitry** — align the budget with finance — by Jul 25»\n"
                "- assign action items only to participants (who spoke or was addressed); "
                "for someone absent write under Open questions: «pass on to Name: …»\n"
                "- an action item is often phrased casually: «can you take this?», «you do it», "
                "«send it to me», «I'll handle that», «have a look, please» — these are action items, not chatter\n"
                "- decisions as: «- **what was decided** — the gist in one line»\n"
                "- participants: names from the conversation; none heard — «owner and counterparts»\n"
                "- empty section: single word «none»\n"
                "- keep the whole document under 900 characters: minutes are a one-minute read",
                system="You are the meeting secretary. Precise, dry minutes in English. " + self.STYLE_EN,
                num_predict=420,
                temperature=0.0,
                _method="minutes", strict=strict,
            )
        return self._doc_stream(
            # Данные отделены тегами от инструкций, правила — позитивные
            # («пиши так»), а не отрицания: qwen следует им заметно лучше.
            # Поля даты в шаблоне нет: модель брала самую заметную дату речи
            # («26 октября» — день переезда); дату встречи все читатели берут
            # из штампа в имени файла, строка в тексте не нужна (№738). У решения нет исполнителя:
            # «— кто внедряет» дублировал поручения в «Решениях», а требование
            # исполнителя уже стоило саммари раздела решений (03.08).
            f"<стенограмма>\n{transcript}\n</стенограмма>\n\n" + block +
            "Составь минутки встречи в markdown по шаблону:\n"
            + (self.minutes_template + "\n\n" if self.minutes_template else
               "# Минутки встречи\n"
               "**Участники:** …\n"
               "## Темы\n## Решения\n## Поручения\n## Открытые вопросы\n## Риски\n\n")
            + "Правила:\n"
            "- бери только то, что прозвучало в стенограмме\n"
            "- каждый пункт — одна строка, максимум 3 пункта в разделе\n"
            "- поручение пиши чекбоксом: «- [ ] **Имя** — что сделать — срок»\n"
            "  пример: «- [ ] **Дмитрий** — согласовать бюджет с финансами — до 25.07»\n"
            "- исполнитель поручения — только участник встречи (кто говорил или к кому "
            "обращались); дело для отсутствующего пиши в «Открытые вопросы»: «передать Имени: …»\n"
            "- поручение часто звучит разговорно: «возьмёшь на себя?», «давай ты», «кинь мне», "
            "«я тогда сделаю», «посмотри, пожалуйста» — это тоже поручения, а не реплики\n"
            "- решение пиши так: «- **что решили** — суть одной строкой»\n"
            "- участники: имена из разговора; если имена не звучали — «владелец и собеседники»\n"
            "- в пустом разделе ставь одно слово «нет»\n"
            "- держи весь документ в пределах 900 знаков: минутки читают за минуту, "
            "это выжимка решений и поручений",
            system="Ты секретарь встречи. Пишешь точные, сухие минутки по-русски. " + self.STYLE,
            num_predict=420,  # потолок ≈1400 знаков: страховка от простыни
            # Замер на реальной встрече: при t=0.3 четыре прогона одной
            # встречи дали 39 разных утверждений, 32 — в единственном
            # экземпляре; один прогон выдумал номер задачи, которого в
            # стенограмме нет. При t=0 три прогона совпали побуквенно,
            # выдумка ушла: жадная выборка режет хвост распределения,
            # где галлюцинации и живут.
            # Оговорка: одинаковость ≠ правота. Стабильная ошибка
            # останется стабильной — на это работает сверка в
            # fact_check, а не температура.
            temperature=0.0,
            _method="minutes", strict=strict,
        )
