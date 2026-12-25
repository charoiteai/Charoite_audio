#!/usr/bin/env python3
"""Финальная стенограмма встречи: пересборка из ПОЛНОЙ записи после Стопа.

Живая лента режет звук 3с-чанками и решает мгновенно — это потолок качества.
Здесь — глобально, как MacWhisper: сегментация голосов по всей записи, STT по
сегментам, имена из разговора. Козырь, которого у MacWhisper нет: каналы
записаны РАЗДЕЛЬНО — голос из mic-канала с максимальным временем = владелец
(его микрофон), собеседники звонка живут в blackhole-канале.

Конвейер: daemon (Стоп) → rebuild_transcript.py <live.md>
  1) <stamp>.md пересобран из записей (живой черновик сохранён в _live.md)
  2) дальше обычный путь: graph_updater по уже чистому файлу
Записей нет/короткие → просто graph_updater по live (как раньше).
Демона убили до финализации записей — .pcm конвертируется здесь же.

Запуск руками: .venv/bin/python src/rebuild_transcript.py transcripts/<stamp>.md
"""
from __future__ import annotations

import contextlib
import hashlib
import live_sidecar
import json
import meeting_source
import channel_trace
import os
import pathlib
import re
from charoite_graph import safe_write
import transcript
import transcript_origin
import subprocess
import sys
import time
import typing
import wave

from charoite_paths import background_popen_args, code_root, durable_replace, harden_umask, log_path, meeting_log, resolve_root


def _root() -> pathlib.Path:
    """Resolve the data root at call time: configuration may change after import."""
    return resolve_root(__file__)
CODE = code_root(__file__)
sys.path.insert(0, str(CODE / "src"))
import deps  # noqa: E402

deps.explain_missing()      # запущено не из .venv — скажем рецепт, а не трейсбек

import numpy as np  # noqa: E402
import yaml  # noqa: E402

import install_profile  # noqa: E402
import action_items  # noqa: E402
import channel_labels  # noqa: E402
import speaker_names  # noqa: E402
import graphs  # noqa: E402
import lexicon  # noqa: E402
import name_fixes  # noqa: E402
import privacy  # noqa: E402
import owner_voice as owner_voice_rules  # noqa: E402
import speech_gate  # noqa: E402
import live_gate  # noqa: E402
from file_locks import fcntl  # noqa: E402
import file_locks  # noqa: E402
import meeting_stamp  # noqa: E402
import meeting_tail  # noqa: E402
from diarize import VETO_BELOW, diarize, merge_shards as merge_voice_shards  # noqa: E402 — pyannote-сегментация + эмбеддинги, весь файл
from diarize_live import LIVE_MAX_SPEAKERS  # noqa: E402 — потолок мест канала живого трекера
import diarize_nemotron  # noqa: E402 — Nemotron процессом чужого интерпретатора (№473)
from exit_codes import EXIT_NO_GRAPH, EXIT_NO_SPEECH, EXIT_SHORT_REFINED  # noqa: E402
from meeting_processing import MeetingStatusStore, find_meeting_note  # noqa: E402
import stt as stt_mod  # noqa: E402
from stt import STT  # noqa: E402
from transcript import Transcript, is_noise  # noqa: E402

SEG_S, OVERLAP_S = 25.0, 1.0
WAIT_WAV_S = 45  # писатель встречи финализирует .wav параллельно нашему старту
# Плашки имён и свёрнутого микрофона живут в transcript: читатель по тексту
# и писатель строки. Прежние имена остаются здесь — их берут тесты и шапка.
NAMES_PENDING_PREFIX = transcript.NAMES_PENDING_PREFIX
NAMES_PENDING_NOTE = transcript.NAMES_PENDING_NOTE
NAMES_REJECTED_NOTE = transcript.NAMES_REJECTED_NOTE
MIC_COLLAPSED_NOTE = transcript.MIC_COLLAPSED_NOTE


#: Строка в шапке стенограммы, когда голоса собеседников размечены не тем
#: движком, что выбран в настройках: сам откат виден в файле, а не только в
#: logs/ (как у NAMES_PENDING_NOTE). В `{reason}` идут только закреплённые
#: фразы без путей машины: стенограмму пересылают людям (№495).
ENGINE_FALLBACK_NOTE = "> ⚠️ Голоса собеседников размечены запасным движком (sherpa): {reason}."
#: То же для микрофона звонка (№509): его размечает Nemotron, когда тот разметил
#: канал собеседников; откат на sherpa стоит до двадцати минут разбора, и человек
#: должен видеть причину. Своя строка: у каналов разные откаты.
MIC_ENGINE_FALLBACK_NOTE = "> ⚠️ Речь микрофона размечена запасным движком (sherpa): {reason}."
#: Причина в шапке, когда Nemotron не разметил. Сырой отказ движка — путь
#: интерпретатора, OSError, последняя строка stderr с путями весов и рецептом
#: `hf download --local-dir …` — несёт имя учётки и уходит только в журнал
#: разбора; человеку, которому переслали стенограмму, диагноз не нужен, а
#: владельцу его покажут журнал и доктор (№495).
ENGINE_REFUSED_REASON = ("Nemotron не разметил голоса — причина в журнале разбора (logs/), "
                         "проверка — доктор (scripts/doctor.py)")
#: Причина отмены пересборки в журнале, когда длинный канал движок не разметил
#: (№622 B1): сбой, а не тишина, и финал из одного канала потерял бы владельца
#: или собеседников, которые были в живой стенограмме. Без путей машины. Код
#: для статуса и приложения — `RebuildSkipped.CHANNEL_LOST`.
CHANNEL_LOST_REASON = "канал не размечен — пересборка отменена, живая стенограмма остаётся"
#: Потолок Nemotron: запуск интерпретатора и загрузка весов плюс десятая доля
#: длительности записи (замер 28.09 с запуском процесса и загрузкой модели:
#: 41 минута — 5 с, 20 минут — 3 с, 8 минут — 2 с).
NEMOTRON_TIMEOUT_S = 60.0
#: Доля записи, которую один-единственный отрезок движка не может покрыть,
#: оставаясь правдоподобным ответом (см. `call_channel_engine`).
DEGENERATE_SHARE = 0.9


def log(msg: str):
    print(f"[rebuild] {msg}", flush=True)


def load_wav(p: pathlib.Path) -> tuple[np.ndarray, int]:
    with wave.open(str(p), "rb") as w:
        sr = w.getframerate()
        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return a.astype(np.float32) / 32768.0, sr


#: Исход двери конвертации, когда `.pcm` нет: снят писателем после публикации
#: `.wav`, ретеншном или «Забыть» между взглядом и открытием. Остальные отказы —
#: исходы заявки из `file_locks`: `BUSY` — писатель держит запись, `NO_FLOCK` —
#: том без flock, судить не по чему. `EMPTY` — `.pcm` нулевой длины: писатель
#: создал его и ещё не взял заявку (окно `open("xb")` → flock) или убит до
#: первого блока; конвертировать нечего, трогать — значит снять имя у живого.
#: `UNREADABLE` — открыть не дали (права, лимит дескрипторов): не «том без
#: flock», и чинит его человек, а не ожидание.
GONE = "gone"
EMPTY = "empty"
UNREADABLE = "unreadable"


#: Кусок чтения `.pcm` при конвертации: канал трёхчасовой встречи — сотни МБ.
_CHUNK = 1 << 20


def pcm_to_wav(pcm: pathlib.Path, sr: int) -> pathlib.Path | str:
    """.pcm → .wav под заявкой на сам `.pcm`; без заявки — ничего не трогаем.

    Заявка — эксклюзивный flock на дескрипторе `.pcm`. Писатель встречи
    (`AudioHub`) держит её от создания файла до `unlink` после публикации
    `.wav` (№728), поэтому взятая здесь заявка доказывает: писателя нет — он
    закончил или убит. Лок встречи для этого не годится: он общий на встречу,
    после автоперезапуска его держит уже новая встреча, а на томе без flock
    консоль пишет без него — пересборка конвертировала чужой живой `.pcm` и
    удаляла его (опыт e2 на 806f67bb: 85 % звука канала потеряно).

    Возвращает путь к `.wav` или исход отказа: `file_locks.BUSY` (писатель
    жив), `file_locks.NO_FLOCK` (том без flock — не трогаем, восстановление
    только вручную), `GONE` (файла нет), `EMPTY` (файл пуст), `UNREADABLE`
    (открыть не дали). Отказ — не потеря канала: решает цикл
    `wait_recording`. Одна попытка: долгих проб `.pcm` нет ни у кого (держит
    долго только сама дверь соседней пересборки), ложное «занято» стоит только
    ещё одного круга ожидания.

    Под заявкой: огрызок `.wav.part` убитого писателя убираем (он производный
    от `.pcm`, который рядом и целый), конвертируем из того же дескриптора,
    публикуем `.wav` переименованием, снимаем `.pcm`. Прямая запись в целевой
    .wav означала бы вот что: обрыв посреди конвертации (kill, полный диск,
    паника) оставляет усечённый .wav, а `wait_recording` при следующем заходе
    принимает его за готовый. Час чужой встречи не переснять.

    Имя временного файла с pid и намеренно НЕ голый `.wav.part` писателя — тот
    суффикс означает «идёт штатная финализация». Ретеншн узнаёт оба имени
    (`meeting_stamp`): иначе обрыв конвертации оставлял бы полный WAV встречи
    на диске навсегда.
    """
    out = pcm.with_suffix(".wav")
    try:
        f = pcm.open("rb")      # не «a»/«w»: заявка не смеет создать .pcm, xb писателя упал бы
    except FileNotFoundError:
        return GONE
    except OSError as e:
        log(f"{pcm.name}: не открыть ({type(e).__name__}) — не трогаю")
        return UNREADABLE
    with f:
        got = file_locks.acquire_outcome(f, attempts=1)
        if got != file_locks.TAKEN:
            return got
        st = os.fstat(f.fileno())
        if st.st_nlink == 0:
            return GONE         # писатель снял имя между open и заявкой: его .wav уже на месте
        if st.st_size == 0:
            # out1 Haiku M2: заявку у такого файла писатель берёт следующей строкой.
            # Снимать пустой .pcm пересборке нельзя и на сроке: писатель без
            # заявки (NO_FLOCK на старте) неотличим от убитого (opusfix1 DS C1).
            # Сиротой пустой .pcm не считается (`daemon._has_sound`), убирает ретеншн.
            return EMPTY
        stale = pcm.with_suffix(".wav.part")
        try:
            stale.unlink()
            log(f"{stale.name}: огрызок убитого писателя — убрала, .pcm цел")
        except FileNotFoundError:
            pass
        tmp = out.with_name(f"{out.name}.part{os.getpid()}")
        try:
            with wave.open(str(tmp), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sr)
                while chunk := f.read(_CHUNK):
                    w.writeframes(chunk)
            durable = durable_replace(tmp, out)
        finally:
            tmp.unlink(missing_ok=True)   # после replace его уже нет; страховка на обрыв
        if not durable:                   # как база: .wav есть, .pcm цел
            log(f"{pcm.name}: .wav не подтверждён на носителе — исходник оставила")
            return out
        # Полный .wav уже опубликован: после этого вызов не проваливается.
        # Снять имя под заявкой может тот, кто её не спрашивает («Забыть»), а
        # сетевой том — отказать (EACCES); остаток заберёт ретеншн (out3 DS M2).
        try:
            pcm.unlink()
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"{pcm.name}: .wav готов, исходник не снят — {type(e).__name__}")
    return out


#: Пауза между заходами `wait_recording`.
WAIT_POLL_S = 2.0

def _no_sound(p: pathlib.Path) -> bool:
    """Звука под этим именем нет и не будет: файла нет (писатель убрал мусор
    короче 5 с, ретеншн) или он пуст. Сбой stat — «не знаем»: такой канал
    остаётся устранимым отказом."""
    try:
        return p.stat().st_size == 0
    except FileNotFoundError:
        return True
    except OSError:
        return False


#: Что значит отказ двери — для строки журнала на сроке.
_REFUSAL_TEXT = {
    file_locks.BUSY: "писатель держит запись",
    file_locks.NO_FLOCK: "том без flock — писателя не видно, запись не трогаю",
    GONE: "записи канала нет",
    EMPTY: "запись пуста",
    UNREADABLE: "запись не открыть — права или лимит дескрипторов",
}


def wait_recording(rec_dir: pathlib.Path, stamp: str, label: str, sr: int, *,
                   sleep=None, now=None) -> pathlib.Path | str | None:
    """Ждём `.wav` канала от писателя; писателя нет — конвертируем `.pcm` сами.

    Кто пишет — решает только заявка на `.pcm` (`pcm_to_wav`): взялась —
    писателя нет, и дверь конвертирует; не взялась — ждём до срока. Лок
    встречи здесь не читается: e1 на 806f67bb — сирота убитого писателя при
    чужой встрече держала канал весь срок, и `rebuild` собирал финал из одного
    канала. Признака по mtime или размеру нет: `rebuild()` сам трогает mtime
    записей, а живой писатель молчит по размеру до 30 с (рестарт стрима).

    Раньше здесь стояло `mtime старше 10 секунд`: у трёхчасовой встречи
    демон не успевал сконвертировать оба канала за это время, и мы писали в
    тот же .wav параллельно ему — два писателя давали кашу, оба удаляли
    исходник. Заявка этого не допускает: писатель держит её всю финализацию.

    Исходы: путь к `.wav`; строка отказа двери (`file_locks.BUSY`,
    `file_locks.NO_FLOCK`, `UNREADABLE`) — `.pcm` есть, но не готов, и `rebuild`
    не собирает финал без этого канала; None — записи канала нет (или она
    пуста). На NO_FLOCK дверь зовём один раз — это свойство тома, — а `.wav`
    писателя ждём до срока (out1 Sonnet I1, out2 Sonnet I1). Конвертации «по
    сроку» нет: без заявки ничего не удаляется. `.wav` есть — канал готов, и
    остаток `.pcm` рядом не трогаем: он живёт до срока хранения
    (`prune_recordings`), а сиротой встречу с финалом не делает
    `daemon._final_beside_leftovers`. Уборка остатка перекодировала готовый
    `.wav` из короткого `.pcm`, на чужой частоте и роняла пересборку на полном
    диске (№728, opusfix11, опыт x19).

    Писатель в обход `AudioHub` (ручной скрипт) заявку не берёт и для
    пересборки неотличим от убитого — это граница механизма.
    `sleep`/`now` — швы часов, как у `live_gate.wait_while_live`.
    """
    # stamp уже разрешён ОДИН РАЗ на пару каналов в rebuild(). Делать это
    # здесь по label нельзя: две встречи в одну минуту способны отдать mic
    # одной и blackhole другой, после чего стенограмма смешает два разговора.
    sleep = sleep or time.sleep
    now = now or time.monotonic
    name = meeting_stamp.recording_path
    wav, pcm = name(rec_dir, stamp, label, "wav"), name(rec_dir, stamp, label, "pcm")
    deadline = now() + WAIT_WAV_S
    refusal = GONE
    while True:
        if wav.exists():
            return wav
        # Том без flock: дверь больше не зовём — заявки там нет ни у кого, —
        # но .wav писателя ждём весь срок: на штатном стопе пересборка
        # стартует раньше, чем демон допишет его (out2 Sonnet I1).
        if pcm.exists() and refusal != file_locks.NO_FLOCK:
            got = pcm_to_wav(pcm, sr)
            if isinstance(got, pathlib.Path):
                log(f"{label}: писателя записи нет — сконвертировал .pcm сам")
                return got
            refusal = got
        if now() >= deadline:
            break
        sleep(WAIT_POLL_S)
    # .pcm — первым: писатель публикует .wav до снятия .pcm, и в таком порядке
    # гонки нет (out2 DS I1): нет .pcm — значит есть .wav, или писатель убрал
    # мусор короче 5 с, или канала нет. Решает `wav.exists()` ниже.
    pcm_left = pcm.exists()
    if wav.exists():
        return wav    # писатель опубликовал между последним заходом и сроком
    if pcm_left and refusal not in (GONE, EMPTY):
        log(f"{label}: запись не готова — {_REFUSAL_TEXT.get(refusal, refusal)}")
        return refusal
    if pcm_left:
        log(f"{label}: {_REFUSAL_TEXT[refusal]} — канал без записи")
    return None


def _yield_to_live(what: str, cap: float | None = None) -> None:
    """Пока идёт живая встреча, тяжёлую модель не трогаем — см. live_gate.

    `cap` — потолок ожидания: внутри уже взятой очереди пересборок
    (rebuild.lock) бесконечная уступка парковала бы очередь на всю чужую
    встречу; после потолка вызов идёт в тесноте, с логом (GLM r2 по #483).
    """
    live_gate.wait_while_live(_root(), log, what=what, poll=10, cap=cap)


def _take_rebuild_queue():
    """Одна пересборка за раз на машину: лок logs/rebuild.lock до конца процесса.

    Без него Стоп встречи запускал две пересборки разом: сирота, отпущенная
    гейтом живой встречи, просыпалась в ту же секунду, что и свежая — два
    полных конвейера STT+диаризация+модель параллельно, тот самый залп,
    от которого строилась цепочка сирот (12.08; ревью 18.08). Ждём молча
    не дольше секунды, дальше — с записью в лог.
    """
    path = _root() / "logs" / "rebuild.lock"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        f = path.open("a")
    except OSError as e:
        log(f"очередь пересборок недоступна ({type(e).__name__}) — иду без неё")
        return None
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except BlockingIOError:
        log("другая пересборка ещё идёт — жду своей очереди")
    except OSError:
        return f          # flock не поддержан (сетевой том) — не блокируемся
    started = time.time()
    fcntl.flock(f, fcntl.LOCK_EX)     # блокирующе: очередь, а не отказ
    log(f"очередь пересборок подошла (ждал {int(time.time() - started)} с)")
    return f


def stt_segment(stt: STT, audio: np.ndarray, sr: int, *,
                on_empty: typing.Callable[[np.ndarray], None] | None = None) -> str:
    parts, prev = [], ""
    seg, ov = int(SEG_S * sr), int(OVERLAP_S * sr)
    for off in range(0, len(audio), seg - ov):
        piece = audio[off:off + seg]
        if len(piece) < sr * 0.6:
            break
        t = stt.transcribe(piece, sr).strip()
        if not t or is_noise(t):
            if on_empty is not None:
                # Test only new audio, excluding the previous window's overlap.
                on_empty(piece[ov:] if off else piece)
            continue
        t = Transcript._cut_overlap(prev, t) if prev else t
        if t:
            parts.append(t)
            prev = parts[-1]
    return " ".join(parts)


#: Отрезок разметки короче этого (с) выбрасывается до разбора голосов — у любого
#: движка: осколок не несёт реплики, а своё STT на полсекунды звука — шум.
MIN_SEGMENT_S = 1.0
#: Канал короче или ровно столько (с) не размечается: на такой записи разметке
#: не по чему судить. Длиннее — размечается, и `None` после разметки уже сбой
#: движка, а не тишина (замер 04.10: тишина и шум дают [], не None; №622 B1).
MIN_DIARIZE_S = 20


def diarize_channel(audio: np.ndarray, sr: int, min_len: float = MIN_SEGMENT_S,
                    num_speakers: int = -1,
                    merge_shards: bool = False,
                    veto: float | None = None, *,
                    threshold: float | None = None) -> list[tuple[float, float, int]] | None:
    """Сегменты (start, end, cluster) канала; короче min_len — отброшены.

    num_speakers > 0 — число кластеров из живой сессии: авто-режим на моно-миксе
    плодит осколки (21.07: 14 «голосов» на встрече, где живьём их было 8).
    merge_shards=True — после подсказки ещё склейка осколков: число становится
    верхней границей (diarize.merge_shards; микрофон очной встречи, №559).
    veto — авто-режим со склейкой под запретом (микрофон комнаты, №565).
    Сбой разметки — None, как «канал не размечали» (контракт None/[] — в
    докстринге resolve_channel_segments): пустой список значил бы «речи нет»,
    а канал собеседников, размеченный пустым, — это молчание (№559).
    """
    try:
        options = {}
        if veto is not None:
            options["veto"] = veto
        if threshold is not None:
            options["threshold"] = threshold
        segs = diarize(audio, sr, num_speakers=num_speakers, **options)
        if merge_shards and num_speakers > 0:     # в авто diarize() уже склеил сам
            segs = merge_voice_shards(audio, sr, segs)
        return [(s, e, k) for s, e, k in segs if e - s >= min_len]
    except Exception as e:  # noqa: BLE001
        log(f"диаризация канала не удалась: {e}")
        return None


def _nemotron(cfg: dict, wav: pathlib.Path, duration_s: float,
              what: str) -> tuple[list[tuple[float, float, int]] | None, str, int]:
    """Вызов Nemotron по записи одного канала — общая часть обоих каналов.

    `(сегменты, "", слотов)` — движок ответил; отрезки короче MIN_SEGMENT_S
    отброшены, как у sherpa в `diarize_channel`, а `слотов` — число занятых слотов
    модели в СЫРОМ ответе, до отсева: слот из одних осколков < 1 с тоже занят
    (вход №596, r4 GLM I3). `(None, ENGINE_REFUSED_REASON, 0)` — отказ: сырой
    отказ с путями машины — только в журнал (№495). Годен ли ответ — политика
    канала у вызывающего: пустой и «один на всю запись» значат у каналов разное.
    """
    sufler = cfg.get("sufler") or {}
    t0 = time.time()
    # Раскладку движка (веса, установленное окружение) знает его модуль: отсюда
    # уходят только настройка и корень данных (№474).
    out = diarize_nemotron.diarize_in_env(
        str(sufler.get("nemotron_python") or ""), wav,
        root=_root(), timeout=NEMOTRON_TIMEOUT_S + 0.1 * duration_s)
    if not out.ok:
        log(f"Nemotron не разметил {what} ({out.kind}: {out.reason}) — размечает sherpa")
        return None, ENGINE_REFUSED_REASON, 0
    segs = [(s, e, k) for s, e, k in out.payload if e - s >= MIN_SEGMENT_S]
    log(f"Nemotron ({what}): {len(segs)} сегментов из {len(out.payload)} "
        f"за {time.time() - t0:.0f} с")
    return segs, "", len({k for *_, k in out.payload})


def call_channel_engine(cfg: dict, wav: pathlib.Path, duration_s: float, *,
                        gate_call: bool) -> tuple[list[tuple[float, float, int]] | None, str]:
    """Разметка канала собеседников выбранным движком, если это не sherpa.

    `(сегменты, "")` — разметил Nemotron; `([], "")` — Nemotron не нашёл
    отрезков, и гейт речи согласен: звонка в канале не было (`gate_call` —
    признак звонка по тому же гейту, что у живой ленты, №586/№587);
    `(None, причина)` — выбранный движок
    не разметил, размечает sherpa, а причина уходит в шапку стенограммы: при
    отказе Nemotron — закреплённая фраза ENGINE_REFUSED_REASON (сырой отказ с
    путями машины — только в журнал, №495), в остальных случаях — своя фраза
    без путей;
    `(None, "")` — выбран sherpa.
    """
    sufler = cfg.get("sufler") or {}
    backend = diarize_nemotron.normalize_engine_key(sufler.get("diarize_backend"))
    if backend == "sherpa":
        return None, ""
    if backend not in diarize_nemotron.ENGINE_BACKENDS:
        reason = (f"движок {backend!r} неизвестен "
                  f"(sufler.diarize_backend: {', '.join(diarize_nemotron.ENGINE_BACKENDS)})")
        log(reason)
        return None, reason
    segs, reason, _ = _nemotron(cfg, wav, duration_s, "голоса собеседников")
    if segs is None:
        return None, reason
    if not segs and not gate_call:
        # Пусто, и гейт речи порога звонка не взял: очная встреча, канал
        # собеседников честно пуст. Откат на sherpa по нему и строка «движок не
        # разметил» в шапке были ложью (№587, замер 02.10: обе очные).
        return [], ""
    if not segs:
        # Успех без единого отрезка, а гейт слышал звонок — не «собеседники
        # молчали», а отказ движка в другой форме (не тот канал, частота,
        # дрейф API): канал собеседников иначе молча пустел бы целиком
        # (выходной круг 1 по №473, C1). Размечает sherpa, шапка говорит почему.
        return None, f"Nemotron — ни одного отрезка на {duration_s:.0f} с записи"
    if len(segs) == 1 and segs[0][1] - segs[0][0] >= DEGENERATE_SHARE * duration_s:
        # Один отрезок почти на всю запись — тоже вырожденный ответ: живая речь
        # рвётся паузами, а склейка Nemotron паузы не заклеивает (MERGE_GAP_S = 0).
        # Звонок один на один — это много отрезков одного голоса, не один (круг 2, M1).
        return None, f"Nemotron — один отрезок на всю запись ({duration_s:.0f} с)"
    return segs, ""


def mic_channel_engine(cfg: dict, wav: pathlib.Path,
                       duration_s: float) -> tuple[list[tuple[float, float, int]] | None, str, bool]:
    """Разметка микрофона ЗВОНКА Nemotron (№509) — `(сегменты, "", False)` или
    `(None, причина, тонкий)`, и тогда микрофон размечает sherpa, как раньше.
    `тонкий` — True, только когда движок ответил, а ответ отвергнут полом речи
    (`_mic_thin`); отказ движка — False. Бит, а не сравнение строк причины: по
    нему `rebuild()` отличает «Nemotron услышал почти тишину» от сбоя, когда
    sherpa затем тоже не разметила (№622 B1).

    Зовётся, только когда Nemotron разметил канал собеседников и в нём есть речь:
    на звонке метки микрофона решает правило владельца (`owner_voices` — все
    голоса после эхо-фильтра), и от движка нужны только отрезки речи. Nemotron
    отдаёт их за секунды, sherpa на часе микрофона — минуты (замер 02.10, запись
    57 минут: 8 с против 1109 с). Слоты Nemotron остаются номерами кластеров —
    метки решает `resolve_channel_segments`, здесь не сворачиваются.

    Политика канала своя: один отрезок на всю запись — годный ответ (монолог
    владельца), а не вырожденный. Речи меньше `MIN_MIC_SECONDS` — отказ: на
    звонке, где собеседники говорили, почти пустой микрофон чаще сбой, чем
    правда, а правило владельца при такой речи имени всё равно не даст — молча
    принятый ответ потерял бы владельца целиком. Откат стоит минут sherpa и
    строки в шапке; владелец, который весь звонок молчал, платит ими зря.
    """
    segs, reason, _ = _nemotron(cfg, wav, duration_s, "речь микрофона")
    if segs is None:
        return None, reason, False
    thin = _mic_thin(segs, duration_s)
    return (None, thin, True) if thin else (segs, "", False)


def speech_seconds(segs: list[tuple[float, float, int]]) -> float:
    """Секунды речи по объединению интервалов: перекрытие отрезков одного
    канала считается один раз. Nemotron даёт самоперекрытия (очные 02.10: 6,8 и
    13,8 с), и сырая сумма завышала речь против той, что после `disjoint` видит
    правило владельца (вход №596)."""
    total, end = 0.0, float("-inf")
    for s, e, _ in sorted(segs):
        if e > end:
            total += e - max(s, end)
            end = e
    return total


def _mic_thin(segs: list[tuple[float, float, int]], duration_s: float) -> str:
    """Пол речи ответа Nemotron на микрофоне — один на звонок и комнату (№596):
    речи по объединению меньше `MIN_MIC_SECONDS` — причина отказа, иначе "".
    Пустой ответ — частный случай. В комнате отрезки микрофона — вся
    стенограмма: почти пустой ответ, принятый молча на настоящей очной, потерял
    бы встречу целиком; откат стоит секунд sherpa на записи, где речи и правда
    нет."""
    speech = speech_seconds(segs)
    if speech < owner_voice_rules.MIN_MIC_SECONDS:
        return (f"Nemotron — {speech:.0f} с речи на {duration_s:.0f} с записи микрофона, "
                f"меньше {owner_voice_rules.MIN_MIC_SECONDS:.0f} с")
    return ""


def room_mic_engine(cfg: dict, wav: pathlib.Path, duration_s: float,
                    live: int | None) -> tuple[list[tuple[float, float, int]] | None, str]:
    """Разметка микрофона ОЧНОЙ встречи Nemotron (№596) — `(сегменты, "")` или
    `(None, причина)`, и тогда микрофон размечает sherpa по `mic_plan`.

    Зовётся, когда Nemotron ответил на канале собеседников, а звонка там нет
    (`call_silent`), либо системного канала нет и выбран Nemotron. Последнее
    не доказывает комнату: подписи остаются нейтральными. Слоты модели —
    локальные метки голосов; на двух очных 02.10
    Nemotron дал столько же меток, сколько sherpa (6 и 3), в 26–31 раз быстрее.
    Годность: отказ движка; речи меньше пола (`_mic_thin`); один отрезок на почти
    всю запись (как у канала собеседников); все `MAX_SLOTS` слотов заняты, когда
    живая сессия насчитала не меньше MIC_HINT_MIN голосов (`live` — `mic_count`,
    без верхней границы подсказки sherpa: при живых 13+ модель тем более упёрлась
    в предел): людей могло быть больше, чем модель способна развести. Слоты —
    по сырому ответу движка. Слитую в одну метку комнату ловит
    `collapsed_mic_labels` по готовым меткам, здесь не дублируется.
    """
    segs, reason, slots = _nemotron(cfg, wav, duration_s, "голоса комнаты")
    if segs is None:
        return None, reason
    thin = _mic_thin(segs, duration_s)
    if thin:
        return None, thin
    if len(segs) == 1 and segs[0][1] - segs[0][0] >= DEGENERATE_SHARE * duration_s:
        return None, f"Nemotron — один отрезок на всю запись ({duration_s:.0f} с)"
    if live is not None and live >= MIC_HINT_MIN and slots >= diarize_nemotron.MAX_SLOTS:
        log(f"Nemotron (голоса комнаты): заняты все {slots} слотов при живом счёте {live} "
            f"— размечает sherpa")
        return None, f"Nemotron — заняты все {diarize_nemotron.MAX_SLOTS} слотов движка"
    return segs, ""


def overlap_frac(a: tuple[float, float], b: tuple[float, float]) -> float:
    inter = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    return inter / max(1e-6, a[1] - a[0])


#: Карлик канала собеседников: голос, набравший за встречу меньше этого (с), —
#: осколок кластеризации, а не отдельный человек. В звонке участники говорят
#: подолгу, и кластер короче 25 с почти наверняка кусок чьего-то голоса
#: (встреча 21.07: 23 «голоса» в канале звонка при 8 людях).
BH_DWARF_S = 25.0
#: Карлик микрофона. Порог с первой версии пересборки (21.07), отдельного
#: замера у него нет.
MIC_DWARF_S = 10.0
#: Карлик канала собеседников, когда голоса размечает Nemotron (№473). Sherpa
#: дробит голос на осколки, Nemotron — нет: замер 28.09 на пяти записях — голоса
#: с 10–22 с речи за встречу по ревизиям живые люди с одной-двумя репликами,
#: 2–4 с — шум. Микрофон остаётся на MIC_DWARF_S. Пересчёт после недели — №476.
NEMOTRON_BH_DWARF_S = 5.0
#: Реплика не длиннее этого (с) целиком внутри чужой отходит объемлющему голосу
#: и не режет чужую фразу на куски (см. `disjoint`).
NESTED_MIN_S = 1.0


def disjoint(segs: list[tuple[float, float, int]]) -> list[tuple[float, float, int]]:
    """Разметка канала без перекрытий: каждый момент — у одного голоса.

    Перекрытие двух отрезков давало два STT одного звука (входной круг 3 по №473,
    C2). Правила для пары: частичное пересечение делится по середине; реплика
    целиком внутри чужой и длиннее NESTED_MIN_S режет объемлющую («до / она /
    после»); не длиннее — её время отходит объемлющей. Авторство короткой
    реплики теряется, как у слитого карлика, звук — нет: STT идёт по интервалу
    объемлющего отрезка, который её содержит (круг 5, I4). Объединение
    интервалов не меняется — эхо-фильтр микрофона не теряет окон (круг 4, C2).
    Несколько пересечений разбираются вставкой по началу, при равном начале —
    длинный раньше: короткие, начавшиеся вместе с ним, вырезаются из него как
    вложенные, и каждый голос сохраняет свою часть (обратный порядок поглощал
    средний голос целиком). Выход отсортирован по началу.
    """
    out: list[tuple[float, float, int]] = []
    for x in sorted(segs, key=lambda t: (t[0], t[0] - t[1])):
        if x[1] > x[0]:
            out = _insert(out, x)
    return out


def _insert(out: list[tuple[float, float, int]],
            x: tuple[float, float, int]) -> list[tuple[float, float, int]]:
    """Вставить `x` в отсортированную разметку без перекрытий по правилам `disjoint`."""
    s, e, k = x
    before = [o for o in out if o[1] <= s]
    after = [o for o in out if o[0] >= e]
    over = [o for o in out if o[1] > s and o[0] < e]
    if not over:
        return before + [x] + after
    first = over[0]
    if first[0] <= s and e <= first[1]:             # x целиком внутри чужого отрезка
        if e - s <= NESTED_MIN_S:
            return out
        parts = [(first[0], s, first[2]), x, (e, first[1], first[2])]
        return before + [p for p in parts if p[1] > p[0]] + after
    pieces: list[tuple[float, float, int]] = []
    cur = s                                          # начало ещё не размещённой части x
    for os_, oe, ok in over:
        if os_ < s:                                  # начался раньше x, кончается внутри
            mid = (s + oe) / 2
            pieces.append((os_, mid, ok))
            cur = mid
        elif oe <= e:                                # целиком внутри x
            if oe - os_ <= NESTED_MIN_S:
                continue                             # его время отходит x
            pieces += [(cur, os_, k), (os_, oe, ok)]
            cur = oe
        else:                                        # начался внутри x, кончается позже
            mid = (os_ + e) / 2
            pieces += [(cur, mid, k), (mid, oe, ok)]
            cur = oe
    pieces.append((cur, e, k))          # хвост x; пустой или вывернутый отсеет фильтр
    return before + [p for p in pieces if p[1] > p[0]] + after


def merge_dwarfs(segs: list[tuple[float, float, int]],
                 min_dur: float) -> list[tuple[float, float, int]]:
    """Кластеры-карлики (< min_dur суммарно) — осколки кластеризации
    (встреча 21.07: 23 «голоса» в канале звонка): вливаем их сегменты
    во временно ближайший крупный кластер — текст не теряется."""
    durs: dict[int, float] = {}
    for s, e, k in segs:
        durs[k] = durs.get(k, 0.0) + (e - s)
    big = {k for k, d in durs.items() if d >= min_dur} or set(durs)
    bigsegs = [t for t in segs if t[2] in big]
    if not bigsegs:
        return segs

    def nearest_big(s: float, e: float) -> int:
        return min(bigsegs, key=lambda x: min(abs(x[0] - e), abs(s - x[1])))[2]
    return [(s, e, k if k in big else nearest_big(s, e)) for s, e, k in segs]


def resolve_channel_segments(
        bh_raw: list[tuple[float, float, int]] | None,
        mic_raw: list[tuple[float, float, int]] | None, *,
        owner_label: str,
        call: bool,
        bh_dwarf_s: float = BH_DWARF_S,
        unsupported: typing.Sequence[tuple[float, float]] = (),
) -> tuple[list[tuple[float, float, str]], dict[str, str], set[str]]:
    """Сырые сегменты двух каналов → отрезки (start, end, метка), канал-источник
    каждой метки («bh» / «mic»: по нему распознавание берёт звук) и метки,
    переподписанные из-за отрезков без опоры.

    `bh_raw` / `mic_raw` — (start, end, номер кластера) от движка разметки;
    None — канал не размечали (записи нет, она короче 20 с или разметка не
    удалась), [] — размечали, речи нет. Ввода-вывода
    здесь нет: звук читает и движок зовёт `rebuild()`. Порядок — системный
    канал, затем микрофон: эхо в микрофоне отсекается по отрезкам собеседников.
    Владелец — правило `owner_voice.owner_voices`, одно с живой лентой: в
    звонке все метки микрофона после эхо-фильтра, если речи в них не меньше
    `MIN_MIC_SECONDS`; иначе метки микрофона нейтральные и продолжают
    нумерацию «Собеседник N» системного канала. Звонок — `call`, порог речи
    гейта в окне по записи канала собеседников (`owner_voice.call_from_gate`,
    то же правило, что у живой ленты, №586), И разметка канала дала отрезки:
    без отрезков эхо-фильтру не по чему резать, и при `bh_raw=None` метки
    микрофона остаются нейтральными. `owner_label` —
    подпись владельца из настроек (`ChannelLabels.mic_signed`); пустая —
    владельца не подписываем. Канал собеседников при любом движке сперва
    лишается перекрытий (`disjoint`), потом карликов (`bh_dwarf_s` — порог
    движка: BH_DWARF_S у sherpa, NEMOTRON_BH_DWARF_S у Nemotron).

    `unsupported` — отрезки без опоры (`owner_voice.unsupported_spans`): там
    канал собеседников молчит нулями или кончился раньше микрофона. ВНЕ них
    геометрия доказывает, какие голоса микрофона — эхо (`echo_voices`); ВНУТРИ
    них такой голос подписывается нейтральной меткой, а не владельцем, раз
    сверять эхо не с чем. Третий элемент выхода — те нейтральные метки; при
    пустом `unsupported` выход побайтно равен базе, и он пуст.
    """
    segments: list[tuple[float, float, str]] = []  # (start, end, метка)
    chan: dict[str, str] = {}  # метка → канал-источник звука
    next_n = 1
    unsupported_labels: set[str] = set()

    # Объявляем ДО ветки: на mic-only машине (нет BlackHole или не выдано
    # разрешение на системный звук) блок ниже не выполняется, а `bh_segs`
    # читается дальше в `call and bool(bh_segs)`. Без объявления там NameError,
    # который `main()` глотает как «пересборка не удалась» — и встреча молча
    # остаётся без разбора по голосам, распознавания по абзацам и имён, а
    # через record_keep_days запись удаляется и вернуть качество уже нечем
    # (ревью 20.08, GLM).
    bh_segs: list[tuple[float, float, int]] = []
    if bh_raw is not None:
        bh_segs = merge_dwarfs(disjoint(bh_raw), bh_dwarf_s)
        mapping: dict[int, str] = {}
        for s, e, k in bh_segs:
            if k not in mapping:
                mapping[k] = f"Собеседник {next_n}"
                chan[mapping[k]] = "bh"
                next_n += 1
            segments.append((s, e, mapping[k]))
        log(f"blackhole: {len(bh_segs)} сегментов, голосов {len(mapping)}")

    if mic_raw is not None:
        # Эхо динамиков: mic-сегмент, больше чем наполовину накрытый речью
        # собеседников, выбрасываем. Доля — по ОБЪЕДИНЕНИЮ их отрезков (они уже без
        # перекрытий, `disjoint`), а не по одному: Nemotron режет реплику на куски,
        # и эхо поверх трёх кусков по 30 % каждый проходило как живая речь. Замер
        # 28.09, встреча 8 минут: по одному отрезку в микрофоне оставалось 69 %
        # речи против 17.5 % у sherpa, по объединению — 17.8 % (№473).
        bh_iv = [(s, e) for s, e, _ in segments]

        def echo_covered(t: tuple[float, float]) -> bool:
            return sum(overlap_frac(t, iv) for iv in bh_iv) > 0.5

        def in_unsupported(s: float, e: float) -> bool:
            return sum(overlap_frac((s, e), iv) for iv in unsupported) > 0.5

        # Карта эха — по СЫРЫМ отрезкам микрофона и только вне отрезков без
        # опоры: там геометрия ещё работает. Отрезок, лежащий больше чем
        # наполовину внутри отрезка без опоры, в карту не идёт — его судьбу
        # решает доказательство, добытое снаружи.
        echo: set[int] = set()
        if unsupported:
            total: dict[int, float] = {}
            removed: dict[int, float] = {}
            for s, e, k in mic_raw:
                if in_unsupported(s, e):
                    continue
                total[k] = total.get(k, 0.0) + (e - s)
                if echo_covered((s, e)):
                    removed[k] = removed.get(k, 0.0) + (e - s)
            echo = owner_voice_rules.echo_voices(total, removed)

        mic_segs = [t for t in mic_raw if not echo_covered((t[0], t[1]))]
        # Без перекрытий — после эхо-фильтра (до него дробление увеличивает
        # утечку эха, №473), до карликов: у Nemotron отрезки микрофона
        # перекрываются, и в комнате один звук шёл в STT дважды под двумя
        # метками (№584, №596). На звонке с владельцем все метки — он, и
        # `paragraphs` склеивает их как раньше; у sherpa перекрытий нет.
        mic_segs = disjoint(mic_segs)
        # Исходный номер голоса — ДО карликов: у голоса-эха, влитого после
        # слияния в чужой кластер, решение о переподписи принимает именно он
        # (карлик эха внутри отрезка без опоры — эхо, а карлик владельца,
        # влитый в голос-эхо, — владелец). Номер берётся по ГРАНИЦАМ отрезка,
        # а не по позиции в списке: после `disjoint` отрезки не пересекаются и
        # длиннее нуля, поэтому пары (start, end) уникальны. `merge_dwarfs`
        # границы не трогает, и перестановка выхода не собьёт соответствие —
        # без опоры на порядок и без `assert` (под `-O` они исчезают).
        orig_by_bounds = {(s, e): k for s, e, k in mic_segs}
        mic_segs = merge_dwarfs(mic_segs, MIC_DWARF_S)

        durs: dict[int, float] = {}
        for s, e, k in mic_segs:
            durs[k] = durs.get(k, 0.0) + (e - s)
        # Владелец — правило живой ленты (№509): в звонке все голоса
        # микрофона, кроме эха. Раньше здесь выбирался один голос по доле
        # (60 % и отрыв 15 пунктов), и звонок, где микрофон разметился на
        # несколько меток, оставался без имени владельца: финал переписывал
        # живое решение на «Собеседник N». Цены — гибрид (коллега у того же
        # микрофона) и остаток эха, не снятый геометрией; описаны в
        # owner_voices и docs/DIARIZATION.md.
        #
        # Эхо здесь отсекает геометрия (пересечения с сегментами
        # системной дорожки убраны выше), а не совпадение номеров
        # голосов: нумерация двух дорожек независима.
        heard = owner_voice_rules.Heard(mic=dict(durs), call=call and bool(bh_segs))
        owners = owner_voice_rules.owner_voices(heard)
        # Имя — из настроек: живая лента подписывает владельца именем из
        # того же ключа, и финальная стенограмма обязана говорить то же
        # самое. Раньше здесь стоял литерал, и после Стопа человек в
        # своей же встрече переименовывался. Пустое имя — «Я», как в
        # хабе захвата (audio.py), а не «владелец»: иначе безымянный
        # переименовывается по-прежнему.
        # Правило одно с живой лентой и захватом — ChannelLabels (D-П2):
        # имя из настроек, пустое — «Я»; имя, совпавшее с нейтральной
        # меткой («Собеседник 2»), подписью быть не может — по метке
        # выбирается дорожка для распознавания, и реплики удалённого
        # собеседника поехали бы из микрофонного аудио (ревью 19.08).
        if not heard.call:
            why = "не назначен (не звонок)"
        elif not owners:
            why = (f"не назначен (речи {sum(durs.values()):.0f} с "
                   f"< {owner_voice_rules.MIN_MIC_SECONDS:.0f})")
        elif not owner_label:
            owners, why = set(), "не назначен (подпись пуста)"
        else:
            why = "все голоса микрофона после эхо-фильтра"
        mapping: dict[int, str] = {}
        base_labels: list[str] = []
        for s, e, k in mic_segs:
            if k not in mapping:
                if k in owners:
                    mapping[k] = owner_label
                else:
                    mapping[k] = f"Собеседник {next_n}"
                    next_n += 1
                chan[mapping[k]] = "mic"
            base_labels.append(mapping[k])

        # Переподпись — вторым проходом ПОСЛЕ базовой: базовые метки и их
        # номера уже разданы, новые продолжают нумерацию за ними. Отрезок
        # становится нейтральным, только если лежит больше чем наполовину
        # внутри отрезка без опоры, его исходный голос доказан эхом вне этих
        # отрезков, а базовая метка — непустой владелец. Один исходный голос —
        # одна метка, где бы он ни звучал внутри отрезков без опоры.
        new_of: dict[int, str] = {}
        resigned_s = 0.0
        owner_left_s = 0.0
        no_bounds: list[tuple[float, float]] = []
        for (s, e, k), base in zip(mic_segs, base_labels):
            # Номер исходного голоса — из словаря по границам. Границ нет —
            # сегодня недостижимо: `merge_dwarfs` границ не меняет. Тогда
            # исходный голос неизвестен, доказательства эха нет, и отрезок
            # сохраняет подпись базы. Правило то же, что у порога доли:
            # исключение действует только при доказанном эхе, а промах оставляет
            # базу.
            k_orig = orig_by_bounds.get((s, e))
            label = base
            if (in_unsupported(s, e) and k_orig in echo and owner_label
                    and base == owner_label):
                if k_orig not in new_of:
                    new_of[k_orig] = f"Собеседник {next_n}"
                    next_n += 1
                    chan[new_of[k_orig]] = "mic"
                    unsupported_labels.add(new_of[k_orig])
                label = new_of[k_orig]
            if in_unsupported(s, e):
                if label == owner_label and owner_label:
                    owner_left_s += e - s
                elif label in unsupported_labels:
                    resigned_s += e - s
                if k_orig is None:
                    no_bounds.append((s, e))
            segments.append((s, e, label))

        log(f"mic: {len(mic_segs)} сегментов, голосов {len(durs)}, "
            f"владелец: {why}")
        if unsupported:
            spans = ", ".join(f"{s:.0f}–{e:.0f}" for s, e in unsupported)
            log(f"без опоры: {len(unsupported)} отрезков ({spans}), "
                f"{sum(e - s for s, e in unsupported):.0f} с; "
                f"эхо-голоса {sorted(echo)}; переподписано {resigned_s:.0f} с, "
                f"владельцу осталось {owner_left_s:.0f} с")
        if no_bounds:
            # Единственная строка о расхождении: сколько отрезков внутри
            # отрезков без опоры не нашло своих границ в базе и потому
            # сохранило базовую метку. Не молчим — иначе такой отрезок
            # выглядел бы как «переподписи не было» (№269).
            log(f"без границ в базе: {len(no_bounds)} отрезков, "
                f"{sum(e - s for s, e in no_bounds):.0f} с — подпись как на базе")
    return segments, chan, unsupported_labels


AFTER_CALL_NOTE = ("Запись шла после конца звонка ({end}): это не часть встречи — в протокол, "
                   "разбор, граф и архив она не идёт. Подписи голосов не проверялись.")
# Строка «Ко-мышления» финала, когда запись после конца звонка вынесена (№733,
# Critical Haiku шага out1): без неё срез тихий — протокол выглядит полным.
# В хвосте заметок, а не в шапке: шапка — речь (`transcript.speech_of`), и
# строка ушла бы в промпт минуток и хеш источника (Critical Sonnet out2, тот же
# класс, что №316 — владелец формата хвоста `transcript.append_note`). Она же —
# признак для минуток, что хвост вынесен ЭТОЙ пересборкой: файл `_после_звонка`
# прошлого прохода переживает отказ разделения.
AFTER_CALL_CUT_PREFIX = channel_trace.AFTER_CALL_CUT_MARK
AFTER_CALL_CUT_NOTE = (AFTER_CALL_CUT_PREFIX + " ({end}–{last}) вынесена в отдельный файл: "
                       "это не часть встречи, в протокол, разбор, граф и архив она не идёт.")


_NOTE_AT = re.compile(r"^> (\d\d):(\d\d) ")


def notes_before(block: str, base, end: float) -> tuple[str, list[str]]:
    """Хвост «Ко-мышления» без мыслей модели позже конца звонка (№733, I4
    выходного круга): демон писал их по живой ленте, где запись после звонка
    ещё внутри. Возвращает хвост и снятые строки — они уходят в файл
    `_после_звонка`, а не пропадают (I3 Sonnet out2: заметка отстаёт от речи,
    и 📌 о прощальной договорённости может лечь минутой позже конца звонка).

    Заметка помечена часами:минутами — той же минуты, что конец звонка,
    остаётся; строка без отметки времени остаётся. След записи
    (`channel_trace.is_trace_line`) — факт о записи, не мысль: остаётся при
    любом времени (M1 DS out2). Многострочная заметка — первая строка с «> »,
    продолжение без него: снимается целиком, сирот не остаётся (M1/M2 out2)."""
    import datetime as dt
    cut = (base + dt.timedelta(seconds=end)).replace(second=0, microsecond=0)
    kept, dropped, skipping = [], [], False
    for line in block.split("\n"):
        if skipping and not line.startswith(("> ", "---", "#")):
            dropped.append(line)              # продолжение, в том числе после пустой строки (M3 out3)
            continue
        skipping = False
        m = _NOTE_AT.match(line)
        if m and not channel_trace.is_trace_line(line):
            at = base.replace(hour=int(m[1]), minute=int(m[2]), second=0, microsecond=0)
            if at < base.replace(second=0, microsecond=0):
                at += dt.timedelta(days=1)       # встреча через полночь
            if at > cut:
                dropped.append(line)
                skipping = True
                continue
        kept.append(line)
    while dropped and not dropped[-1].strip():      # хвостовые пустые строки — разметка блока, не заметка
        kept.append(dropped.pop())
    return "\n".join(kept), dropped


def after_call_path(live: pathlib.Path) -> pathlib.Path:
    """Файл записи после конца звонка рядом со стенограммой (№733)."""
    return live.with_name(live.stem + meeting_stamp.AFTER_CALL_SUFFIX + ".md")


def write_after_call(live: pathlib.Path, stamp: str, end: float | None,
                     lines: list[tuple[float, float, str, str]], fmt,
                     notes: list[str] = ()) -> None:
    """Записать реплики после конца звонка отдельным файлом — стенограмма не
    теряет ни слова, а речь встречи их не содержит. Подписи — метки разметки:
    имена встречи сюда не переносятся, голос из комнаты не должен получить имя
    собеседника. Хвоста нет — прежний файл не трогаем: его могли править.
    `notes` — заметки ко-мышления, снятые со стенограммы `notes_before`.
    `end` есть ровно тогда, когда разделение вынесло хвост, — то же условие,
    что у строки среза в финале: файл и строка не расходятся (Critical out3),
    файл бывает и без реплик (STT пуст). Снятые заметки прошлых проходов
    сохраняются: в новом финале их уже нет (I4 DS out3)."""
    path = after_call_path(live)
    if end is None:
        if path.exists():
            log(f"запись после звонка не выделена, прежний {path.name} оставлен")
        return
    notes = _merged_after_call_notes(path, list(notes))
    body = [f"# После звонка {stamp}", "", AFTER_CALL_NOTE.format(end=fmt(end)), ""]
    prior = _after_call_replies(path) if not lines else ""
    if prior:
        # STT хвоста в этом проходе пуст — реплики прежнего файла (и правки
        # человека в них) не затираются (I2 Sonnet out4); шапка и время конца —
        # этого прохода (Minor 1 Sonnet out5)
        body += [prior, ""]
    for s, e, spk, text in lines:
        span = fmt(s) if fmt(s) == fmt(e) else f"{fmt(s)}–{fmt(e)}"
        body += [f"**{spk}** [{span}]:", text, ""]
    if notes:
        body += [f"## {transcript.NOTES_TITLE} после звонка", *notes, ""]
    text, _ = privacy.scrub_local_paths("\n".join(body).rstrip() + "\n")
    if not _keep_edited_after_call(live, path, text):
        return
    safe_write.write_text(path, text)
    _remember_sha(live, "after_call_sha256", _sha(text))
    replies = f"{len(lines)} реплик" if lines else ("реплики прежнего прохода сохранены" if prior else "0 реплик")
    log(f"после звонка: {replies}, {sum(n.startswith('> ') for n in notes)} заметок → {path.name}")


def _keep_edited_after_call(live: pathlib.Path, path: pathlib.Path, text: str) -> bool:
    """Прежний файл хвоста, если его правил не этот код (хеш не тот, что записан
    в `after_call_sha256`), — байтами в .prev/ (M2 Opus): машинный не копируется,
    иначе третий проход вытеснил бы правку человека (I2 Haiku), не UTF-8 — тоже
    копия (I1 DS). False — копия не сохранилась, файл не перезаписывать."""
    try:
        if not path.exists():
            return True
        old = path.read_bytes()
    except OSError as exc:
        log(f"прежний {path.name} не прочитан ({exc}) — оставлен как есть")
        return False
    try:
        recorded = live_sidecar.valid_sha((live_sidecar.read(live) or {}).get("after_call_sha256"))
    except OSError:                    # сайдкар не читается — хеша нет (I2 DS проверки правок Opus)
        recorded = None
    digest = hashlib.sha256(old).hexdigest()
    if old == text.encode("utf-8") or digest == recorded:
        return True
    try:
        # Занятый слот с другими байтами не затирается: без хеша (легаси, сбой
        # записи) машинный файл неотличим от правки, а в слоте может лежать
        # единственная копия правки (I2 Sonnet = I2 Haiku проверки правок Opus)
        slot = live_sidecar.prev_path(live, path)
        if slot.exists() and slot.read_bytes() != old:
            slot = slot.with_name(f"{slot.name}.{digest[:8]}")
        safe_write.write_bytes(slot, old)
    except OSError as exc:
        log(f"прежний {path.name} не сохранён в .prev/ ({exc}) — оставлен как есть")
        return False
    return True


def _read_after_call(path: pathlib.Path) -> str:
    """Текст прежнего файла `_после_звонка`; нечитаемый — пусто: файл хвоста
    не роняет запись финала (M4 Haiku out5)."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _after_call_replies(path: pathlib.Path) -> str:
    """Реплики прежнего файла `_после_звонка`: без шапки с временем конца и без
    раздела снятых заметок — их пишет `write_after_call` этого прохода."""
    old = _read_after_call(path)
    at = old.find(f"\n## {transcript.NOTES_TITLE} после звонка\n")
    old = old[:at] if at >= 0 else old
    lines = old.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("**"):
            return "\n".join(lines[i:]).rstrip("\n")
    return ""


def _merged_after_call_notes(path: pathlib.Path, notes: list[str]) -> list[str]:
    """Заметки прежнего файла `_после_звонка` и новые снятые — без повторов,
    прежние первыми. Повтор — заметка целиком (строка «> » с продолжением):
    построчно пропадали одинаковые строки продолжения разных заметок (Haiku-5 out4)."""
    head = f"## {transcript.NOTES_TITLE} после звонка"
    old = _read_after_call(path)
    at = old.find("\n" + head + "\n")
    prior = old[at + len(head) + 2:].rstrip("\n").split("\n") if at >= 0 else []
    seen = set(_note_blocks(prior))
    return prior + [ln for b in _note_blocks(notes) if b not in seen for ln in b]


def _note_blocks(lines: list[str]) -> list[tuple[str, ...]]:
    """Строки заметок блоками: строка «> » и её продолжения."""
    blocks: list[list[str]] = []
    for ln in lines:
        if ln.startswith("> ") or not blocks:
            blocks.append([ln])
        else:
            blocks[-1].append(ln)
    return [tuple(b) for b in blocks]


def paragraphs(segments: list[tuple[float, float, str]], gap: float = 2.0) -> list[list]:
    """Склейка соседних кусков одного голоса (зазор < gap) — цельные абзацы.

    Вход сортируется по началу устойчиво: при равном начале отрезок звонка
    остаётся раньше микрофонного, как их вернул `resolve_channel_segments`.
    """
    merged: list[list] = []
    for s, e, spk in sorted(segments, key=lambda t: t[0]):
        if merged and merged[-1][2] == spk and s - merged[-1][1] < gap:
            merged[-1][1] = max(merged[-1][1], e)
        else:
            merged.append([s, e, spk])
    return merged


def _cut_lines(text: str, limit: int) -> str:
    """Первые `limit` знаков, но по границе строки (или слова, если строка
    одна): обрезок слова с заглавной («Лен» от «Ленинградское») стал бы для
    гвардов доверия формой имени «Лена» (GLM I1 по #551)."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    sep = "\n" if "\n" in head else " "
    return head.rsplit(sep, 1)[0] if sep in head else head


def known_first_names(cfg: dict) -> tuple[str, ...]:
    """Первые имена людей графа — для приведения падежей (правило 4
    speaker_names), тем же путём, что у живого опознания в демоне."""
    try:
        root = graphs.graph_dir(cfg)
        people = root / "Люди" if root else None
        if people is None or not people.is_dir():
            return ()
        return tuple(sorted({q.stem.split()[0] for q in people.glob("*.md")
                             if q.stem.strip() and not q.stem.startswith("Собеседник")}))
    except OSError:
        return ()


def _sample_line(spk: str, text: str) -> str:
    """Строка sample для модели и гвардов — «[·] метка: текст»: формат хвоста
    живой стенограммы («] метка:» читают гварды), без номера в скобках —
    номер подталкивал бы модель ключевать ответ им, а не меткой (DS M4 по #551)."""
    return f"[·] {spk}: {text}"


class NamesOutcome(typing.NamedTuple):
    """Итог разбора имён моделью — значением, не bool «ответила ли» (№499).

    `outcome` — ANSWERED (ответ годен, даже если имён в разговоре не звучало),
    SILENT (молчание, не-JSON, исключение) или REJECTED (модель предложила
    `proposed` имён, гварды отвергли все). У двух последних своя плашка в
    шапке: совет «пересобрать» честен только для молчания.
    """
    names: dict[str, str]
    outcome: str
    proposed: int = 0

    # Без аннотации: в теле NamedTuple аннотированное имя — поле кортежа (№477).
    ANSWERED = "answered"
    SILENT = "silent"
    REJECTED = "rejected"


class RebuildSkipped(typing.NamedTuple):
    """Устранимый отказ пересборки — значением с кодом, а не немым None (№500).

    Пересборка не выполнилась по причине, которую снимает повтор: записи ещё
    не готовы, канал записи потерян, сбой посреди прогона. `main()` переносит
    код в статус встречи (`rebuild_skipped`), приложение показывает пометку и
    кнопку «Пересобрать результат». Отказ ложен, как прежний None: `if
    rebuild(...)` по-прежнему видит «не пересобрано». Детерминированный отказ
    (повтор даст то же) остаётся None.
    """
    reason: str

    # Без аннотации: в теле NamedTuple аннотированное имя — поле кортежа (№477).
    RECORDING_NOT_READY = "recording_not_ready"
    CHANNEL_LOST = "channel_lost"      # вернёт гейт потерянного канала (№622 B1)
    FAILED = "failed"

    def __bool__(self) -> bool:
        return False


def _speaker_label_sort_key(label: str) -> tuple[int, int, str]:
    match = re.search(r"\d+", label)
    return (0, int(match.group()), label) if match else (1, 0, label)


def _name_speakers_system(labels: list[str], user_name: str) -> str:
    """Системный промпт для name_speakers без буквальных имён-примеров (№1153)."""
    owner = user_name.strip()
    owner_clause = f" Имя владельца «{owner}» никому из «Собеседник N» не присваивай." if owner else ""
    return (
        f"По стенограмме определи личные имена ТОЛЬКО для меток: {', '.join(labels)}. "
        "Правила: 1) Имя внутри реплики — почти всегда ОБРАЩЕНИЕ к другому "
        "(обращающийся НЕ носит это имя; носитель — тот, кто отвечает следующей репликой). "
        "2) Ставь имя, если человек представился сам ИЛИ в предыдущей реплике к нему обратились по имени и он ответил следующим. "
        f"3) Имя — в именительном падеже.{owner_clause} "
        "4) Обращения («коллеги», «ребята»), должности, названия компаний и междометия именем НЕ являются. "
        "5) Если для метки нет прямого доказательства — верни quote=\"\" и name=\"?\". Не выдумывай имена. "
        "Верни СТРОГО JSON-объект, где ключи — только перечисленные метки, "
        "а значение — {\"quote\": \"фраза самопредставления или обращения к этому говорящему из текста, либо пусто\", \"name\": \"Имя или ?\"}."
    )


def name_speakers(cfg: dict, lines: list[tuple[str, str]],
                  known: tuple[str, ...] = ()) -> NamesOutcome:
    """qwen: «Собеседник N» ↔ имена из разговора; владельца не трогаем.

    Возвращает NamesOutcome: имена и исход. Исход — не педантизм: пустой
    словарь означает и «имён в разговоре не звучало», и «модель молчала, ответ
    не разобрался». 12.08 случилось второе, стенограмма ушла с «Собеседник
    1..5», а прогон записался успешным — та же тихая деградация, которую
    чинили в ночных досье. Различаем: первое нормально, второе стоит показать.
    Ответ, которым нельзя воспользоваться, — тоже не годный ответ: если гварды
    отвергли всё, что предложила модель, плашка «имена не определены» обязана
    остаться (критика DS по #551) — но со своей причиной, не «модель молчала»
    (№499).

    Ответ модели — кандидат, не приговор: каждое имя проходит те же гварды
    доверия, что живое опознание в демоне (speaker_names.trustworthy_name):
    владелец по словам `user_name`, а не по полной строке («Игорь» против
    «Игорь Ветров»); имя, которого в разговоре не слышно, — выдумано;
    имя только в собственных репликах метки без представления — обращение
    к другому. До аудита зон 12.09 (зона 1) пересборка верила модели почти
    на слово — и цена ошибки здесь та же: метка переписывается по всей
    стенограмме, минутки и граф наследуют её молча.
    """
    import llm
    user_name = str((cfg.get("sufler") or {}).get("user_name") or "")
    # Формат хвоста живой стенограммы — «[…] метка: текст»: его читают
    # гварды доверия («] метка:» — реплика самой метки). Времени у строк
    # пересборки тут нет, в скобках — номер реплики.
    sample = _cut_lines("\n".join(_sample_line(spk, text) for spk, text in lines if text), 7000)
    labels = sorted(
        {s for s in re.findall(r"^\[·\] ([^:\n]+):", sample, re.M) if s.startswith("Собеседник")},
        key=_speaker_label_sort_key,
    )
    if not labels:
        return NamesOutcome({}, NamesOutcome.ANSWERED, 0)
    labels_set = set(labels)
    # Уступка живой встрече — с потолком: очередь пересборок (rebuild.lock)
    # уже взята, бесконечное ожидание парковало бы её на всю чужую встречу
    # (тот же потолок, что у минуток).
    _yield_to_live("имена", cap=600)
    try:
        raw = llm.LLM(cfg).complete(
            sample,
            system=_name_speakers_system(labels, user_name),
            model=cfg["llm"]["model"], json_format=True, think=False,
            num_ctx=8192, timeout=240)
        # Ответ разбираем терпимо к прозе и ```-заборам: сборка сервера без
        # грамматики отвечает текстом, и объект в нём ещё надо найти.
        data = llm.parse_json_block(raw)
        if data is None:
            log("имена: не удалось ("
                + (f"модель ответила не-JSON ({len(raw)} знаков)" if raw
                   else "пустой ответ") + ")")
            return NamesOutcome({}, NamesOutcome.SILENT)
    except Exception as e:  # noqa: BLE001
        log(f"имена: не удалось ({e})")
        return NamesOutcome({}, NamesOutcome.SILENT)
    names: dict[str, str] = {}
    proposed = 0
    for k, v in data.items():   # parse_json_block отдаёт только объект или None — None уже выше
        if not (isinstance(k, str) and k in labels_set):
            continue
        raw_name = v.get("name") if isinstance(v, dict) else v
        if not isinstance(raw_name, str) or raw_name.strip() in ("", "?"):
            continue
        verdict = speaker_names.judge_name(raw_name, sample=sample, label=k, owner_name=user_name,
                                           known=known)
        if verdict.name:
            proposed += 1
            names[k] = verdict.name
        elif speaker_names.is_refusal(verdict):
            # какое правило отказало — в журнал; шапка остаётся общей (№502). «NONE» —
            # ответ «имени нет», не предложенное имя: плашку «отвергнуты» не зовёт
            proposed += 1
            log(f"имена: {speaker_names.refusal_line(k, verdict)}")
    # Годный ответ — объект, и хоть чем-то из него можно воспользоваться (массив
    # или строка под json_format — тот же мусор, что молчание, GLM M1 по #551:
    # parse_json_block отдаёт на них None, и это молчание выше). Всё предложенное
    # отвергнуто — отдельный исход со своей плашкой (№499). Владелец определён
    # каналом и в ответе не ждётся.
    if proposed and not names:
        log(f"имена: модель предложила {proposed}, гварды отвергли все — плашка «имена не определены» с этой причиной")
        return NamesOutcome({}, NamesOutcome.REJECTED, proposed)
    return NamesOutcome(names, NamesOutcome.ANSWERED, proposed)


def live_meta(live: pathlib.Path) -> dict:
    """Данные живой сессии рядом со стенограммой: число голосов и опознанные имена.

    Пишет демон при завершении встречи (<стенограмма>.live.json). Нет файла —
    работаем как раньше: авто-кластеризация и определение имён по репликам.
    """
    try:
        p = live_meta_path(live)
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
    except Exception as e:  # noqa: BLE001 — подсказка не обязательна
        log(f"live.json не прочитан: {e}")
    return {}


def live_meta_path(live: pathlib.Path) -> pathlib.Path:
    """Где лежит live.json этой встречи — единый резолвер live_sidecar:
    свой файл, иначе единственный сайдкар минуты (наследие до 0.69.1),
    неоднозначно — путь под своим именем (его нет → мета пустая, имена
    соседки не подставляются; GLM advisory r2 по #489)."""
    p = live_sidecar.sidecar_for(live)
    return p if p is not None else live.with_name(live.name + ".live.json")


def live_session_names(meta: dict) -> dict[str, str]:
    """Имена живой сессии из live.json — с санитайзом формы.

    live.json может быть битым или правленным руками («names»: список, число
    вместо имени): без фильтра исключение вылетало бы ПОСЛЕ write_final и
    хоронило перештамповку, а прогон записывался как «пересборка не удалась»
    при живой стенограмме (DS r2 M1 / GLM r2 M3 по #464).
    """
    d = meta.get("names")
    if not isinstance(d, dict):
        return {}
    return {k: v.strip() for k, v in d.items()
            if isinstance(k, str) and isinstance(v, str) and v.strip()}


#: Сколько голосов живой сессии пересборка вообще готова принять за правду:
#: больше — правленый руками или битый сайдкар, числу не верим.
MAX_LIVE_SPEAKERS = 60
#: Подсказка числа голосов кластеризатору: вне этого диапазона — авто-режим.
HINT_RANGE = (2, 12)
#: Микрофону подсказка идёт с этого числа: на двоих авто справляется, а
#: монолог, раздробленный живым трекером на 2 метки, не режем (№559).
MIC_HINT_MIN = 3


def speakers_count(meta: dict, key: str = "speakers") -> int | None:
    """Сколько голосов слышала живая сессия (`speakers` в live.json) — с санитайзом
    формы, как у live_session_names: целое (bool — нет, float — только целый) от
    1 до MAX_LIVE_SPEAKERS, иначе None. Строка из правленого руками сайдкара —
    тоже None: `int(...)` на мусоре ронял бы всю пересборку (№559). `key` —
    какой счёт: все голоса или только микрофона (`speakers_mic`)."""
    v = meta.get(key) if isinstance(meta, dict) else None
    if isinstance(v, bool):
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    if not isinstance(v, int) or not 1 <= v <= MAX_LIVE_SPEAKERS:
        return None
    return v


def speakers_hint(meta: dict, key: str = "speakers") -> int | None:
    """Число голосов для кластеризатора: speakers_count в HINT_RANGE, иначе None."""
    n = speakers_count(meta, key)
    return n if n is not None and HINT_RANGE[0] <= n <= HINT_RANGE[1] else None


def channel_count_key(meta: dict, key: str) -> str:
    """Какой счёт голосов читать для канала: свой (`speakers_mic`), если сайдкар его
    несёт, иначе общий `speakers` (сайдкары до №573). С квотой мест
    микрофона общий счёт на звонке доходит до 16 и выпадает из HINT_RANGE, поэтому
    у каждого канала свой. Решает присутствие ключа, а не его истинность: ключ с
    нулём или мусором — счёта канала нет, авто-режим."""
    return key if isinstance(meta, dict) and key in meta else "speakers"


def call_hint(meta: dict) -> int | None:
    """Подсказка числа голосов каналу собеседников — как до №573: общий счёт живой
    сессии, но не выше мест одного канала трекера. До квоты микрофона общий счёт сам
    не превышал LIVE_MAX_SPEAKERS; теперь доходит до двух таких, и без потолка
    большой звонок выпадал бы из HINT_RANGE. На сумме ≤ LIVE_MAX_SPEAKERS — бит в бит
    прежнее число. Подсказка счётом `speakers_call` меняла бы итог каждого звонка
    (один на один: 1 вместо 2, авто-режим) — только с замером DER пересборки (№572,
    финальный Opus по №573)."""
    n = speakers_count(meta)
    if n is None:
        return None
    return speakers_hint({"speakers": min(n, LIVE_MAX_SPEAKERS)})


def mic_count(meta: dict) -> int | None:
    """Сколько голосов живая сессия слышала в микрофоне (`speakers_mic`) — для
    подсказки микрофону и вердикта слитой метки."""
    return speakers_count(meta, channel_count_key(meta, "speakers_mic"))


def mic_hint(meta: dict, call_silent: bool) -> int | None:
    """Подсказка числа голосов микрофону: только когда канал собеседников молчит
    (очная встреча, машина без системного звука) и живых голосов не меньше
    MIC_HINT_MIN. Счёт — голоса микрофона (`speakers_mic`); сайдкар без него —
    общий, как было."""
    n = speakers_hint(meta, channel_count_key(meta, "speakers_mic"))
    return n if call_silent and n is not None and n >= MIC_HINT_MIN else None


#: Запись канала собеседников короче этой доли микрофона — канал умер посреди
#: встречи, и его тишина ничего не говорит о комнате (вход №565, r3).
ROOM_MIN_CALL_SHARE = 0.8


def mic_plan(meta: dict, call_silent: bool, call_s: float | None,
             mic_s: float) -> tuple[int | None, float | None]:
    """Как размечать микрофон: (подсказка числа голосов, запрет склейки).

    Сегодняшняя ячейка подсказки (`mic_hint`) делится надвое по положительному
    факту. Запись канала собеседников есть, размечена пустой и идёт почти всю
    встречу (`call_s` — её длина, None — записи нет) — это комната: микрофон
    идёт в авто со склейкой под запретом (`diarize.VETO_BELOW`), без подсказки.
    Подсказку даёт живой трекер, который упирается в 8 мест и сливает людей, а
    число кластеров sherpa решает внутри себя, куда запрет не достаёт: на очной
    29.09 подсказка дала 3 метки, запрет — 4 (№565). Записи канала нет вовсе
    (машина без системного звука, стрим не открылся) — различить комнату и звонок
    в наушниках нечем, подсказка как была (№559). Вне ячейки подсказки — авто без
    запрета, как было: монолог при живых < 3 запрет раскалывал бы.
    """
    hint = mic_hint(meta, call_silent)
    if hint is None:
        return None, None
    if call_s is not None and call_s >= ROOM_MIN_CALL_SHARE * mic_s:
        return None, VETO_BELOW
    return hint, None


def mic_sherpa(mic: np.ndarray, sr: int, plan: tuple[int | None, float | None],
               silence: str) -> list[tuple[float, float, int]] | None:
    """Разметка микрофона sherpa по плану `mic_plan` — (подсказка, запрет).

    Очная встреча: в микрофоне вся комната, а одиночная связь авто-режима
    сцепляет разных людей в один голос (29.09: 30 кластеров → 1). Запись канала
    собеседников есть и молчит — комната: авто со склейкой под запретом (№565).
    Записи нет — число живой сессии верхней границей, со склейкой осколков после
    (№559). `silence` — словами, почему канал собеседников молчит, для журнала.
    """
    hint, veto = plan
    if veto is not None:
        log(f"mic: комната ({silence}), авто-разметка, склейка с запретом пар ниже {veto}")
        return diarize_channel(mic, sr, veto=veto)
    if hint is not None:
        log(f"mic: подсказка голосов {hint} ({silence}), склейка осколков после")
        segs = diarize_channel(mic, sr, num_speakers=hint, merge_shards=True)
        if not segs:
            log("mic: разметка с подсказкой ничего не дала — повторяю без подсказки")
            _yield_to_live("разметка голосов микрофона", cap=600)
            segs = diarize_channel(mic, sr)
        return segs
    return diarize_channel(mic, sr)


def collapsed_mic_labels(chan: dict[str, str], live_count: int | None,
                         call_silent: bool) -> set[str]:
    """Нейтральная метка микрофона, в которую разметка свела всех, — когда её
    одну не отличить от слияния людей: звонка нет, нейтральная метка микрофона
    ровно одна, а живая сессия слышала не меньше MIC_HINT_MIN голосов. Имя
    одного живого участника на такой метке — ложь о всех остальных (встреча
    29.09: 93 реплики шестерых под одним именем), поэтому ей не дают имени ни
    перенос по времени, ни модель. Две и больше меток — не слияние: очная
    встреча на двоих с живым трекером, насчитавшим шесть, остаётся с именами.
    Живой счёт выше HINT_RANGE — тот, которому не верит и подсказка: вердикт
    по нему не выносим (выход r1, Sonnet I2). Монолог при раздробленном живом
    трекере тоже даёт одну метку — цена ложного срабатывания: имя вписать
    руками, плашка говорит факт, а не «слились»."""
    if (not call_silent or live_count is None
            or not MIC_HINT_MIN <= live_count <= HINT_RANGE[1]):
        return set()
    neutral = {lbl for lbl, c in chan.items()
               if c == "mic" and channel_labels.is_neutral_label(lbl)}
    return neutral if len(neutral) == 1 else set()


def minutes_names(meta: dict) -> dict[str, str]:
    """Имена для перештамповки минуток — по тому, ЧЬЕЙ нумерацией они написаны.

    Минутки живой сессии (черновик демона, «Протокол» по кнопке) написаны
    метками живой сессии — к ним подходят имена из live.json. Минутки,
    собранные прошлой пересборкой из финальной стенограммы (в сайдкаре лежит
    `minutes_source_sha256`), написаны нумерацией пересборки: имена там уже
    стоят в тексте, а оставшиеся «Собеседник N» — другие люди, чем
    одноимённые метки живой сессии. Штамповать их именами live.json значило
    бы приклеить имя не тому (аудит зон 12.09, зона 1) — остаются нейтральные.
    Мусор вместо хеша не считается признаком пересборки: прежнее поведение.
    Признак — хеш, а не отдельная отметка (критика DS по #551): отметка писалась
    бы тем же best-effort сайдкаром и падала бы вместе с ним; отказ записи
    _finish объявляет вслух, а не тихо.
    """
    if not isinstance(meta, dict):
        return {}
    if live_sidecar.valid_sha(meta.get("minutes_source_sha256")):
        return {}
    return live_session_names(meta)


def names_by_time(live_text: str, base, segments: list[tuple[float, float, str]],
                  allowed: set[str], exclude: typing.AbstractSet[str] = frozenset()) -> dict[str, str]:
    """Переносит имена из живой стенограммы на метки пересборки ПО ВРЕМЕНИ.

    Метки живой сессии и пересборки — разные кластеризации, поэтому переносить
    «Собеседник 1» → «Собеседник 1» нельзя (приклеит имя не тому). Сопоставляем
    по пересечению интервалов: у какой метки больше всего совпадений по времени
    с репликами живого «Алексея» — та и Алексей. Имя достаётся одной метке.
    `exclude` — метки, которым имени не дают вовсе (collapsed_mic_labels).
    """
    import datetime as _dt
    spans: list[tuple[float, float, str]] = []
    for m in re.finditer(r"^\*\*(.+?)\*\* \[(\d{2}:\d{2})(?:–(\d{2}:\d{2}))?\]:", live_text, re.M):
        spk, t1, t2 = m.group(1).strip(), m.group(2), m.group(3)
        # только имена, которые демон РЕАЛЬНО опознал за встречу (allowed из
        # live.json). Иначе в имена попадают служебные потоки, пишущие в тот же
        # файл под своей меткой (21.07: «Темы» — 27 блоков наравне со спикерами)
        if spk not in allowed:
            continue
        def _sec(hhmm: str) -> float:
            h, mi = (int(x) for x in hhmm.split(":"))
            d = _dt.datetime.combine(base.date(), _dt.time(h, mi))
            if d < base - _dt.timedelta(hours=12):
                d += _dt.timedelta(days=1)  # встреча через полночь
            return (d - base).total_seconds()
        s = _sec(t1)
        e = _sec(t2) + 60 if t2 else s + 60  # у живых блоков точность до минуты
        spans.append((s, e, spk))
    if not spans:
        return {}
    score: dict[str, dict[str, float]] = {}
    for s, e, spk in segments:
        # Метка владельца («Я» или имя из настроек) в скоринг не входит:
        # владелец говорит больше всех, и живое имя, звучавшее во время его
        # реплик (обращение к нему же), уходило бы ЕГО метке — а строка
        # `spk = names.get(spk, spk)` дальше переименовала бы абзацы
        # владельца в чужое имя в финальной стенограмме (№147, класс
        # Critical DS по #464). Владелец уже подписан каналом; живые имена —
        # только нейтральным меткам пересборки.
        if (not channel_labels.is_neutral_label(spk) or spk == channel_labels.NEUTRAL_OTHER
                or spk in exclude):
            continue   # владельца, голую канальную метку и слитую метку не скорим
        for ls, le, name in spans:
            ov = min(e, le) - max(s, ls)
            if ov > 0:
                score.setdefault(spk, {})[name] = score.setdefault(spk, {}).get(name, 0.0) + ov
    # жадно: сначала самые уверенные пары, каждое имя — только одной метке
    pairs = sorted(((v, lbl, nm) for lbl, d in score.items() for nm, v in d.items()),
                   reverse=True)
    out: dict[str, str] = {}
    used: set[str] = set()
    for _v, lbl, nm in pairs:
        if lbl not in out and nm not in used:
            out[lbl] = nm
            used.add(nm)
    return out


def _channel_lost(channel: str, seconds: float, note: str) -> RebuildSkipped:
    """Отмена пересборки: канал длиннее MIN_DIARIZE_S движок не разметил (№622 B1).

    Одна строка журнала на оба канала: причина, канал, длина записи и причина
    отката движка, если откат был. Живая стенограмма остаётся, `write_final` не
    зовётся; повтор пересборки может разметить канал, поэтому отказ устранимый.
    """
    log(f"{CHANNEL_LOST_REASON}: {channel}, {seconds:.0f} с записи"
        + (f"; откат движка: {note}" if note else ""))
    return RebuildSkipped(RebuildSkipped.CHANNEL_LOST)


def rebuild(live: pathlib.Path, cfg: dict) -> pathlib.Path | RebuildSkipped | None:
    """Пересобрать стенограмму встречи по записям каналов.

    Исходы:
    - `Path` — финал или правленая стенограмма;
    - `RebuildSkipped` — устранимый отказ (записи не готовы, длинный канал не
      размечен), повтор его снимет;
    - `None` — детерминированный отказ, повтор даст то же.
    """
    # Штамп берём целиком: демон называет записи ИМЕНЕМ СТЕНОГРАММЫ (daemon
    # передаёт tr.stamp в AudioHub), поэтому любая обрезка здесь означает
    # поиск файла, которого не существует. Срез [:15] отбрасывал секунды и с
    # 28.07 не находил ни одной записи — ни одна встреча не пересобиралась.
    # stamp_of отделяет главный файл (в т.ч. уже с темой — так приходит retry
    # из приложения) от производных: пересборка по «_разбор.md» перезаписала
    # бы стенограмму разбором.
    stamp = meeting_stamp.stamp_of(live.stem)
    if stamp is None:
        return None
    meta = live_meta(live)
    # Стенограмму правили руками после последней пересборки (хеш, снятый
    # write_final, не совпал): STT заново затёр бы правки в .prev, а минутки
    # собрались бы по машинному тексту (№131). Правленый финал — канон:
    # заново только производное. Без хеша (старые встречи, первая
    # пересборка живого черновика) — как прежде, распознаём.
    edited = human_edited_transcript(live, meta)
    if edited is not None:
        # тем же источником (речь + оговорка), что писатель паспорта: сравнение
        # с голой речью после появления оговорки не совпадало никогда (№317)
        if (meeting_source.of(live, edited).matches((meta or {}).get("minutes_source_sha256"))
                and meeting_source.of(live, edited).bookmarks_match((meta or {}).get("minutes_bookmarks_sha256"))):
            log("стенограмма правлена руками, минутки уже собраны по этому тексту — "
                "ничего не меняю")
            return live
        log("стенограмма правлена руками после пересборки — STT пропущен, "
            "минутки пересобираю по правленому тексту")
        _finish(live, edited, meta, cfg)
        return live
    sr_cfg = int(cfg["audio"]["samplerate"])
    rec_dir = _root() / (cfg.get("log", {}) or {}).get("recordings_dir", "recordings")
    if os.environ.get("SUFLER_RECORDINGS_DIR"):
        rec_dir = pathlib.Path(os.environ["SUFLER_RECORDINGS_DIR"])

    # Retry знает минутное имя с темой, записи — посекундный штамп демона.
    # Точный штамп — из сайдкара (демон пишет его при стопе, накат темы —
    # при переименовании); без него разрешаем по минуте один раз сразу для
    # обоих каналов, и единственный кандидат с собственной стенограммой —
    # соседка, а не мы (№164). Кандидаты не совпали — не берём ни один
    # вместо склейки двух разных встреч.
    exact = live_sidecar.exact_stamp(live)
    if exact:
        log(f"штамп записей из сайдкара: {exact}")
    recording_stamp = meeting_stamp.resolve_stamp(rec_dir, stamp, exact=exact, tdir=live.parent)
    if exact is None and recording_stamp == stamp and meeting_stamp.minute_of(stamp) == stamp \
            and not any(meeting_stamp.recording_path(rec_dir, stamp, lab, ext).exists()
                        for lab in meeting_stamp.RECORDING_LABELS for ext in meeting_stamp.RECORDING_EXTS):
        # Отказ по минуте — событие, а не тишина (DS r1 по #492): дальше
        # ожидание под минутным именем, и «записей нет» без этой строки
        # выглядело бы как отсутствие записей, а не как отвод чужих. Запись,
        # названная самой минутой (демон до 28.07), — не отказ (DS r2 M3).
        log("точного штампа нет, запись по минуте однозначно не разрешена "
            "(нет кандидатов, две встречи в минуту или у кандидата своя стенограмма)")
        # Ждать нечего: под минутным именем записи нет и не появится (демон с
        # 28.07 пишет посекундно), посекундные кандидаты отведены — 2×45 с
        # ожидания были бы пустыми (GLM M5 по main 05.09)
        log("записей нет — оставляю живую стенограмму")
        return None
    # Под минутой нет ни одного файла канала — ждать нечего ни при точном
    # штампе (записи сметены ретеншном, импорт без записей), ни при
    # секундном: 2×45 с под rebuild.lock были пустыми (аудит GLM/DS 05.09).
    # У живой встречи .pcm/.wav.part под минутой уже лежит — её не задеваем.
    if not rec_dir.is_dir() or not meeting_stamp.recordings_under_minute(
            rec_dir, meeting_stamp.minute_of(recording_stamp)):
        log("записей нет — оставляю живую стенограмму")
        return None
    base = meeting_stamp.started_at(recording_stamp)
    if base is None:
        return None

    # Столбим записи свежим mtime. Ретеншн щадит только штампы, о которых
    # знает демон (_recover_orphans на его старте), а сюда приходит и retry из
    # приложения — по встрече любого возраста: «позавчерашняя ошибка так же…».
    # Пока мы ждём канал (до 45 с на каждый), демон новой встречи успевает
    # провести чистку — и запись старше record_keep_days исчезает из-под ног:
    # тот же исход, что у P0-1, только через другой вход. Канала связи с
    # демоном у нас нет, а возраст файла — ровно тот язык, на котором ретеншн
    # принимает решения; touch честно продлевает жизнь на keep_days от старта
    # пересборки. Тот же обход отвечает, есть ли под СВОИМ штампом хоть
    # один файл канала: под минутой бывают файлы соседки, а свои смёл ретеншн
    # — тогда ждать нечего, повтор даст то же, и 2×45 с под rebuild.lock были
    # бы пустыми (Sonnet M1, DS M3 выходных кругов №500). Ошибка листинга —
    # «есть»: не знаем — ждём, как recordings_under_minute.
    own = False
    for _label in meeting_stamp.RECORDING_LABELS:
        for _ext in meeting_stamp.RECORDING_EXTS:
            _p = meeting_stamp.recording_path(rec_dir, recording_stamp, _label, _ext)
            try:
                if _p.exists():
                    own = True
                    os.utime(_p)
            except OSError:
                own = True    # не продлили — ретеншн решит по старому mtime
    if not own:
        log("записей нет — оставляю живую стенограмму")
        return None

    got = {lbl: wait_recording(rec_dir, recording_stamp, lbl, sr_cfg) for lbl in ("mic", "blackhole")}
    # Решение о канале — после ОБОИХ ожиданий: пока ждали второй, писатель мог
    # опубликовать .wav первого (out1 DS I1). Перепроверяем только «не готов»:
    # None — на сроке не было .pcm (а значит и .wav не будет) или .pcm пуст.
    for lbl, g in got.items():
        wav = meeting_stamp.recording_path(rec_dir, recording_stamp, lbl, "wav")
        if isinstance(g, str) and wav.exists():
            got[lbl] = wav
    refusals = {lbl: g for lbl, g in got.items() if isinstance(g, str)}
    if file_locks.NO_FLOCK in refusals.values():
        # Том без flock: .wav писателя не пришёл за весь срок, а сами мы живого
        # писателя от убитого не отличим — отказ детерминированный, без кнопки
        # «Пересобрать» (out1 Sonnet I1): после краха она не сработала бы никогда.
        log("том записей без flock — запись не трогаю, оставляю живую стенограмму; "
            "восстановление только вручную")
        return None
    # Канал с .pcm под своим штампом, но без .wav — не «канала не было», а «не
    # готов»: финал из одного канала вытеснил бы живую стенограмму, где были
    # оба (№728, in2 DS C2). Повтор после финализации соберёт оба.
    if not refusals and all(
            g is None and _no_sound(meeting_stamp.recording_path(rec_dir, recording_stamp, lbl, "pcm"))
            for lbl, g in got.items()):
        # Звука ни в одном канале нет: .pcm пусты (писатель убит до первого
        # блока) или убраны писателем как мусор короче 5 с — повтор этого не
        # изменит, без кода и кнопки (out2 DS M4, out3 DS I1).
        log("записи каналов пусты или убраны — оставляю живую стенограмму")
        return None
    if refusals or all(g is None for g in got.values()):
        log(f"записи не готовы ({', '.join(refusals) or 'нет ни одной'}) — оставляю живую стенограмму")
        return RebuildSkipped(RebuildSkipped.RECORDING_NOT_READY)
    mic_p, bh_p = got["mic"], got["blackhole"]

    # Сырые сегменты каналов: None — канал не размечали (записи нет или она
    # не длиннее MIN_DIARIZE_S; сбой разметки длинного канала отменяет
    # пересборку ниже), [] — размечали, речи не нашли. Разметку по голосам и
    # эхо решает resolve_channel_segments; здесь — только звук и движок.
    bh_raw: list[tuple[float, float, int]] | None = None
    mic_raw: list[tuple[float, float, int]] | None = None
    bh_dwarf_s = BH_DWARF_S
    engine_note = ""               # почему голоса собеседников размечены запасным движком
    mic_engine_note = ""           # почему микрофон размечен запасным движком
    mic_engine = "sherpa"          # кто разметил микрофон — для строки журнала комнаты
    bh_by_nemotron = False         # канал собеседников разметил Nemotron, а не откат
    call_s: float | None = None    # длина записи канала собеседников — для признака комнаты
    gate_call = False              # порог речи гейта в окне — признак звонка (№586)
    bh_long = False                # канал собеседников размечается — его None уже сбой
    mic_long = False               # то же для микрофона
    if bh_p is not None:
        bh, sr = load_wav(bh_p)
        bh_sr = sr                    # частота канала собеседников — mic ниже перезапишет sr
        call_s = len(bh) / sr
        chunk_s, overlap_s, vad_db = speech_gate.settings(cfg["audio"])
        gate = speech_gate.build_gate(cfg["audio"], sr=sr)
        gate_call = owner_voice_rules.call_from_gate(
            speech_gate.speech_starts(bh, sr, chunk_s, overlap_s, vad_db, gate=gate),
            speech_gate.step_seconds(chunk_s, overlap_s))
        bh_long = len(bh) > sr * MIN_DIARIZE_S
        if bh_long:
            # Уступка встрече — перед каждой тяжёлой разметкой, а не только на
            # входе в очередь: пересборка, простоявшая за соседней, о начавшейся
            # встрече не знает, а разметка канала — минуты работы (№508).
            _yield_to_live("разметка голосов собеседников", cap=600)
            bh_raw, engine_note = call_channel_engine(cfg, bh_p, len(bh) / sr,
                                                      gate_call=gate_call)
            if bh_raw is not None:
                bh_dwarf_s = NEMOTRON_BH_DWARF_S
                bh_by_nemotron = True
            else:
                if engine_note:
                    # отказ Nemotron мог съесть его потолок — минуты, за которые
                    # началась встреча: уступка перед sherpa свежая (выход №509)
                    _yield_to_live("разметка голосов собеседников", cap=600)
                # сколько голосов слышала живая сессия — жёсткая подсказка кластеризации;
                # без неё авто-режим дробит голоса на осколки (14 «людей» вместо 8)
                bh_raw = diarize_channel(bh, sr, num_speakers=call_hint(meta) or -1)
    if bh_long and bh_raw is None:
        # Длинный канал, который движок не разметил, — сбой, а не тишина: финал
        # по одному микрофону потерял бы собеседников живой стенограммы. Микрофон
        # не размечаем — на часе записи это минуты sherpa впустую (№622 B1).
        return _channel_lost("канал собеседников", len(bh) / sr, engine_note)
    # Канал собеседников молчит: записи нет или она размечена пустой. Запись
    # не длиннее MIN_DIARIZE_S (None) — не тишина: звонок мог быть, число
    # живых голосов считает его собеседников, а эхо-фильтру микрофона не по чему
    # резать (выход r1 №559, обе головы). Одно значение на подсказку микрофону
    # и на вердикт слияния ниже — два места не расходятся. Отрезки без порога
    # гейта — тоже комната: тот же признак звонка, что у подписи владельца
    # (выход №586, обе головы), иначе короткий звук в динамиках очной уводил
    # микрофон из ветки комнаты.
    call_silent = bh_p is None or bh_raw == [] or (bh_raw is not None and not gate_call)
    silence = ("канала собеседников нет" if bh_p is None
               else "канал собеседников размечен пустым" if bh_raw == []
               else "в канале собеседников нет порога звонка")
    if mic_p is not None:
        mic, sr = load_wav(mic_p)
        mic_long = len(mic) > sr * MIN_DIARIZE_S
        if mic_long:
            _yield_to_live("разметка голосов микрофона", cap=600)
            # Канал собеседников разметил Nemotron — микрофон тоже Nemotron.
            # Звонок (№509) — тот же, что у подписи владельца: порог гейта И
            # отрезки собеседников; все метки микрофона станут владельцем, и
            # нужны только отрезки. Комната (№596) — слоты Nemotron и есть
            # люди. Без записи канала пробуем выбранный Nemotron с проверками
            # комнаты: это не доказательство очной встречи, поэтому имена
            # остаются нейтральными. После отказа на канале повторно движок
            # не зовём: второй отказ стоил бы ещё одного потолка ожидания.
            mic_thin = False   # Nemotron звонка ответил, но речи меньше пола
            mic_only_nemotron = (bh_p is None and
                diarize_nemotron.normalize_engine_key(
                    (cfg.get("sufler") or {}).get("diarize_backend")) == "nemotron")
            if bh_by_nemotron or mic_only_nemotron:
                if call_silent:
                    mic_raw, mic_engine_note = room_mic_engine(
                        cfg, mic_p, len(mic) / sr, mic_count(meta))
                else:
                    mic_raw, mic_engine_note, mic_thin = mic_channel_engine(
                        cfg, mic_p, len(mic) / sr)
                if mic_raw is None:
                    # отказ мог съесть потолок движка — уступка перед sherpa свежая
                    _yield_to_live("разметка голосов микрофона", cap=600)
                else:
                    mic_engine = "Nemotron"
            if mic_raw is None:
                mic_raw = mic_sherpa(mic, sr, mic_plan(meta, call_silent, call_s, len(mic) / sr),
                                     silence)
                if mic_thin and not mic_raw:
                    # Nemotron слышал почти тишину, sherpa упала или речи не
                    # нашла: ответ движка есть, и он «речи почти нет» — микрофон
                    # размечен пустым, финал по каналу собеседников, как до
                    # гейта. В комнате отрезки микрофона — вся стенограмма, там
                    # сбой sherpa — гейт (№622 B1). Строка — на оба исхода sherpa:
                    # владелец пропал из финала, журнал говорит почему (выход r1, DS).
                    log("mic: Nemotron услышал почти тишину, sherpa "
                        + ("не разметила" if mic_raw is None else "речи не нашла")
                        + " — микрофон размечен пустым")
                    mic_raw = []
                if mic_raw == []:
                    # шапка не говорит «разметил sherpa», когда речи не нашёл никто;
                    # при None причина отката нужна строке гейта ниже
                    mic_engine_note = ""
        if mic_long and mic_raw is None:
            # Длинный микрофон не размечен — сбой, а не тишина: финал по одному
            # каналу собеседников потерял бы все реплики владельца (№622 B1).
            return _channel_lost("микрофон", len(mic) / sr, mic_engine_note)
    # Отрезки без опоры: канал собеседников молчит нулями или кончился раньше
    # микрофона — эхо-фильтру в них не с чем сверять. Нули и длины считаются по
    # частоте СВОИХ записей: канала собеседников — `bh_sr`, микрофона — `sr`
    # (частота канала собеседников была перезаписана при загрузке микрофона).
    # Только когда загружены оба канала; нет записи — нет и отрезков. Подпись
    # ими пользуется, только когда микрофон разметил Nemotron: авто-режим sherpa
    # в звонке может слить владельца с эхом в один кластер, замеров нет — тогда
    # подпись как на базе, а в журнале строка. И только в звонке: без `gate_call`
    # базовая метка — не владелец, переподписи не бывает, а строка о молчащем
    # всю встречу канале на каждой очной выглядела бы как сбой (№269).
    unsupported: list[tuple[float, float]] = []
    channel_doubt = ""             # почему не верить концу звонка по каналу (№733)
    if bh_p is not None and mic_p is not None:
        runs = speech_gate.zero_runs(bh, bh_sr, 10.0)
        log(f"нули канала собеседников: серий ≥ 10 с — {len(runs)}, "
            f"самая длинная {max((e - s for s, e in runs), default=0.0):.0f} с")
        if gate_call:
            unsupported = owner_voice_rules.unsupported_spans(
                runs, len(bh) / bh_sr, len(mic) / sr)
            if unsupported and mic_engine != "Nemotron":
                spans = ", ".join(f"{s:.0f}–{e:.0f}" for s, e in unsupported)
                log(f"отрезки без опоры: {spans} — микрофон размечен sherpa, "
                    f"подпись как на базе")
                unsupported = []
                channel_doubt = "отрезки без опоры, микрофон размечен не Nemotron"
    # Подпись владельца читается из настроек, только когда микрофон размечен
    # (длинный неразмеченный до сюда не доходит): без микрофона пересборка
    # конфиг здесь не читала и не читает.
    owner_label = (channel_labels.ChannelLabels.from_config(cfg).mic_signed
                   if mic_raw is not None else "")
    segments, chan, unsupported_labels = resolve_channel_segments(
        bh_raw, mic_raw, owner_label=owner_label,
        call=gate_call, bh_dwarf_s=bh_dwarf_s, unsupported=unsupported)
    if not segments:
        log("сегментов не нашлось — оставляю живую стенограмму")
        return None
    live_count = mic_count(meta)
    if call_silent and mic_raw is not None:
        log(f"mic комнаты: разметил {mic_engine}, меток "
            f"{sum(1 for c in chan.values() if c == 'mic')}, живой счёт {live_count}")
    collapsed = collapsed_mic_labels(chan, live_count, call_silent)
    if collapsed:
        log(f"⚠️ разметка микрофона свела всех в одну метку при живых голосах {live_count} "
            f"({silence}) — имена ей не переносятся и модели не отдаются")
    # Запись после конца звонка (№733) — отдельно от встречи и до абзацев:
    # `paragraphs` иначе слил бы прощание владельца с первой бытовой фразой.
    if not channel_doubt and channel_trace.lost_till_end(
            channel_trace.events_of(live), "blackhole"):
        channel_doubt = "канал собеседников пропал и не вернулся до конца"
    # Звонок — тот же признак, что у подписи владельца: порог гейта и метки
    # канала собеседников (`call and bool(bh_segs)` в resolve_channel_segments).
    tail = meeting_tail.split(segments, chan,
                              call=gate_call and "bh" in chan.values(),
                              unsupported=unsupported,
                              unsupported_labels=unsupported_labels, doubt=channel_doubt)
    if tail.after:
        log(f"после звонка: {len(tail.after)} отрезков микрофона — {tail.why}; "
            f"в стенограмму не идут")
    elif gate_call and tail.why:
        log(f"запись после звонка не выделена: {tail.why}")
    merged = paragraphs(tail.meeting)
    log(f"итог: {len(merged)} абзацев")

    # STT по абзацам (какой канал брать — по метке)
    _yield_to_live("распознавание", cap=600)
    stt = stt_mod.load_rebuild_stt(cfg, factory=STT, log=log)
    mic_a = load_wav(mic_p)[0] if mic_p is not None else None
    bh_a = load_wav(bh_p)[0] if bh_p is not None else None
    t0 = time.time()

    def recognize(paras: list[list]) -> list[tuple[float, float, str, str]]:
        out: list[tuple[float, float, str, str]] = []
        for s, e, spk in paras:
            src = mic_a if chan.get(spk, "mic") == "mic" else bh_a
            if src is None:
                src = mic_a if mic_a is not None else bh_a
            if src is None:
                continue
            text = stt_segment(stt, src[int(s * sr_cfg):int(e * sr_cfg)], sr_cfg)
            if text:
                out.append((s, e, spk, text))
        return out

    lines = recognize(merged)
    after_lines = recognize(paragraphs(tail.after)) if tail.after else []
    model_label = getattr(stt, "model_label", None)
    log(f"STT: {len(lines)} абзацев за {time.time() - t0:.0f}с"
        + (f" [{model_label}]" if model_label else "")
        + (f", после звонка {len(after_lines)}" if tail.after else ""))
    if not lines:
        return None

    # часы:минуты от реального начала встречи — base посчитан из штампа выше
    import datetime as dt

    # Имена: сперва переносим добытые ЖИВОЙ сессией (демон проверял их всю
    # встречу — самопредставления, ответы после обращения), сопоставляя по
    # времени. Затем qwen досматривает только те метки, которым имя не досталось.
    allowed = set(live_session_names(meta).values())
    # Метки без имени — свёрнутый микрофон И переподписанные из-за отрезков
    # без опоры: имя собеседника ни той, ни другой не присваивается, в модель
    # и перенос они не идут. Плашка шапки при этом — только про свёрнутый
    # микрофон: отрезок без опоры человеку покажет след канала (№654).
    no_names = collapsed | unsupported_labels
    names = names_by_time(live.read_text(encoding="utf-8"), base,
                          [(s, e, spk) for s, e, spk, _ in lines], allowed,
                          exclude=no_names) if allowed else {}
    if names:
        log("имена из живой сессии: " + ", ".join(f"{k}→{v}" for k, v in names.items()))
    # Безымянными считаются только НЕЙТРАЛЬНЫЕ метки: владелец имя по
    # построению не получает (фильтр скоринга выше), и без этого отсева он
    # вечно сидел бы в rest — холостой вызов модели на каждой пересборке, а
    # при её молчании ложная плашка «имена не определены» на полностью
    # названной встрече (DS+GLM I1 по #465).
    neutral = {spk for _, _, spk, _ in lines
               if channel_labels.is_neutral_label(spk)}
    # Слитая метка микрофона модели не отдаётся: она назвала бы её по
    # самопредставлению любого из тех, кто под ней (№559, вход r1 C2).
    rest = neutral - set(names) - no_names
    naming = NamesOutcome({}, NamesOutcome.ANSWERED)
    if rest:
        naming = name_speakers(
            cfg, [(spk, txt) for _, _, spk, txt in lines if spk in rest],
            known=known_first_names(cfg))
        guessed = naming.names
        for k, v in guessed.items():
            if k in rest and v not in names.values():  # одно имя — одной метке
                names[k] = v
        if guessed:
            log("имена от модели: " + ", ".join(f"{k}→{v}" for k, v in guessed.items()))
    # Молчащая модель или отвергнутые гвардами имена + оставшиеся безымянные
    # метки = потеря, которую человеку надо видеть в самом файле; причина — своя
    # у каждого исхода (№499). Пустой ответ модели при полностью названных
    # участниках ничего не стоит: помечаем только когда потеря видна в файле.
    unnamed = neutral - set(names) - no_names
    pending_note = None
    if unnamed and naming.outcome == NamesOutcome.SILENT:
        pending_note = transcript.names_pending_line(NAMES_PENDING_NOTE, unnamed)
        log(f"⚠️ имена не разобраны: модель молчала, безымянных меток {len(unnamed)}")
    elif unnamed and naming.outcome == NamesOutcome.REJECTED:
        pending_note = transcript.names_pending_line(
            NAMES_REJECTED_NOTE.format(proposed=naming.proposed), unnamed)
        log(f"⚠️ имена не разобраны: модель предложила {naming.proposed}, гварды отвергли все, "
            f"безымянных меток {len(unnamed)}")
    fmt = lambda sec: (base + dt.timedelta(seconds=sec)).strftime("%H:%M")
    body = [f"# Встреча {stamp}", ""]
    if pending_note:
        body += [pending_note, ""]
    if collapsed:
        body += [MIC_COLLAPSED_NOTE.format(live=live_count), ""]
    if engine_note:
        body += [ENGINE_FALLBACK_NOTE.format(reason=engine_note), ""]
    if mic_engine_note:
        body += [MIC_ENGINE_FALLBACK_NOTE.format(reason=mic_engine_note), ""]
    for s, e, spk, text in lines:
        spk = names.get(spk, spk)
        span = fmt(s) if fmt(s) == fmt(e) else f"{fmt(s)}–{fmt(e)}"
        body += [f"**{spk}** [{span}]:", text, ""]
    # ко-мышление из живого черновика — переносим
    live_text = live.read_text(encoding="utf-8")
    m = re.search(rf"\n---\n## {transcript.NOTES_TITLE}.*", live_text, re.S)
    late_notes: list[str] = []
    if m:
        # строка среза — производная этого прохода: прежняя снимается всегда,
        # иначе копится от пересборки к пересборке и переживает проход без выноса (I3 DS out3)
        notes = "\n".join(ln for ln in m.group(0).lstrip("\n").split("\n")
                          if not channel_trace.is_after_call_cut(ln))
        if tail.after and tail.end is not None:
            notes, late_notes = notes_before(notes, base, tail.end)
        body.append(notes)

    final_text = "\n".join(body).rstrip() + "\n"
    final_text = _with_recording_summary(live, final_text)
    # Пометка — по тому же условию, что срез заметок: разделение вынесло хвост
    # (Haiku out2 — шапка шла по распознанному, срез по вынесенному).
    if tail.after and tail.end is not None:
        final_text = transcript.append_note(final_text, AFTER_CALL_CUT_NOTE.format(
            end=fmt(tail.end), last=fmt(max(e for _, e, _ in tail.after))))
    # Путь машины — до лексикона: алиас, равный имени каталога, переписал бы
    # его внутри пути (слово между «/»), и игла больше не совпала бы.
    final_text, _scrub = privacy.scrub_local_paths(final_text)
    # Канон написаний из графа (№149): «Гельского» → «Вельского»,
    # «крам» → «КРАМ» — только по подтверждённым алиасам узлов; похожие
    # слова без алиаса не трогаются, а уходят в отчёт-кандидаты.
    final_text = canonize(final_text, cfg)
    # Запись после звонка — до финала: упади пересборка между ними, на диске
    # останется живая стенограмма целиком, а не финал без хвоста и без файла.
    write_after_call(live, stamp, tail.end if tail.after else None, after_lines, fmt, late_notes)
    write_final(live, final_text, live_text)
    _finish(live, final_text, meta, cfg)
    return live


def human_edited_transcript(live: pathlib.Path, meta: dict) -> str | None:
    """Текст стенограммы, если после последней машинной записи её правили руками.

    Признак — хеш из сайдкара (`transcript_sha256`; его снимают write_final и
    graph_updater.retitle) не совпал с файлом. Нет хеша, мусор вместо него,
    сайдкар неоднозначен (две встречи в одну минуту), файл не читается или
    задан CHAROITE_FORCE_STT=1 — None: распознаём как прежде, ничего не
    «охраняем» вслепую.
    """
    if os.environ.get("CHAROITE_FORCE_STT") == "1":
        log("CHAROITE_FORCE_STT задан — распознаю заново, правки уйдут в .prev")
        return None
    if live_sidecar.sidecar_for(live) is None:
        log("два сайдкара одной минуты — хеш стенограммы не применяю, распознаю заново")
        return None
    expected = live_sidecar.valid_sha(meta.get("transcript_sha256") if isinstance(meta, dict) else None)
    if not expected:
        return None
    try:
        current = live.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        log(f"стенограмма не прочиталась ({e}) — распознаю заново")
        return None
    return current if _sha(current) != expected else None


def _finish(live: pathlib.Path, final_text: str, meta: dict, cfg: dict) -> None:
    """Производное от финальной стенограммы: минутки и их хеш."""
    # Минутки: нетронутый автотекст — заново по финальной стенограмме; правленный
    # руками — только перештамповать (маркер и имена той нумерации, которой
    # минутки написаны: живой сессии — из live.json, прошлой пересборки —
    # никаких; пересборочный `names` живёт в другом пространстве номеров и
    # клеил бы имя не тому — GLM Critical по #464, аудит зон 12.09).
    outcome = finalize_minutes(live, final_text, meta, cfg, minutes_names(meta))
    mpath = meeting_stamp.derivative_path(live, "minutes")   # одно правило имени на всех писателей (№309)
    record_minutes_passport(live, mpath, outcome, final_text, cfg)


_LEX_CACHE: list = [None]


def _lexicon_for(cfg: dict) -> "lexicon.Lexicon | None":
    """Лексикон один на процесс пересборки: узлы читаются один раз."""
    if _LEX_CACHE[0] is None:
        root = graphs.graph_dir(cfg)
        if root is None:
            return None
        try:
            lex = lexicon.load(root)
        except Exception as e:  # noqa: BLE001 — улучшатель не роняет пересборку
            log(f"лексикон не собрался: {e}")
            return None
        # Частично собранный лексикон не должен быть неотличим от пустого
        # (GLM-9 по #469): пропуски и снятые из-за неоднозначности правила
        # видны по одной строке лога.
        tail = ""
        if lex.skipped_nodes or lex.foreign_stem or lex.shared_alias:
            tail = (f", пропущено узлов {lex.skipped_nodes}, алиас=чужая"
                    f" фамилия {lex.foreign_stem}, общий алиас {lex.shared_alias}")
        log(f"лексикон: правил {len(lex.by_stem)}+{len(lex.by_word)}{tail}")
        _LEX_CACHE[0] = lex
    return _LEX_CACHE[0]


def canonize(text: str, cfg: dict) -> str:
    """Применить канон графа к тексту; кандидатов — в logs/lexicon_candidates.md."""
    lex = _lexicon_for(cfg)
    # Лексикон, у которого все правила снялись конфликтами, «пуст» для
    # замен, но снятия обязаны дойти до отчёта — иначе они невидимы.
    if lex is None or (lex.empty() and not lex.dropped_stems):
        return text
    fixed, replaced = lexicon.apply(text, lex)
    if replaced:
        top = ", ".join(sorted(set(replaced))[:6])
        log(f"лексикон: замен {len(replaced)} ({top})")
    cand = lexicon.candidates(text, lex)
    # Снятые из-за общего алиаса основы — тоже строки отчёта: молчаливое
    # снятие невидимо человеку, а канал кандидатов советовал бы добавить
    # алиас, который уже конфликтует (advisory GLM r3). Пишутся и при
    # пустых кандидатах текста; дедуп общий.
    for st, nodes_ in sorted(lex.dropped_stems.items()):
        cand.append(f"- алиас с основой «{st}» у узлов {nodes_} — "
                    "правило снято, уточните узлы")
    if cand:
        try:
            out = _root() / "logs" / "lexicon_candidates.md"
            # Повторные пересборки одной встречи не дописывают те же
            # строки (GLM-8 по #469): дубли отсекаются по содержимому,
            # разросшийся отчёт теряет старую половину, не новую.
            # Битый UTF-8 (обрыв старого append, ручная правка) не роняет
            # пересборку (GLM-3 круга 2) и НЕ глушит канал навсегда
            # (DS r3): битый хвост усекается до последней валидной
            # границы блока — отчёт самовосстанавливается, с логом.
            before = safe_write.stat_snapshot(out)
            raw = out.read_bytes() if out.exists() else b""
            try:
                old = raw.decode("utf-8")
            except UnicodeDecodeError as e:
                cut = raw.rfind(b"\n## ", 0, e.start)
                old = raw[:cut + 1 if cut >= 0 else 0].decode("utf-8", "ignore")
                safe_write.write_text(out, old, expect=before)
                before = safe_write.stat_snapshot(out)
                log("лексикон: отчёт кандидатов был битым — усечён до валидной границы")
            if len(old) > 200_000:
                # ротация: свежая половина, срез — по границе блока «## »;
                # запись атомарная (safe_write), обрыв не оставит огрызок.
                # expect: ручная правка между чтением и записью не должна
                # молча теряться (DS r3 Minor) — при гонке пропускаем ход.
                half = old[len(old) // 2:]
                cut = half.find("\n## ")
                if cut < 0:
                    # нет границы блока — хотя бы не рвать строку (GLM r3)
                    cut = half.find("\n")
                old = half[cut + 1:] if cut >= 0 else half
                if not safe_write.write_text(out, old, expect=before):
                    log("лексикон: отчёт изменился под рукой — ротация отложена")
                    return fixed
            # fresh — по УЖЕ урезанному old: кандидат из выброшенной
            # половины не должен пропадать из отчёта (DS-4 круга 2).
            # Цена: он всплывёт под свежей датой блока — осознанно, дедуп
            # по содержимому строк важнее точной метки первого показа.
            fresh = [c for c in cand if c not in old]
            if fresh:
                out.parent.mkdir(parents=True, exist_ok=True)
                with out.open("a", encoding="utf-8") as f:
                    f.write(f"\n## {time.strftime('%Y-%m-%d %H:%M')}\n"
                            + "\n".join(fresh) + "\n")
                log(f"лексикон: кандидатов в отчёт — {len(fresh)}")
        except OSError as e:
            log(f"лексикон: отчёт кандидатов недоступен ({e.__class__.__name__})")
    return fixed


def canonize_file(path: pathlib.Path, cfg: dict) -> None:
    """Канон для готового файла (минутки) — с гейтом потери обновления.

    Проигранная гонка (mcp-«Минутки», редактор) не молчит, а перечитывает
    и пробует ещё раз — та же схема, что у restamp_minutes (DS M1 по
    #469); после второй неудачи — громкая строка в лог, канон догонит
    следующая пересборка. Пустой лексикон не повод пропустить путь машины:
    файл, где менять больше нечего, всё равно переписывается.
    """
    lex = _lexicon_for(cfg)
    replaced: list[str] = []

    def edit(text: str) -> tuple[str, int]:
        replaced.clear()
        if lex is None or lex.empty():
            return text, 0
        fixed, found = lexicon.apply(text, lex)
        replaced.extend(found)
        return fixed, (1 if fixed != text else 0)

    live = path.with_name(path.name[: -len("_minutes.md")] + ".md") \
        if path.name.endswith("_minutes.md") else None
    try:
        # .prev/ уже держит прошлое поколение (finalize_minutes): помощник
        # затёр бы его свежими минутками (№504).
        _edit_n, wrote = name_fixes.rewrite_meeting_text(
            path, edit, live=live or path, sha_key="minutes_sha256" if live is not None else None,
            what="лексикон в минутках не тронут", keep_prev=False)
    except safe_write.LostRace as e:
        if e.kind == safe_write.LostRace.CHANGED:
            log("лексикон в минутках: файл изменился под рукой")
        return
    except (OSError, UnicodeDecodeError):
        return
    if wrote and replaced:
        log(f"лексикон в минутках: замен {len(replaced)}")


def _with_recording_summary(live: pathlib.Path, final_text: str) -> str:
    """Итог по эпизодам канала — из сайдкара, не только от демона на стопе
    (№316): при SIGKILL демона строки итога нет, а события в сайдкаре — все.
    Та же строка, что писал бы демон (`channel_trace.summary_of`), в хвост
    «Ко-мышления» через владельца формата хвоста (`transcript.append_note`):
    без секции строка ушла бы в речь и дублировалась на каждом прогоне
    (Critical DS входного круга). Уже есть — не дублировать; неоднозначный
    сайдкар (две встречи в минуту) — событий нет, и об этом говорим."""
    events = channel_trace.events_of(live)
    if not channel_trace.summary_line(events):
        if live_sidecar.sidecar_for(live) is None:
            log("сайдкар неоднозначен — итог по каналам не восстановлен")
        return final_text
    # одно правило дописывания на всех писателей хвоста — импорт, сверку пар и
    # пересборку (Important DS и GLM круга 2 по №200)
    text, n = channel_trace.tail_with_summary(final_text, events)
    if n:
        log("итог по каналам записи восстановлен из сайдкара")
    return text


def write_final(live: pathlib.Path, text: str, live_text: str) -> pathlib.Path:
    """Записать финальную стенограмму, сохранив то, что было до неё.

    `_live.md` — живой черновик, пишется один раз и навсегда. Но карточка
    советует «исправьте стенограмму и пересоберите», а вторая пересборка
    заново распознаёт аудио — правки человека исчезали без копии (№131).
    Версия ДО каждой пересборки уходит в скрытую `.prev/<имя>` (одно
    поколение): скрытая папка — не новый суффикс, списки и Swift её не видят.
    """
    live_copy = live.with_name(live.stem + "_live.md")
    if not live_copy.exists():
        # Живой писатель путь не чистит: копию чистит эта запись. .prev ниже —
        # сырой текст, по нему восстанавливают правку человека.
        scrubbed_live, _scrub = privacy.scrub_local_paths(live_text)
        safe_write.write_text(live_copy, scrubbed_live)
    prev_dir = live.parent / ".prev"
    prev_dir.mkdir(exist_ok=True)
    safe_write.write_text(prev_dir / live.name, live_text)
    safe_write.write_text(live, text)
    log(f"финальная стенограмма записана: {live.name} (живой черновик → {live_copy.name}, "
        f"версия до пересборки → .prev/{live.name})")
    # Хеш — по тем байтам, что ушли на диск: следующая пересборка отличит
    # свой текст от правленного руками (№131).
    _remember_sha(live, "transcript_sha256", _sha(text))
    import debrief_pipeline
    debrief_pipeline.final_written(live, text)
    return live


# Порог, ниже которого минутки не пересобираем, — тот же, с которого демон
# начинает живой черновик (minutes_loop: «< 400 знаков — рано»).
MINUTES_MIN_CHARS = 400


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _remember_minutes_sha(live: pathlib.Path, sha: str) -> None:
    """Хеш машинных минуток — в live.json, чтобы следующая пересборка тоже
    видела в них автотекст, а не правку руками. Зовётся из rebuild() после
    канонизации — по байтам, которые реально лежат на диске."""
    _remember_sha(live, "minutes_sha256", sha)


def _remember_sha(live: pathlib.Path, key: str, sha: str) -> bool:
    """Хеш последней МАШИННОЙ записи файла — в сайдкар под своим ключом
    (`minutes_sha256`, `transcript_sha256`, `minutes_source_sha256`):
    совпадение с диском означает, что текста никто не касался. Нет
    сайдкара — создаётся; неоднозначен — не пишем (False)."""
    try:
        ok = live_sidecar.remember(live, key, sha)
    except OSError:                    # сбой ФС при выборе сайдкара — тот же отказ
        ok = False
    if not ok:
        log(f"хеш {key} не записан: сайдкар неоднозначен или не пишется")
    return ok



def _built_from_a_cut_final(meta) -> bool:
    """Минутки последней регенерации собраны из финала со срезом: паспорт
    записал хеш источника под обоими ключами (`live_sidecar.attest` с `cut` —
    у пересборки и у MCP «Минутки»).
    Регенерация из финала без среза меняет `minutes_source_sha256`, и ключи
    расходятся; перештамповка не трогает ни один (Haiku-C1 = Sonnet I1 out4)."""
    if not isinstance(meta, dict):
        return False
    cut = meta.get("minutes_cut_source_sha256")
    return live_sidecar.valid_sha(cut) and cut == meta.get("minutes_source_sha256")


def record_minutes_passport(live: pathlib.Path, mpath: pathlib.Path, outcome: str,
                            final_text: str, cfg: dict) -> None:
    """Канонизация и паспорт минуток после `finalize_minutes` — одна тройка
    «запись → канон → хеши» для пересборки и ретро-прогона (ретро писал
    минутки без канона и без паспорта — DS M7 входного круга по №309).

    Хеш — по байтам, которые ЛЕЖАТ на диске после канона, и только когда файл
    машинный. Раньше он писался до canonize_file (лексикон менял байты —
    вторая пересборка видела «правку руками»), а после транзиентного отказа
    модели перештампованный файл терял признак автотекста навсегда (DS r1
    Imp-1/Imp-2 по #483). Хеш речи-источника — только после настоящей
    регенерации: перештамповка не собирала минутки из этого текста (DS I1 /
    GLM I2 r2); источник — речь плюс оговорка о записи, одним объектом
    `meeting_source.MeetingSource` (№317)."""
    canonize_file(mpath, cfg)
    if outcome == "human":
        return
    try:
        minutes = mpath.read_text(encoding="utf-8")
        if outcome != "regenerated":
            _remember_minutes_sha(live, _sha(minutes))
            return
        # источник — речь + оговорка о записи, тем же объектом, что читает
        # fresh-проверка в finalize_minutes: писатель и читатель физически не
        # могут разъехаться (Critical DS / Important GLM входного круга по №317).
        # Паспорт — общим `attest` одним merge, с признаком среза, как у MCP
        # «Минутки» (I1, I2 Sonnet out5)
        source = meeting_source.of(live, final_text)
        if not live_sidecar.attest(live, "minutes", minutes, source.sha(), cut=source.cut):
            # Без этого хеша minutes_names сочтёт минутки живыми и следующая
            # перештамповка возьмёт имена live.json на нумерацию пересборки
            # (DS I3 по #551): сказать громко, пока минутки нетронуты
            log("⚠️ минутки пересобраны, а признак их нумерации не записан — "
                "следующая пересборка может перештамповать их именами живой сессии; "
                "проверьте сайдкар .live.json")
        else:
            bm_sha = source.bookmarks_sha()
            if bm_sha is not None:
                _remember_sha(live, "minutes_bookmarks_sha256", bm_sha)
            elif (cur_meta := live_sidecar.read(live)) and cur_meta.get("minutes_bookmarks_sha256"):
                _remember_sha(live, "minutes_bookmarks_sha256", "")
    except (OSError, UnicodeDecodeError) as e:
        log(f"хеш минуток не снят ({e}) — следующая пересборка их не тронет")


def finalize_minutes(live: pathlib.Path, final_text: str, meta: dict, cfg: dict,
                     live_names: dict[str, str]) -> str:
    """Минутки после пересборки: пересобрать по финалу или перештамповать.

    Живой черновик пишется лёгкой моделью по голове и хвосту НЕЗАКОНЧЕННОЙ
    встречи, с метками «Собеседник N» и без финального STT. Перештамповка
    (№146) лечила шапку и метки, но не содержание: 02.09 10:21 финальные
    минутки утверждали «ИИ для перевода» и раздавали поручения «Собеседнику
    6», пока стенограмма рядом была верной и с именами. Круг по #464 отверг
    регенерацию из-за цены LLM-вызова и риска затереть ручные правки; цена
    замерена — 13 с на 10 000 знаков местной моделью, а ручные правки
    отсекает хеш: демон кладёт в live.json sha256 последней СВОЕЙ записи
    минуток (черновик или «Протокол»), и совпадение с файлом означает, что
    текста никто не касался. Не совпало (правили в редакторе, писал mcp
    «Минутки», демон старее этой правки) — только перештамповка, как прежде.
    Нет минуток вовсе (короткая встреча, упавший поток) — собираем, если
    стенограмма длиннее порога черновика.

    Возвращает исход: «regenerated» — собраны заново из final_text,
    «restamped» — машинный файл лишь перештампован (по нему rebuild() после
    канона снимает хеш, но источник минуток не запоминает — DS I1 / GLM I2
    r2 по #489), «human» — правленный руками, его хеш не трогаем.
    Перед регенерацией прежняя версия уходит в .prev/ рядом со стенограммой
    (одно поколение): уверенная, но неверная генерация не должна быть
    невозвратной (advisory DS r1 по #483).
    """
    mpath = live.with_name(live.stem + "_minutes.md")
    before = safe_write.stat_snapshot(mpath)
    # Паспорт — на момент решения, а не снимок начала пересборки: за минуты STT
    # MCP «Минутки» могли записать минутки и свой паспорт (I2 Opus по №733)
    meta = _passport_now(live, meta)
    if live_sidecar.valid_sha(meta.get("minutes_source_sha256")):
        # имена — по тому же паспорту, что и решение (`minutes_names`): минутки
        # нумерации пересборки или MCP именами живой сессии не штампуются (M4 DS)
        live_names = {}
    current: str | None = None
    if before is not None:
        try:
            current = mpath.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            # не-UTF8 файл из редактора ронял бы всю пересборку после
            # записи финала (GLM Minor-6 по #483)
            log(f"минутки не прочитались ({e}) — перештамповка")
            restamp_minutes(live, live_names)
            return "human"
    elif mpath.exists():
        log("минутки не пересобраны (stat не удался) — перештамповка")
        restamp_minutes(live, live_names)
        return "human"
    expected = meta.get("minutes_sha256") if isinstance(meta, dict) else None
    owned = current is None or (bool(expected) and _sha(current) == expected)
    if not owned:
        log("минутки правлены не демоном (или без хеша в live.json) — перештамповка")
        restamp_minutes(live, live_names)
        return "human"
    # Модели — только речь: хвост «Ко-мышление» (📌/💎/💭 живого контура) —
    # мысли модели, не сказанное вслух; кнопка «Протокол» получает tr.full()
    # без него, и здесь так же (GLM Imp-4 по #483). Порог коротких встреч
    # модель не зовёт; существующий черновик без среза перештамповывается —
    # финал бывает короче живого текста (эхо-фильтр микрофона; GLM Minor-5),
    # со срезом — уходит в .prev/ (ниже).
    source = meeting_source.of(live, final_text)
    speech = source.speech
    if (current is not None
            and source.matches(meta.get("minutes_source_sha256") if isinstance(meta, dict) else None)
            and source.bookmarks_match(meta.get("minutes_bookmarks_sha256") if isinstance(meta, dict) else None)):
        # машинные минутки уже собраны по этой самой речи: повторный клик без
        # правок не должен перегенерировать протокол — обещание стояло в
        # комментарии при записи хеша, а читал хеш только путь правленой
        # стенограммы (Critical GLM входного круга по №309)
        log("минутки уже собраны по этой речи — модель не зову")
        return "fresh"
    # Финал вынес запись после звонка (№733), а минутки на месте собраны не
    # по этой речи (свежие вышли выше): перештамповать их — значит, возможно,
    # отдать быт в протокол. Признак один — строка среза в этом финале.
    after_call = source.cut
    if len(speech) < MINUTES_MIN_CHARS:
        # Замена содержательного черновика регенератом из пустого промпта
        # хуже, чем создание с нуля (advisory GLM r2): короткий финал —
        # прежнее поведение №146, перештамповка. Финал со срезом: речь звонка
        # (запись после звонка в финал не входит) короче порога — черновик
        # уходит в .prev/ без модели, исход один при любой модели (№733: иначе
        # отказ модели переносил черновик, а следующий проход по порогу модель
        # уже не звал). Минуток не было на старте — решает тоже
        # _defer_live_draft: MCP мог записать их за чтение источника (I1 DS out3).
        log(f"минутки не пересобраны: речи короче {MINUTES_MIN_CHARS} знаков")
        if after_call:
            return _defer_live_draft(mpath, before, current, live, meta, live_names, source, short=True)
        return "restamped" if _fallback_restamp(mpath, before, current, live, live_names) else "human"
    from llm import LLM
    # Тяжёлый вызов не спорит с идущей встречей (GLM Imp-2), но и очередь
    # пересборок не паркует на час: потолок 10 минут.
    _yield_to_live("минутки", cap=600)
    t0 = time.monotonic()
    try:
        options = {"strict": True} if transcript_origin.is_external_audio(live, final_text) else {}
        minutes_stream = (
            LLM(cfg).minutes(speech, recording_note=source.recording_note, bookmarks=source.bookmarks, **options)
            if source.bookmarks
            else LLM(cfg).minutes(speech, recording_note=source.recording_note, **options)
        )
        doc = "".join(minutes_stream).strip()
    except Exception as e:  # noqa: BLE001 — модель лежит: не терять прежние минутки
        log(f"минутки не пересобраны ({type(e).__name__}: {e})")
        if after_call:
            return _defer_live_draft(mpath, before, current, live, meta, live_names, source, short=False)
        return "restamped" if _fallback_restamp(mpath, before, current, live, live_names) else "human"
    if not doc:
        log("минутки не пересобраны (модель промолчала)")
        if after_call:
            return _defer_live_draft(mpath, before, current, live, meta, live_names, source, short=False)
        return "restamped" if _fallback_restamp(mpath, before, current, live, live_names) else "human"
    # Те же шаги, что у кнопки «Протокол», — общим входом минуток (№732):
    # сверка по тому множеству, что видела модель (речь + оговорка, DS I5),
    # чекбоксы, владелец одним написанием до пометки «не участник» (№188),
    # строка о неполной записи механически, скраб пути машины.
    sufler = cfg.get("sufler") or {}
    user_name = str(sufler.get("user_name") or "")
    doc = meeting_source.finish_minutes(
        doc, source, owner=user_name,
        participants=action_items.participants_of(speech, owner=user_name),
        lang=str(sufler.get("language") or "ru"))
    if current is not None:
        # без сохранённой прежней версии минутки не перезаписываются; ошибка ФС
        # не роняет прогон после записанного финала (I2 Haiku out5)
        prev_dir = live.parent / ".prev"
        try:
            prev_dir.mkdir(exist_ok=True)
            safe_write.write_text(prev_dir / mpath.name, current)
        except OSError as exc:
            log(f"минутки: прежняя версия не сохранена в .prev/ ({exc}) — оставлены как есть")
            return "human"
    # Гейт в обе стороны: существовавший файл — тем же снимком, отсутствовавший
    # — «его по-прежнему нет»: mcp «Минутки» или редактор за время генерации
    # могли создать документ (GLM Critical по #483).
    if not safe_write.write_text(mpath, doc, expect=before, expect_absent=before is None):
        # Проигранная гонка — та же развилка, что у отказа модели: минутки MCP
        # по ленте с записью после звонка — машинные байты, они уходят в .prev/
        # под этот протокол, а не остаются (C1 DS = C2 Haiku проверки правок Opus)
        taken = _machine_bytes_now(mpath, live, meta) if after_call else None
        if taken is None:
            log("минутки сменились под пересборкой — оставлены как есть")
            return "human"
        _, before, current = taken
        try:
            (live.parent / ".prev").mkdir(exist_ok=True)
            safe_write.write_text(live.parent / ".prev" / mpath.name, current)
        except OSError as exc:
            log(f"минутки: прежняя версия не сохранена в .prev/ ({exc}) — оставлены как есть")
            return "human"
        if not safe_write.write_text(mpath, doc, expect=before):
            log("минутки сменились под пересборкой — оставлены как есть")
            return "human"
        log("минутки: под пересборкой их записала машина не из среза — заменены")
    log(f"минутки пересобраны по финальной стенограмме: {mpath.name} "
        f"({len(final_text)} знаков → {len(doc)}, {time.monotonic() - t0:.0f}с"
        + (", прежняя версия → .prev/" if current is not None else "") + ")")
    return "regenerated"


def _passport_now(live: pathlib.Path, meta) -> dict:
    """Сайдкар на этот миг поверх снимка вызывающего; сбой ввода-вывода знания
    не даёт — остаётся снимок (Minor DS проверки правок Opus по №733)."""
    try:
        fresh = live_sidecar.read(live) or {}
    except OSError:
        fresh = {}
    return {**(meta if isinstance(meta, dict) else {}), **fresh}


def _machine_bytes_now(mpath: pathlib.Path, live: pathlib.Path, meta):
    """Минутки на этот миг, если их записала машина: паспорт этого мига знает
    байты (FRESH/STALE оракула производных) — `(паспорт, снимок, текст)`.
    None — файла нет, он не читается или байтов паспорт не знает (правка
    человека). Одна развилка для отказа модели и проигранной гонки записи."""
    meta = _passport_now(live, meta)
    now = safe_write.stat_snapshot(mpath)
    if now is None or live_sidecar.derivative_state(mpath, meta, "minutes", "") not in (
            live_sidecar.FRESH, live_sidecar.STALE):
        return None
    try:
        return meta, now, mpath.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _defer_live_draft(mpath: pathlib.Path, before, current: str | None, live: pathlib.Path,
                      meta: dict, live_names: dict[str, str], source: meeting_source.MeetingSource,
                      *, short: bool) -> str:
    """Запись после звонка (№733), а модель минутки не дала: отказала или не
    звалась — речь звонка короче порога (`short`). Машинные минутки собраны
    не по этой речи — черновик живой ленты или финал прохода, который хвост
    не вынес; они уходят в .prev/, файла минуток нет.

    Перештамповка отдала бы быт в протокол (Critical Haiku выходного круга).
    Пометка на месте файла была бы новым состоянием, которое чужой писатель
    (мост ревизии, рука) запирает навсегда: хеш не совпал — «правлено руками»
    (Critical DS out2). Нет файла — состояние MISSING оракула производных:
    его собирают и следующая пересборка, и ретро-обход (`POLICY_RETRO`) — кроме
    `short`: тот же порог их не соберёт, как короткую встречу без черновика.
    «Собраны из финала» (`minutes_source_sha256`) чистоты не доказывает:
    прежний финал мог хвост не вынести (до №733, сомнение в канале) — Critical
    DS и Important Sonnet out3. Доказывает другое — паспорт: последняя
    регенерация шла из финала со срезом (`_built_from_a_cut_final`); такие
    минутки чисты, им прежняя перештамповка (правленый финал, ретро-обход,
    сменившаяся оговорка — Haiku-C1 out4). Опубликованные копии не
    отзываются — №609.

    Решение — по файлу и паспорту на этот миг: за ожидание и вызов модели MCP
    «Минутки» могли записать минутки со своим паспортом; такие байты — машинные
    и судятся тем же правилом, а не остаются на месте (C1 Haiku проверки правок
    Opus). Байты, которых паспорт не знает, — правка человека, не трогаем.
    """
    meta = _passport_now(live, meta)
    now = safe_write.stat_snapshot(mpath)
    if now is not None and now != before:
        taken = _machine_bytes_now(mpath, live, meta)
        if taken is None:
            log("минутки сменились под пересборкой — оставлены как есть")
            return "human"
        meta, before, current = taken
        if source.matches(meta.get("minutes_source_sha256")):
            # MCP собрал их за ожидание по этой самой речи — свежие, не черновик
            # с бытом (I DS n733-mut-out4)
            log("минутки собраны по этой речи, пока шла пересборка — оставлены")
            return "fresh"
    if live_sidecar.valid_sha(meta.get("minutes_source_sha256")):
        live_names = {}   # минутки с паспортом источника — не черновик живой ленты (I1 DS)
    if _built_from_a_cut_final(meta):
        return "restamped" if _fallback_restamp(mpath, before, current, live, live_names) else "human"
    if current is None or safe_write.stat_snapshot(mpath) != before:
        if current is not None:
            log("минутки сменились под пересборкой — оставлены как есть")
        return "human"
    prev_dir = live.parent / ".prev"
    # перенос, а не удаление: проиграй гонку — в .prev/ уедут чужие байты, но не пропадут
    try:
        prev_dir.mkdir(exist_ok=True)
        os.replace(mpath, prev_dir / mpath.name)
    except OSError as exc:              # стенограмма уже записана — прогон не падает (M6 out3)
        log(f"минутки: не перенесены в .prev/ ({exc}) — оставлены как есть")
        return "human"
    if short:
        log("минутки собраны не по этой речи (запись после звонка) → .prev/; "
            f"пересборка их не соберёт: речь звонка короче {MINUTES_MIN_CHARS} знаков")
    else:
        log("минутки собраны не по этой речи (запись после звонка) → .prev/, "
            "соберутся следующей пересборкой или ретро-обходом")
    return "human"


def _fallback_restamp(mpath: pathlib.Path, before, current: str | None,
                      live: pathlib.Path, live_names: dict[str, str]) -> bool:
    """Отказ регенерации: перештамповать и сказать, машинный ли файл.

    Машинным файл остаётся, только если он тот же, что finalize_minutes
    прочла (снимок не сменился), и перештамповка его записала или
    оставила байт-в-байт. Минуток не было, файл подменил чужой процесс
    за время ожидания/вызова, перештамповка проиграла гонку — False:
    иначе хеш снимался бы с чужих байтов, и следующая пересборка
    регенерировала бы поверх них (DS r2 Imp-1, GLM r2 Imp-1 по #483).
    """
    if current is None or safe_write.stat_snapshot(mpath) != before:
        if current is not None:
            log("минутки сменились под пересборкой — оставлены как есть")
        return False
    return restamp_minutes(live, live_names)


def restamp_minutes(live: pathlib.Path, live_names: dict[str, str]) -> bool:
    """Минутки после пересборки: снять маркер черновика, подставить имена.

    Возвращает True, если файл после вызова — те байты, за которые она
    отвечает: записала сама или менять было нечего; False — нет файла,
    не прочитался, гонка проиграна дважды.

    Минутки пишет демон по ходу встречи; автофинализации нет, и после
    пересборки человек читал документ с шапкой «черновик, встреча идёт» и
    участниками «Собеседник 2, Собеседник 4», хотя стенограмма рядом уже
    финальная и с именами (№146, встреча 08:45 31.08). Этот путь — для
    минуток, которых касались руки или чужой процесс (finalize_minutes):
    их не перегенерируем, перештамповка точечная — маркер и метки.

    `live_names` — словарь ЖИВОЙ сессии (live.json: «Собеседник N» → имя):
    его метки — та же нумерация, которой написаны минутки. Имена, доугаданные
    пересборкой по СВОИМ меткам, сюда не идут — без выравнивания нумераций
    это подстановка наугад (GLM Critical по #464).
    """
    mpath = live.with_name(live.stem + "_minutes.md")

    def edit(text: str) -> tuple[str, int]:
        # Счёт правки — снят ли маркер черновика (0 или 1): по нему строка лога.
        fixed = text
        for line in (transcript.MINUTES_DRAFT_MARK + "\n", transcript.MINUTES_DRAFT_MARK):
            fixed = fixed.replace(line, "", 1)
        stripped = 0 if fixed == text else 1
        for label, name in live_names.items():
            # Только нейтральные метки — включая голый «Собеседник» канала
            # без диаризации (audio.SPEAKER; GLM r2 I1). Любой другой ключ
            # (метка владельца «Я», короткое имя) без границ слова переписал
            # бы живой текст — «Ясно» → «Имясно» (DS Critical по #464).
            # (?!\s*\d): голая метка не съедает префикс «Собеседник 2»;
            # (?!\w) держит «Собеседник 22» от «Собеседник 2» и «Январь» от
            # «Ян»; имя — литералом, не шаблоном замены.
            if not name or not channel_labels.is_neutral_label(label):
                continue
            fixed = re.sub(r"(?<!\w)" + re.escape(label) + r"(?!\s*\d)(?!\w)",
                           lambda _m, n=name: n, fixed)
        return fixed, stripped

    # Гейт потери обновления + одна повторная попытка — внутри помощника
    # (safe_write.rewrite_file): пересборка — отдельный процесс, minutes_lock
    # демона её не видит (GLM r2 по #464). Путь, где больше менять нечего,
    # всё равно переписывается. Ошибка чтения не рвёт пересборку.
    try:
        # .prev/ — прошлое поколение минуток (его кладёт удачная регенерация).
        # Отказ модели доходит сюда раньше этой записи и не должен его затереть.
        stripped_marker, wrote = name_fixes.rewrite_meeting_text(
            mpath, edit, live=live, sha_key="minutes_sha256",
            what="минутки не перештампованы", keep_prev=False)
    except safe_write.LostRace as e:
        if e.gone:
            # Нет минуток — штатная тишина; отказ по правам на существующем — вслух.
            if mpath.exists():
                log("минутки не перештампованы (stat не удался)")
            return False
        if e.unreachable:
            log("минутки не перештампованы (не прочитались)")
            return False
        log("минутки меняются под пересборкой — перештамповка пропущена")
        return False
    except UnicodeDecodeError as e:
        log(f"минутки не перештампованы (не прочитались): {e.reason}")
        return False
    except OSError:
        log("минутки не перештампованы (не прочитались)")
        return False
    if wrote:
        # «снят маркер» — только когда маркер правда был: путь без маркера
        # тоже переписывается, и прежняя фраза тогда была бы ложью.
        if live_names:
            extra = f" (имена: {', '.join(f'{k}→{v}' for k, v in live_names.items())})"
        elif stripped_marker:
            extra = " (снят маркер черновика)"
        else:
            extra = ""
        log(f"минутки перештампованы: {mpath.name}{extra}")
    return True


def retry_unfinished(status: MeetingStatusStore) -> None:
    """Догнать встречи, которые не доехали до готовности.

    Зовётся в конце удачной обработки — момент, когда точно известно, что
    конвейер жив, а LLM отвечает. 03.08 разбор упал на вставшей модели, и
    встреча пролежала необработанной полдня: повторять её было некому, а
    снаружи это выглядело как «программа перестала раскладывать по папкам».

    Повторы идут по одному и без рекурсии: очередь разбирается за столько
    удачных встреч, сколько в ней хвостов, — зато ни две модели разом в
    памяти, ни лавина процессов после недельного простоя.
    """
    try:
        pending = status.unfinished()
    except Exception as e:  # noqa: BLE001 — подбор не должен ронять удачную встречу
        log(f"подбор незавершённых не удался ({type(e).__name__}: {e})")
        return
    if not pending:
        return
    target = pathlib.Path(pending[0]["transcript_path"])   # запись очереди проверил unfinished()
    log(f"повтор незавершённой встречи: {target.name} "
        f"(в очереди {len(pending)}, попытка {int(pending[0].get('attempts', 0)) + 1})")
    # Живую встречу родитель не ждёт: ребёнок уступает ей сам, до очереди пересборок.
    # Готовый родитель, ждущий часами, держал отметку «пересборка идёт» своей встречи
    # (выходной круг 1 по №514, критика). Повтор попутен: любой сбой его запуска —
    # строка, а не трейсбек готовой пересборки (там же, M1).
    try:
        _spawn_retry(target)
    except Exception as e:  # noqa: BLE001 — своя встреча уже готова, повтор её не судит
        log(f"повтор {target.name} не запустился ({type(e).__name__}: {e})")


def _spawn_retry(target: pathlib.Path) -> None:
    """Запустить пересборку `target` в своей сессии, с журналом повтора, если он открылся."""
    env = dict(os.environ, CHAROITE_NO_RETRY="1")
    # по полному имени файла, не по 15 знакам: две встречи одной минуты
    # (и две минутные встречи прежних версий) писали в один лог, и второй
    # спавн усекал лог первого (аудит 30.08, GLM; DS r1)
    journal = meeting_log(_root(), "retry", stem=target.stem)
    name = journal.name
    try:
        out = open(journal, "w")
    except OSError as e:
        # журнал — не повод не повторять: без него повтор идёт молча (№514)
        log(f"журнал повтора {name} не открылся ({type(e).__name__}: {e}) — повтор без журнала")
        out = subprocess.DEVNULL
    try:
        cmd, popen_kw = background_popen_args(
            [sys.executable, str(CODE / "src" / "rebuild_transcript.py"), str(target)]
        )
        subprocess.Popen(
            cmd,
            env=env, stdout=out, stderr=subprocess.STDOUT,
            **popen_kw,
        )
    finally:
        if out is not subprocess.DEVNULL:
            out.close()   # у ребёнка своя копия дескриптора


def _pid_file(stamp: str) -> pathlib.Path:
    return log_path(_root(), "rebuild_pid", stamp)


_RUNNING_LOCKS: list = []   # открытые pid-файлы под flock (иначе GC закроет и снимет замок)


class RunningElsewhere(RuntimeError):
    """Отметку не взять: замок держит другой прогон — второй заход запрещён."""


def _lock_key(live: pathlib.Path) -> str | None:
    """Ключ замка пересборки — ключ встречи (`live_sidecar.meeting_key`), а не
    имя файла: повтор по имени после наката темы иначе получал минуту, а прогон
    держал секунды (№699)."""
    return live_sidecar.meeting_key(live)


def _refusal_line(live: pathlib.Path, holder: str) -> str:
    """Строка отказа второму прогону — с ключом замка. По минуте отказ соседке
    той же минуты иначе неотличим от дубля самой встречи (DS M4 входа 7 №699);
    только здесь, а не на каждом прогоне — там строка была шумом и врала
    о встречах с минутным штампом (выход 1 №699, DS M1, Sonnet M3)."""
    key = _lock_key(live)
    note = (", по минуте: посекундного штампа у встречи нет"
            if key is not None and meeting_stamp.minute_of(key) == key else "")
    return f"пересборка этой встречи уже идёт ({holder}; замок {key}{note}) — выхожу"


def running_elsewhere(live: pathlib.Path, *, quiet: bool = False) -> int | None:
    """Pid живой пересборки этой же встречи, если она уже идёт.

    12.08: обновление приложения посреди разбора дало два прогона на одну
    встречу. Первый осиротел (его демона закрыли), но продолжил работать;
    новый демон при старте увидел прерванную встречу и запустил пересборку
    заново — он проверяет ЛОК ДЕМОНА, а осиротевшая пересборка лока не
    держит вовсе. Два процесса по 100% CPU диаризовали одно и то же и
    дрались за финальный файл: чей `replace` последний, того и результат.

    Отметка живёт весь прогон, а не отдельный его шаг. Пробовать опознать
    работу по временному `<имя>.wav.part<pid>` бесполезно: он существует
    только в окне конвертации, а дубль случился на диаризации — то есть
    ровно там, где такого файла уже нет.

    Признак один — flock на pid-файле: живой прогон держит его от
    `mark_running` до выхода, а снимает замок сама ОС, когда процесс
    умирает. Поэтому мёртвая отметка (машину выключили посреди пересборки)
    ничего не запрещает — её перепишет следующий прогон. Живость по pid
    (`kill 0`, старт процесса из `ps`) и уборка чужих файлов здесь
    намеренно отсутствуют: pid переиспользуется, а unlink по имени под
    чужим свежим замком снимал бы отметку живого прогона (круг по #455).
    Отметки версий без замка не распознаются — разово, при обновлении.
    """
    stamp = _lock_key(live)
    if not stamp:
        return None
    f = _pid_file(stamp)
    try:
        with f.open("r") as fh:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                raw = fh.read().strip()
                return int(raw) if raw.isdigit() else -1   # -1: держатель есть, pid не прочитать
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except FileNotFoundError:
        return None
    except OSError as e:
        # том без flock (SMB/NFS/FUSE): работаем без защиты, но не молча —
        # иначе двойной прогон 12.08 вернулся бы незаметно (DS r2 по #455)
        if not quiet:
            log(f"замок пересборки недоступен ({e}): защита от двойного прогона снята")
        return None
    return None


def mark_running(live: pathlib.Path) -> pathlib.Path | None:
    """Отметить, что пересборка этой встречи идёт под нашим pid.

    Файл после выхода не снимается: замок отпускает ОС, а unlink по имени в
    окне выхода снимал бы отметку прогона, стартовавшего следом (DS r2 по
    #455). Цена — файл в несколько байт на встречу в logs/.
    """
    stamp = _lock_key(live)
    if not stamp:
        return None
    f = _pid_file(stamp)
    fh = None
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        fh = f.open("a")           # не «w»: усечение до замка стирало pid живого прогона (DS, Critical)
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            raise RunningElsewhere("замок пересборки держит другой процесс")
        fh.truncate(0)
        fh.seek(0)
        fh.write(str(os.getpid()))
        fh.flush()
    except OSError as e:
        if fh is not None:
            fh.close()             # том без flock: дескриптор не держим (GLM r3)
        log(f"отметка пересборки не взята ({e}): защита от двойного прогона снята")
        return None
    _RUNNING_LOCKS.append(fh)   # держим открытым — замок живёт, пока жив процесс
    return f


@contextlib.contextmanager
def hold_meeting_lock(live: pathlib.Path, *, strict: bool = False):
    """Удерживать по-встречный flock пересборки на время блока (№1209).

    Использует тот же pid-файл, что `mark_running`/`running_elsewhere`, и не
    удаляет его при выходе (см. `mark_running`). Бросает `RunningElsewhere`,
    если встречу уже держит пересборка или другая операция.
    При `strict=True` пробрасывает `OSError` вместо молчаливого вывода в stdout
    и работы без замка (выходной круг №1209, Minor #1).
    """
    stamp = _lock_key(live)
    if not stamp:
        yield None
        return
    f = _pid_file(stamp)
    fh = None
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        fh = f.open("a")
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.close()
            fh = None
            raise RunningElsewhere("замок пересборки держит другой процесс") from None
        fh.truncate(0)
        fh.seek(0)
        fh.write(str(os.getpid()))
        fh.flush()
    except OSError as e:
        if fh is not None:
            fh.close()
            fh = None
        if strict:
            raise
        log(f"отметка пересборки не взята ({e}): защита от двойного прогона снята")
        yield None
        return
    try:
        yield f
    finally:
        if fh is not None:
            fh.close()


def main():
    harden_umask()  # данные встреч — только владельцу (аудит 16.08)
    live = pathlib.Path(sys.argv[1]).expanduser()
    if not live.exists():
        sys.exit(f"нет файла: {live}")
    # Второй прогон той же встречи — не помощь, а вред: та же работа вдвое,
    # та же память вдвое и гонка за финальный файл.
    busy = running_elsewhere(live)
    if busy:
        log(_refusal_line(live, f"pid {busy}"))
        return
    try:
        mark = mark_running(live)
    except RunningElsewhere as e:   # проскочили проверку одновременно: решает замок (DS по #455)
        log(_refusal_line(live, str(e)))
        return
    status = MeetingStatusStore(_root())
    pipeline_started = time.time()
    if mark is None:
        log("пересборка идёт без отметки — второй прогон этой встречи не будет отклонён")

    def publish(method, *args):
        try:
            return method(*args)
        except Exception as e:  # noqa: BLE001 — статус не должен ломать сам пайплайн
            log(f"статус обработки не записан ({type(e).__name__}: {e})")
            return None

    import debrief_pipeline
    handoff = debrief_pipeline.from_arguments(sys.argv[2:])
    refine_attempted = (handoff is not None or debrief_pipeline.binding_path(live).exists()
                        or debrief_pipeline.handoff_path(live).exists()
                        or "--refinement-unbound" in sys.argv[2:])
    refinement_error = None
    parent_proof = None
    try:
        if handoff is not None:
            debrief_pipeline.remember_handoff(live, handoff)
        elif not debrief_pipeline.binding_path(live).exists():
            handoff = debrief_pipeline.pending_handoff(live)
    except Exception as error:  # noqa: BLE001 — canonical rebuild still runs on identity storage failure
        refinement_error = f"Уточнение разбора не завершено: {type(error).__name__}: {error}"

    publish(status.processing, live, "waiting_for_audio")
    # Живая встреча важнее пересборки целиком, включая STT и диаризацию:
    # 18.08 пересборка держала модель, а Whisper — GPU, пока шла встреча.
    _yield_to_live("пересборка")
    queue = _take_rebuild_queue()   # держим до выхода процесса — это и есть очередь
    try:
        cfg = yaml.safe_load((_root() / "config" / "config.yaml").read_text(encoding="utf-8"))
        publish(status.processing, live, "rebuilding_transcript")
        try:
            edited_before = human_edited_transcript(live, live_meta(live))
        except OSError:
            edited_before = None
        try:
            with debrief_pipeline.capture_final(live) as final_proof:
                outcome = rebuild(live, cfg)
        except Exception as e:  # noqa: BLE001 — граф важнее идеальной пересборки
            log(f"пересборка не удалась ({type(e).__name__}: {e}) — граф по живой версии")
            outcome = RebuildSkipped(RebuildSkipped.FAILED)
        # Код отказа — до шага графа: retitle переименует файл позже. Машинный
        # финал этой стенограммы уже был (или сайдкар неизвестен) — пометки нет:
        # человек видит готовый результат, а не живой черновик (№500).
        skipped = (outcome.reason
                   if isinstance(outcome, RebuildSkipped) and not live_sidecar.machine_final(live)
                   else None)
        graph_refinement_args = ["--skip-legacy-debrief", "--refinement-refused"] if refine_attempted else []
        # Повторная пересборка правленной вручную стенограммы (например, после
        # переименования спикеров в UI, №1209): `debrief_pipeline` намеренно
        # отказывает в Stop-разборе на не-машинном финале (`canonical_final_unproven`).
        # Пропускаем Stop-разбор ТОЛЬКО когда: это не Stop-handoff и не --refinement-unbound,
        # .debrief-handoff.json отсутствует, .debrief-binding.json уже существует,
        # rebuild() действительно отработал по ветке human_edited_transcript и файл
        # не менялся гонкой за время rebuild() (выходной круг 2 №1209, C1 + I1).
        human_unchanged = False
        if edited_before is not None and isinstance(outcome, pathlib.Path) and final_proof["sha256"] is None:
            try:
                human_unchanged = live_sidecar.sha(live.read_text(encoding="utf-8")) == live_sidecar.sha(edited_before)
            except (OSError, UnicodeDecodeError):
                human_unchanged = False
        human_rebuild_without_handoff = (
            handoff is None
            and "--refinement-unbound" not in sys.argv[2:]
            and not debrief_pipeline.handoff_path(live).exists()
            and debrief_pipeline.binding_path(live).exists()
            and human_unchanged
        )
        if refine_attempted and refinement_error is None:
            if human_rebuild_without_handoff:
                graph_refinement_args = ["--skip-legacy-debrief", "--debrief-human-skip"]
                log("стенограмма правлена вручную — уточнённый разбор (debrief-binding) "
                    "пропущен; обновляю минутки, саммари и граф")
            else:
                try:
                    parent_proof = debrief_pipeline.prepare_for_graph(
                        live, cfg, handoff=handoff,
                        final_sha=final_proof["sha256"] if isinstance(outcome, pathlib.Path) else None)
                    if parent_proof is None:
                        graph_refinement_args = ["--skip-legacy-debrief", "--debrief-empty"]
                    else:
                        graph_refinement_args = ["--skip-legacy-debrief", "--refine-before-archive",
                                                 parent_proof, "--debrief-parent-ack"]
                except Exception as error:  # noqa: BLE001 — preserve the canonical rebuild and archive
                    refinement_error = f"Уточнение разбора не завершено: {type(error).__name__}: {error}"
                    log(refinement_error)
        # Профиль мог выключить узлы графа (`sufler.graph: false`). Сам
        # graph_updater при этом всё равно нужен: архив встречи, копии в
        # vault и post_meeting_hook живут там же и от модели не зависят.
        graph_on = install_profile.graph_enabled(cfg)
        if not graph_on:
            log("граф выключен профилем (sufler.graph: false) — "
                "узлы не строим, архив и копии собираем")
        publish(status.processing, live, "updating_graph")
        _yield_to_live("разбор графа")   # graph_updater ждёт и сам — здесь ради честного лога
        result = subprocess.run(
            [sys.executable, str(CODE / "src" / "graph_updater.py"), str(live)]
            + graph_refinement_args,
            check=False,
        )
        if result.returncode == EXIT_NO_SPEECH:
            if parent_proof is not None:
                debrief_pipeline.parent_publication(live, parent_proof, reject=True)
            # Тишину повторять бессмысленно: статус честно говорит, что речи
            # в записи нет, и подбор незавершённых сюда больше не вернётся.
            log("в записи нет речи — граф не трогаем")
            publish(status.no_speech, live)
            return
        if refinement_error is not None:
            raise RuntimeError(refinement_error)
        if result.returncode == EXIT_NO_GRAPH:
            # Архив, копии и хук собраны, а узлов графа нет: статус — ошибка,
            # чтобы retry_unfinished вернулся, когда модель оживёт.
            raise RuntimeError("модель не дала разбор — граф не обновлён "
                               "(архив встречи собран, повторим позже)")
        if refine_attempted and result.returncode == EXIT_SHORT_REFINED:
            graph_on = False
        elif result.returncode:
            raise RuntimeError(f"graph_updater завершился с кодом {result.returncode}")
        # Заметку встречи создаёт разбор в узлы: выключен профилем — её нет
        # и быть не должно, и требовать её значило бы ронять готовую встречу.
        note = find_meeting_note(cfg, live, newer_than=pipeline_started - 2) if graph_on else None
        if graph_on and note is None:
            raise RuntimeError("заметка встречи не создана")
        if not status.has_transcript(live):
            raise RuntimeError("финальная стенограмма не найдена")
        # Признак и причину считает ready() по тексту того файла, который
        # найдёт find_final_transcript: после переименования шагом графа
        # исходного пути уже нет, а плашка — в файле с темой. Флаг через
        # пайплайн врал бы в обе стороны (№501). Код отказа пересборки — иное:
        # это факт прогона, а не содержимое файла, и знает его только конвейер.
        if parent_proof is not None:
            accepted = debrief_pipeline.parent_publication(live, parent_proof)
            try:
                # Only the accepted derivative is delivered here: the child has
                # already copied the transcript/minutes and other artifacts.
                from graph_updater import publish_accepted_debrief
                delivery_graph = note.parent.parent if note is not None else graphs.graph_dir(cfg)
                delivery_stamp = (note.stem if note is not None else
                                  meeting_stamp.graph_key(accepted.parent, accepted.stem, delivery_graph))
                publish_accepted_debrief(accepted, delivery_graph, delivery_stamp)
            except Exception as delivery_error:  # noqa: BLE001 — optional copies cannot invalidate acceptance
                log(f"копии принятого разбора не обновлены ({type(delivery_error).__name__})")
        publish(status.ready, live, note, skipped)
    except Exception as e:  # noqa: BLE001 — статус ошибки обязан пережить процесс
        if parent_proof is not None:
            try:
                debrief_pipeline.parent_publication(live, parent_proof, reject=True)
            except Exception as rollback_error:  # noqa: BLE001 — preserve the original processing error
                log(f"откат уточнённого разбора отложен ({type(rollback_error).__name__})")
        log(f"обработка не завершена ({type(e).__name__}: {e})")
        publish(status.failed, live, f"{type(e).__name__}: {e}")
        raise
    finally:
        if queue is not None:
            queue.close()   # отпускаем очередь: следующая пересборка может стартовать
    # Своя встреча готова — значит конвейер жив и LLM отвечает. Лучший момент
    # вернуться к тем, кому в прошлый раз не повезло. Повтор — после очереди и
    # вне перехвата статуса: его сбой не красит готовую встречу в «ошибку», а
    # ожидание чужой встречи не держит очередь пересборок (круги 1–3 по №514);
    # ребёнок берёт очередь сам.
    if os.environ.get("CHAROITE_NO_RETRY") != "1":
        retry_unfinished(status)


if __name__ == "__main__":
    # корень данных называет тот, кто запускает: приложение и демон передают
    # CHAROITE_ROOT, ручной запуск без него получает рецепт и код 5 (№340)
    from charoite_paths import name_data_root_or_exit
    name_data_root_or_exit(__file__)
    main()
