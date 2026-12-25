"""Суфлёр-демон для UI: события NDJSON в stdout, команды из stdin.

События:  {"type":"status","text":...} | {"type":"transcript","ts":"HH:MM:SS","text":...}
          {"type":"stt_progress","backlog_seconds":...} — пульс именно STT,
          отдельно от heartbeat главного потока
          {"type":"hb","stt_stage":...,"stt_stalled":bool,
          "recording_ok":bool} — main-thread probe; не является прогрессом STT
          {"type":"thesis","text":...}  | {"type":"hint","text":...,"manual":bool}
          {"type":"hint_done","manual":bool} — manual: стрим запрошен человеком
          (вопрос/⌘⏎/протокол), не авто-циклом; панель по нему решает, что
          вправе гасить карточку (старый UI поле просто не читает)
Команды (stdin, по строке): hint | summary | expand [тема] | stop
"""
from __future__ import annotations

import contextlib
import datetime as dt
import functools
import hashlib
import json
import os
import pathlib
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from collections import deque

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import deps  # noqa: E402

deps.explain_missing()      # запущено не из .venv — скажем рецепт, а не трейсбек

import yaml  # noqa: E402

import action_items  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
import autostop as autostop_rules  # noqa: E402
import channel_labels  # noqa: E402
import cloud  # noqa: E402
import owner_voice  # noqa: E402
import speech_gate  # noqa: E402
import frame_drops  # noqa: E402
from charoite_graph import embed_door  # noqa: E402
import llm as llm_mod  # noqa: E402
from exit_codes import EXIT_PRIVACY_REFUSED, EXIT_ROOT_UNNAMED  # noqa: E402
from meeting_processing import MeetingStatusStore  # noqa: E402
from meeting_thread import Thread as MeetingThread  # noqa: E402
import channel_trace  # noqa: E402
import decision_gate  # noqa: E402
import live_nemotron  # noqa: E402
import live_sidecar  # noqa: E402
import debrief_pipeline  # noqa: E402
import machine_power  # noqa: E402
import meeting_source  # noqa: E402
import model_ledger  # noqa: E402
import privacy  # noqa: E402

import question_filter  # noqa: E402
import speaker_names  # noqa: E402
import stt_runtime  # noqa: E402
import thesis_rules  # noqa: E402
import threads  # noqa: E402
import voice_pitch  # noqa: E402
from audio import AudioHub, keep_days_refusal, resolve_record_keep_days  # noqa: E402
from llm import LLM  # noqa: E402
from stt import STT  # noqa: E402
from transcript import MINUTES_DRAFT_MARK, Transcript, _speech_speakers, is_noise  # noqa: E402

import brain  # noqa: E402
import file_locks  # noqa: E402
import graphs  # noqa: E402
import hint_guard  # noqa: E402
import live_gate  # noqa: E402
import meeting_stamp  # noqa: E402

from charoite_paths import (
    LOG_KINDS,
    MODELS_DIR,
    background_cmd,
    background_popen_kwargs,
    code_root,
    log_path,
    meeting_log,
    sweep_globs,
    harden_existing,
    harden_umask,
    resolve_root,
    secure_dir,
    require_data_root,
    RootNotNamed,
)


#: Пачек прогрева кэша векторов ядер за один проход: ~4 с работы эмбеддера, не минута.
#: Цикл дежавю удалён (№775: 18,6 строки на встречу, по теме 2 из 10); дверь
#: `deja_vu_embed` и прогрев `warm_core_vectors` оставлены под смысловой допуск
#: ядер на авто-⏮ (этап 2 №776) — читателя в демоне до него нет.
WARM_BATCHES = 4


def deja_vu_embed(cfg: dict, texts: list[str]) -> list[list[float]]:
    """Векторы для дежавю. 20 с, не 120: эмбеддинг занимает ~0.2 с, и если Ollama
    занят тяжёлой генерацией — лучше пропустить проход дежавю, чем держать поток
    заблокированным две минуты. keep_alive=None: дежавю делит слот с чат-моделью
    и не держит bge-m3 резидентом.

    Дверь собирается на каждый ВЫЗОВ — пачку прогрева или запрос прохода, адрес и
    модель из текущего конфига; срок 20 с — тоже на вызов. Потолок прохода на
    занятой машине — `WARM_BATCHES` × 20 с на прогрев плюс 20 с на запрос.

    Функцией модуля, а не строкой в замыкании `main()`: поведение (тело запроса
    без keep_alive) проверяет тест, а не поиск по исходнику (выходной круг 1 по
    №423, DS I2)."""
    return llm_mod.embedder(cfg, keep_alive=None).run(texts, 20)


def warm_core_vectors(cores, vecs: dict, embed, max_batches: int = WARM_BATCHES) -> int:
    """Добрать векторы ядер в кэш дежавю пачками двери, не больше `max_batches`
    за проход; удачная пачка ложится в кэш сразу, сбой — конец прохода.

    Одним вызовом на весь граф дверь отвечает «всё или ничего», а 800 ядер не
    укладывались в 20 с на машине, занятой встречей, — кэш не грелся никогда,
    а каждый проход платил за полную перепосылку (круг 1 по коду №358, Opus
    I1). Возвращает, сколько ядер добавлено.
    """
    fresh = [p for p in cores if p.stem not in vecs]
    добавлено = 0
    for старт in range(0, min(len(fresh), max_batches * embed_door.EMBED_BATCH_TEXTS),
                       embed_door.EMBED_BATCH_TEXTS):
        пачка = fresh[старт:старт + embed_door.EMBED_BATCH_TEXTS]
        payload = []
        for p in пачка:
            txt = p.read_text(encoding="utf-8")
            m = re.search(r"## Статус\n(.+)", txt)
            st = re.sub(r"_\(.*?\)_", "", m.group(1)).strip() if m else ""
            payload.append(f"{p.stem}. {st}"[:400])
        got = embed(payload)
        if len(got) != len(пачка):
            break
        for p, v in zip(пачка, got):
            vecs[p.stem] = v
        добавлено += len(пачка)
    return добавлено


STT_PRODUCER_CUTOFF_S = 5.0


def cut_stop_producers(hub, grounded_feed, timeout: float = STT_PRODUCER_CUTOFF_S) -> list[str]:
    """Cut live producers before export even when hub.stop itself fails.

    Legacy meetings (no grounded feed) keep the old propagate-on-failure
    behaviour exactly; only the grounded path gets the visible fallback.
    """
    if grounded_feed is None:
        hub.stop()
        return []
    def merge(reasons: list[str]) -> None:
        existing = [r for r in (getattr(grounded_feed, "producer_cutoff_failure", None) or "").split(",") if r]
        for reason in reasons:
            if reason and reason not in existing:
                existing.append(reason)
        grounded_feed.producer_cutoff_failure = ",".join(existing) or None

    late = []
    try:
        hub.stop()
    except Exception as error:  # noqa: BLE001 - Stop still must cut and export
        merge(["hub_stop_failed"])  # recorded before waiting, so a wait failure cannot hide it
        print("grounded feed: hub.stop failed, producers were cut with the fallback: "
              + type(error).__name__, file=sys.stderr)
        try:
            late = wait_live_producers(timeout)
        except Exception as wait_error:  # noqa: BLE001 - cleanup continues and failure is visible
            merge(["cutoff_wait_failed"])
            print("grounded feed: producer cutoff wait failed: " + type(wait_error).__name__,
                  file=sys.stderr)
    else:
        late = wait_live_producers(timeout)
    if late:
        merge(late)
        print("grounded feed: producers survived Stop cutoff: " + ",".join(late), file=sys.stderr)
    return late


def close_grounded_export(grounded_feed, transcript: Transcript) -> bool:
    """Bind the Stop snapshot to this transcript and its capture epoch."""
    return grounded_feed.close(
        export_path=transcript.path.with_name(transcript.path.name + ".grounded.json"),
        session_epoch=transcript.stamp,
        request_id=f"close-{transcript.stamp}",
    )


def wait_live_producers(timeout: float = STT_PRODUCER_CUTOFF_S) -> list[str]:
    """Give the audio/STT/transcript producers a bounded, visible cutoff before export.

    A drain-to-empty does not protect against a portion accepted after the empty
    batch: the producer must reach its own end first, otherwise Stop silently
    loses the tail. Returns the names that refused to stop in time.
    """
    deadline = time.monotonic() + timeout
    names = {"stt-loop", "thread-loop"}
    targets = [t for t in threads.ours() if t.name in names]
    late = []
    for thread in targets:
        thread.join(max(0.0, deadline - time.monotonic()))
        if thread.is_alive():
            late.append(thread.name)
    return late


def _root() -> pathlib.Path:
    """Resolve the data root at call time: configuration may change after import."""
    return resolve_root(__file__)
CODE = code_root(__file__)         # src/ и scripts/ — рядом с этим файлом
THESIS_EVERY = 40.0     # автотезисы: раз в N секунд по новым фразам
MINUTES_EVERY = 600.0   # живой черновик минуток: раз в N секунд, пока он свежий (№808: 4 → ≈1,5 мин
                        # основной модели на час; после стопа минутки всё равно строит пересборка)
MINUTES_RETRY = 150.0   # первого черновика нет или такт уступил — следующая попытка раньше, а не через 600 с
THINK_MAX_CHARS = 6_000  # тезисы: потолок свежего фрагмента в промпте (~четверть num_ctx)
HINT_EVERY = 75.0       # автоподсказки: не чаще, чем раз в N секунд
HINT_MIN_NEW = 220      # и только если накопилось столько новых знаков разговора
HINT_RETRY = 20.0       # сорвалась (модель занята) — следующая попытка раньше, а не через 75 с
THREAD_TICK = 30.0      # нить встречи: как часто СМОТРИМ, набежал ли разговор
THREAD_MIN_NEW = 900    # и сколько новых знаков нужно, чтобы позвать модель
STT_PROGRESS_EVERY = 5.0   # отдельный пульс потребителя; главный hb его не заменяет
STT_LAG_LOG_EVERY = 30.0   # цифры отставания в daemon.err.log без спама
# Сводка по STT раз в пять минут — при ЛЮБОМ состоянии. Строка отставания
# пишется только когда очередь растёт, а на спокойной машине этого не бывает:
# 28.08 четыре встречи подряд прошли без единого лага, и цифр по STT не
# осталось вовсе. Без периодической сводки здоровые встречи молчат, и судить
# о конвейере приходится по единственному плохому дню.
STT_SUMMARY_EVERY = 300.0
# heartbeat для watchdog UI: главный тред жив → hb каждые 30с; тишина 100с
# при живом процессе = зависание, UI перезапустит демон. Порог stalled —
# только диагностика; решение о рестарте остаётся за 100-секундным
# watchdog приложения. Цифры живут здесь, рядом с объяснением, а не
# дефолтами в stt_runtime (ревью 22.08, Sonnet 5).
MAIN_HB_EVERY = 30.0
STT_STALL_THRESHOLD = 30.0
STT_STALL_LOG_EVERY = 30.0

_out_lock = threading.Lock()
# Общий стоп: emit ставит его, когда приложение закрыло свой конец пайпа.
# Ссылка на событие main появляется при старте — до неё emit просто молчит.
_stop_event: threading.Event | None = None


def emit(obj: dict):
    """Событие в приложение. Смерть читателя — повод завершиться штатно.

    Раньше исключение отсюда летело в вызывающий поток. Если это был stt_loop
    (единственное место, где emit стоял вне try), поток умирал молча: главный
    цикл продолжал слать hb, watchdog приложения видел «демон жив», а
    транскрипция стояла. Ровно этот профиль наблюдался 20.07 — «встреча шла,
    транскрипция молча стояла 20 минут».
    """
    try:
        with _out_lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        return True
    except (BrokenPipeError, ValueError):
        # Приложение закрылось или перезапустилось: доигрывать некому.
        # Ставим общий стоп — main дойдёт до finally и сохранит встречу.
        if _stop_event is not None:
            _stop_event.set()
        return False


def _content_age(hub) -> str:
    """Возраст содержимого канала собеседников для пульса (№654): агрегат, по нему
    сверяется живой признак мёртвого канала на следующих встречах."""
    age = hub.health_snapshot().get("channels", {}).get("blackhole", {}).get("content_age_seconds")
    return "-" if age is None else f"{age:.0f}"


def quiet_loop_warn(tag: str):
    """Голос для вспомогательного контура, который раньше молчал.

    разметка/имена глотали ЛЮБОЕ исключение через pass: отказ
    name_loop (имена не появятся всю встречу) снаружи неотличим от «имён
    не звучало» — тот же класс тихой деградации, что чинили в пересборке
    (names_pending, аудит 14.08). Совсем убрать except нельзя — контуры
    вспомогательные и не должны ронять встречу; поэтому статус. Эмитим при
    СМЕНЕ текста ошибки, а не каждый проход 40-90-секундного цикла: одна
    и та же беда (модель встала) сыпала бы статусами до конца встречи.
    """
    last: dict[str, str | None] = {"msg": None}

    def warn(e: Exception) -> None:
        msg = f"{tag}: {type(e).__name__}: {e}"
        if msg != last["msg"]:
            last["msg"] = msg
            emit({"type": "status", "text": f"{msg} — контур продолжает"})

    return warn


_hint_file_lock = threading.Lock()   # шесть контуров пишут в один файл


def append_hint(tr_path: pathlib.Path, header: str, body: str):
    """Дозапись в _hints.md. Полный диск/недоступная папка не должны молча
    убивать вечный тред (open стоял вне try в трёх контурах).

    Заголовок и тело — без пути машины: архив копирует файл байт в байт,
    а инструмент подсказок отдаёт его клиенту.
    """
    try:
        header, _n = privacy.scrub_local_paths(header)
        body, _n = privacy.scrub_local_paths(body)
        hpath = tr_path.with_name(tr_path.stem + "_hints.md")
        with _hint_file_lock, hpath.open("a", encoding="utf-8") as f:
            f.write(f"\n## {header}\n{body}\n")
    except Exception as e:  # noqa: BLE001
        emit({"type": "status", "text": f"запись подсказок: {e}"})


def minutes_document(text: str) -> str:
    """Минутки перед записью: путь машины снят. Оба писателя демона —
    черновик и ручной «Протокол» — пишут эти байты и передают их же в
    ``note_minutes_written``."""
    scrubbed, _n = privacy.scrub_local_paths(text)
    return scrubbed


def write_minutes(mpath: pathlib.Path, text: str, note) -> str | None:
    """Финальные минутки на диск: скраб пути машины, запись через tmp и
    replace (общий ``safe_write.write_text``), затем ``note`` с теми же
    байтами — по ним пересборка узнаёт нетронутый автотекст. Скраб здесь —
    страховка писателя поверх скраба входа ``meeting_source.finish_minutes``
    (идемпотентен): у пересборки и MCP ``write_minutes`` нет, их скраб — только
    во входе, снимать его оттуда нельзя.

    Возвращает записанный текст. Запись отклонена гейтом писателя — None и
    без ``note``: хеш в live.json обязан описывать байты на диске, иначе
    пересборка приняла бы чужой файл за свой автотекст. Ошибка записи идёт
    вызывающему, ``note`` не зовётся."""
    doc = minutes_document(text)
    if not safe_write.write_text(mpath, doc):
        return None
    note(doc)
    return doc


def minutes_draft(text: str) -> str:
    """Черновик минуток: путь машины снят, маркер черновика — первая строка."""
    return MINUTES_DRAFT_MARK + "\n" + minutes_document(text)


#: Фраза для человека по виду отказа двери модели (`llm.failure_kind`). Вида нет в
#: таблице — строка ошибки с типом: битый ответ, прочий HTTP и не-модель (диск,
#: звук) не притворяются «занятой моделью» (№454).
SHORT_ERROR_PHRASES = {
    "queue": "модель занята",
    "unavailable": "облако недоступно",
    "unreachable": "сервер модели не отвечает",
    "timeout": "модель не ответила вовремя",
}


def short_error(e: BaseException) -> str:
    """Ошибка модели одной строкой для человека: «занята», «не отвечает», а не
    стек requests с URL и портом на пол-экрана. Решает вид отказа у двери, а не
    подстрока в тексте: «503» в пути или причине не делало ошибку очередью."""
    phrase = SHORT_ERROR_PHRASES.get(llm_mod.failure_kind(e))
    return phrase if phrase is not None else f"{type(e).__name__}: {str(e)[:80]}"


def report_drop_once(reporter: list, msg: str) -> None:
    """Сказать о переполнении очереди кадров — из своего потока и одним глашатаем
    за раз: зажатый stdout не плодит потоки (DS r2), а аудио-поток не пишет в
    stdout сам (luna r1 по #457). Ручка кладётся до старта: проверку «глашатай
    жив» делает аудио-поток на следующем переполнении (выходной круг 1 по #658)."""
    if reporter[0] is not None and reporter[0].is_alive():
        return
    reporter[0] = threads.spawn(emit_error, args=(msg,), name="frame-drop-report",
                                role="meeting", start=False,
                                detached="глашатай переполнения очереди живёт, пока живо подключение")
    reporter[0].start()


_last_error: dict[str, float] = {}
_ERROR_REPEAT_S = 300.0


def emit_error(text: str, reason: str = ""):
    """Статус о сбое: приложение красит его как отказ, обычный статус — нет.

    Один и тот же текст не чаще раза в пять минут: с мёртвой моделью нить
    ретраит каждый тик и слала бы «модель занята» до конца встречи (тот же
    приём, что quiet_loop_warn — «на смене текста»).

    `reason` — машинная причина рядом с человеческим текстом: приёмник,
    решающий «повторять ли запуск», обязан читать значение, а не искать
    подстроку (№277, №310). Незнакомые ключи `consume` игнорирует, поэтому
    поле безопасно для старых сборок приложения.
    """
    now = time.monotonic()
    if now - _last_error.get(text, -_ERROR_REPEAT_S) < _ERROR_REPEAT_S:
        return
    _last_error[text] = now
    событие = {"type": "status", "text": text, "error": True}
    if reason:
        событие["reason"] = reason
    emit(событие)


def _record_graph_read_error(errors: list[str] | None, scope: str) -> None:
    if errors is not None and scope not in errors:
        errors.append(scope)


def _list_graph_markdown(
    folder: pathlib.Path, *, errors: list[str] | None = None, scope: str = "graph"
) -> list[pathlib.Path]:
    try:
        if not folder.exists():
            return []
        return sorted(folder.glob("*.md"))
    except OSError:
        _record_graph_read_error(errors, scope)
        return []


def startup_graph_warning(
    errors: list[str] | tuple[str, ...], *, partial: bool, lang: str = "ru"
) -> dict | None:
    """Sticky info status for unreadable startup graph files (never leaks local paths)."""
    if not errors:
        return None
    if partial:
        text = (
            "Часть файлов графа недоступна — запись идёт с неполными стартовыми подсказками"
            if lang == "ru"
            else "Some memory graph files are unreadable — recording continues with partial startup context"
        )
    else:
        text = (
            "Нет доступа к файлам графа — запись идёт без стартовых подсказок из графа"
            if lang == "ru"
            else "Memory graph files are unreadable — recording continues without startup graph context"
        )
    return {
        "type": "status",
        "text": text,
        "sticky": True,
        "topic": stt_runtime.TOPIC_GRAPH_READ,
    }


def start_brief(cfg: dict, *, errors: list[str] | None = None) -> str:
    """Компактный бриф последней встречи для стартовой карточки подсказок.

    Файловый парс без моделей: старт должен быть мгновенным. Только основной
    граф — соседние сферы vault (личные) в рабочий бриф не подмешиваются.
    """
    gdir = graphs.graph_dir(cfg)
    meetings = _list_graph_markdown(gdir / "Встречи", errors=errors, scope="brief") if gdir else []
    if not meetings:
        return ""
    last = meetings[-1]
    try:
        text = last.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        # Файл графа может быть нечитаем ровно на старте: iCloud отдал
        # placeholder, права, битый диск. Бриф — украшение, а не условие
        # запуска: демон обязан подняться и без него (аудит 0.46.0).
        _record_graph_read_error(errors, "brief")
        return ""
    title = last.stem
    for line in text.splitlines():
        if line.startswith("# "):
            title = line[2:].strip()
            break
    lines: list[str] = [f"📚 Прошлая встреча: {title}"]
    if "## Решения" in text:
        sec = text.split("## Решения", 1)[1].split("\n## ", 1)[0]
        dots = [ln.strip() for ln in sec.splitlines() if ln.strip().startswith("- ")][:4]
        if dots:
            lines.append("Договорились:")
            lines += [f"  {d}" for d in dots]
    open_tasks = text.count("- [ ]")
    if open_tasks:
        lines.append(f"Открытых задач: {open_tasks}")
    return "\n".join(lines)[:900] + "\n"


def load_known_people(cfg: dict, *, errors: list[str] | None = None) -> list[str]:
    """Канон имён из узлов Люди/ графа; отказ доступа не роняет старт записи."""
    gdir = graphs.graph_dir(cfg)
    if gdir is None:
        return []
    return sorted(q.stem for q in _list_graph_markdown(gdir / "Люди", errors=errors, scope="people"))


def load_graph_context(cfg: dict, *, errors: list[str] | None = None) -> str:
    """Память прошлых встреч из Obsidian-графа: MOC, последние встречи и по выбору локальная сводка дня."""
    from charoite_graph import temporal_ledger

    gdir = graphs.graph_dir(cfg)
    limit = int(cfg["sufler"].get("graph_context_chars", 2500))
    if gdir is None:
        return ""
    try:
        if not gdir.exists():
            return ""
    except OSError:
        _record_graph_read_error(errors, "context")
        return ""
    separator = "\n---\n"
    parts: list[str] = []
    moc = gdir / "_MOC.md"
    try:
        if moc.exists():
            parts.append(moc.read_text(encoding="utf-8", errors="ignore")[:1200])
    except OSError:
        _record_graph_read_error(errors, "context")
    meetings = _list_graph_markdown(gdir / "Встречи", errors=errors, scope="context")
    for m in meetings[-2:]:
        try:
            parts.append(m.read_text(encoding="utf-8", errors="ignore")[:900])
        except OSError:
            _record_graph_read_error(errors, "context")
    if (cfg["sufler"].get("daily_graph_prep") is True
            and not privacy.cloud_live_enabled(cfg)
            and privacy.llm_engine(cfg) != "cloud"
            and privacy.is_loopback_url(privacy.chat_model_url(cfg))):
        try:
            data_dir = _root() / "data"
            prep = temporal_ledger.read_valid_meeting_prep(
                data_dir / "meeting_prep_today.md", data_dir=data_dir,
                expected_graph_id=temporal_ledger.graph_identity_hash(gdir),
                today=dt.date.today().isoformat(),
            )
        except OSError:
            _record_graph_read_error(errors, "context")
            prep = ""
        if prep:
            # Reserve at most a quarter for the brief when the existing context is full.
            reserve = min(len(prep), 1200, limit // 4)
            available = max(0, limit - reserve - len(separator) * len(parts))
            total = sum(map(len, parts))
            if total > available:
                parts = [part[:len(part) * available // total] for part in parts]
            parts.append(prep[:1200])
    return separator.join(parts)[:limit]


def _prune_graph_logs(cfg: dict) -> None:
    """Логи графа стареют по тому же сроку, что и записи.

    На каждую встречу создавался logs/graph_<штамп>.log, и не удалял их никто.
    В них попадают имена участников, названия ядер и куски цитат — то есть
    содержимое встреч, на которое ретеншн record_keep_days не распространялся.
    За год это тысячи файлов с личными данными в каталоге, про который никто
    не помнит.
    """
    logs = _root() / "logs"
    if not logs.is_dir():
        return
    keep_days = resolve_record_keep_days(cfg.get("audio", {}).get("record_keep_days", 2))
    if keep_days is None:
        return
    cutoff = time.time() - max(keep_days, 1) * 86400
    # cloud_review_*.log — тот же класс: имена файлов встречи (тема стоит в
    # имени), счётчики и stderr CLI. Имя другое, поэтому ретеншн его не
    # видел (аудит 16.08). retry_*.log — stdout повторной пересборки:
    # маппинг имён участников, тема, stderr LLM — тоже жил вечно
    # (аудит DeepSeek 16.08). recover_*.log — stdout восстановления после
    # падения демона: то же содержимое плюс сырой отказ движка с путями машины
    # (№495, выходной круг 1, I1). nemotron_live_* — журнал тени потока Nemotron
    # (числа) и stderr её ребёнка (пути машины в трассировках): тот же срок
    # (№478 A2, выходной круг 1). Виды и глобы — из реестра LOG_KINDS (№514): там же
    # общий журнал графовых решений с его ротацией .old и вывод уборки импорта;
    # замок пересборки ретеншн не трогает (№528).
    # set: глоб `graph_*.log` покрывает и общий журнал graph_unlinked.log — у обоих видов
    # одна политика срока, пересечение держит тест (выходной круг 1 по №514 PR 2, M1)
    for old in sorted({p for entry in LOG_KINDS.values() for pattern in sweep_globs(entry)
                       for p in logs.glob(pattern)}):
        try:
            if old.stat().st_mtime < cutoff:
                old.unlink(missing_ok=True)
        except FileNotFoundError:
            continue


# Папка импорта приложения — её выбирает владелец во вкладке «Внешняя запись»
# (UserDefaults приложения); CLI и сборки без приложения задают её в
# config.yaml (audio.import_dir). Обе — законные папки импорта, у каждой свои
# копии, демон чистит обе.
IMPORT_DEFAULTS_DOMAIN = "ai.charoite.app"
IMPORT_DEFAULTS_KEY = "charoite.importDir"
IMPORT_PRUNE_TIMEOUT = 300
_PRUNE_MARK = re.compile(r"^prune=copies:(\d+),archive:(\d+),temporaries:(\d+)", re.M)


def _app_import_folder() -> pathlib.Path | None:
    """Выбор владельца в приложении: `defaults read ai.charoite.app charoite.importDir`.
    Нет ключа, нет папки, нет `defaults` — None."""
    try:
        r = subprocess.run(["defaults", "read", IMPORT_DEFAULTS_DOMAIN, IMPORT_DEFAULTS_KEY],
                           capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    raw = r.stdout.strip() if r.returncode == 0 else ""
    if not raw:
        return None
    folder = pathlib.Path(raw).expanduser()
    return folder if folder.is_dir() else None


def _import_folders(cfg: dict) -> list[pathlib.Path]:
    """Папки импорта для ретеншна копий: `audio.import_dir` из config.yaml И
    выбор владельца в приложении — обе, если различаются. Мёртвый путь в
    конфиге не глушит уборку живой папки и не молчит: строка в stderr
    (Important GLM r1 по №170)."""
    found: list[pathlib.Path] = []
    raw = (cfg.get("audio") or {}).get("import_dir")
    if raw:
        folder = pathlib.Path(str(raw)).expanduser()
        if folder.is_dir():
            found.append(folder)
        else:
            print(f"ретеншн импорта: audio.import_dir={raw} — папки нет, пропускаю",
                  file=sys.stderr, flush=True)
    app = _app_import_folder()
    if app is not None and app not in found:
        found.append(app)
    return found


def _prune_one_import_folder(folder: pathlib.Path) -> None:
    """Один прогон `import_meeting.py --prune` — тем же скриптом, что зовёт
    приложение. Вывод ребёнка идёт в файл, а не в пайп: демон может выйти
    посреди уборки (встреча кончилась), и ребёнок, писавший в закрытый пайп,
    падал бы на BrokenPipe с недобитыми копиями (Minor GLM r1). Итог читается
    по машинному маркеру `prune=copies:N,archive:M`."""
    # Лог — на папку: обе папки могут зваться одинаково, а сирота-ребёнок
    # прошлого демона ещё пишет в свой файл, когда новый открывает «w»
    # (Minor GLM r2)
    safe_name = re.sub(r"[^-\w]", "_", folder.name)
    log = log_path(_root(), "import_prune", safe_name)
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "w", encoding="utf-8") as out:
            r = subprocess.run([sys.executable, str(CODE / "scripts" / "import_meeting.py"),
                                "--prune", str(folder)],
                               stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                               timeout=IMPORT_PRUNE_TIMEOUT)
        text = log.read_text(encoding="utf-8", errors="replace")
        if r.returncode != 0:
            print(f"ретеншн импорта ({folder}): код {r.returncode}: {text.strip()[-300:]}",
                  file=sys.stderr, flush=True)
            return
        m = _PRUNE_MARK.search(text)
        if m is None:
            # Дрейф формата маркера в ребёнке не должен выглядеть как «ничего
            # не удалено» (Minor GLM r2)
            print(f"ретеншн импорта ({folder}): маркера итога нет — {text.strip()[-200:]}",
                  file=sys.stderr, flush=True)
            return
        copies, archive, temporaries = (int(g) for g in m.groups())
        if copies + archive + temporaries:
            parts = [f"удалено копий — {copies}"]
            if archive:
                parts.append(f"аудио-исходников в архиве — {archive}")
            if temporaries:
                parts.append(f"брошенных временных файлов — {temporaries}")
            emit({"type": "status", "text": "Ретеншн импорта: " + ", ".join(parts)})
    except (OSError, subprocess.SubprocessError) as e:
        print(f"ретеншн импорта ({folder}): {e}", file=sys.stderr, flush=True)


def _prune_import_folder(cfg: dict) -> threading.Thread:
    """Ретеншн копий импорта из демона — в фоне и с потолком времени.

    Приложение чистит done/ и аудио-«Исходник» в архиве раз в шесть часов —
    но только пока запущено; при закрытом приложении копии переживали
    import_keep_days сколько угодно (критика GLM r1/r2 по #496, №170).
    Демон добирает на каждом старте встречи (он и поднимается под встречу) —
    в том числе в установках без приложения, где чистить было некому. Уборка —
    не повод задержать встречу: и `defaults read`, и subprocess живут в
    отдельном потоке (подвисший cfprefsd держал бы старт до 10 с — Minor
    GLM r1), любая ошибка — строка в stderr, не исключение.
    """
    def run():
        for folder in _import_folders(cfg):
            _prune_one_import_folder(folder)

    return threads.spawn(run, name="import-prune", role="process",
                         detached="уборка копий импорта живёт, пока идёт встреча")


#: Пауза перед второй пробой «том без flock» (`_volume_without_flock`).
NO_FLOCK_CONFIRM_S = 0.5


def _confirm_pause(seconds: float) -> None:
    """Шов паузы подтверждения: тесты подменяют его, а не общий `time.sleep`."""
    time.sleep(seconds)


def _maybe_exists(path: pathlib.Path) -> bool:
    """Сбой проверки (EACCES, EIO) — «не знаем», считаем файл на месте: канал
    тогда не голосует за «том без flock», встреча остаётся под защитой
    (opusfix5 Haiku I2)."""
    try:
        return path.exists()
    except OSError:
        return True


def _has_sound(pcm: pathlib.Path) -> bool:
    """Маркер сироты — непустой `.pcm`. Пустой (писатель убит до первого блока)
    восстанавливать нечего; маркером он делал встречу сиротой на каждом старте с
    придержанным ретеншном (финальный Opus I1а). Снимать его не нужно никому:
    ретеншн уберёт по сроку, а снять пересборкой нельзя — писатель без заявки
    неотличим от убитого (opusfix1 DS C1). Сбой stat (и файл, пропавший после
    обхода) — «не знаем», маркер: дальше решает проба."""
    try:
        return pcm.stat().st_size > 0
    except OSError:
        return True


def _volume_without_flock(rec_dir: pathlib.Path, stamp: str) -> bool:
    """Все непустые `.pcm` встречи без готового `.wav` отвечают NO_FLOCK:
    пересборка их не сконвертирует (`pcm_to_wav` на NO_FLOCK отказывает), и
    встреча была бы сиротой навсегда. Один TAKEN или BUSY — flock на томе есть,
    восстанавливаем (opusfix2 Haiku C1). Сбой открытия не голосует (opusfix1
    DS I3). Канал с готовым `.wav` не голосует: финал из него соберётся на любом
    томе, а остаток `.pcm` рядом живёт до срока хранения и сиротой встречу с
    финалом не делает (`_final_beside_leftovers`, opusfix4 DS C1). Проба — одна
    попытка на канал: BUSY (дверь пересборки прежнего демона) не держит старт
    записи (opusfix3 DS I3). NO_FLOCK `acquire_outcome` не повторяет — ответ
    подтверждает вторая проба через паузу в `_recover_orphans`."""
    pcms = [p for label in meeting_stamp.RECORDING_LABELS
            if _has_sound(p := meeting_stamp.recording_path(rec_dir, stamp, label, "pcm"))
            and not _maybe_exists(meeting_stamp.recording_path(rec_dir, stamp, label, "wav"))]
    outcomes = []
    for pcm in pcms:
        try:
            with pcm.open("rb") as f:
                outcomes.append(file_locks.acquire_outcome(f, attempts=1))
        except OSError:
            continue
    return bool(outcomes) and all(o == file_locks.NO_FLOCK for o in outcomes)


def _final_beside_leftovers(rec_dir: pathlib.Path, stamp: str, live: pathlib.Path) -> bool:
    """Финал встречи уже собран, а `.pcm` рядом с `.wav` — остаток, а не
    сирота: у каждого канала со звуком есть `.wav`, и в сайдкаре стенограммы
    записан машинный хеш финала (`write_final`; `retitle` и `restamp` ставят
    его только поверх совпавшего). Остаток остаётся, когда `.wav` не
    подтверждён на носителе (том без `F_FULLFSYNC` — у каждой встречи) или
    дверь его не тронула (том без flock): пересборка такой встречи на каждом
    старте — STT заново, а ретеншн придерживал бы звук сверх срока хранения
    (№728, опыт x17: финал без темы). Остаток живёт по обычному сроку.
    Закончена — только по хешу: статус встречи здесь не спрашиваем. `ready`
    хеша не доказывает: конвейер пишет его после удачного графа и без хеша,
    а `machine_final` с `unknown=True` решает у него только `rebuild_skipped`
    — два круга подряд чтение статуса прятало сироту (opusfix13 C1,
    opusfix14 C1, опыт x26). Цена — встреча без хеша финала и с остатком
    пересобирается на каждом старте (№615).
    «Не знаем» — сирота: канал без `.wav`, сбой проверки, неоднозначный
    сайдкар восстанавливаются, как прежде. Канал без `.pcm` не проверяем:
    звук либо уже в `.wav` (писатель или дверь сняли исходник), либо его не
    было — запись без второго устройства. `_has_sound` на пропавшем файле
    отвечает «звук есть» ради ретеншна, и встреча из одного канала
    пересобиралась бы на каждом старте."""
    for label in meeting_stamp.RECORDING_LABELS:
        try:
            if meeting_stamp.recording_path(rec_dir, stamp, label, "pcm").stat().st_size == 0:
                continue
        except FileNotFoundError:
            continue
        except OSError:
            return False
        try:
            if not meeting_stamp.recording_path(rec_dir, stamp, label, "wav").exists():
                return False
        except OSError:
            return False
    return live_sidecar.machine_final(live, unknown=False)


def _recover_orphans(cfg: dict, current_stamp: str) -> set[str]:
    """Добить встречи, оборванные аварийно. Возвращает штампы, которые
    пересобираются прямо сейчас, — их записи ретеншну трогать нельзя.

    SIGKILL (watchdog приложения на 12-й секунде, OOM, паника) не исполняет
    finally — значит rebuild_transcript не запускался, и остаются сырые .pcm
    без стенограммы, минуток, графа и архивной папки. Ни один старт и ни одна
    ночная джоба этого не замечали, а через record_keep_days запись удалялась
    вместе с последним шансом восстановить встречу.

    Здесь мы, наоборот, запускаем пересборку для каждой чужой записи —
    ровно то, что сделал бы штатный стоп. Пересборки идут ПО ОДНОЙ, цепочкой
    в фоновом потоке (см. _rebuild_orphans_sequentially): параллельный залп
    Popen по всем сиротам после аварийных выходных — это несколько
    одновременных diarize+STT+LLM, ровно тот memory-thrash, что 12.08
    положил сервер (аудит 14.08).

    Почему возвращаем множество, а не просто спавним. Комментарий в `main`
    обещал «добиваем ДО чистки», но `Popen` — это запуск, а не завершение:
    ретеншн в том же потоке успевал удалить .pcm за миллисекунды, пока
    потомок ещё грузил интерпретатор. Гонка была не вероятностной, а
    выигранной заранее — пересборка по конструкции не трогает .pcm, пока жив
    лок демона, то есть ждёт своих 45 секунд, а prune к тому моменту давно
    отработал. Сценарий: краш в пятницу, старт в понедельник, записи старше
    record_keep_days — восстановление объявлено, а восстанавливать уже нечего
    (аудит 0.46.0, P0-1).
    """
    _prune_graph_logs(cfg)
    recovering: set[str] = set()
    pending: list[pathlib.Path] = []   # очередь цепочки, в порядке штампов
    rec_dir = _root() / (cfg.get("log", {}) or {}).get("recordings_dir", "recordings")
    tdir = _root() / cfg["log"]["transcripts_dir"]
    if not rec_dir.is_dir():
        return recovering
    # Формат имени знает meeting_stamp: rsplit здесь был бы четвёртым местом
    # со своим знанием формата — а расхождение формата уже дважды стоило
    # проекту встреч (см. докстринг meeting_stamp).
    stamps = sorted({s for p in rec_dir.glob("*.pcm")
                     if (s := meeting_stamp.stamp_of_recording(p.name)) and _has_sound(p)})
    candidates = []
    for stamp in stamps:
        if stamp == current_stamp:
            continue                      # наша встреча, она только началась
        live = tdir / f"{stamp}.md"
        # Сбой проверки — «стенограмма на месте»: OSError отсюда уронил бы
        # старт записи до `hub.start()` (opusfix6 Sonnet I1).
        if not _maybe_exists(live):
            continue                      # без стенограммы пересобирать нечего
        if _final_beside_leftovers(rec_dir, stamp, live):
            continue                      # финал собран, рядом остаток — не сирота
        candidates.append((stamp, live))
    # «Том без flock» подтверждает вторая проба через паузу: разовый ENOLCK не
    # уводит встречу из-под защиты ретеншна (opusfix4 DS I4). Пауза — одна на
    # старт (opusfix5 DS I1), а вторую пробу после неё проходит каждая
    # подозреваемая встреча (opusfix6 DS I1, Haiku I-2).
    suspects = {stamp for stamp, _ in candidates if _volume_without_flock(rec_dir, stamp)}
    if suspects:
        _confirm_pause(NO_FLOCK_CONFIRM_S)
    for stamp, live in candidates:
        if stamp in suspects and _volume_without_flock(rec_dir, stamp):
            # Том без flock: пересборка такую запись не тронет (писателя не
            # видно), и встреча была бы сиротой навсегда — пересборка на каждом
            # старте, звук придержан сверх record_keep_days. Не защищаем: запись
            # живёт по сроку хранения, восстановление — вручную (финальный Opus I1б).
            # Срок мог уже выйти, а пересборка на этом томе откажет и вручную —
            # называем шаг, который сработает (opusfix1 DS M5, opusfix3 DS M5).
            emit({"type": "status", "text": f"Встреча {stamp}: том записей без flock, "
                                            "автовосстановления нет — звук хранится по обычному "
                                            "сроку; пока он не вышел, для финала перенесите записи "
                                            "на локальный диск и пересоберите встречу"})
            continue
        # Помечаем ДО запуска, а не после: даже неудавшийся спавн означает, что
        # встреча ждёт восстановления, и удалять её звук нельзя тем более.
        recovering.add(stamp)
        # Осиротевшие .wav.part прежнего демона убираем сразу: мы ЗНАЕМ, что
        # прежний писатель мёртв — лок встречи в наших руках (взят до вызова),
        # второго писателя при нём не бывает. Пересборка с №728 и сама убирает
        # такой .part — под заявкой на .pcm (`rebuild_transcript.pcm_to_wav`),
        # а не по локу встречи, который после автоперезапуска держим уже мы.
        # Здесь — без заявки, только потому, что лок встречи у нас.
        for label in meeting_stamp.RECORDING_LABELS:
            stale = meeting_stamp.recording_path(rec_dir, stamp, label, "wav.part")
            try:
                if stale.exists():
                    emit({"type": "status",
                          "text": f"Убираю осиротевший {stale.name} прежнего демона"})
                    stale.unlink(missing_ok=True)
            except OSError:
                pass                      # не смогли убрать — пересборка дождётся таймаута
        pending.append(live)
    if pending:
        _start_orphan_chain(pending)
    return recovering


def _start_orphan_chain(lives: list[pathlib.Path]) -> None:
    """Фоновый поток цепочки: старт демона не ждёт часовых пересборок."""
    threads.spawn(_rebuild_orphans_sequentially, args=(lives,), name="orphan-rebuild-chain",
                  role="process", detached="старт демона не ждёт часовых пересборок сирот")


def _rebuild_orphans_sequentially(lives: list[pathlib.Path]) -> None:
    """Пересборка сирот по одной: следующая стартует после завершения текущей.

    Одна пересборка держит модель и память, остальные ждут своей очереди —
    вместо залпа параллельных процессов (memory-thrash класса 12.08).
    Статус «recovering» ставится непосредственно перед запуском, а не всем
    сразу: иначе retry_unfinished из завершившейся пересборки увидел бы
    очередь «незавершённых» и запустил бы дубль (гвард running_elsewhere
    его отсёк бы, но и провоцировать гонку незачем). Демон умер посреди
    цепочки — не страшно: .pcm и стенограммы живы, protect-набор уже
    отработал на этот запуск, следующий старт найдёт хвост заново.
    """
    statuses = MeetingStatusStore(_root())
    for live in lives:
        emit({"type": "status",
              "text": f"Догоняю прерванную встречу {live.stem} — пересборка фоном"})
        try:
            statuses.processing(live, "recovering")
        except Exception:  # noqa: BLE001 — статус вспомогателен; запись всё равно восстанавливаем
            pass
        try:
            # start_new_session: пересборка переживает смерть демона (как и
            # раньше); run вместо Popen — это и есть очередь. Журнал — как у
            # основного пути (graph_*) и повтора (retry_*): шапка стенограммы
            # отсылает причину отказа движка «в журнал разбора», и в DEVNULL она
            # пропадала бы целиком (№495).
            try:
                journal = meeting_log(_root(), "recover", stem=live.stem)
                journal.parent.mkdir(exist_ok=True)
                rlog = open(journal, "w")
            except OSError as e:
                # журнал не открылся (диск, права) — пересборка важнее журнала:
                # без него она идёт как до №495 (выходной круг 1, M1)
                print(f"журнал восстановления {live.stem} не открылся ({e}) — "
                      f"пересборка без журнала", file=sys.stderr)
                rlog = subprocess.DEVNULL
            try:
                subprocess.run(
                    background_cmd([
                        sys.executable,
                        str(CODE / "src" / "rebuild_transcript.py"), str(live),
                    ]),
                    stdin=subprocess.DEVNULL,   # командный пайп приложения — не его дело
                    stdout=rlog, stderr=subprocess.STDOUT,
                    check=False,
                    **background_popen_kwargs(),
                )
            finally:
                if rlog is not subprocess.DEVNULL:
                    rlog.close()
        except Exception as e:  # noqa: BLE001 — восстановление должно быть видимым
            statuses.failed(live, f"не удалось запустить восстановление: {e}")


PENDING_Q_TTL = 25.0   # секунд: старше — разговор ушёл, облако/⚡ отвечают по хвосту (хвост 20.08, DS)


def fresh_question(pending: dict, now: float, ttl: float = PENDING_Q_TTL) -> str:
    """Последний вопрос, если он ещё свежий; иначе пусто — и ни панель, ни
    промпт не притворяются, что отвечают «на вопрос», которого в хвосте уже
    нет. `at` = 0.0 (вопросов не было) — пусто при любом monotonic."""
    text = pending.get("text", "")
    return text if text and now - pending.get("at", 0.0) < ttl else ""


GIGASTT_HEALTH = "http://127.0.0.1:9876/health"
GIGASTT_WS = "ws://127.0.0.1:9876/v1/ws"


def gigastt_alive() -> bool:
    """Отвечает ли gigastt на этой машине: `/health` напрямую, мимо прокси (№525)."""
    import requests
    try:
        requests.get(GIGASTT_HEALTH, timeout=2, **privacy.proxies_for(GIGASTT_HEALTH)).raise_for_status()
    except requests.RequestException:
        return False
    return True


class GigasttUnavailable(Exception):
    """Быстрого триггера нет: нет библиотеки websockets или gigastt не отвечает."""


def gigastt_stream_client():
    """`connect` websocket-клиента с `proxy=None`; нет библиотеки или сервера — `GigasttUnavailable`."""
    try:
        from websockets.sync.client import connect
    except ImportError as exc:
        raise GigasttUnavailable("нет библиотеки websockets") from exc
    if not gigastt_alive():
        raise GigasttUnavailable("gigastt не отвечает")
    # proxy=None: звук встречи к loopback мимо прокси окружения (№525)
    return functools.partial(connect, proxy=None)


def _note_memory(notice: stt_runtime.MemoryNotice) -> None:
    """Давление памяти — на старте записи и на heartbeat главного цикла.

    Сбой меры (исключение или None) слой не трогает. Исключение отсюда не
    выходит: главный цикл без этой обёртки закончил бы встречу.
    """
    try:
        state = live_nemotron.memory_state()
    except Exception as e:  # noqa: BLE001 — сбой меры не трогает слой
        print(f"давление памяти не измерено: {e}", file=sys.stderr, flush=True)
        return
    try:
        stt_runtime.announce_memory(
            notice, state, emit=emit,
            log=lambda line: print(line, file=sys.stderr, flush=True))
    except Exception as e:  # noqa: BLE001 — статус не смеет ронять встречу
        print(f"давление памяти: {e}", file=sys.stderr, flush=True)


def _note_power(notice: stt_runtime.PowerNotice) -> None:
    """Режим энергосбережения — там же, где давление памяти (№783).

    Подсказки в этом режиме идут медленнее (№583), человек видит медленные
    подсказки, а не причину. Исключение отсюда не выходит, как у `_note_memory`.
    """
    try:
        low = machine_power.read_low_power()
    except Exception as e:  # noqa: BLE001 — сбой меры не трогает слой
        print(f"режим питания не прочитан: {e}", file=sys.stderr, flush=True)
        return
    try:
        stt_runtime.announce_power(
            notice, low, emit=emit,
            log=lambda line: print(line, file=sys.stderr, flush=True))
    except Exception as e:  # noqa: BLE001 — статус не смеет ронять встречу
        print(f"режим питания: {e}", file=sys.stderr, flush=True)


def _handle_mark_command(raw: str, tr, channel_sink, emit, *, render_thread=None) -> str:
    """Обработать stdin-команду `mark [текст]` (№1244): скраб, запись в заметки, нить и статус."""
    stripped = raw.strip()
    raw_mark = stripped[5:].strip() if len(stripped) > 4 else ""
    ctx = "" if raw_mark else tr.last()
    mark_line = meeting_source.format_bookmark(raw_mark, context=ctx)
    try:
        tr.note(mark_line)
    except OSError as exc:
        emit({"type": "status", "text": f"⚠️ Не удалось сохранить метку ({type(exc).__name__})", "error": True})
        return ""
    try:
        channel_sink(mark_line)
    except ValueError:
        pass
    if render_thread is not None:
        emit({"type": "thread", "text": render_thread()})
    emit({"type": "status", "text": mark_line})
    return mark_line


def main():
    # Маска — первой строкой: она состояние процесса и корня не касается, а
    # закрыть всё созданное позже обязана независимо от того, где данные
    # (сторож `test_каждая_точка_входа_закрывает_маску`).
    harden_umask()
    # Сразу за ней — назвать корень данных, до любого касания диска. Где они
    # лежат, знает тот, кто запускает: приложение ставит `CHAROITE_ROOT`
    # детям, launchd-агент несёт её в job, рецепт запуска — в README.
    #
    # Раньше здесь стоял `use_data_root(_root())`, и это была не называние, а
    # узаконивание догадки: `_root()` при пустом окружении возвращает третий
    # ответ канона (положение файла), тот ложится в `_given` и публикуется в
    # окружение — дети читают догадку как решение владельца, а позднейший
    # отказ в каноне до такого процесса уже не добирается (входной круг по
    # №332, DS C1). `--угадай-корень` — та же догадка, но названная вслух:
    # ручной прогон из checkout.
    try:
        require_data_root(__file__, guess_from_code="--угадай-корень" in sys.argv)
    except RootNotNamed as e:
        # Двумя каналами, и оба — существующие. `status` с `error: True`
        # приложение уже рисует красным (`SuflerService.consume`), поэтому
        # рецепт доходит до человека без единой правки Swift; `EXIT_ROOT_UNNAMED`
        # видит launchd и любой скрипт. Первая редакция слала `type: fatal` —
        # тип, которого не знает ни один приёмник: `default: break` в Swift
        # молча гасил его, да ещё и отмечал демона живым его же предсмертным
        # сообщением (круг 1 по коду №332, обе головы независимо).
        emit_error(str(e), reason="root_unnamed")   # причина — значением, текст — человеку
        print(e, file=sys.stderr, flush=True)
        return EXIT_ROOT_UNNAMED
    # Разово чиним уже созданное — установки до правки лежат с правами 0644.
    # Здесь, а не выше: правит она файлы в корне ДАННЫХ, значит корень уже
    # должен быть назван (аудит 16.08).
    harden_existing(_root())
    # single-instance: второй демон устроил бы битую стенограмму (один .tmp-путь)
    secure_dir(_root() / "logs")
    lockf = open(live_gate.lock_path(_root()), "w")   # имя лока — у владельца (выход 5 №725, DS I1)
    # Ретраи против микросекундных проб фона — в хелпере. busy=(OSError,) —
    # демон не различает «занято» и «flock не поддержан»: вторым не стартует
    # в обоих случаях (семантика прежнего цикла сохранена, D-П6).
    if not file_locks.acquire_exclusive(lockf, attempts=5, pause=0.1,
                                        busy=(OSError,)):
        text, reason = live_gate.refusal(_root())
        if reason:
            emit_error(text, reason=reason)
        else:
            emit({"type": "status", "text": text})
        return
    cfg = yaml.safe_load((_root() / "config" / "config.yaml").read_text(encoding="utf-8"))
    # Граф перекрыт переменной окружения (тесты, демо): сказать об этом в
    # логе сразу, а не обнаруживать по пути записи после встречи (круг-1 по
    # PR #385, Sonnet и DeepSeek).
    if graphs.env_override():
        print(f"граф перекрыт переменной окружения: {graphs.graph_dir(cfg)}",
              file=sys.stderr, flush=True)
    # Grounded backlog (№859) is default-off and additive. Resolve the mode
    # BEFORE any model constructor, Transcript or owner write: a requested but
    # unusable grounded mode is a visible startup refusal, not a silent legacy
    # meeting and not a transcript in the real root.
    from live_feed import FeedPolicy, ManualPriority
    from grounded_feed import bridge as grounded_feed_bridge
    feed_policy = FeedPolicy.from_config(cfg)
    grounded_activation = grounded_feed_bridge.select(feed_policy, emit)
    grounded_feed = grounded_activation.session
    feed_on, auto_hint_on, auto_expand_on = (grounded_activation.feed_on,
                                             grounded_activation.auto_hint,
                                             grounded_activation.auto_expand)
    # Отказ политики по адресу модели — тот же канал, что «корень не назван».
    # `type: fatal` приложение не знает и молча гасит (круг 1 по №332): статус
    # с `error` и причиной значением, код выхода — не 1, чтобы это не читалось
    # как сбой. До загрузки STT: иначе человек ждёт веса, а текст отказа
    # остаётся трейсбеком в daemon.err.log. `LLM(cfg)` ниже бросает то же
    # `PrivacyRefused`, если проверка адреса и конструктор разъедутся.
    try:
        privacy.chat_model_url(cfg)
        emit({"type": "status", "text": "Загружаю модели…"})
        vad_gate = speech_gate.build_gate(cfg["audio"], sr=int(cfg["audio"]["samplerate"]))
        req_chunk_mode = speech_gate.chunk_settings(cfg["audio"])[0]
        from stt import load_live_stt
        stt = load_live_stt(
            cfg,
            allow_v4=(vad_gate.backend == "silero" and req_chunk_mode in ("auto", "vad")),
            factory=STT,
            log=lambda msg: print(f"[stt] {msg}", file=sys.stderr, flush=True),
        )
        llm = LLM(cfg)
    except privacy.PrivacyRefused as e:
        emit_error(str(e), reason="privacy_refused")   # причина — значением, текст — человеку
        print(e, file=sys.stderr)
        sys.stderr.flush()
        return EXIT_PRIVACY_REFUSED
    # Каталог аренд модели — в лог один раз: писатель и читатель аренд
    # (транспорт демона и llm_health любого процесса) обязаны смотреть в один
    # корень, а расхождение CHAROITE_ROOT между процессами иначе немо —
    # защита от перезапуска под живой генерацией выключилась бы без следа
    # (выходной круг GLM M2 / DS I3 по №264)
    print(f"аренды модели: {llm.lease_stamp()}", file=sys.stderr, flush=True)
    # Нить встречи живёт весь разговор: её дописывают, а не пересобирают.
    import cancellable_http
    local_authority = None
    local_defer_err = None
    if grounded_feed is not None:
        from grounded_feed.local_runner import LocalLoopbackAuthority

        try:
            local_authority, local_defer_err = LocalLoopbackAuthority.verify_or_defer(llm)
        except (ValueError, privacy.PrivacyRefused) as e:
            emit_error(str(e), reason="privacy_refused")
            print(e, file=sys.stderr, flush=True)
            return EXIT_PRIVACY_REFUSED
    # env-override для тестов: стенограммы в песочницу, не в боевую папку
    tdir = os.environ.get("SUFLER_TRANSCRIPTS_DIR")
    stop = threading.Event()
    tr = Transcript(pathlib.Path(tdir) if tdir else _root() / cfg["log"]["transcripts_dir"])
    if grounded_feed is not None:
        from grounded_feed.runtime import SourceProducerCutoff, bind_product_source

        def cutoff_grounded_source(timeout_s):
            stop.set()
            return not wait_live_producers(timeout_s)

        bind_product_source(grounded_feed, tr, SourceProducerCutoff(cutoff_grounded_source),
                            source_only_notice=False, local_product_authority=True)
        if local_defer_err is None:
            status_text = (f"Живая нить: {local_authority.display_model} (локально)"
                           if llm.lang == "ru"
                           else f"Live feed: {local_authority.display_model} (local)")
        else:
            status_text = (
                f"Живая нить ожидает локальную модель {local_authority.display_model} — запись встречи идёт"
                if llm.lang == "ru"
                else f"Live feed waiting for local model {local_authority.display_model} — recording continues"
            )
        emit({"type": "status", "text": status_text})
    thread = MeetingThread()
    emit({"type": "feed_mode", "enabled": feed_on})
    # Штамп записи — тот же, что у стенограммы: rebuild_transcript ищет .wav
    # по имени .md, и разъехавшиеся на границе минуты штампы означали молча
    # пропущенную финальную пересборку.
    hub = AudioHub.for_meeting(cfg, stamp=tr.stamp, gate=vad_gate)
    # След события канала в документах встречи (№234): сайдкар (долговечно),
    # хвост «Ко-мышления» стенограммы и нить — одним владельцем по структурному
    # событию хаба, не по подстрокам статуса
    channel_sink = grounded_feed.add_system if grounded_feed is not None else thread.add_system
    trace = channel_trace.ChannelTrace(pathlib.Path(tr.path), tr.note, channel_sink, bare=tr.stamp)
    hub.on_channel = trace.on_event
    # Смерть записи на диск — не серый статус, который затрёт следующий же
    # «⚡ отвечаю»: флаг error красит строку как отказ, и человек видит её
    # до конца встречи (ревью 21.08, GLM).
    # Статус хаба — в приложение одной формой: липкость и окраску ставит
    # писатель (`stt_runtime.Status`), сериализует контрактный модуль; демон
    # больше не гадает по подстрокам маркеров (№310, круг по №235)
    hub.on_status = lambda s: emit(stt_runtime.status_event(s))
    # Встречи, оборванные аварийно, запускаем ДО чистки и говорим ретеншну их
    # не трогать: «до» тут не про порядок строк, а про то, что запись обязана
    # дожить до конца пересборки. Порядка строк было мало — Popen возвращается
    # мгновенно, и чистка успевала съесть .pcm первой.
    hub.protect_stamps = _recover_orphans(cfg, tr.stamp)
    # Ретеншн аудио не должен зависеть от того, началась ли новая встреча:
    # раньше чистка жила внутри _open_sinks, поэтому при record: false или
    # недельном простое записи лежали дольше обещанного в PRIVACY.
    keep_days = (cfg.get("audio") or {}).get("record_keep_days", 2)
    # Показ отказа — свой try: сбой записи в stdout не смеет отменить уборку
    # при верном сроке (тот же развод, что в AudioHub._open_sinks, круг 4 по #809)
    try:
        refusal = keep_days_refusal(keep_days)
        if refusal is not None:
            emit(stt_runtime.status_event(refusal))
    except Exception as e:  # noqa: BLE001
        print(f"отказ срока хранения не показан: {e}", file=sys.stderr, flush=True)
    try:
        held = AudioHub.prune_recordings(
            _root() / (cfg.get("log", {}) or {}).get("recordings_dir", "recordings"),
            keep_days,
            protect=hub.protect_stamps,
        )
        # Сырые потоки приложения (data/sck/*) жили вне
        # ретеншна: краш оставлял полное аудио встречи навсегда (аудит 16.08).
        dropped = AudioHub.prune_stream_files(_root() / "data", keep_days)
        if dropped:
            emit({"type": "status",
                  "text": f"Убраны сырые потоки прошлых встреч: {dropped}"})
        # Копии импорта (done/ и аудио-«Исходник» в архиве) — тем же сроком
        # import_keep_days, что и приложение, но и при закрытом приложении (№170)
        _prune_import_folder(cfg)
        if held:
            # Вслух: задержка сверх обещанного в PRIVACY срока — это исключение,
            # и человек должен видеть, что оно случилось и почему.
            emit({"type": "status",
                  "text": f"Ретеншн придержал {held} записей: встречи ещё "
                          "восстанавливаются"})
    except Exception as e:  # noqa: BLE001 — уборка не повод не начать встречу
        print(f"чистка записей: {e}", file=sys.stderr, flush=True)
    system_base = llm.system   # без памяти: живой контекст пересобирает поверх
    graph_read_errors: list[str] = []
    graph_ctx = load_graph_context(cfg, errors=graph_read_errors)
    if graph_ctx:
        llm.system += f"\n\nПамять прошлых встреч (из графа проекта):\n{graph_ctx}"
        emit({"type": "status", "text": f"Граф подключён к промптам ({len(graph_ctx)} зн. памяти)"})
    # архив ГЛАЗАМИ с первой секунды: карточка подсказок пустует до первой
    # генерации — кладём туда бриф последней встречи (тема, решения, задачи)
    brief = start_brief(cfg, errors=graph_read_errors) if auto_hint_on else ""
    if brief:
        # manual: панель различает стримы — авто-контент (бриф, автоподсказки)
        # уступает место и гаснет с нитью, ручной ответ живёт до крестика
        emit({"type": "hint", "text": brief, "manual": False})
        emit({"type": "hint_done", "manual": False})
        append_hint(tr.path, "стартовый бриф (архив)", brief)   # аудит: бриф был
    # канон имён: узлы Люди/ графа — чтобы короткие формы подписывались
    # каноничной формой, а не плодили дубли узлов
    known_people = load_known_people(cfg, errors=graph_read_errors)
    known_first = sorted({n.split()[0] for n in known_people if n and not n.startswith("Собеседник")})
    warn_ev = startup_graph_warning(
        graph_read_errors,
        partial=bool(graph_ctx or brief or known_people),
        lang=llm.lang,
    )
    if warn_ev is not None:
        emit(warn_ev)
        print(
            f"стартовое чтение графа недоступно ({', '.join(graph_read_errors)}) — запись продолжается",
            file=sys.stderr,
            flush=True,
        )
    # сверка разговора с узлами графа (ревью 15.08): старые договорённости
    # находятся локально, без brain-сервера — индекс живёт в памяти демона
    node_index = None
    try:
        _gdir = graphs.graph_dir(cfg) or pathlib.Path("")
        if _gdir.exists():
            from charoite_graph import graph_nodes
            from charoite_schema import CHAROITE
            # схема хранилища обязательна: без неё индекс узлов не знает, какие
            # папки — узлы, и отказывает громко, а не пустеет на встрече (№422)
            node_index = graph_nodes.NodeIndex(_gdir, schema=CHAROITE)
            node_index.refresh()
            emit({"type": "status",
                  "text": f"Сверка с узлами графа: {node_index.size} узлов"})
    except Exception as e:  # noqa: BLE001 — сверка вспомогательна
        print(f"узлы графа: {e}", file=sys.stderr, flush=True)
    threads.spawn(llm.warmup,
                  args=(local_authority.model,) if local_authority is not None else (),
                  name="llm-warmup", role="process",
                  detached="прогрев модели не держит старт встречи")

    # память подсказок — индекс графа в процессе демона (№250): прогреть до
    # первого вопроса владельца, векторы блоков — из кэша; сервер памяти и сеть
    # не нужны. Файлы на встрече не индексируются — только вектор запроса.
    def _warm_memory() -> None:
        try:
            mem = brain.warm(cfg)
        except Exception as e:  # noqa: BLE001 — память вспомогательна
            print(f"память по графу: {e}", file=sys.stderr, flush=True)
            return
        if mem is not None:
            emit({"type": "status", "text": f"Память по графу: {mem.size} файлов, векторов {mem.vectors}"})
    threads.spawn(_warm_memory, name="memory-warm", role="process",
                  detached="прогрев памяти по графу не держит старт встречи")
    active_llm_tag = local_authority.model if local_authority is not None else llm.resolve_model()
    emit({"type": "status", "text": f"Слушаю: {' + '.join(hub.sources)} · LLM: {active_llm_tag}"})

    threads.spawn(llm.hold_meeting_model, args=(stop,), name="llm-hold", role="process",
                  detached="срок модели переутверждается до конца встречи, ждать нечего")
    # Живая речь для автостопа: когда в стенограмму последний раз лёг НОВЫЙ
    # текст и звучала ли речь за эту запись вообще. По распознанному тексту, а
    # не по громкости: энергетический гейт срабатывает на кулер и клавиатуру, и
    # «тишины» не наступало бы никогда (см. src/autostop.py).
    heard = {"at": None, "spoke": False, "farewells": 0}
    farewell_streak = autostop_rules.FarewellStreak()
    global _stop_event
    _stop_event = stop          # emit сможет остановить нас при обрыве пайпа
    # SIGTERM (Swift terminate по грейсу) → штатный стоп с finally, а не убийство
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    # Режим питания (№783) — то же одно состояние на встречу, что mem_notice ниже.
    power_notice = stt_runtime.PowerNotice()
    # Одно состояние на встречу: новый объект на каждом heartbeat слал бы
    # слой заново и заново красил строку статуса.
    mem_notice = stt_runtime.MemoryNotice()
    try:
        hub.start()
    except Exception as e:  # noqa: BLE001 — «ни один аудиоканал не открылся» и подобное
        # До 13.09 падение старта уходило трейсбеком в stderr мимо finally: ни
        # строки в UI, ни уборки .pcm-заготовок (кадров в них нет). Скажем вслух
        # и закроем то, что успели открыть (аудит 13.09, DS M5 / GLM M5).
        emit_error(f"захват не стартовал: {short_error(e)}")
        try:
            hub.stop()
        except Exception:  # noqa: BLE001 — стоп недостартовавшего хаба не важнее причины
            pass
        raise
    # Старт записи — до главного цикла: давление уже критичное человек видит
    # сразу, а не через первый heartbeat.
    _note_memory(mem_notice)
    # Режим энергосбережения — так же сразу (№783).
    _note_power(power_notice)
    # Возраст записи — по СТЕННЫМ часам (потолок длительности обязан быть
    # шестью часами, а не шестью часами бодрствования: монотонные часы macOS
    # во сне стоят), тишина — по монотонным (сон — не тишина в комнате).
    record_started = time.monotonic()
    record_started_wall = time.time()

    # Живая диаризация ОБОИХ каналов: звонок кладёт чужие голоса в BlackHole,
    # очная встреча — все голоса в микрофон. Трекер один и различает голоса
    # между собой; ЧЕЙ голос владельца, решает не трекер, а канал захвата —
    # см. src/owner_voice.py (угадывать голос внутри канала пробовали 20.07,
    # «первый голос mic» ловил лектора из видео).
    # Метки каналов и владелец — одна точка правды (D-П2): сырая метка канала,
    # подпись владельца и имя для сверки по словам собраны один раз и не
    # расходятся между захватом, счётчиками и подписью (аудит 30.08, DS).
    # Собираются до трекера: квоту мест микрофона трекер берёт отсюда (№573),
    # а сбор позже ушёл бы в NameError внутри широкого except диаризации.
    chan = channel_labels.ChannelLabels.from_capture(
        cfg, mic_raw=hub.SPEAKER["mic"], other=hub.SPEAKER["blackhole"])   # из факта захвата — без расхождений
    spk_tracker = None
    voice_names: dict[int, str] = {}
    voice_names_lock = threading.Lock()
    # Голоса трекера, чья речь дошла до стенограммы, — счёт `speakers` сайдкара. Отдельно от
    # `voice_names`: в режиме `on` (№478 B) имена получают метки потока, а подсказка числа
    # голосов пересборке — по-прежнему счёт трекера.
    tracker_voices: set[int] = set()
    stream_voices = None           # метки потока Nemotron в режиме `on` (diarize_live.StreamVoices)
    stream_fault = {"said": False}  # сбой раскладки по потоку сказан человеку (раз за встречу)
    diarize_on = bool(cfg["sufler"].get("live_diarize", True))
    emb_model = _root() / MODELS_DIR / "diar" / "embedding.onnx"
    seg_model = _root() / MODELS_DIR / "diar" / "segmentation.onnx"
    try:
        from diarize_live import (SpeakerTracker, StreamVoices, availability_note,
                                  jobs_for, live_tracker, tracker_jobs_on, tracker_kind, with_recon)
        stream_voices = StreamVoices(sr=hub.sr, show_s=live_nemotron.SLOT_SHOW_S)
        # сначала честный ответ: почему диаризации не будет или почему она
        # будет хуже обещанной. Модели в поставку не входят, и раньше этот
        # случай проходил вообще без сообщения
        note = availability_note(diarize_on, emb_model, seg_model)
        if note:
            emit({"type": "status", "text": note})
        kind = tracker_kind(seg_model, emb_model) if diarize_on else None
        if kind == "segments":
            # эмбеддинг по кускам речи, а не по трёхсекундному чанку: на
            # границе реплик чанк смешивает голоса, и трекер залипал на первом
            # (замер: DER 0.725 и один голос из четырёх против 0.246 и всех)
            # шаг нарезки чанков — из конфига хаба, а не константой (от него
            # зависит правило придержки на правой границе); у микрофона свои
            # места (№573) — сборка одна с прогоном тени по записи
            spk_tracker = live_tracker(
                seg_model, emb_model, sample_rate=hub.sr, chunk_s=hub.chunk_s,
                overlap_s=hub.overlap_s, mic_channel=chan.mic_raw)
            emit({"type": "status", "text": "👥 живая диаризация голосов включена"})
        elif kind == "chunks":
            spk_tracker = SpeakerTracker(
                emb_model, sample_rate=hub.sr,
                threshold=float(cfg["sufler"].get("live_diarize_threshold", 0.45)))
            emit({"type": "status", "text": "👥 живая диаризация: упрощённый режим"})
    except Exception as e:  # noqa: BLE001 — диаризация вспомогательна
        emit({"type": "status", "text": f"живая диаризация недоступна: {e}"})

    # Частоты основного тона по метке говорящего — только для того, чтобы не
    # назвать басовитого собеседника Анной (см. src/voice_pitch.py). Живут в
    # памяти встречи и умирают вместе с процессом, как и эмбеддинги голосов;
    # в стенограмму, граф и документы регистр голоса не попадает никогда.
    voice_f0: dict[str, list[float]] = {}

    def _note_pitch(label: str, chunk) -> None:
        try:
            f0 = voice_pitch.estimate_f0(chunk, hub.sr)
        except Exception:  # noqa: BLE001 — подсказка вспомогательна
            return
        if f0:
            vals = voice_f0.setdefault(label, [])
            vals.append(f0)
            del vals[:-40]      # держим последние — голос за встречу не меняется

    def _voice_name(n: int) -> str:
        """Имя нейтрального голоса по номеру трекера или метке потока (с заведением нового)."""
        with voice_names_lock:
            name = voice_names.get(n)
            if name is None:
                name = f"Собеседник {len(voice_names) + 1}"
                voice_names[n] = name
            return name

    def _voice_names_snapshot() -> set[str]:
        with voice_names_lock:
            return set(voice_names.values())

    def voice_label(channel_speaker: str, chunk) -> str:
        """Метка голоса для чанка.

        Голос владельца определяет КАНАЛ: микрофон — его аппаратный вход,
        системный звук — удалённые собеседники. Угадывать голос ВНУТРИ
        канала перестали 20.07 («первый голос mic» ловил лектора из видео),
        и сюда это не возвращается: owner_voice решает по каналу, отбрасывая
        эхо и очные встречи, где в микрофоне вся комната.

        Имена собеседникам по-прежнему расставляют name_loop (из разговора)
        и финальная пересборка после Стопа.
        """
        # Признак звонка здесь не ставится: его копит `note_gate` в цикле
        # батча, один раз на чанк и до раскладки — voice_label зовётся по
        # кускам, и секунды порога считались бы дважды (№586).
        if spk_tracker is None:
            _note_pitch(channel_speaker, chunk)
            return channel_speaker  # без трекера канальные метки честны в звонке
        try:
            n = spk_tracker.label(chunk)
        except Exception:  # noqa: BLE001
            return channel_speaker
        heard_by_channel.note(n, len(chunk) / hub.sr,
                              is_mic=chan.is_mic(channel_speaker), now=time.monotonic())
        if n is None:
            return channel_speaker
        tracker_voices.add(n)
        name = _owner_label(n, channel_speaker, _voice_name(n))
        _note_pitch(name, chunk)
        return name

    # Имя владельца — для гейта мгновенных ответов: ⚡ стреляет по вопросу
    # «той стороны», а владелец отсекается пословной сверкой user_name.
    # Имя не задано — сверяем с меткой своего канала («Я»): иначе гейт
    # открыт на собственные вопросы у всех, кто не заполнил настройку
    # (ревью 19.08, DeepSeek).
    owner_name = chan.owner_name

    # Кто владелец — по КАНАЛУ, а не по догадке о голосе. Счётчики секунд
    # речи по номеру голоса живут здесь, в памяти встречи, и умирают вместе
    # с процессом: это производное от голоса, и обещание «ничего голосового
    # на диск» распространяется и на них.
    #
    # Побочно это чинит гейт мгновенных ответов: пока реплики владельца были
    # «Собеседник N», `is_counterpart` считал их чужими, и ⚡ отвечала на
    # вопросы самого хозяина встречи (ревью 19.08, DeepSeek).
    heard_by_channel = owner_voice.Heard()
    # Секунды звука, которые приносит каждый прошедший гейт чанк, — шаг разреза
    # хаба; тот же шаг берёт пересборка (speech_gate.step_seconds, №586).
    gate_step_s = speech_gate.step_seconds(hub.chunk_s, hub.overlap_s)
    # Имя, неотличимое от нейтральной метки («Собеседник», «Собеседник 2»),
    # подписью быть не может: захват честно подставил «Я», подписывать нечем.
    # Решение — поле ChannelLabels.mic_signed; здесь только сказать об этом.
    if chan.collision:
        emit({"type": "status", "text":
              "ваше имя в настройках совпадает с нейтральной меткой — "
              "задайте другое (sufler.user_name), чтобы реплики подписывались"})

    #: Что уже сказали человеку про подпись: статус меняется по ходу встречи
    #: (сначала решать не на чем, потом появляется имя), но повторять одно и
    #: то же каждые три секунды нельзя.
    owner_note = {"said": ""}
    #: Последнее решение о том, чей голос владельца: держим его, чтобы метка
    #: не мигала на границе долей (ревью 19.08).

    def _is_owner_line(name: str) -> bool:
        """Реплика владельца? Гейт мгновенных ответов спрашивает это.

        Метка СВОЕГО канала — владелец по определению, как бы она ни
        называлась: это устройство захвата, а не догадка об имени. Сверка
        только по `user_name` ломалась дважды: при незаданном имени метка
        «Я» считалась чужой, а при имени, совпавшем с нейтральной меткой,
        захват подставлял «Я», и ⚡ снова отвечала на собственные вопросы
        хозяина встречи (ревью 19.08, круги 4 и 7).
        """
        return chan.is_owner_line(name)

    def _mic_voice_is_stranger(voice: int | None) -> bool:
        """Голос с микрофона — не владелец? Только когда владельцы уже
        накоплены и этот голос не среди них; неизвестный голос — не довод."""
        if voice is None:
            return False
        owners = owner_voice.owner_voices(heard_by_channel)
        return bool(owners) and voice not in owners

    def _owner_label(voice: int | None, speaker: str, neutral: str) -> str:
        is_mic = chan.is_mic(speaker)
        label = chan.signed_for(voice, speaker, heard=heard_by_channel, neutral=neutral)
        if not is_mic:
            # Реплика собеседника ничего не говорит о том, подписан ли
            # владелец: раньше она уводила статус в «в микрофоне несколько
            # человек», и на каждой смене говорящего лента получала пару
            # противоречащих сообщений (ревью 19.08).
            return label
        if chan.collision:
            # Подпись выключена осознанно и сказано на старте: статусная
            # машина «в микрофоне несколько человек» тут противоречила бы
            # предупреждению (DS r1 по #459)
            return label
        if voice is None:
            # Голос неизвестен (раскладка не решила, трекер промолчал): это
            # не довод ни за, ни против подписи. Сбрасывать здесь состояние
            # значило рушить гистерезис на каждом тихом куске и стрелять
            # статусом «в микрофоне несколько человек» сразу после «реплики
            # подписываются» (ревью 19.08, второй круг).
            return label
        _say_owner_state(label != neutral)
        return label

    def _say_owner_state(signed: bool) -> None:
        """Сказать вслух, подписываются реплики владельца или нет.

        Молчаливое «Собеседник 1» на собственных словах человек читает как
        поломку — и не может знать, что это осознанный отказ: в микрофоне
        несколько голосов или встреча очная.
        """
        why = "" if signed else owner_voice.unsigned_reason(heard_by_channel)
        if signed:
            note = ""
        elif why == owner_voice.SAY_NOTHING:
            return          # речи мало или порог звонка копится (№586)
        elif why == owner_voice.SAY_ROOM:
            note = ("собеседников в динамиках не слышно — похоже на очную "
                    "встречу, где микрофон один на всех: реплики остаются "
                    "нейтральными")
        elif not owner_name:
            # Имя не задано вовсе — проверяем КОНФИГ, а не обнулённую
            # переменную: сырая метка при незаданном имени равна «Я» и
            # непуст, поэтому прежняя ветка не срабатывала никогда, а при
            # коллизии сюда и не доходит (ревью 19.08, седьмой круг).
            note = ("задайте своё имя в настройках (sufler.user_name), "
                    "чтобы ваши реплики подписывались")
        else:
            note = ("в микрофоне слышно несколько человек — ваши реплики "
                    "оставляю нейтральными, чтобы не приписать вам чужие слова")
        if note and note != owner_note["said"]:
            owner_note["said"] = note
            emit({"type": "status", "text": note})
        elif not note and owner_note["said"] != "signed":
            owner_note["said"] = "signed"
            emit({"type": "status", "text":
                  f"ваши реплики подписываются как «{chan.mic_signed}» (канал микрофона)"})

    # Голоса вспомогательных контуров: их отказ больше не немой (см. quiet_loop_warn)
    warn_markup = quiet_loop_warn("разметка реплик")
    warn_names = quiet_loop_warn("имена")

    # Последняя стадия STT читается главным потоком. Если native inference
    # зависнет, сам STT уже ничего не залогирует, а main-thread останется жив:
    # отдельная метка позволяет написать в daemon.err.log, ГДЕ и сколько он
    # стоит, до того как приложение применит 100-секундный watchdog.
    stt_probe_lock = threading.Lock()
    stt_probe: dict[str, object] = {"stage": "starting", "at": time.monotonic()}

    def mark_stt_stage(stage: str) -> None:
        with stt_probe_lock:
            stt_probe["stage"] = stage
            stt_probe["at"] = time.monotonic()

    def stt_stage_snapshot() -> tuple[str, float]:
        with stt_probe_lock:
            stage = str(stt_probe["stage"])
            age = stt_runtime.stage_age(time.monotonic(), float(stt_probe["at"]))
        return stage, age

    def stt_loop():
        # Главный heartbeat доказывает только жизнь main-thread. Этот пульс
        # испускает сам единственный потребитель аудио: блокировка native STT
        # или необработанное исключение остановят события, и приложение
        # сможет отличить их от обычной тишины на встрече.
        last_progress_emit = 0.0
        last_lag_log = 0.0
        last_summary_log = 0.0
        last_cycle_ms = 0.0
        last_diarization_ms = 0.0
        last_transcription_ms = 0.0
        last_audio_s = 0.0
        # Сколько раз звали модель и каким был самый короткий кусок — НЕ за
        # цикл, а с начала записи. Иначе цифры описывали бы пустоту: строка
        # `state=lagging` пишется только при отставании, а при отставании
        # раскладка уходит в `shed` и даёт один кусок на чанк целиком. То
        # есть в сохраняемой строке `calls` всегда равнялось бы числу
        # каналов, а `shortest_s` — длине чанка, независимо от того, дробит
        # конвейер звук в здоровых циклах или нет (GLM, круг-1 по PR #442).
        # Накопленный итог виден в любой строке и описывает всю встречу.
        total_stt_calls = 0
        total_audio_s = 0.0
        total_transcription_ms = 0.0
        shortest_piece_s = 0.0
        lagging = False

        def report_progress(*, force: bool = False) -> None:
            # Телеметрия не смеет ронять распознавание: любой её сбой — строка
            # в stderr, а не смерть stt_loop (ревью 21.08, Gemini).
            nonlocal last_progress_emit, last_lag_log, last_summary_log
            now_mono = time.monotonic()
            if stt_runtime.progress_throttled(force=force, now=now_mono,
                                              last=last_progress_emit,
                                              every=STT_PROGRESS_EVERY):
                return
            try:
                health = hub.health_snapshot()
            except Exception as e:  # noqa: BLE001
                print(f"stt-health: снапшот не отработал ({e!r})",
                      file=sys.stderr, flush=True)
                last_progress_emit = now_mono
                return
            backlog = float(health["backlog_seconds"])
            input_age = health["input_age_seconds"]
            stage, stage_age = stt_stage_snapshot()
            # снапшот здоровья целиком (через JSON-гейт) плюс именные поля —
            # одной функцией: датчик, появившийся в снапшоте, доезжает до
            # приложения, а несериализуемое значение не убивает поток STT (№311)
            emit(stt_runtime.progress_event(
                health, lagging=lagging, stage=stage, stage_age=stage_age,
                last_cycle_ms=last_cycle_ms, last_diarization_ms=last_diarization_ms,
                last_transcription_ms=last_transcription_ms, last_audio_s=last_audio_s,
                total_stt_calls=total_stt_calls, total_audio_s=total_audio_s,
                total_transcription_ms=total_transcription_ms, shortest_piece_s=shortest_piece_s))
            last_progress_emit = now_mono
            if stt_runtime.lag_log_due(lagging=lagging, now=now_mono,
                                       last=last_lag_log, every=STT_LAG_LOG_EVERY):
                age_text = "unknown" if input_age is None else f"{float(input_age):.1f}"
                rtf = stt_runtime.realtime_factor(last_audio_s,
                                                  last_transcription_ms)
                rtf_all = stt_runtime.realtime_factor(total_audio_s,
                                                      total_transcription_ms)
                # Время в строке — чтобы эпизоды раскладывались по времени
                # суток: без него «машина спокойна» и «машина под нагрузкой»
                # неотличимы, а из этого и делается вывод о причине (№105).
                print(f"{dt.datetime.now():%H:%M:%S} stt-health state=lagging "
                      f"backlog_s={backlog:.1f} "
                      f"cycle_ms={last_cycle_ms:.0f} "
                      f"diarization_ms={last_diarization_ms:.0f} "
                      f"transcription_ms={last_transcription_ms:.0f} "
                      f"audio_s={last_audio_s:.1f} "
                      f"calls={total_stt_calls} "
                      f"shortest_s={shortest_piece_s:.1f} "
                      f"rtf_total={'?' if rtf_all is None else f'{rtf_all:.1f}'} "
                      f"rtf={'?' if rtf is None else f'{rtf:.1f}'} "
                      f"input_age_s={age_text}",
                      file=sys.stderr, flush=True)
                last_lag_log = now_mono
            # Сводка идёт независимо от состояния: она и нужна для спокойных
            # встреч, где строка отставания не появляется никогда.
            if stt_runtime.heartbeat_due(now=now_mono, last=last_summary_log,
                                         every=STT_SUMMARY_EVERY):
                rtf_all = stt_runtime.realtime_factor(total_audio_s,
                                                      total_transcription_ms)
                print(f"{dt.datetime.now():%H:%M:%S} stt-summary "
                      f"state={'lagging' if lagging else 'healthy'} "
                      f"calls={total_stt_calls} "
                      f"audio_s={total_audio_s:.0f} "
                      f"rtf={'?' if rtf_all is None else f'{rtf_all:.1f}'} "
                      f"shortest_s={shortest_piece_s:.1f} "
                      f"backlog_s={backlog:.1f}",
                      file=sys.stderr, flush=True)
                last_summary_log = now_mono

        # Метка, под которой канал писал последний раз: сменилась (лаг →
        # здоровый, канал → голос) — стенограмма сверит шов с ней (№69);
        # номер чанка канала — чтобы сосед определялся по звуку, а не по часам.
        last_label_by_channel: dict[str, str] = {}
        mark_stt_stage("idle")
        report_progress(force=True)
        while not stop.is_set():
            cycle_started = time.monotonic()
            try:
                mark_stt_stage("audio_pull")
                queued_before_pull = hub.health_snapshot()
                batch = hub.pull_placed()
            except Exception as e:  # noqa: BLE001 — смерть этого потока «тихая»:
                # heartbeat живёт, а стенограмма просто молчит (профиль 20.07);
                # в трёх соседних местах это уже чинили, вызов остался вне try
                emit({"type": "status", "text": f"звук: {e} — поток STT живёт"})
                time.sleep(1)
                continue
            try:
                health_after_pull = hub.health_snapshot()
            except Exception as e:  # noqa: BLE001 — телеметрия не роняет STT
                print(f"stt-health: снапшот не отработал ({e!r})",
                      file=sys.stderr, flush=True)
                health_after_pull = queued_before_pull
            # На входе считаем всю очередь, чтобы включить разгрузку уже на
            # двух чанках. На выходе — остаток, иначе активный режим никогда
            # не увидит порог восстановления: сам текущий чанк всегда >= 3с.
            backlog = float((health_after_pull if lagging else queued_before_pull)
                            ["backlog_seconds"])
            next_lagging = stt_runtime.should_shed_diarization(
                backlog_seconds=backlog,
                active=lagging,
                chunk_seconds=hub.shed_chunk_s,
            )
            if stt_runtime.lag_transition(lagging, next_lagging):
                lagging = next_lagging
                if lagging:
                    suffix = (" — временно отключаю live-диаризацию"
                              if stt_runtime.has_split_tracker(spk_tracker)
                              else "")
                    emit({"type": "status", "text":
                          f"⚠️ STT отстаёт на {backlog:.1f}с{suffix}; "
                          "запись на диск продолжается"})
                    last_lag_log = 0.0
                else:
                    # Пустая очередь при мёртвом входе — не «догнал»: кадры
                    # перестали приходить, и буфер просто выело (ревью 21.08,
                    # DeepSeek). Хвалимся только при живом аудио.
                    input_age = health_after_pull["input_age_seconds"]
                    # Порог — chunk_s, не 30: кадры пишет _pump из своего
                    # потока непрерывно, у живого входа возраст доли секунды
                    # независимо от скорости STT. Порог 30с пропускал ложный
                    # «догнал»: после смерти входа быстрый STT доедал буфер
                    # за 2-20с, и возраст ещё не дорастал до порога (круг 3,
                    # DeepSeek).
                    if stt_runtime.live_input_young_enough(input_age, hub.chunk_s):
                        emit({"type": "status", "text":
                              f"✅ STT догнал живой звук (очередь {backlog:.1f}с)"})
                    else:
                        emit({"type": "status", "text":
                              "STT: очередь пуста, но аудиовход молчит — "
                              "жду кадров"})
                    print(f"stt-health state=healthy backlog_s={backlog:.1f}",
                          file=sys.stderr, flush=True)
                report_progress(force=True)
            if hub.chunk_mode == "vad":
                heard_by_channel.note_gate_ticks(hub.drain_gate_ticks())
                if heard_by_channel.call:
                    hub.set_call()
            if not batch:
                mark_stt_stage("idle")
                report_progress()
                time.sleep(0.1)
                continue
            cycle_diarization_ms = 0.0
            cycle_transcription_ms = 0.0
            # Сколько СЕКУНД ЗВУКА прошло через модель за цикл. Без этого
            # «транскрипция 3200 мс» не значит ничего: непонятно, модель
            # медленная или кусок большой. С ним считается RTF, и причина
            # отставания обсуждается по цифре, а не по догадке (№105).
            cycle_audio_s = 0.0
            for placed in batch:
                # чанк с местом на оси хаба и номером среза — из одного замка (№478)
                speaker, chunk = placed.speaker, placed.chunk
                # Признак канала собеседников — ЗДЕСЬ, до STT и до любых
                # отсевов, один раз на чанк. Раньше он стоял после
                # распознавания, и короткие «угу» собеседника (микро-куски,
                # отсеянные политикой раскладки) до него не доходили: запись
                # живого звонка выглядела бы одинокой, и правило `alone` резало
                # бы её втрое раньше срока (ревью 20.08, DeepSeek I1). Чанк
                # приходит после энергетического гейта — RMS-порог в дБFS, а не
                # модель речи (speech_gate). Поэтому два ответа (№586):
                # «слышно ли собеседников вообще» — первый же чанк (автостоп,
                # статус); «звонок ли» — порог в окне (подпись владельца), чтобы
                # «дзынь» на очной не подписывал весь микрофон владельцем.
                # Собеседник тише порога гейта или отсутствующий канал захвата
                # не дадут ни того, ни другого — живой звонок попадёт под
                # короткий порог автостопа.
                # Признак канала — labels.is_mic (сырая метка), не подпись: та
                # обнуляется, когда имя владельца совпало с нейтральной меткой
                # (см. ниже по main), и тогда микрофон считался бы чужим
                # каналом — признак «звонок» взводила бы первая же реплика
                # владельца, а правило `alone` умирало (ревью 20.08, DeepSeek).
                if hub.chunk_mode != "vad":
                    heard_by_channel.note_gate(placed.start / hub.sr, gate_step_s,
                                               is_mic=chan.is_mic(speaker))
                    if heard_by_channel.call:
                        # звонок идёт — признак мёртвого содержимого канала собеседников
                        # судит хаб по своим часам (№654); липкий, повтор безвреден
                        hub.set_call()
                placed_step_s = (
                    placed.step_s if placed.step_s is not None
                    else (spk_tracker.step_s if spk_tracker is not None and hasattr(spk_tracker, "step_s") else gate_step_s)
                )
                # Позиционная раскладка (ревью 15.08): если в чанке говорили
                # несколько человек кусками от секунды, распознаём по кускам —
                # текст на границе реплик перестаёт уходить чужому голосу
                # (замер сегментного пути: DER 0.246 → 0.090). Раскладка идёт
                # ДО STT, потому что решает, что именно распознавать.
                # Контракт трекера трёхсостоянный: None-pieces — распознавать
                # чанк целиком (раскладка не сказала ничего или голос один и
                # покрыт весь чанк); [] — не распознавать вовсе (вся речь
                # исключена политикой: придержанный хвост, микро-куски —
                # STT целого чанка подписал бы их слова не тому); окна —
                # распознавать по окнам. Голос в jobs — номером: имя
                # заводится только после непустого текста, чтобы пустое
                # распознавание не плодило «Собеседника-призрака».
                # Задание — (кусок, номер подписи, сырой кусок, доли сверки): подпись
                # называет голос в стенограмме, доли сверки — голоса трекера в куске
                # с долей его звука — кормят эхо-фильтр каналов (owner_voice.Heard).
                # Без потока это один номер трекера с долей 1; в режиме `on` подпись —
                # метка потока, сверка — голоса трекера (№478 B, diarize_live.Job).
                jobs: list[tuple[object, int | None, object | None, tuple]] | None
                # выбор ветки — чистой функцией: инлайновое условие мутатор
                # ломал в «диаризация выключена навсегда» без единого красного
                # теста (ревью 21.08, GLM)
                plan = stt_runtime.diarization_plan(
                    lagging=lagging,
                    has_split=stt_runtime.has_split_tracker(spk_tracker),
                    channel=placed.seq[0], stream_channel=nemotron_shadow.stream_channel,
                    stream_live=nemotron_shadow.live)
                if plan == "shed":
                    # Позиционная раскладка может породить несколько STT-задач
                    # из одного чанка. Когда очередь уже растёт, важнее один
                    # непрерывный текст с честной канальной меткой; финальный
                    # offline rebuild вернёт точных говорящих по записи.
                    jobs = with_recon([(chunk, stt_runtime.CHANNEL_LABEL_ONLY, None)])
                    tracker_state = "shed"
                elif plan in ("diarize", "stream"):
                    mark_stt_stage("diarization")
                    diarization_started = time.monotonic()
                    try:
                        # упала — (None, True): jobs_for даст канальную метку без
                        # voice_label, повторного вызова трекера нет (ревью 15.08 ×2)
                        res, split_failed = stt_runtime.guarded_split(
                            spk_tracker, chunk, speaker,
                            step_s=(placed_step_s if hub.chunk_mode == "vad" else None),
                            allow_defer=placed.has_next_overlap,
                        )
                    finally:
                        cycle_diarization_ms += (
                            time.monotonic() - diarization_started) * 1000
                        mark_stt_stage("planning")
                    # окно без голоса (кандидат без места, №571) — под меткой
                    # канала только там, где она никого не называет: на
                    # микрофоне метка канала — подпись владельца
                    tracker_jobs = jobs_for(res, chunk,
                                            channel_label_neutral=chan.label_names_nobody(speaker))
                    tracker_state = live_nemotron.diarized_state(split_failed, tracker_jobs)
                    # канал потока в `on` вне ожидания (поток ещё не LIVE или уже мёртв):
                    # куски трекера — под метками связей, иначе названный потоком человек
                    # на краях потока получал бы второе имя
                    # план stream подписывает чанк ниже (label_chunk): здесь — только diarize
                    jobs = (tracker_jobs_on(stream_voices, tracker_jobs,
                                            stream_channel=placed.seq[0] == nemotron_shadow.stream_channel,
                                            stream_dead=nemotron_shadow.dead)
                            if plan == "diarize" else None)
                else:
                    jobs = [(chunk, None, None, ())]  # None: метку решит voice_label
                    tracker_state = "off"
                # строка тени — на КАЖДЫЙ принятый чанк: после выбора плана и
                # раскладки, до пропуска (вход 2 по №478, I2); тени нет — NO_SHADOW,
                # проверок на None в цикле нет. Режим `on` (план stream): трекер уже
                # разложил чанк (его номера — сверка эха и запасная раскладка), кусок
                # ждёт метку потока не дольше WAIT_CAP_S; не дождался — задания трекера
                # под метками связей. Строку пишет label_chunk — одну, после раскладки.
                if plan == "stream":
                    mark_stt_stage("diarization")      # этап, который знает приложение
                    stream_started = time.monotonic()
                    try:
                        jobs = nemotron_shadow.label_chunk(
                            placed, tracker_state,
                            lambda segs, res=res, tracker_jobs=tracker_jobs:
                                stream_voices.plan(segs, origin=int(placed.start), chunk=chunk,
                                                   tracker=res, tracker_jobs=tracker_jobs,
                                                   stream_dead=nemotron_shadow.dead,
                                                   neutral=chan.label_names_nobody(speaker),
                                                   step_s=(placed_step_s if hub.chunk_mode == "vad" else spk_tracker.step_s),
                                                   allow_defer=placed.has_next_overlap))
                    except Exception as e:  # noqa: BLE001 — раскладка по потоку и её запас упали: чанк — трекеру
                        # строку журнала label_chunk уже записал (fallback build_failed);
                        # нить STT не умирает молча (выходной круг GLM по №478 B, I1)
                        # куски трекера на канале потока — только через метки связей
                        # (финальный Opus по №478 B, M2); упал и он — голые номера
                        try:
                            jobs = stream_voices.fallback(tracker_jobs, stream_dead=nemotron_shadow.dead)
                        except Exception:  # noqa: BLE001 — запас запаса: чанк всё равно распознаётся
                            jobs = with_recon(tracker_jobs)
                        if not stream_fault["said"]:
                            stream_fault["said"] = True
                            emit({"type": "status", "text":
                                  f"поток Nemotron: раскладка упала ({type(e).__name__}: {e}) — "
                                  "метки собеседников от трекера"})
                    finally:
                        cycle_diarization_ms += (time.monotonic() - stream_started) * 1000
                        mark_stt_stage("planning")
                else:
                    nemotron_shadow.note_chunk(placed, tracker_state)   # не ждёт и не бросает
                if jobs is None:
                    continue  # вся речь чанка исключена — пропуск

                # сначала все распознавания, потом все добавления: упавший STT
                # посреди чанка не оставляет в стенограмме половину с дублем
                # при откате (замечание ревью 15.08)
                rows: list[tuple[str, str, bool]] = []   # (метка, текст, из головы чанка?)
                pitch_best: dict[str, tuple[int, object]] = {}
                for job_index, (piece, n, raw_piece, recon_shares) in enumerate(jobs):
                    mark_stt_stage("transcription")
                    transcription_started = time.monotonic()
                    try:
                        text = stt.transcribe(piece, hub.sr)
                    except Exception as e:  # noqa: BLE001
                        emit({"type": "status", "text": f"STT: {e}"})
                        continue
                    finally:
                        cycle_transcription_ms += (
                            time.monotonic() - transcription_started) * 1000
                        try:
                            piece_s = len(piece) / float(hub.sr)
                            cycle_audio_s += piece_s
                            total_stt_calls += 1
                            total_audio_s += piece_s
                            if shortest_piece_s == 0.0 or piece_s < shortest_piece_s:
                                shortest_piece_s = piece_s
                        except (TypeError, ValueError, ZeroDivisionError):
                            pass        # телеметрия не смеет ронять распознавание
                        mark_stt_stage("postprocess")
                    if not text or is_noise(text):
                        continue
                    # Секунды речи по голосам — ПОСЛЕ отсева: клавиатура и
                    # шум комнаты добирали порог «15 секунд речи» вместо
                    # голоса, а в чанковом режиме учёт и так шёл после
                    # фильтра — две ветки считали по-разному (ревью 19.08).
                    # Границы — сырые, без pad-запаса: в запас попадает сосед.
                    # номер СВЕРКИ — голос трекера, больше всех звучавший в куске; секунды
                    # куска делятся между всеми голосами трекера по их доле (№478 B)
                    recon = recon_shares[0][0] if recon_shares else None
                    for recon_voice, recon_share in recon_shares:
                        # НЕ `heard`: этим именем выше по функции назван словарь
                        # автостопа, и локальная переменная его затеняла. Питон
                        # делает `heard` локальной для всего stt_loop — отметка
                        # речи `heard["at"]` ниже падала UnboundLocalError, поток
                        # STT умирал на первой же реплике, а автостоп через пять
                        # минут глушил живую встречу, считая, что речи не было
                        # (инцидент 20.08: встреча 08:57 обрезана на 09:02).
                        voiced = raw_piece if raw_piece is not None else piece
                        # канал — по СЫРОЙ метке захвата: обнулённый при коллизии
                        # имени (обнулённая подпись) травил счётчики (хвост 20.08, DS 5d)
                        # номер СВЕРКИ: эхо собеседника в микрофоне узнаётся по
                        # голосу трекера, метка потока его не знает (№478 B)
                        heard_by_channel.note(recon_voice, recon_share * len(voiced) / hub.sr,
                                              is_mic=chan.is_mic(speaker),
                                              now=time.monotonic())
                        tracker_voices.add(recon_voice)
                    # Текстовые пары (№93): фраза, совпавшая с недавней
                    # фразой другого канала, считается в ТЕЛЕМЕТРИЮ
                    # owner-pulse; на подпись не влияет — включение пометки
                    # отдельным решением по полевым данным.
                    heard_by_channel.note_text(
                        recon, text,
                        is_mic=chan.is_mic(speaker), now=time.monotonic())
                    if n is None:
                        name = voice_label(speaker, piece)
                    elif n < 0:
                        # Раскладка не решила — метка канальная, как было до
                        # фичи. Пропускать её через политику бессмысленно:
                        # голос неизвестен, и «нейтралью» пришлось бы
                        # подставлять сам канал (ревью 19.08, круги 2 и 5).
                        # Секунды такого куска в счётчики не идут: приписать
                        # их некому.
                        name = speaker
                        _note_pitch(name, piece)
                    else:
                        # та же подпись владельца, что и в voice_label: без
                        # неё метка владельца мигала бы между именем (ветка
                        # n < 0, когда раскладка не решила) и «Собеседник N»,
                        # разрывая его абзац надвое (ревью 19.08, DeepSeek)
                        name = _owner_label(n, speaker, _voice_name(n))
                        # высота голоса — по самому длинному сырому куску
                        # каждого голоса, без pad-запаса: в запас попадает
                        # сосед (ревью 15.08)
                        cand = raw_piece if raw_piece is not None else piece
                        best = pitch_best.get(name)
                        if best is None or len(cand) > best[0]:
                            pitch_best[name] = (len(cand), cand)
                    # голова чанка — по месту куска в раскладке, а не по месту в rows:
                    # пустой/шумовой первый кусок не делает головой второй голос (luna r2)
                    rows.append((name, text, job_index == 0))
                for name, (_n, cand) in pitch_best.items():
                    _note_pitch(name, cand)
                prev_label = last_label_by_channel.get(speaker)
                seams = stt_runtime.seam_for_rows(prev_label, [(name, head) for name, _, head in rows])
                added_labels: list[str] = []
                seq = placed.seq
                for (name, text, _head), (head, seam_with) in zip(rows, seams):
                    try:
                        added = tr.add(text, speaker=name, seam_with=seam_with,
                                       seq=seq, head=head)
                    except Exception as e:  # noqa: BLE001 — стенограмма не должна убивать STT-тред
                        emit({"type": "status", "text": f"стенограмма: {e}"})
                        continue
                    if not added:  # полностью съеденные дедупом не эмитим
                        continue
                    added_labels.append(name)
                    last_label_by_channel[speaker] = stt_runtime.next_channel_label(
                        prev_label, added_labels)
                    # Речь для автостопа отмечаем ЗДЕСЬ, после дедупа: на шуме
                    # STT повторяет одну и ту же фантомную фразу, дедуп её
                    # съедает — но таймер тишины она сбрасывала бы, и в шумной
                    # пустой комнате автостоп не сработал бы никогда (ревью
                    # 18.08, GLM).
                    heard["at"] = time.monotonic()
                    heard["spoke"] = True
                    # Прощания подряд: одно срежет порог тишины автостопа,
                    # два — обмен прощаниями, конец встречи. Шов чанков и
                    # межканальное эхо дедупятся внутри FarewellStreak
                    # (DS r1 по #471 — иначе одна реплика давала два).
                    heard["farewells"] = farewell_streak.feed(
                        added, time.monotonic())
                    disp = tr.display_name(name)
                    emit({
                        "type": "transcript",
                        "ts": f"{dt.datetime.now():%H:%M:%S}",
                        "speaker": disp,   # UI клеит куски одного голоса в абзац
                        "plain": added,
                        "text": f"{disp}: {added}",  # совместимость со старым UI
                    })
                    # режим собеседования: вопрос с той стороны → мгновенный ответ.
                    # «Не владелец» вместо startswith(«Собеседник»): строгое
                    # равенство оставляло ⚡/☁️ мёртвыми всю встречу, а startswith
                    # глушил их с момента, когда name_loop опознавал собеседника
                    # по имени (аудит 14.08). Сверка — _is_owner_line: сперва
                    # метка своего канала, затем имя из настроек.
                    # Микрофон — не «та сторона» по умолчанию, но и не глухая
                    # стена: на очной встрече вопрос человека в комнате тоже
                    # приходит с микрофона. Стреляем оттуда только по голосу,
                    # который положительно НЕ владелец (владельцы уже накоплены,
                    # этот — не из них); пока владелец не набран — молчим: это
                    # закрывает первые секунды, когда своя реплика ещё
                    # нейтральна (DS r1/r2 по #459).
                    if instant_on and toggles["hints"] \
                            and (not chan.is_mic(speaker) or _mic_voice_is_stranger(recon)) \
                            and not _is_owner_line(name) \
                            and question_filter.looks_question(added):
                        fire_question(added)
            last_cycle_ms = (time.monotonic() - cycle_started) * 1000
            last_diarization_ms = cycle_diarization_ms
            last_transcription_ms = cycle_transcription_ms
            last_audio_s = cycle_audio_s
            total_transcription_ms += cycle_transcription_ms
            mark_stt_stage("idle")
            report_progress()

    # Промпт и фильтр тезисов — в src/thesis_rules.py (тестируются без аудио).
    # 💎 убран 03.08: факты ведёт нить, тезисам остались 📌 и 💭.

    # Дедуп тезисов по СМЫСЛУ. Модель каждые 40с смотрит свежий фрагмент и на
    # длинной встрече переоткрывает уже сказанное другими словами — контекст в
    # 800 знаков этого не лечит. Подстрочное сравнение дубли-перефразы не
    # ловит, эмбеддинги путают «согласован»/«не согласован», поэтому NLI:
    # дубль = двустороннее следование (nli.py, ONNX, без torch). Дорогой
    # инференс (~0.2с) прикрыт дешёвым difflib-префильтром — в NLI идут только
    # словесно похожие кандидаты. Нет модели на диске — дедуп выключен, причина
    # в логе один раз (thesis_dedup_off — флаг «уже сказали»).
    recent_theses: deque[str] = deque(maxlen=16)
    thesis_dedup_off: list[str] = []

    def is_dup_thesis(line: str) -> bool:
        import difflib as _dl
        import sys as _sys

        import nli
        if not nli.is_available():
            if not thesis_dedup_off:
                thesis_dedup_off.append(nli.refusal())
                print(f"тезис-дедуп выключен: {thesis_dedup_off[0]}", file=_sys.stderr, flush=True)
            return False
        text = thesis_rules.strip_mark(line)
        if len(text) < 12:
            return False
        words = text.lower().split()
        for prev in reversed(recent_theses):
            # 0.3, не выше: перефраз с аббревиатурами («2 RPS» ↔ «2 запроса в
            # секунду») словесно далёк, и жадный порог отрезал бы его до NLI
            if _dl.SequenceMatcher(None, words, prev.lower().split()).ratio() < 0.3:
                continue  # совсем далёкие пары NLI не беспокоят
            # 0.8 — осторожный режим: лучше редкий повтор в ленте, чем
            # потерянный тезис с новым фактом
            try:
                dup = nli.is_duplicate(text, prev, threshold=0.8)
            except Exception as e:  # noqa: BLE001
                # судья отказал (контракт выхода, ORT, токенайзер) — значит, не
                # дубль: тезис в ленту, а не исключение, которое уронит хвост
                # тезисов этого тика
                print(f"тезис-дедуп: судья отказал ({type(e).__name__}: {e}) — тезис оставлен",
                      file=_sys.stderr, flush=True)
                return False
            if dup:
                print(f"тезис-дубль отсеян: «{text[:80]}» ≈ «{prev[:80]}»",
                      file=_sys.stderr, flush=True)
                return True
        recent_theses.append(text)
        return False

    def think_loop():
        """Ко-мышление: КТ, ценные факты и мысли модели по ходу встречи."""
        if grounded_feed is not None:
            return  # grounded feed active: no classic generation
        seen = 0
        context_tail = ""
        while not stop.is_set():
            time.sleep(THESIS_EVERY)
            if not toggles["theses"]:
                continue
            full = tr.full()
            fresh = full[seen:]
            if len(fresh) < 120:  # мало нового — не гонять модель
                continue
            # После часа выключенных тезисов или серии сбоев fresh — вся встреча:
            # Ollama молча режет голову промпта по num_ctx, ранняя часть теряется
            # без следа (аудит 13.09, GLM M1). Берём ГОЛОВУ по потолку и двигаем
            # seen на прочитанное: бэклог доедет за несколько тактов в хронологии,
            # а не выбрасывается (DS r1 M1 по #558).
            consumed = len(full)
            if len(fresh) > THINK_MAX_CHARS:
                fresh = fresh[:THINK_MAX_CHARS]
                consumed = seen + THINK_MAX_CHARS
            try:
                parts: list[str] = []
                yielded = False
                # Под арбитром, как разметка и нить: в дефолтном шаблоне think_model
                # = model, и тезисы каждые 40 с держали ту же очередь Ollama, что
                # подсказки, — ручной вопрос ждал 45 с и получал «занято» (аудит
                # 13.09, DS I1 / GLM I2; остаток №53). Замок тихо, на секунду: не
                # взяли — фрагмент разберём следующим тиком, seen не двигаем.
                with hint_slot("тезисы", timeout=1.0, quiet=True) as got:
                    if not got:
                        continue
                    for tok in llm.stream(
                            (f"Контекст (уже обработано):\n{context_tail}\n\n" if context_tail else "")
                            + f"НОВЫЙ фрагмент стенограммы:\n{fresh}",
                            model=cfg["sufler"].get("think_model", llm.small),
                            system=thesis_rules.THINK_SYSTEM,
                    ):
                        if manual_evt.is_set():
                            yielded = True   # человек задал вопрос — тяжёлая модель ему нужнее
                            break
                        parts.append(tok)
                if yielded:
                    continue   # seen не двигаем: фрагмент разберём следующим тиком
                seen = consumed
                out = "".join(parts)
                context_tail = fresh[-800:]
                # Строки без живого префикса отбрасываются целиком: вступления
                # («Вот что важно:») и отставной 💎 в ленте выглядели репликами.
                for line in thesis_rules.parse(out):
                    if is_dup_thesis(line):
                        continue
                    # Тезис — строка нити: одно полотно вместо двух панелей,
                    # между которыми человек метался глазами на встрече.
                    if thread.add_thesis(line) and not feed_on:
                        emit({"type": "thread", "text": thread.render()})
                    tr.note(line)
            except Exception as e:  # noqa: BLE001
                emit({"type": "status", "text": f"мышление: {e}"})

    hint_lock = threading.Lock()   # подсказки/минутки на 26b — по одной за раз
    manual_evt = ManualPriority()  # each manual caller owns its pending registration

    def _collect(tokens) -> str | None:
        """Собрать стрим целиком, уступив ручному запросу: None — прервано
        (manual_evt взведён), вызывающий не двигает свой seen и вернётся к
        куску следующим тактом. Одна проверка на всех держателей замка вместо
        копии условия в каждом цикле (DS/GLM r1 по #558). Потребитель в журнале
        вызовов модели — тот, кто позвал помощника, а не сам помощник (№807)."""
        parts: list[str] = []
        with model_ledger.consumer(model_ledger.caller_name(1)):
            for tok in tokens:
                if manual_evt.is_set():
                    return None
                parts.append(tok)
        return "".join(parts)

    @contextlib.contextmanager
    def hint_slot(who: str, timeout: float = 240.0, *, clear_manual_on_busy: bool = False,
                  quiet: bool = False):
        """hint_lock с потолком ожидания вместо вечного with (круг-1 по #393).

        Зависший держатель обездвиживал ВСЕХ соседей по замку до конца
        встречи. Не взяли за timeout — честный emit_error и ok=False, тело
        решает само (continue/return). clear_manual_on_busy — для путей,
        которые перед ожиданием взводят manual_evt: сигнал «уступи» обязан
        быть транзиентным, иначе после таймаута авто-генерация вечно уступает
        несуществующему ручному запросу (Critical круга-1, DS+Codex).
        """
        try:
            ok = hint_lock.acquire(timeout=timeout)
        except BaseException:
            if clear_manual_on_busy:
                manual_evt.clear()
            raise
        if not ok:
            if clear_manual_on_busy:
                manual_evt.clear()
            if not quiet:   # вспомогательные контуры уступают молча (разметка, #457)
                emit_error(f"{who}: подсказчик занят — прежняя генерация не отпустила замок")
        try:
            yield ok
        except cancellable_http.CleanupIncomplete:
            # Fail closed: never start another model request beside an unconfirmed child.
            ok = False
            emit_error("HTTP cancellation unconfirmed — model slot quarantined until meeting ends")
            raise
        finally:
            if clear_manual_on_busy:
                manual_evt.clear()
            if ok:
                hint_lock.release()
    max_ctx = int(cfg["llm"]["max_context_chars"])
    if not (cfg.get("llm") or {}).get("small_model"):
        # Нить и фоновые контуры рассчитывают на малую модель; без неё
        # llm.small молча падает в основную 35b (круг-5 DS M2) — говорим
        # об этом один раз на старте, а не тихой деградацией на встрече.
        print("конфиг: llm.small_model не задан — фоновые контуры пойдут "
              "на основной модели", file=sys.stderr, flush=True)
    quiet = bool(cfg["sufler"].get("quiet", True))
    instant_on = feed_policy.instant
    # Решающий гейт в ТЕНИ (src/decision_gate.py): вердикт «вопрос или нет»
    # считается рядом с ⚡ и уходит в err-лог с исходом ответа. Ничего не
    # решает — копит замер для scripts/gate_bench.py shadow. Вся проводка —
    # в `shadow_for`: здесь одна строка без условий, шов тотальный и ⚡ от тени
    # не зависит (выходные круги по #651; мутации CI нашли условия проводки,
    # до которых не дотягивается ни один тест, пока они жили в демоне).
    gate_shadow = decision_gate.shadow_for(cfg, instant_on)
    auto_model = llm.small if quiet else None  # тихий режим: весь фон без 26b
    instant_evt = threading.Event()
    cloud_live = privacy.cloud_live_enabled(cfg)  # молчание конфига = «нет», см. src/privacy.py
    cloud_hints = privacy.cloud_hints_enabled(cfg)  # свой ключ ПОВЕРХ cloud_live
    cloud_evt = threading.Event()
    _last_fire = [0.0]
    _cloud_last = {"t": 0.0, "words": set()}
    # последний вопрос и когда прозвучал — панели показывают его над ответом;
    # ячейка со словарём, как _last_fire: fire_question подменяет словарь целиком
    _pending_q = [{"text": "", "at": 0.0}]
    # Черновик и финальные минутки: проверка маркера и запись — одним куском.
    # Между read_text и write_text черновика финал от «Протокола» успевал лечь
    # на диск и заворачивался черновиком (класс 0.46.0, аудит 30.08 DS M1).
    minutes_lock = threading.Lock()
    # Хеш последней версии минуток, записанной ЭТИМ демоном (черновик или
    # «Протокол»). Уходит в live.json: пересборка по нему отличает нетронутый
    # автотекст (перегенерировать по финальной стенограмме) от правленного
    # руками или чужим процессом (только перештамповать). Встреча 02.09 10:21:
    # финал остался черновиком середины встречи — «Собеседник 3», «ИИ для
    # перевода», поручения безымянным — при верной стенограмме рядом.
    minutes_sha = {"v": None}

    def note_minutes_written(text: str) -> None:
        minutes_sha["v"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
    # живые тумблеры UI (`set hints|theses|cloud on|off`): выключенные контуры
    # молчат до обратного включения; дефолты хранит и присылает приложение
    toggles = {"hints": True, "theses": True, "cloud": True}

    def fire_question(q: str = ""):
        """Один вопрос = один ⚡/☁️: fast_trigger и stt_loop не дублируют друг друга.

        Обрывок вопросом не считается. STT ставит «?» по интонации, и в
        панель шли «Что?», «С какого бы?» — на каждый уходил вызов локальной
        модели И облачной, а в ответ приходило «уточните вопрос» на четыре
        строки (04.08). Проверка структурная, без списков фраз —
        src/question_filter.py.
        """
        if not toggles["hints"]:
            return   # тумблер «Подсказки» выключен: ни ⚡, ни ☁️ — из любого триггера
        now = time.time()
        if now - _last_fire[0] < 8:
            return
        # previous — только СВЕЖИЙ вопрос (тот же TTL, что у ответов):
        # сырой text жил до конца встречи, и после отказа модели повтор
        # того же вопроса глушился навсегда (аудит 18.08, №52). Протухший
        # previous — не дедуп, а кляп.
        if q.strip() and not question_filter.is_worth_asking(
                q, fresh_question(_pending_q[0], time.monotonic())):
            return
        _last_fire[0] = now
        if q.strip():  # панели показывают, НА ЧТО отвечают — без этого ответ висел без вопроса
            # Без обрезки: потолки живут в аудит-лейблах ([:400]) — резать
            # у источника было нечего, а дедуп и сверка с графом сравнивали
            # сырой вопрос с усечённым (№95; круг-2 по #405, DS — «источнику
            # вообще нечего резать»). Это одно высказывание STT: сотни
            # символов, памяти не грозит.
            # новый словарь, а не мутация: читатель берёт снимок по ссылке в
            # момент вызова, и text одного вопроса с at другого не встречаются
            # ни при записи, ни при чтении (аудит 30.08, DS M2; DS r1 по #457)
            _pending_q[0] = {"text": " ".join(q.split()), "at": time.monotonic()}
        instant_evt.set()
        if not (cloud_live and toggles["cloud"]):
            return
        # Облако — только по строгому порогу: мягкая форма («Что вообще?»)
        # оплачивается секундами малой модели, а не срезом стенограммы
        # наружу и квотой Claude (GLM I1 + критика-1 по #466). Короткий
        # вопрос получает быстрый локальный ответ без облачного.
        if q.strip() and not question_filter.is_worth_asking(q, strict=True):
            return
        # Дедуп облака по содержанию вопроса: переформулировка/повтор той же фразы
        # (partial → финал STT, «то есть…») давала второй ответ Haiku на тот же
        # вопрос — Haiku отвечает 15-20с, временной дебаунс 8с это не ловил.
        words = set(re.findall(r"[а-яёa-z0-9]{3,}", q.lower()))
        prev = _cloud_last["words"]
        same = words and prev and len(words & prev) / len(words | prev) > 0.5
        if same and now - _cloud_last["t"] < 60:
            return
        if words:  # пустой вопрос («ну а вы?») не должен продлевать чужое окно дедупа
            _cloud_last["t"], _cloud_last["words"] = now, words
        cloud_evt.set()
    if quiet:
        emit({"type": "status", "text": f"🔇 тихий режим: фон на {llm.small}, 26b — только точечно"})

    def gen_hint(header: str | None = None, manual: bool = False,
                 model: str | None = None) -> str:
        """Одна подсказка. Возвращает код: «done» — дошла до конца, «yielded» —
        уступила ручному запросу, «failed» — модель упала, «busy» — замок занят.
        Коды, а не bool: авто-циклу нужно отличать сбой (считается в серию
        «три подряд») от вежливой уступки (не считается) — круг-1 по #393.

        Сбой модели — статус, а не текст подсказки. Раньше `[LLM: 503 …]`
        уходил событием hint: заголовок «━━ авто ━━» уже сбросил карточку, и
        ошибка ЗАМЕНЯЛА последнюю хорошую подсказку — 18.08 панель 45 минут
        показывала стек-текст вместо конспекта. Теперь заголовок эмитится
        с первым настоящим токеном, при сбое карточка не трогается, а человеку
        (ручной запрос — он ждёт) приходит короткое «модель занята».
        """
        wait_started = time.monotonic()
        _started = {"model": None}      # присваивание из вложенного with

        def _telemetry(reason: str, model_ms: int | None = None) -> None:
            """Исход захода — в состояние своего контура, на любом выходе.

            `model_ms` передают, когда модель уже отработала, а до выхода
            остались доставка в UI и запись файла: замеренное по месту время
            честнее, чем «до этой строки» (круг-2).
            """
            slot = hint_state["manual" if manual else "auto"]
            slot["reason"] = reason
            began = _started["model"]
            slot["wait_ms"] = round(((began or time.monotonic()) - wait_started) * 1000)
            if model_ms is not None:
                slot["model_ms"] = model_ms
            else:
                slot["model_ms"] = (0 if began is None
                                    else round((time.monotonic() - began) * 1000))

        if grounded_feed is not None:
            _telemetry("classic hints disabled for grounded feed")
            return  # grounded feed active: no classic generation
        if manual:
            manual_evt.set()  # сигнал авто-генерации уступить
        # Замок — с потолком ожидания, не навсегда: 24.08 (встреча 10:14)
        # зависший держатель hint_lock обездвижил и авто-цикл, и ручную
        # кнопку до конца встречи, панель молчала без единого слова. Человек
        # нажал — человек должен получить либо подсказку, либо честное
        # «занято», а не тишину.
        with hint_slot("ручная подсказка" if manual else "авто-подсказка",
                       timeout=45.0 if manual else 240.0,
                       clear_manual_on_busy=manual) as got:
            if not got:
                if manual:
                    emit({"type": "hint", "text": "\n⚠ подсказчик занят — попробуйте ещё раз",
                          "manual": True})
                    emit({"type": "hint_done", "manual": True})
                # Замок не взят — это тоже исход, и именно он был у зависшего
                # держателя 24.08: пульс обязан назвать причину, а не молчать
                # с чужой от прошлой попытки (круг-1 по PR #440, все три головы).
                _telemetry("замок подсказок занят")
                return "busy"
            # Замок взят — дальше идёт работа модели. С этой секунды считается
            # model_ms; всё, что было до, — ожидание чужой генерации (замок
            # держат нить, минутки, ответ на вопрос, тема архива).
            _started["model"] = time.monotonic()
            if manual:
                manual_evt.clear()
            tail = tr.tail(max_ctx)
            if not tail:
                emit({"type": "hint", "text": "Стенограмма пока пуста.", "manual": manual})
                emit({"type": "hint_done", "manual": manual})
                # Ранний выход — тоже исход. Без этой строки пульс показывал
                # причину от прошлой попытки, то есть врал ровно там, где его
                # и читают: молчит подсказка — почему (круг-2, все три головы).
                _telemetry("стенограмма пуста")
                return "done"
            parts: list[str] = []
            failed: Exception | None = None
            yielded = False
            try:
                for tok in llm.hint(tail, model=model):
                    if not manual and manual_evt.is_set():
                        yielded = True
                        if parts:   # уже начали показывать — честно оборвать на экране
                            emit({"type": "hint", "text": " …⏸", "manual": manual})
                            parts.append(" …⏸")
                        break  # уступаем ручному запросу
                    if header is not None and not parts:
                        emit({"type": "hint", "text": header, "manual": manual})
                    emit({"type": "hint", "text": tok, "manual": manual})
                    parts.append(tok)
            except Exception as e:  # noqa: BLE001
                failed = e
                emit_error(f"{'подсказка' if manual else 'авто-подсказка'}: {short_error(e)}")
                if manual:   # человек ждёт ответа: короткая строка в карточку
                    emit({"type": "hint", "text": f"\n⚠ {short_error(e)} — попробуйте ещё раз",
                          "manual": True})
                elif parts:  # авто оборвалась после токенов: обрезок не должен выглядеть целым
                    emit({"type": "hint", "text": " …⚠", "manual": False})
                    parts.append(" …⚠")
            if not parts and failed is None and not yielded:
                # Пустой стрим без исключения — не подсказка: кусок разговора
                # считался разобранным, серия сбоев обнулялась, а человек не видел
                # ни символа (аудит 13.09, DS M3). Дальше — путь обычного сбоя.
                failed = RuntimeError("модель вернула пустой ответ")
                if manual:
                    emit({"type": "hint", "text": "\n⚠ модель вернула пустой ответ — попробуйте ещё раз",
                          "manual": True})
            # Модель отработала здесь. Дальше идут доставка в UI и запись
            # файла: замок вывода, пайп, диск. Их место — не в model_ms,
            # иначе занятый пайп читается как медленная модель (круг-2).
            _model_ms_at_finish = round((time.monotonic() - _started["model"]) * 1000)
            emit({"type": "hint_done", "manual": manual})
            if parts:  # подсказки тоже сохраняем — лог полного разговора
                kind = "ручная" if manual else "авто"
                if failed is not None:
                    kind += f", сорвалась: {short_error(failed)}"
                append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] подсказка ({kind})", "".join(parts))
            # Причина — той же человеческой строкой, что видит человек в
            # статусе: «сервер модели не отвечает», «модель занята».
            _telemetry(short_error(failed) if failed is not None else "",
                       model_ms=_model_ms_at_finish)
            if failed is not None:
                return "failed"
            return "yielded" if yielded else "done"   # уступила — вернёмся к куску раньше


    _refine_last = {"len": 0}

    def _cloud_refine_thread():
        """Облако правит нить, а не комментирует её сбоку.

        Раньше уточнение Haiku падало отдельным блоком «☁️ …» под подсказкой —
        человек сам сопоставлял его с полотном (двойное чтение на живой
        встрече; решение 05.08). Теперь ревизор получает нить и свежие
        реплики, возвращает пары «FIX: строка => точнее» — строки правятся
        на месте, изменённые слова выделены ==так==. «Было → стало» целиком
        уходит в файл-лог: аудит не на экране. Тумблер прежний (cloud_hints):
        это тот же постоянный поток стенограммы в облако.
        """
        if feed_on or not (cloud_hints and toggles["cloud"]):
            return
        tail = tr.tail(max_ctx)
        # Прирост меряем по ПОЛНОЙ стенограмме: хвост обрезан до max_ctx, и
        # после насыщения его длина не растёт — ревизия срабатывала один раз
        # в начале встречи и больше никогда (аудит 18.08 ×3).
        grown = len(tr.full())
        if grown - _refine_last["len"] < 1200:
            return   # разговор не набежал — ревизору не на чем ловить неточности
        woven = thread.as_context(topics=2)
        if not woven.strip():
            return   # нити ещё нет — счётчик не двигаем, иначе первая ревизия уедет вдвое дальше
        _refine_last["len"] = grown

        def cloud_thread_refine():
            # Проверка дублирует внешний cheap-gate намеренно: именно эта
            # функция запускает процесс, а значит сама держит privacy-границу.
            # Перенос/ручной вызов вложенной функции не должен сделать её
            # сетевым выходом без рубильника.
            if not privacy.cloud_hints_enabled(cfg):
                return
            claude_bin = cloud.claude_bin()
            model = cloud.model(cfg, "cloud_hints_model")
            env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
            cloud.add_proxy(env)
            short = model.split("-")[1] if model.count("-") else model
            try:
                r = subprocess.run(
                    [claude_bin, "-p",
                     "Рабочая встреча. Нить (конспект на экране):\n" + woven +
                     "\n\nСвежие реплики:\n" + tail[-3500:] +
                     "\n\nНайди строки нити, которые НЕТОЧНЫ по репликам: "
                     "перепутан факт, статус, стадия работы, акцент. На каждую "
                     "неточность — ровно одна строка ответа:\n"
                     "FIX: <строка нити как есть> => <исправленная, до 14 слов>\n"
                     "Только правки существующих строк, ничего нового не добавляй, "
                     "не комментируй. Всё точно — ответь ровно: NONE",
                     # нить и реплики — чужие слова в промпте: инструментов
                     # этому вызову не положено (см. cloud.text_only_args)
                     "--model", model,
                     *cloud.effort_args(cloud.effort(cfg, "cloud_live_effort")),   # №214
                     *cloud.text_only_args()],
                    # stdin=DEVNULL обязателен: без него потомок наследует
                    # командный пайп от приложения. Claude на унаследованном
                    # fifo ждёт EOF (см. соседний вызов ниже, там это уже
                    # учтено) — ревизия висит до таймаута и молча гибнет, а
                    # выпитые из пайпа байты — это команды UI, которых демон
                    # уже не увидит.
                    stdin=subprocess.DEVNULL,
                    capture_output=True, text=True, timeout=60, env=env)
                out = (r.stdout or "").strip()
                if r.returncode != 0:
                    # отказ CLI (версия без --settings, 403) — не тишина: строка в
                    # stderr демона, как у ответа на вопрос (GLM M3 по #528)
                    print(f"{dt.datetime.now():%H:%M:%S} нить: облако не ответило: "
                          f"{(r.stderr or '').strip()[:150]}", file=sys.stderr, flush=True)
                    return
            except Exception:  # noqa: BLE001 — ревизия не критична, тишина честнее
                return
            from meeting_thread import parse_edits
            applied = thread.apply_edits(parse_edits(out))
            if not applied:
                return
            log = "\n".join(f"было: {a}\nстало: {b}" for a, b in applied)
            append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] ревизия нити ({short}, {len(applied)})", log)
            if not feed_on:
                emit({"type": "thread", "text": thread.render()})

        threads.spawn(cloud_thread_refine, name="cloud-thread-refine", role="meeting",
                      detached="облачная ревизия нити не держит цикл встречи")

    if grounded_feed is not None and local_authority is not None:
        from grounded_feed.local_runner import LocalFeedRunner

        grounded_feed.attach_local_runner(LocalFeedRunner(
            grounded_feed._actor, tr, llm, local_authority,
            slot=hint_slot, stop=stop, priority=manual_evt,
            enabled=lambda: toggles["hints"], interval_s=15.0,
        ))

    @manual_evt.requested
    def gen_grounded_answer(token, question: str) -> None:
        """Локальный ответ на вопрос владельца прямо в живую нить (нулевой облачный выход)."""
        nonlocal local_authority
        if grounded_feed is None:
            return
        from grounded_feed.local_runner import build_grounded_answer_prompt, combine_cancel

        manual_id = token.manual_id
        cancel_ev = token.cancel_event
        done_emitted = False

        def emit_done_once() -> None:
            nonlocal done_emitted
            if not done_emitted:
                done_emitted = True
                emit({"type": "hint_done", "manual": True, "manual_id": manual_id})

        try:
            if cancel_ev.is_set() or stop.is_set():
                return
            memory_block = ""
            try:
                mem = brain.search(brain.ANSWER, question, cfg=cfg)
                memory_block = brain.pack(brain.ANSWER, mem).text
            except Exception:  # noqa: BLE001 — локальная память вспомогательна
                memory_block = ""
            with hint_slot("ответ в нити", timeout=45.0, clear_manual_on_busy=True) as got:
                if not got:
                    if not cancel_ev.is_set() and not stop.is_set():
                        msg = ("⚠ Модель занята — повторите вопрос через пару секунд."
                               if llm.lang == "ru"
                               else "⚠ Local model is busy — try again in a moment.")
                        committed = None
                        try:
                            committed = grounded_feed.commit_manual_answer(token, msg)
                        except Exception:  # noqa: BLE001
                            pass
                        if committed is not None:
                            emit_error("ответ в нити: модель занята")
                            emit({"type": "hint", "text": msg, "manual": True, "manual_id": manual_id})
                    return
                if cancel_ev.is_set() or stop.is_set():
                    return
                grounded_feed.ingest_source_once(limit=64)
                sys_prompt, user_prompt = build_grounded_answer_prompt(
                    llm.lang, question, grounded_feed.render(), tr.tail(3000), memory_block,
                )
                signal = combine_cancel(stop, cancel_ev)
                parts: list[str] = []
                failed: Exception | None = None
                cancelled = False
                answer_model = None
                try:
                    if local_authority is not None:
                        if not local_authority.verified:
                            local_authority = local_authority.ensure_verified(llm)
                            adopt = getattr(grounded_feed, "adopt_local_authority", None)
                            if callable(adopt):
                                adopt(local_authority)
                        answer_model = local_authority.model
                    with contextlib.closing(
                        llm.grounded_answer(
                            user_prompt, system=sys_prompt, cancel_event=signal,
                            model=answer_model,
                        )
                    ) as stream:
                        for tok in stream:
                            if cancel_ev.is_set() or stop.is_set():
                                cancelled = True
                                break
                            emit({"type": "hint", "text": tok, "manual": True, "manual_id": manual_id})
                            parts.append(tok)
                except cancellable_http.StreamCancelled:
                    cancelled = True
                except cancellable_http.CleanupIncomplete:
                    raise
                except Exception as exc:  # noqa: BLE001
                    failed = exc
                if cancelled or cancel_ev.is_set() or stop.is_set():
                    return
                answer = "".join(parts).strip()
                fallback: str | None = None
                if failed is not None or not answer:
                    reason_str = short_error(failed) if failed is not None else (
                        "модель вернула пустой ответ" if llm.lang == "ru" else "empty model answer"
                    )
                    fallback = (f"⚠ {reason_str} — попробуйте ещё раз."
                                if llm.lang == "ru"
                                else f"⚠ {reason_str} — please try again.")
                    answer = f"{answer} …⚠" if answer else fallback
                committed = None
                try:
                    committed = grounded_feed.commit_manual_answer(token, answer)
                except Exception as exc:  # noqa: BLE001
                    print(f"grounded manual_answer error: {exc}", file=sys.stderr, flush=True)
                if committed is None:
                    return
                if fallback is not None:
                    reason_str = short_error(failed) if failed is not None else (
                        "модель вернула пустой ответ" if llm.lang == "ru" else "empty model answer"
                    )
                    emit_error(f"ответ в нити: {reason_str}")
                    emit({"type": "hint", "text": f"\n{fallback}", "manual": True,
                          "manual_id": manual_id})
                emit_done_once()
                append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] вопрос в нити",
                            f"**{question}**\n\n{answer}")
        finally:
            try:
                emit_done_once()
            finally:
                grounded_feed.end_manual_generation(token)

    def run_feed_loop():
        if grounded_feed is not None:
            grounded_feed.run(stop, enabled=lambda: toggles["hints"])

    def thread_loop():
        """Нить встречи: растёт по мере разговора, не переписывается заново.

        Отличие от подсказки принципиальное. Подсказка каждый раз сочиняет
        конспект последних двух минут — и повторяет уже сказанное: за встречу
        03.08 лог подсказок вырос до 68 КБ, в основном пересказом. Здесь модель
        видит уже собранную нить и дописывает только новое; не появилось нового
        — возвращает NONE, и на экране ничего не дёргается.

        Зовём не по часам, а по приросту разговора: молчание в переговорной не
        рождает новых строк, сколько ни жди.

        Модель — малая (llm.small, если сконфигурирована — см. гвард
        старта), без ретраев на большую:
        большая и слот — подсказкам (инцидент 26.08, PR #430). Слот нить
        почти не ждёт (timeout=1); после 4 пропусков подряд — ОДИН заход
        с ожиданием 20 с (бурст, счётчик сбрасывается до захода), иначе
        на плотной встрече она молча стояла бы часами (круг-3 DS I2,
        круг-4 критика-1).
        """
        if feed_on:
            run_feed_loop()
            return
        seen = 0
        quiet_rounds = 0
        slot_misses = 0
        while not stop.is_set():
            time.sleep(THREAD_TICK)
            if not toggles["hints"]:
                continue
            full = tr.full()
            # Порог растёт после пустых заходов: если разговор идёт, а нового в
            # нём нет (обсуждают одно и то же по кругу), дёргать модель каждую
            # минуту незачем — она снова ответит NONE.
            need = THREAD_MIN_NEW * (1 + min(quiet_rounds, 3))
            if len(full) - seen < need:
                continue
            tail = tr.tail(3500)
            if len(tail) < 400:
                seen = len(full)
                continue
            try:
                # Нить — фон на МАЛОЙ модели: в live auto_model=None гнал
                # её на ОСНОВНОЙ 35b с ожиданием слота 240 с — подсказчик
                # голодал (26.08, встречи 11:07 и 11:35: stall 167–461 с,
                # last=busy/failed, сторож #398; DS I1 по #430). Слот и
                # большая модель — подсказкам; нить ждёт слот 1 с (после
                # серии пропусков — один 20-секундный заход, см. докстринг).
                # На mlx-server параметр model игнорируется движком — это
                # больше не молча: llm.py пишет строку в err-лог (круг-2 DS).
                burst = slot_misses >= 4   # условие, не сравнение таймаутов
                slot_wait = 20.0 if burst else 1.0
                if burst:
                    slot_misses = 0   # бурст: один длинный заход, не защёлка
                with hint_slot("нить", timeout=slot_wait) as got:
                    if not got:
                        # Неудавшийся бурст сам засчитан пропуском — следующая
                        # серия до бурста короче на один (круг-5 DS M3).
                        slot_misses += 1
                        continue
                    slot_misses = 0
                    parts: list[str] = []
                    yielded = False

                    # Нить — СТРОГО малая модель, без ретраев на большую:
                    # resolve_model на отказе малой возвращал 35b в слот
                    # нити — тот же класс, что инцидент 26.08 (круг-4 DS,
                    # критика-2; правило «упрощать, а не латать»). Отказ
                    # малой виден через emit_error ниже; пропущенный тик
                    # нити дёшев, кусок дождётся следующего.
                    for tok in llm.thread(tail, thread.as_context(),
                                          model=llm.small):
                        if manual_evt.is_set():
                            yielded = True   # ручной вопрос важнее: бросаем, кусок дождётся
                            break
                        parts.append(tok)
                if yielded:
                    continue   # seen не двигаем — этот кусок разговора разберём в следующий тик
                answer = "".join(parts)
                # seen — только ПОСЛЕ удачного ответа: сбой модели раньше
                # выкидывал кусок из нити навсегда (нить дописывает лишь
                # новое, повторного покрытия, как у подсказок, у неё нет)
                seen = len(full)
                added = thread.ingest(answer, at=f"{dt.datetime.now():%H:%M}")
                quiet_rounds = 0 if added else quiet_rounds + 1
                if added:
                    if not feed_on:
                        emit({"type": "thread", "text": thread.render()})
                    append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] нить (+{added})",
                                thread.full())
                    _cloud_refine_thread()
            except Exception as e:  # noqa: BLE001 — поток не должен умирать молча
                emit_error(f"нить встречи: {short_error(e)}")

    expand_lock = threading.Lock()

    # headless-only с 24.08: кнопка ⏮ и её протокол убраны из приложения
    # (пакет владельца, PR #394); команда «expand» остаётся для CLI/stdin.
    def expand_topic(title: str = ""):
        """⏮ по клавише: что было по теме раньше — из графа прямо в нить.

        Живой контекст подтягивает память в системный промпт молча. Здесь
        наоборот: человек явно просит хвосты по теме, и ответ дописывается в
        нить строками ⏮ — туда, где он его ждёт, а не в отдельное окно.
        Без названия разбирается текущая (последняя) тема нити.
        """
        if grounded_feed is not None:
            return  # grounded feed active: no classic generation
        if feed_on:
            emit({"type": "status", "text": "Archive expansion is available in classic mode."})
            return
        if not expand_lock.acquire(blocking=False):
            emit({"type": "status", "text": "⏮ прошлый разбор ещё выполняется"})
            return
        try:
            emit({"type": "expand_started"})
            title = title.strip() or thread.last_topic_title
            if not title:
                emit({"type": "status", "text": "⏮ нить пуста — разбирать нечего"})
                return
            def _nodes_direct() -> int:
                """Фолбэк ручного ⏮ (ревью 15.08): узлы графа отвечают и без
                brain-сервера — их история читается напрямую из файлов."""
                if node_index is None:
                    return 0
                try:
                    node_index.refresh()
                    found = node_index.lookup(title, strict=False, limit=1)
                except Exception:  # noqa: BLE001
                    return 0
                if not found:
                    return 0
                lines = node_index.digest(found[0], with_name=False)
                return thread.add_archive(found[0].name, lines)

            try:
                mem = brain.search(brain.EXPAND, title, cfg=cfg)
            except Exception as exc:  # noqa: BLE001 — память не готова: сначала узлы, потом честный статус
                added = _nodes_direct()
                if added:
                    if not feed_on:
                        emit({"type": "thread", "text": thread.render()})
                    append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] ⏮ {title} (узлы)",
                                thread.full())
                else:
                    why = ("граф не настроен" if isinstance(exc, brain.MemoryUnavailable)
                           else "память по графу ещё прогревается")   # «прогревается» вечно — ложь (GLM M8)
                    emit({"type": "status", "text": f"⏮ память недоступна ({why})"})
                return
            # состояние памяти — полем, слова — из таблицы фасада (круги 3–4 по
            # #577): уверенная выдача — модели; слабая или пустая — узлы графа; не
            # проверенная семантикой — сначала узлы (точные по имени), без них —
            # фрагменты по словам с оговоркой, а не молчание (DS критика 1 r3);
            # «пусто» в статусе — только по проверенной выдаче (DS C1 r4)
            if mem.status is not brain.Verdict.CONFIDENT:
                added = _nodes_direct()
                if added:
                    if not feed_on:
                        emit({"type": "thread", "text": thread.render()})
                    append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] ⏮ {title} (узлы)",
                                thread.full())
                    return
                if brain.absence_only(mem):   # политика — в таблице фасада (GLM M1, №295)
                    # не «в архиве»: индекс памяти архив встреч не читает вовсе, а
                    # чего не читали — говорит сам фасад в absence_note (№295)
                    emit({"type": "status", "text": f"⏮ по «{title}»: {brain.absence_note(mem)}"})
                    return
            v = brain.pack(brain.EXPAND, mem).text   # шапка с оговоркой — из таблицы фасада, как у остальных контуров (GLM r5)
            try:
                with hint_slot("⏮ прошлые встречи") as got:  # не толкаться на одной модели
                    if not got:
                        return
                    # модель, системный промпт и промпт — из профиля (№629 ч. 2)
                    out = "".join(llm.stream(brain.expand_prompt(title, v),
                                             **brain.stream_kwargs(brain.EXPAND, llm)))
            except Exception as e:  # noqa: BLE001
                emit({"type": "status", "text": f"⏮ разбор сорвался: {e}"})
                return
            from meeting_thread import parse_archive_facts
            added = thread.add_archive(title, parse_archive_facts(out))
            if added:
                if not feed_on:
                    emit({"type": "thread", "text": thread.render()})
                append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] ⏮ {title}",
                            thread.full())
            else:
                emit({"type": "status", "text": f"⏮ по «{title}» нового не нашлось"})
        finally:
            try:
                emit({"type": "expand_done"})
            finally:
                expand_lock.release()

    # Состояние слоя авто-подсказок, живущее ПОВЕРХ потока: сторож
    # пересоздаёт поток, а прочитанное (seen) и счётчик рестартов остаются.
    hint_state = {"thread": None, "restarts": 0, "seen": 0,
                  "pulse_mono": time.monotonic(),
                  # Почему молчат подсказки и сколько ждали — видно в пульсе.
                  # 27.08 пульс говорил только «fails=22», и чтобы узнать, что
                  # лежала Ollama, пришлось лезть в логи руками (№91).
                  #
                  # У авто и у ручной подсказки СВОИ поля: они идут из разных
                  # потоков, и общая пара затирала причину сбоя авто-цикла
                  # ручным запросом (круг-1 по PR #440, DS Critical 1).
                  # Ожидание замка отделено от работы модели: замок держат и
                  # нить, и минутки, и ответ на вопрос, и «сколько ждали
                  # модель» из общей цифры не читалось (GLM Important 2).
                  "auto": {"reason": "", "wait_ms": 0, "model_ms": 0},
                  "manual": {"reason": "", "wait_ms": 0, "model_ms": 0}}

    def auto_hint_loop():
        """Подсказки в реальном времени: сами, по мере накопления разговора.

        Сорвалась (модель занята) — следующая попытка через HINT_RETRY, а не
        через полный интервал, и без требования новых HINT_MIN_NEW знаков:
        разговор, на котором сорвались, ещё не законспектирован.

        Под try — ВЕСЬ шаг итерации, а не только gen_hint: tr.full() стоял до
        try, и исключение в нём убивало поток навсегда — панель молчала, а
        heartbeat шёл (встреча 24.08 10:14: 40 минут без единой авто-подсказки,
        тот же класс, что смерть потока 18.08). Три сбоя подряд — статус
        человеку: молчание не должно выглядеть как «нечего сказать».
        """
        # seen — в hint_state: перезапуск стражем наследует прочитанное, а
        # не считает всю стенограмму «новой» и не генерит внеплановый рекап
        # (круг-1 по PR #398, DS Minor-3).
        if grounded_feed is not None:
            return  # grounded feed active: no classic generation
        if not auto_hint_on:
            stop.wait()
            return
        wait = HINT_EVERY
        failures = 0
        last_outcome = "-"
        last_pulse = 0.0
        while not stop.is_set():
            time.sleep(wait)
            wait = HINT_EVERY
            try:
                # Пульс наблюдаемости (инцидент 24.08: слой молчал три
                # встречи подряд, а жив ли цикл и почему — проверить нечем:
                # py-spy к hardened-релизу не подключается даже под root).
                # Каждый такт цикла (~75 с), в err-лог, состояние — не
                # контент. Под try: пульс не смеет убивать наблюдаемый поток
                # (круг-1 по PR #398, DS Critical — tr.full() вне брони),
                # а сбой счётчика печатается как «?», не роняя строку.
                if time.monotonic() - last_pulse >= 60.0:
                    last_pulse = time.monotonic()
                    hint_state["pulse_mono"] = last_pulse  # для stall-детектора main
                    if not toggles["hints"]:
                        new_chars = "-"   # seen стоит при off — число врало бы бэклогом
                    else:
                        try:
                            new_chars = str(len(tr.full()) - hint_state["seen"])
                        except Exception:  # noqa: BLE001 — пульс живучее счётчика
                            new_chars = "?"
                    auto = hint_state.get("auto") or {}
                    reason = str(auto.get("reason") or "")
                    # Пульс — про АВТО-цикл, и поля берутся его: ручной запрос
                    # идёт своим потоком и свою причину пишет отдельно.
                    print("hint-pulse: on=" + str(toggles["hints"]) +
                          f" new={new_chars} last={last_outcome} fails={failures}"
                          f" wait_ms={auto.get('wait_ms', 0)}"
                          f" model_ms={auto.get('model_ms', 0)}"
                          + (f" reason={reason}" if reason else ""),
                          file=sys.stderr, flush=True)
                if not toggles["hints"]:
                    continue
                full = tr.full()
                if len(full) - hint_state["seen"] < HINT_MIN_NEW:
                    continue  # разговор не набежал — молчим
                outcome = gen_hint(header=f"\n\n━━ авто {dt.datetime.now():%H:%M} ━━\n",
                                   model=auto_model)
                last_outcome = outcome
                if outcome == "done":
                    hint_state["seen"] = len(full)
                    failures = 0
                    continue
                wait = HINT_RETRY
                if outcome == "yielded":
                    # Уступка ручному запросу рвёт серию: подсказки идут,
                    # просто не авто. Иначе три старых сбоя + активные ручные
                    # запросы давали бы «не выходят» каждые 20 секунд при
                    # работающих подсказках (круг-2, DS + Codex).
                    failures = 0
                    continue
                # Осталось failed/busy — настоящие сбои инцидента 24.08.
                failures += 1
            except Exception as e:  # noqa: BLE001 — поток обязан пережить любой шаг
                failures += 1
                last_outcome = "failed"
                emit_error(f"авто-подсказка сорвалась: {e}")
            # Напоминание на каждой полной тройке НОВЫХ сбоев — и только в
            # итерации, где счётчик вырос: клин может начаться и на двадцатой
            # минуте встречи, но чинить нечего, пока серия не копится.
            if failures % 3 == 0:
                emit({"type": "status",
                      "text": "⚠️ авто-подсказки не выходят три раза подряд — "
                              "жива ручная кнопка; подробности в статусах"})

    def instant_loop():
        """Режим собеседования: вопрос от собеседника → готовый ответ без задержки.

        Лёгкая модель: первые слова через ~2-3с после конца фразы, кулер молчит.
        """
        if grounded_feed is not None:
            return  # grounded feed active: no classic generation
        if not instant_on:
            stop.wait()
            return
        while not stop.is_set():
            if not instant_evt.wait(timeout=0.5):
                continue
            instant_evt.clear()
            manual_evt.set()  # авто-подсказка уступает мгновенному ответу
            try:
                # Снимок (вопрос, хвост) берётся ЗДЕСЬ и не перечитывается под
                # локом: пока поток ждал hint_lock, мог прийти второй вопрос — и
                # модель отвечала бы на него с узлами первого, а ответ ложился
                # под чужим вопросом в нить и лог (ревью 15.08 ×3).
                q = fresh_question(_pending_q[0], time.monotonic())
                tail = tr.tail(1600)
                # сверка вопроса с узлами графа — ДО hint_lock и вне STT-пути:
                # файловый лукап не смеет держать ни распознавание, ни очередь
                # подсказок. Явный вопрос — чувствительный режим. Опознанные
                # спикеры — только реально прозвучавшие на ЭТОЙ встрече: весь
                # список людей графа делал бы «опознанным» любого (ревью ×3).
                nodes_block = ""
                if node_index is not None and q:
                    try:
                        node_index.refresh()
                        found = node_index.lookup(q, strict=False,
                                                  known_names=_voice_names_snapshot(),
                                                  limit=2)
                        nodes_block = "\n".join(
                            ln for n in found for ln in node_index.digest(n))[:600]
                    except Exception:  # noqa: BLE001
                        nodes_block = ""
            except BaseException:
                manual_evt.clear()
                raise
            # 45 с, как у ручных путей: ⚡ отвечает на прозвучавший вопрос,
            # ответ через четыре минуты никому не нужен, а взведённый
            # manual_evt всё это время глушил бы авто-подсказки (круг-2, DS).
            with hint_slot("⚡ ответ", timeout=45.0, clear_manual_on_busy=True) as got:
                if not got:
                    continue
                manual_evt.clear()
                if not tail:
                    continue
                # тень гейта — на вопрос, на который ⚡ действительно отвечает:
                # занятый слот и пустой хвост выше выходят без ответа, и вердикт
                # там был бы работой впустую (выходной круг 1 по #651, DS I2).
                # Считается параллельно генерации, ⚡ её не ждёт.
                shadow = gate_shadow.start(q)
                emit({"type": "status", "text": f"⚡ отвечаю: {q[:60]}" if q else "⚡ отвечаю"})
                parts: list[str] = []
                try:
                    # Вопрос — явно: из fast_trigger он в tail не попадает
                    # (стрим в стенограмму не пишет), и модель отвечала по
                    # хвосту без вопроса (аудит 18.08, №52).
                    for tok in llm.instant(tail, nodes=nodes_block, question=q[:300]):
                        parts.append(tok)
                except Exception as e:  # noqa: BLE001
                    emit_error(f"⚡ ответ не собрался: {short_error(e)}")
                answer = "".join(parts)
                shadow.finish(decision_gate.outcome_of(
                        answer, question_filter.is_refusal(answer)))
                # Отказ модели («вопроса не вижу, уточните») — не ответ, и в
                # полотно он не идёт: раньше такие абзацы занимали пол-панели.
                if answer and not question_filter.is_refusal(answer):
                    if thread.add_answer(q, question_filter.squeeze(answer)) and not feed_on:
                        emit({"type": "thread", "text": thread.render()})
                    # 400, не 120: реальные вопросы владельца длиннее, и
                    # аудит терял хвост (№95, находка Ox Alpha 24.08).
                    label = f"⚡ ответ на: {q[:400]}" if q else "⚡ мгновенный ответ"
                    append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] {label}", answer)
                elif q and question_filter.is_refusal(answer):
                    # Вопрос НЕ отвечен — дедупить повтор против него нечего:
                    # «я же спросил» через 10–20 с молчал до протухания TTL
                    # (GLM I3 по #466). Сбрасываем только СВОЙ вопрос: пока
                    # шла генерация, мог прийти новый — его не трогаем.
                    if _pending_q[0]["text"] == " ".join(q.split()):
                        _pending_q[0] = {"text": "", "at": 0.0}

    def cloud_loop():
        """Лестница live: параллельно локальному ⚡ — ответ Claude в нить встречи.

        Headless `claude -p` по подписке Max (API-ключ вырезан из env).
        Локальный ответ приходит за ~2-3с, Sonnet догоняет глубже за ~10-20с.

        Выключатель спрашиваем ЗДЕСЬ, а не только у вызывающего: сюда ведут
        две дороги — авто-детект вопроса (fire_question) и ручная команда
        `cloud` из stdin (кнопка «Claude», ⌘⇧⏎). Вторая проверку обходила,
        и нажатие отправляло стенограмму при cloud_live: false.
        """
        if grounded_feed is not None:
            return  # grounded feed active: no classic generation
        if feed_on:
            stop.wait()
            return
        claude_bin = cloud.claude_bin()
        model = cloud.model(cfg, "cloud_live_model")
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
        cloud.add_proxy(env)  # без прокси из GUI-запуска — 403 по региону
        while not stop.is_set():
            if not cloud_evt.wait(timeout=0.5):
                continue
            cloud_evt.clear()
            # Спрашиваем privacy непосредственно перед сетевым выходом, а не
            # доверяем снимку из main: сторож ниже доказывает связь именно с
            # subprocess.run, и ручная команда не может обойти рубильник.
            if not privacy.cloud_live_enabled(cfg):
                # молча отказать — значит оставить человека гадать, почему кнопка
                # не работает; поэтому статус, а не пустой continue
                emit({"type": "status", "text": "облако выключено: sufler.cloud_live"})
                continue
            if not toggles["cloud"]:
                emit({"type": "status", "text": "облако выключено тумблером"})
                continue
            tail = tr.tail(2200)
            if not tail:
                continue
            q = fresh_question(_pending_q[0], time.monotonic())
            short = model.split("-")[1] if model.count("-") else model  # claude-haiku-… → haiku
            think = f"☁️ {dt.datetime.now():%H:%M:%S} {short} думает" + (f" над: ❓ {q[:120]}" if q else "…")
            # «думает над ❓…» жило в полотне и дублировало вопрос, который
            # печатала панель ответа. Это служебная строка — её место в статусе.
            emit({"type": "status", "text": think})
            try:
                r = subprocess.run(
                    [claude_bin, "-p",
                     # Контекст в промпте — ТОЛЬКО роль, без тем. Раньше здесь был
                     # перечень рабочих тем — и на тонкой стенограмме (начало
                     # встречи, «можно начинать?») модель брала повестку ИЗ ПРОМПТА
                     # и уверенно выдавала её как реальную повестку встречи.
                     "Рабочая встреча, пользователь владелец — техлид. "
                     "Последние реплики:\n" + tail + "\n\n"
                     # Просроченный вопрос (fresh_question → "") — модель не обязана
                     # «отвечать на вопрос», которого в хвосте уже нет (GLM по #455)
                     + (f"Собеседник задал вопрос: «{q[:300]}». Дай владельцу ГОТОВЫЙ ответ "
                        if q else
                        "Если в последних репликах есть вопрос к владельцу — дай на него ГОТОВЫЙ "
                        "ответ; вопроса нет — одну полезную мысль по последним репликам. ")
                     + "От первого лица: 3-5 предложений, по делу, по-русски. "
                     "ЧЕСТНОСТЬ ВАЖНЕЕ УВЕРЕННОСТИ: отвечай только тем, что следует из "
                     "стенограммы или общих знаний; конкретные факты встречи (повестку, "
                     "цифры, статусы задач) НЕ выдумывай — если их нет в репликах, так и "
                     "скажи («по повестке уточню») или отвечай без них. "
                     "Только текст ответа — без преамбул, без markdown-заголовков.",
                     "--model", model,
                     # усилие в темпе разговора — cloud_live_effort (№214)
                     *cloud.effort_args(cloud.effort(cfg, "cloud_live_effort")),
                     # изоляция «только текст» — единый контракт всех
                     # headless-вызовов (список запретов жил здесь копией)
                     *cloud.text_only_args()],
                    capture_output=True, text=True, timeout=90, env=env,
                    stdin=subprocess.DEVNULL,  # иначе claude наследует fifo демона и ждёт EOF вечно
                )
                failure = ""
                out = (r.stdout or "").strip()
                # Код возврата смотрим ОБЯЗАТЕЛЬНО: раньше stderr падения
                # («Unknown model», 403) становился строкой ответа и уходил
                # в полотно и аудит как облачный ответ — контур не отличал
                # «сработало» от «сломалось» (аудит облака 26.08, GLM I1).
                if r.returncode != 0 or not out:
                    failure = (r.stderr or "пустой ответ").strip()[:150]
                    out = ""
            except subprocess.TimeoutExpired:
                out, failure = "", "таймаут 90с"
            except Exception as e:  # noqa: BLE001
                out, failure = "", str(e)[:150]
            # В нить — только сам ответ: строка ⚡ теперь подсвечена, и
            # вклеенный «❓ вопрос» стал бы самым ярким текстом полотна —
            # ровно то, что владелец просил убрать (круг-1 по #394, DS+Codex).
            # Вопрос остаётся в аудите (label ниже) и в облачной ленте панели.
            refusal = bool(out) and question_filter.is_refusal(out)
            if failure:
                # Сбой — в статус со признаком ошибки, не в нить: полотно
                # встречи не место для текста ошибки CLI, а аудит не должен
                # хранить её как ответ на вопрос.
                emit_error(f"☁️ облако не ответило: {failure}")
            elif out and not refusal:
                if thread.add_answer(q, question_filter.squeeze(out, max_lines=3, max_chars=380)) and not feed_on:
                    emit({"type": "thread", "text": thread.render()})
            # Вопрос в живом UI больше не показывается (пакет владельца 24.08):
            # в нить идёт чистый ответ, аудит несёт вопрос в label «на: {q}»
            # (облачной ленты в приложении больше нет — №53, круг по #466).
            # cloud_done больше не эмитим: приложение канал cloud не слушает
            # (лента выпилена — №53), а другого потребителя у события не было.
            if failure or not out:
                continue          # в аудит идут ответы, а не сообщения о сбое
            # отказ («не вижу вопроса») — в аудит с ярлыком, а не как ответ: без
            # ярлыка он выглядел отвеченным вопросом (аудит 13.09, DS M4), без
            # записи исчезал бесследно (критика GLM r1 по #558)
            head = f"☁️ отказ {model}" if refusal else f"☁️ {model}"
            label = f"{head} — на: {q[:400]}" if q else head
            append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] {label}", out)

    def fast_trigger_loop():
        """Быстрый триггер вопросов через gigastt-стрим: partial ~0.8с вместо чанка 3с.

        ТОЛЬКО детект вопроса (текст стриминга хуже нашего STT и в стенограмму не идёт):
        финалы канала Собеседника → looks_question → ⚡/☁️ на ~2.5с раньше.
        Если локальный gigastt-сервер не поднят — тихо работаем по-старому.
        Обрыв WebSocket (keepalive-таймаут под CPU-голоданием 20.07) раньше выключал
        триггер до конца встречи — теперь реконнект с backoff.
        """
        if grounded_feed is not None:
            return  # grounded feed active: no classic generation
        if feed_on or not (instant_on or cloud_live) or not bool(cfg["sufler"].get("fast_trigger", True)):
            return
        try:
            ws_connect = gigastt_stream_client()
        except GigasttUnavailable:
            return  # сервера или библиотеки нет — обычный путь через чанки
        import queue as _q
        frame_q: _q.Queue = _q.Queue(maxsize=300)
        drops = frame_drops.DropMeter()
        reporter: list = [None]      # один поток-глашатай за раз: зажатый stdout не плодит потоки (DS r2)

        def _tap(src, part):
            if src != "blackhole":
                return
            try:
                frame_q.put_nowait(part)      # без full()+put: не опираемся на «один продюсер» (GLM)
                return
            except _q.Full:
                pass
            # переполнение роняло кадр молча: стрим не успевал, вопросы
            # переставали триггерить ⚡, статус «подключён» врал (DS I2).
            # Сказать — не из аудио-потока: emit пишет в stdout, и при
            # заторе на той стороне _pump перестал бы забирать звук
            # (luna r1 по #457); сообщение уходит из своего потока.
            msg = drops.dropped()
            if msg:
                report_drop_once(reporter, msg)

        hub.add_frame_listener(lambda label, _start, part: _tap(label, part))
        emit({"type": "status", "text": "⚡ быстрый триггер вопросов: gigastt-стрим подключён"})
        delay = 5.0
        while not stop.is_set():
            opened = time.time()
            try:
                # дренаж: за backoff в очереди скапливается до 75с УСТАРЕВШЕГО звука —
                # новый коннект стрелял бы ложными ⚡ по давно прозвучавшим вопросам
                while not frame_q.empty():
                    try:
                        frame_q.get_nowait()
                    except _q.Empty:
                        break
                conn_done = threading.Event()
                sender_thread = None
                try:
                    with ws_connect(GIGASTT_WS, max_size=None) as ws:
                        ws.recv()  # {"type":"ready"}
                        ws.send(json.dumps({"type": "configure", "sample_rate": hub.sr}))

                        def sender(ws=ws, done=conn_done):
                            import numpy as _np
                            while not stop.is_set() and not done.is_set():
                                try:
                                    part = frame_q.get(timeout=0.3)
                                except _q.Empty:
                                    continue
                                if done.is_set():
                                    return
                                try:
                                    ws.send((_np.clip(part, -1, 1) * 32767).astype("<i2").tobytes())
                                except Exception:  # noqa: BLE001 — сокет умер, reader переподключит
                                    return
                            try:
                                ws.close()
                            except Exception:  # noqa: BLE001
                                pass

                        sender_thread = threads.spawn(
                            sender, name="fast-trigger-sender", role="meeting",
                            detached="отправка кадров живёт, пока живо подключение")
                        recent = ""
                        for msg in ws:
                            if stop.is_set():
                                return
                            if isinstance(msg, bytes):
                                continue
                            d = json.loads(msg)
                            if d.get("type") != "final":
                                continue
                            recent = (recent + " " + (d.get("text") or "")).strip()[-160:]
                            if question_filter.looks_question(recent):
                                fire_question(recent)
                                recent = ""
                finally:
                    conn_done.set()
                    if sender_thread is not None:
                        sender_thread.join(timeout=1.0)
            except Exception as e:  # noqa: BLE001
                if stop.is_set():
                    return
                if time.time() - opened > 120:
                    delay = 5.0  # сессия жила долго — обрыв разовый, backoff с нуля
                emit({"type": "status", "text":
                      f"быстрый триггер: обрыв ({type(e).__name__}), реконнект через {int(delay)}с"})
                if stop.wait(delay):
                    return
                delay = min(delay * 2, 60.0)

    def dialog_markup_loop():
        """Семантические реплики в живом окне: e4b расставляет диалоговые «—»
        внутри отлежавшегося абзаца. Акустика одного микрофона не видит смену
        голоса в комнате — смысл текста видит («— А ты что думаешь?»).
        Слова не меняются (проверка кодом), файл финально пересоберёт rebuild."""
        if not bool(cfg["sufler"].get("live_dialog_markup", True)):
            return
        seen: set[tuple[int, int]] = set()
        norm = lambda t: re.findall(r"[а-яёa-z0-9]+", t.lower())
        while not stop.is_set():
            time.sleep(6)
            blk = tr.last_block()
            if blk is None:
                continue
            idx, t1, spk, text = blk
            key = (idx, len(text))
            # ждём паузу в блоке (реплика закончилась) и достаточно текста
            if key in seen or len(text) < 320 or "\n— " in text \
                    or (dt.datetime.now() - t1).total_seconds() < 6:
                continue
            seen.add(key)
            # Разметка вне арбитра держала модель на 900 токенов каждые 6 с, пока
            # подсказчик и ⚡ стояли в очереди к ней (аудит 30.08, DS I1); с 13.09
            # под арбитром и тезисы с черновиком минуток. Контракт целиком: выключенные подсказки и
            # взведённый manual_evt (ручной вопрос ждёт) — уступаем, замок берём
            # тихо на секунду; во всех трёх случаях абзац вернётся в следующий
            # цикл — разметка дешевле задержки подсказки (DS r1 по #457).
            if not toggles["hints"] or manual_evt.is_set():
                seen.discard(key)     # абзац вернётся в следующий цикл
                continue
            # Через арбитр, тихо: взяли замок на секунду — иначе абзац подождёт.
            # Ручной вопрос (manual_evt) взводится ДО ожидания замка и должен
            # прервать и стрим разметки: 900 токенов держали ⚡ дольше его
            # потолка 45 с, и вопрос терялся молча (GLM по #457) — итерируем с
            # уступкой, как авто-подсказка; оборванный вывод валидацию не пройдёт.
            with hint_slot("разметка", timeout=1.0, quiet=True) as got:
                if not got or manual_evt.is_set():
                    seen.discard(key)
                    continue
                try:
                    chunks: list[str] = []
                    for tok in llm.stream(
                        f"Фрагмент живой стенограммы (в нём могли слиться реплики РАЗНЫХ "
                        f"говорящих):\n{text}\n\n"
                        "Разбей на реплики диалога: каждая реплика с новой строки, "
                        "начинается с «— ». СЛОВА НЕ МЕНЯЙ, ничего не добавляй и не "
                        "удаляй. Если это одна реплика одного человека — верни текст "
                        "без изменений.",
                        # разметке нужна дословность: бенч 21.07 — qwen3.5:4b чуть
                        # правит слова (валидация режет), gemma держит их точно
                        model=cfg["sufler"].get("markup_model", llm.small),
                        system="Ты расставляешь границы реплик в стенограмме. Слова неприкосновенны.",
                        num_predict=900,
                    ):
                        if manual_evt.is_set() or not toggles["hints"]:
                            seen.discard(key)
                            break
                        chunks.append(tok)
                    out = "".join(chunks).strip()
                    # валидация: слова обязаны совпасть — e4b не имеет права переписывать
                    if not out or norm(out) != norm(text) or out.count("— ") < 2:
                        continue
                    if tr.update_block_text(idx, text, out):
                        emit({"type": "transcript_markup", "speaker": tr.display_name(spk),
                              "text": out})
                except Exception as e:  # noqa: BLE001 — разметка вспомогательна
                    warn_markup(e)

    def _median_f0(label: str) -> float | None:
        """Медианная частота основного тона этой метки за встречу.

        Медиана, а не среднее: смех и вопросительная интонация задирают
        отдельные чанки, но не голос человека.
        """
        vals = voice_f0.get(label) or []
        if len(vals) < voice_pitch.MIN_CHUNKS:
            return None
        return float(sorted(vals)[len(vals) // 2])

    _gender_cache: dict[str, str] = {}

    def name_gender(raw_name: str) -> str | None:
        """Мужское имя, женское или подходит обоим. None — не смогли решить.

        Спрашиваем лёгкую модель, а не список имён: списком «Саша», «Женя» и
        «Валя» не разложить, а уменьшительных в живой речи больше, чем полных.
        Ответ кэшируется на встречу — имён на встрече единицы.
        """
        name = (raw_name or "").strip().capitalize()
        if not name:
            return None
        if name in _gender_cache:
            return _gender_cache[name]
        try:
            out = "".join(llm.stream(
                f"Имя «{name}». Оно мужское, женское или подходит обоим? "
                "Ответь ОДНИМ словом: male, female или unisex. "
                "Сомневаешься — unisex.",
                model=llm.small,
                system="Ты отвечаешь одним словом: male, female или unisex.",
            )).strip().lower()
        except Exception:  # noqa: BLE001 — подсказка вспомогательна
            return None
        verdict = next((w for w in ("female", "male", "unisex") if w in out), None)
        if verdict:
            _gender_cache[name] = verdict
        return verdict

    def name_loop():
        """Опознание людей из разговора, всю встречу (каждые ~90с).

        Живая замена меток: «Собеседник N» → имя, как только оно определено
        НАДЁЖНО (человек представился, или к нему обратились и он ответил).
        Меняется задним числом стенограмма (rename_speaker), лента приложения
        (событие rename) и все будущие реплики (voice_names). владельца не
        угадываем (решение 20.07). Без диаризации — старый одиночный режим.

        Поверх текстовых проверок стоит гейт по голосу: если регистр голоса
        метки и род имени уверенно противоречат («Анна» у баса), имя
        отклоняется и метка остаётся честным «Собеседник N».
        """
        named = False
        listed: list[str] = []
        renamed: dict[str, str] = {}  # «Собеседник 1» → «Дмитрий»
        # владельца не подписываем: его голос определяется каналом микрофона,
        # а не разговором. Пусто в конфиге — проверка просто не сработает.
        # Строка идёт в speaker_names целиком: сравнение по словам, потому что
        # в user_name обычно имя И фамилия, а модель предлагает одно имя.
        owner_name = chan.owner_name
        last_len = -1
        # отказ гварда звучит в журнале раз на встречу (№502): чистый лист
        speaker_names.forget_refusals()
        while not stop.is_set():
            time.sleep(90)
            grown = len(tr.full())
            if grown == last_len:
                continue  # с прошлого такта ничего не сказано — тот же ответ, зря гонять модель (аудит 13.09, GLM M4)
            prev_len, last_len = last_len, grown
            sample = tr.tail(3000)
            if sample.count("Собеседник") < 2 and not listed:
                continue  # та сторона ещё толком не говорила
            try:
                # под арбитром, как остальные фоновые контуры: три стрима такта на
                # think_model/small шли в ту же очередь Ollama мимо hint_slot
                # (DS r1 I2 / GLM M3 по #558); не взяли — такт вернётся, last_len назад
                with hint_slot("имена", timeout=1.0, quiet=True) as got:
                    if not got:
                        last_len = prev_len
                        continue
                    if spk_tracker is not None:
                        # мультиспикер: qwen сопоставляет имена меткам, JSON + гварды
                        labels = sorted(set(re.findall(r"Собеседник \d+", sample)) - set(renamed))
                        if labels:
                            out = _collect(llm.stream(
                                f"Стенограмма (метки говорящих условные):\n{sample}\n\n"
                                "Определи ИМЕНА говорящих. КРИТИЧНО: имя внутри реплики — "
                                "почти всегда ОБРАЩЕНИЕ к ДРУГОМУ человеку («Саш, а ты…» "
                                "говорит НЕ Ольга). Говорящий получает имя только если: "
                                "(а) он сам представился («это Таня», «меня зовут…»), или "
                                "(б) к нему обратились по имени В ЧУЖОЙ реплике и он ответил "
                                "СЛЕДУЮЩЕЙ репликой. Имя — в именительном падеже (Таня, не "
                                "Тань). Не путай с названиями компаний и междометиями. "
                                'Верни ТОЛЬКО JSON вида {"Собеседник 1": "Имя"} — лишь метки, '
                                "в которых УВЕРЕН. Не уверен ни в ком — верни {}.",
                                model=cfg["sufler"].get("think_model", llm.small),
                                system="Ты сопоставляешь имена говорящим по стенограмме. Только JSON.",
                            ))
                            if out is None:
                                last_len = prev_len
                                continue   # уступили ручному запросу — такт имён вернётся (DS/GLM r1 по #558)
                            # берём ПОСЛЕДНИЙ плоский {...}: жадный \{.*\} склеивал
                            # два объекта в один невалидный кусок, если модель добавляла прозу
                            cands = re.findall(r"\{[^{}]*\}", out, re.DOTALL)
                            try:
                                pairs = json.loads(cands[-1]) if cands else {}
                            except ValueError:
                                pairs = {}
                            for label, raw_name in pairs.items():
                                # все гварды доверия — в одном месте (src/speaker_names.py),
                                # чтобы безмодельная ветка ниже не расходилась с этой:
                                # владелец по словам user_name, «обращение ≠ говорящий»,
                                # выдуманные имена, падежи по людям графа
                                verdict = speaker_names.judge_name(
                                    raw_name, sample=sample, label=label,
                                    owner_name=owner_name, known=tuple(known_first),
                                    voice=voice_pitch.register(_median_f0(label)),
                                    name_gender=name_gender(str(raw_name)))
                                name = speaker_names.settle(label, verdict, labels=labels,
                                                            taken=renamed.values())
                                if name:
                                    renamed[label] = name
                                    tr.rename_speaker(label, name)
                                    with voice_names_lock:
                                        for vid, vname in list(voice_names.items()):
                                            if vname == label:
                                                voice_names[vid] = name
                                    emit({"type": "rename", "from": label, "to": name})
                                    emit({"type": "status", "text": f"👤 {label} → {name}"})
                    elif not named:
                        out = _collect(llm.stream(
                            f"Стенограмма встречи:\n{sample}\n\n"
                            "С той стороны говорит ОДИН человек? Если да и его имя явно "
                            "прозвучало (представился или к нему обращались) — ответь ТОЛЬКО "
                            "именем, одним словом. Если людей несколько или имя не звучало — "
                            "ответь ровно NONE.",
                            model=llm.small,
                            system="Ты определяешь имя говорящего по стенограмме. Одно слово или NONE.",
                        ))
                        if out is None:
                            last_len = prev_len
                            continue   # уступили ручному запросу — такт имён вернётся (DS/GLM r1 по #558)
                        raw_name = out.strip().split()[0] if out.strip() else ""
                        # та же проверка доверия, что в мультиспикерной ветке выше:
                        # эта ветка работает БЕЗ модели голосов, то есть по умолчанию,
                        # и раньше была слабее — гварда «обращение ≠ говорящий» в ней
                        # не было вовсе, а владелец узнавался только по полной строке
                        verdict = speaker_names.judge_name(
                            raw_name, sample=sample, label="Собеседник",
                            owner_name=owner_name, known=tuple(known_first),
                            voice=voice_pitch.register(_median_f0("Собеседник")),
                            name_gender=name_gender(raw_name))
                        name = verdict.name
                        # принятое имя — не отказ: строки не будет
                        speaker_names.say_refusal("Собеседник", verdict)
                        if name:
                            tr.rename_speaker("Собеседник", name)
                            emit({"type": "rename", "from": "Собеседник", "to": name})
                            emit({"type": "status", "text": f"👤 Собеседник опознан: {name}"})
                            named = True
                            continue
                    out = _collect(llm.stream(
                        f"Стенограмма встречи:\n{sample}\n\n"
                        "Перечисли ИМЕНА людей, которые реально звучали в разговоре "
                        "(участники, к кому обращались, кто упоминался как присутствующий). "
                        "Только имена через запятую, без пояснений. Если имён не было — NONE.",
                        model=llm.small,
                        system="Ты извлекаешь имена из стенограммы. Только список через запятую или NONE.",
                    ))
                    if out is None:
                        last_len = prev_len
                        continue   # уступили ручному запросу — такт имён вернётся (DS/GLM r1 по #558)
                    raw = out.strip().splitlines()[0] if out.strip() else ""
                    if raw and "NONE" not in raw.upper():
                        names = [n.strip(" .«»\"") for n in raw.split(",")]
                        names = [n for n in names if n and n.replace("-", "").replace(" ", "").isalpha()
                                 and 2 <= len(n) <= 25][:12]
                        if names and set(names) != set(listed):
                            listed = names
                            tr.set_participants(names)
                            emit({"type": "status", "text": f"👥 Звучали: {', '.join(names)}"})
            except Exception as e:  # noqa: BLE001 — имена вспомогательны, но их
                # отказ до конца встречи неотличим от «имён не звучало»
                warn_names(e)

    def minutes_loop():
        """Живые минутки: черновик _minutes.md дорабатывается по ходу встречи.

        Идёт на think_model под тем же арбитром, что подсказки: в дефолтном
        шаблоне это одна модель и одна очередь Ollama, и черновик (тогда раз в
        150 с) иначе ставил подсказки в очередь на минуты (аудит 13.09, GLM I2).
        Финальную версию делает кнопка «Протокол» или пересборка после стопа.

        Такт MINUTES_EVERY — только после такта, который записал черновик;
        после любого другого исхода (первого черновика нет, уступка слота,
        пустой ответ, исключение, проигранная запись) следующий взгляд — через
        MINUTES_RETRY. Иначе встреча короче 10 минут оставалась без минуток
        при отказе модели на пересборке (её запасной путь перештамповывает
        только готовый черновик), а сбой стоил бы дыры в 20 минут (№808,
        круги in1 и out1). Флаг один и ставится только у записи: новый выход
        из тела цикла не может удлинить такт. Это частота взгляда, а не
        повтор того же текста: сбой после генерации уже сдвинул seen, и
        модель зовётся снова, когда набегут новые 400 знаков — как до №808.
        Ждём через stop.wait: после стопа цикл не будит модель ради черновика,
        который проверка перед записью всё равно выбросит.
        """
        seen = 0
        wrote = False   # прошлый такт записал черновик
        mpath = tr.path.with_name(tr.path.stem + "_minutes.md")
        while not stop.is_set():
            if stop.wait(MINUTES_EVERY if wrote else MINUTES_RETRY):
                return
            wrote = False
            try:
                # кнопка «Протокол» пишет ФИНАЛЬНЫЕ минутки (26b) без маркера черновика —
                # авточерновик лёгкой модели не должен их затирать. Чтение — в try:
                # iCloud-заглушка или права убивали поток до конца встречи молча.
                if mpath.exists() and not mpath.read_text(encoding="utf-8").startswith(MINUTES_DRAFT_MARK):
                    continue
            except Exception as e:  # noqa: BLE001
                emit_error(f"минутки: {short_error(e)}")
                continue
            full = tr.full()
            if len(full) - seen < 400:
                continue
            grown = len(full)   # seen двигаем после удачной генерации (см. thread_loop)
            # Вся стенограмма в промпт не влезает: num_ctx 8192 — это ~25 000
            # знаков, и Ollama молча режет ГОЛОВУ. Черновику отдаём начало
            # (повестка, участники) и хвост (свежие решения) — тот же приём,
            # что у финальных минуток (_fit) и debrief_excerpt.
            # сверка фактов черновика — по всей речи, не по окну: даты из
            # срезанной середины иначе числились бы выдуманными (№732, Sonnet I1)
            whole = full
            if len(full) > 18_000:
                full = full[:3_000] + "\n\n[… середина опущена …]\n\n" + full[-14_000:]
            # оговорка о неполной записи — блоком ПОСЛЕ обрезки окна, снаружи
            # стенограммы; та же строка потом ляжет в черновик механически (№317)
            note = trace.summary()
            try:
                with hint_slot("черновик минуток", timeout=1.0, quiet=True) as got:
                    if not got:
                        continue   # seen не двигаем — черновик в следующий такт
                    # черновик — самая долгая генерация живого пути: без уступки он
                    # держал замок до конца стрима, и ручной вопрос через 45 с
                    # получал «занято» (DS/GLM r1 I1 по #558)
                    out = _collect(
                      llm.stream(
                        f"Стенограмма встречи (идёт, реплики по спикерам):\n\n{full}\n\n"
                        + llm.recording_block(note)
                        + "Обнови ЧЕРНОВИК минуток (markdown): участники (из контекста), "
                        "темы, решения, поручения списком «- **Кто** — что — срок», "
                        "открытые вопросы. Только факты.",
                        model=cfg["sufler"].get("think_model", llm.small),
                        system="Ты секретарь встречи. Черновик минуток по-русски, сухо. "
                               "БЕЗ markdown-таблиц (|…|) — только списки «- …»: "
                               "таблицы нечитаемы в plain-тексте.",
                    )
                )
                if out is None:
                    continue   # уступили ручному запросу — черновик следующим тактом, seen не двигаем
                seen = grown
                if out.strip():
                    # Поручения черновика — сразу в формат окна «Задачи»:
                    # normalize стоял только на РУЧНОМ «Протоколе», и проза
                    # черновика была невидима окну задач (жалоба 31.08: «58
                    # задач как месяц назад»). После стопа минутки строит
                    # заново пересборка по финальной стенограмме (12 из 12 по
                    # логам, №808); черновик остаётся итогом, только если она
                    # не смогла (модель легла, демон упал без хеша в live.json).
                    # Исполнитель — только участник встречи (05.09), владелец —
                    # одним написанием, строка итога — механически: шаги и их
                    # порядок — у общего входа минуток (№732)
                    out = meeting_source.finish_minutes(
                        out, meeting_source.live(whole, note, day=meeting_stamp.day_of(tr.path)), owner=owner_name,
                        participants=action_items.participants_set(tr.participants(), owner=owner_name),
                        lang=llm.lang)
                    # Маркер перепроверяем ПЕРЕД записью, а не только на входе
                    # в итерацию: генерация выше занимает десятки секунд, и
                    # если за это время человек нажал «Протокол», финальные
                    # минутки (26b, без маркера) уже лежат на диске — черновик
                    # лёгкой модели затирал их молча (аудит 0.46.0).
                    with minutes_lock:
                        # Финал пишет не только «Протокол» этого процесса, но и
                        # mcp «Минутки» из другого — замок его не видит; сверяем
                        # файл по stat перед подменой (GLM по #457). Снимок и
                        # проверка — общим safe_write.expect: локальная копия
                        # протокола дважды расходилась с оригиналом (DS+GLM по
                        # #465). before is None = первого черновика ещё нет —
                        # expect=None пишет свободно, семантика прежняя.
                        before = safe_write.stat_snapshot(mpath)
                        if before is not None and not mpath.read_text(
                                encoding="utf-8").startswith(MINUTES_DRAFT_MARK):
                            continue
                        # Генерация шла десятки секунд; если за это время
                        # встречу остановили, live.json с хешем уже записан —
                        # поздний черновик сделал бы файл «чужим» для
                        # пересборки (DS Minor-1 по #483).
                        if stop.is_set():
                            continue
                        draft = minutes_draft(out)
                        if not safe_write.write_text(mpath, draft, expect=before):
                            continue          # файл сменился под нами — не затираем чужой финал
                        note_minutes_written(draft)
                        wrote = True
                    emit({"type": "status", "text": f"🗒 минутки-черновик обновлены ({dt.datetime.now():%H:%M})"})
            except Exception as e:  # noqa: BLE001
                emit_error(f"минутки: {short_error(e)}")

    @manual_evt.requested
    def gen_answer(question: str):
        """Вопрос пользователя из UI: ответ по живой стенограмме + графу/vault.

        Скорость — приоритет: владелец спрашивает ПОСРЕДИ встречи. Отклик в панель
        мгновенно (до lock), vault не дольше 2.5с, ответ каплен 220 токенами
        на лёгкой модели. От Enter до первых слов около 3,5 с (поиск p50 0,42 с
        плюс первый токен p50 3,06 с), ответ целиком около 7,8 с; условия — малая
        модель qwen3.5:4b на Apple M1 Max, хвост стенограммы 2947 знаков без кэша
        префикса, потолок ответа 220, бюджет блока 3000. Ожидание слота подсказчика
        не входит.
        """
        if grounded_feed is not None:
            return  # grounded feed active: no classic generation
        emit({"type": "hint", "text": f"\n\n❓ {question}\n", "manual": True})
        manual_evt.set()  # авто-контуры уступают
        # vault ищем ДО лока: HTTP на 2.5с не смеет держать очередь подсказок
        # (⚡ и авто ждут тот же lock), а сам поиск в модели не нуждается
        block = ""
        search_failed = False
        try:  # граф и документы — память по графу в процессе демона (№250)
            search_q = brain.anchor_query(
                question,
                topic=getattr(thread, "last_topic_title", ""),
                speakers=lambda: _speech_speakers(tr.tail(3000)),
            )
            mem = brain.search(brain.ANSWER, search_q, cfg=cfg)
            # шапка и оговорка — из таблицы фасада по статусу (круги 3–4 по #577):
            # слабые совпадения — модель обязана честно сказать «почти ничего» по
            # прочитанной части, а не проверенные семантикой — подавать как
            # возможные, не как факт
            block = brain.pack(brain.ANSWER, mem).text
        except Exception:  # noqa: BLE001
            # ветка отказа (№652 ч. 2): индекс прогревается, движок поиска или
            # упаковщик бросил — собственная память ответа не доехала
            search_failed = True
        with hint_slot("ответ на вопрос", timeout=45.0, clear_manual_on_busy=True) as got:
            if not got:
                emit({"type": "hint", "text": "\n⚠ подсказчик занят — попробуйте ещё раз", "manual": True})
                emit({"type": "hint_done", "manual": True})
                return
            manual_evt.clear()
            parts: list[str] = []
            try:
                # модель, потолок ответа и промпт — из профиля (№629 ч. 2);
                # system — роль без памяти (№652): память встречи в общем
                # llm.system нужна авто-подсказке, а ответу её даёт собственный
                # поиск (`block`); память в system стоила ответу 1,2–1,3 с первого
                # токена без прибавки по счёту (замер 06.10, 37 вопросов эталона).
                # Собственный поиск не сработал (индекс прогревается, упал движок
                # поиска или упаковщик) — собственная память ответа не доехала.
                # Ответ берёт то, что демон держит в общем system для авто-подсказки,
                # как до №652. Цену 1,2–1,3 с первого токена платит только эта ветка.
                # Поиск отработал и ничего не нашёл — роль, так решил замер.
                # У system один владелец (№652 ч. 2): system профиля, если задан,
                # побеждает; выбор демона — умолчание.
                kw = brain.stream_kwargs(brain.ANSWER, llm)
                kw.setdefault("system", llm.system if search_failed else system_base)
                for tok in llm.stream(brain.answer_prompt(question, block, tr.tail(3000)), **kw):
                    emit({"type": "hint", "text": tok, "manual": True})
                    parts.append(tok)
            except Exception as e:  # noqa: BLE001
                emit_error(f"ответ на вопрос: {short_error(e)}")
                emit({"type": "hint", "text": f"\n⚠ {short_error(e)} — попробуйте ещё раз", "manual": True})
            emit({"type": "hint_done", "manual": True})
            if parts:
                append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] ❓ {question}", "".join(parts))

    @manual_evt.requested
    def _do_summary():
        if grounded_feed is not None:
            return  # grounded feed active: no classic generation
        manual_evt.set()   # фон (нить, тезисы, авто-подсказка) уступает, как ручной подсказке
        with hint_slot("минутки", timeout=45.0, clear_manual_on_busy=True) as got:
            if not got:
                emit({"type": "hint", "text": "\n⚠ подсказчик занят — попробуйте ещё раз", "manual": True})
                emit({"type": "hint_done", "manual": True})
                return
            manual_evt.clear()
            chunks: list[str] = []
            ok = True
            # источник = речь + оговорка о записи: оговорка уходит в промпт
            # отдельным блоком после свёртки, в документ — строкой (№317)
            source = meeting_source.live(tr.full() or "(пусто)", trace.summary(), day=meeting_stamp.day_of(tr.path))
            live_marks = meeting_source.bookmarks_of_notes(tr.notes())
            try:
                minutes_stream = (
                    llm.minutes(source.speech, recording_note=source.recording_note, bookmarks=live_marks)
                    if live_marks
                    else llm.minutes(source.speech, recording_note=source.recording_note)
                )
                for tok in minutes_stream:
                    chunks.append(tok)
                    emit({"type": "hint", "text": tok, "manual": True})
            except Exception as e:  # noqa: BLE001
                ok = False
                emit_error(f"протокол: {short_error(e)}")
                emit({"type": "hint", "text": f"\n⚠ {short_error(e)} — протокол не сохранён, "
                                             "нажмите ещё раз", "manual": True})
            emit({"type": "hint_done", "manual": True})
            # Усечённый документ не пишем как готовый: обрыв стрима на длинной
            # встрече оставлял минутки без решений из хвоста, и внешне они
            # выглядели полными (аудит 18.08). Файл — только с полного ответа.
            if chunks and ok:  # минутки — отдельным файлом рядом со стенограммой
                mpath = tr.path.with_name(tr.path.stem + "_minutes.md")
                # Сверка номеров и дат по речи И оговорке, чекбоксы окна
                # «Задачи» (на рабочем графе из 138 файлов минуток чекбоксы
                # нашлись в двух), канон владельца → пометка (№188), строка
                # итога — общим входом минуток (№732)
                doc = meeting_source.finish_minutes(
                    "".join(chunks), source, owner=owner_name,
                    participants=action_items.participants_set(tr.participants(), owner=owner_name),
                    lang=llm.lang)
                # Скраб (страховка поверх входа), tmp и replace — в write_minutes: обрыв посреди записи
                # не оставит усечённых минуток поверх готовых (аудит 14.08), а
                # путь машины не уйдёт на диск при любом порядке строк здесь.
                with minutes_lock:
                    if stop.is_set():
                        return
                    write_minutes(mpath, doc, note_minutes_written)
                emit({"type": "status", "text": f"Минутки: {mpath}"})

    def _dispatch_grounded_manual(question: str) -> None:
        manual_seq = hint_state.get("grounded_manual", 0) + 1
        hint_state["grounded_manual"] = manual_seq
        manual_id = f"manual-{manual_seq}"
        try:
            label = "Вопрос по ходу встречи" if llm.lang == "ru" else "Manual question"
            grounded_feed.manual_request(manual_id, question, topic_label=label)
            token = grounded_feed.begin_manual_generation(manual_id)
        except (ValueError, RuntimeError) as exc:
            msg = (f"Вопрос отклонён ({short_error(exc)}, максимум 8000 байт UTF-8)"
                   if llm.lang == "ru"
                   else f"Question rejected ({short_error(exc)}, max 8000 UTF-8 bytes)")
            emit({"type": "status", "text": msg, "error": True})
            emit({"type": "hint_done", "manual": True, "manual_id": manual_id, "rejected": True})
            return
        try:
            threads.spawn(gen_grounded_answer, args=(token, question),
                          name="grounded-answer", role="meeting",
                          detached="локальный ответ в нити не держит разбор команд")
        except Exception as exc:  # noqa: BLE001
            grounded_feed.end_manual_generation(token)
            emit({"type": "status", "text": short_error(exc), "error": True})
            emit({"type": "hint_done", "manual": True, "manual_id": manual_id, "rejected": True})

    def stdin_loop():
        # команды — в отдельных потоках: синхронная генерация (минутки 26b — минуты!)
        # блокировала чтение stop → Swift терминейтил демона без finally (потеря графа)
        for raw in sys.stdin:
            cmd = raw.strip().lower()
            # Аудит доставки: 24.08 команды панели (hint/set) не давали
            # видимого эффекта, и нечем было отличить «панель не шлёт» от
            # «демон не слышит». Пишем ФАКТ получения. Команды с payload
            # владельца (ask/expand) — только слово и длина: err-лог чаще
            # прочих уезжает в баг-репорт (круг-1 по PR #398, DS).
            head = cmd.split(" ", 1)[0]
            # Красным — ПО ПРИЗНАКУ аргументов, не по списку имён: будущая
            # команда с payload не утечёт в err-лог по чьей-то забывчивости
            # (круг-2 по PR #398, DS). Единственное исключение — set: его
            # аргументы — служебные токены слоёв (hints/theses on/off quiet).
            safe = cmd[:40] if " " not in cmd or head == "set" \
                else f"{head} len={len(cmd)}"
            print(f"cmd-in: {safe}", file=sys.stderr, flush=True)
            if cmd == "stop":
                stop.set()
                return
            if cmd == "hint":
                if grounded_feed is not None:
                    prompt_q = ("Что сейчас главное и какие вопросы открыты?"
                                if llm.lang == "ru"
                                else "What are the key points and open questions right now?")
                    _dispatch_grounded_manual(prompt_q)
                else:
                    threads.spawn(gen_hint, kwargs={"manual": True}, name="hint-manual", role="meeting",
                                  detached="ручная подсказка не держит разбор команд панели")
            elif cmd.startswith("ask "):
                q = raw.strip()[4:].strip()
                if q and grounded_feed is not None:
                    _dispatch_grounded_manual(q)
                elif q:
                    threads.spawn(gen_answer, args=(q,), name="answer-ask", role="meeting",
                                  detached="ответ на вопрос панели не держит разбор команд")
            elif cmd == "cloud":
                cloud_evt.set()  # ручной запрос облачного ответа
            elif cmd == "expand" or cmd.startswith("expand "):
                # ⏮: разбор темы нити по графу; без аргумента — текущая тема
                t = raw.strip()[7:].strip() if cmd.startswith("expand ") else ""
                threads.spawn(expand_topic, args=(t,), name="topic-expand", role="meeting",
                              detached="разбор темы не держит разбор команд панели")
            elif cmd == "mark" or cmd.startswith("mark "):
                _handle_mark_command(
                    raw, tr, channel_sink, emit,
                    render_thread=(thread.render if grounded_feed is None else None),
                )
            elif cmd == "summary":
                threads.spawn(_do_summary, name="summary-manual", role="meeting",
                              detached="саммари по команде не держит разбор команд панели")
            elif cmd.startswith("set "):
                parts = cmd.split()
                if (len(parts) == 3 or (len(parts) == 4 and parts[3] == "quiet")) \
                        and parts[1] in toggles and parts[2] in ("on", "off"):
                    wanted = parts[2] == "on"
                    changed = toggles[parts[1]] != wanted
                    toggles[parts[1]] = wanted
                    if parts[1] == "hints" and grounded_feed is not None:
                        grounded_feed.set_auto_feed_enabled(wanted)
                    # «quiet» — стартовая синхронизация дефолтов: тумблеры не
                    # переживают рестарт процесса, и приложение шлёт свои
                    # «set … off» при каждом запуске — без метки любой
                    # авто-рестарт рождал «⚙️ … выключены» и затирал строку
                    # «Запись прервалась — восстанавливаю» (круги 1-2 по #394:
                    # Codex — про theses, Sonnet — что то же верно для
                    # hints/cloud, сохранённых выключенными). Статус — только
                    # на живое переключение, без метки quiet.
                    quiet_sync = len(parts) == 4 and parts[3] == "quiet"
                    if changed and not quiet_sync:
                        ru = {"hints": "подсказки", "theses": "тезисы", "cloud": "Claude"}
                        state = "включены" if wanted else "выключены"
                        emit({"type": "status", "text": f"⚙️ {ru[parts[1]]} {state}"})
        stop.set()  # stdin закрылся — родитель умер

    def live_context_loop():
        """Архив подтягивается ПО ТЕМЕ идущей встречи, а не «две последние».

        Стартовый load_graph_context слеп: тема встречи проявляется в первые
        минуты разговора. Здесь: хвост стенограммы → small-модель выжимает
        тему и термины → brain.search(LIVE) по графу → блок «Память прошлых
        встреч» в системном промпте пересобирается. Подсказки, instant и
        ответы на вопросы начинают видеть старые договорённости по теме.
        """
        if not cfg["sufler"].get("live_context", True):
            return
        interval = int(cfg["sufler"].get("live_context_interval", 600))
        seen_bytes = 0
        first = True
        shown_nodes: set[str] = set()   # авто-⏮: узел показывается раз за встречу
        NODE_CAP = 4                    # и не больше четырёх узлов на встречу
        while not stop.is_set():
            stop.wait(75 if first else interval)
            if stop.is_set():
                return
            first = False
            tail = tr.tail(2500)
            if len(tail) < 400:
                continue
            try:  # прирост стенограммы мал — тема не менялась, не дёргаемся
                size = tr.path.stat().st_size
            except OSError:
                continue
            if size - seen_bytes < 1500:
                continue
            query = ""
            try:
                with hint_slot("тема для архива") as got:  # не толкаться на одной модели
                    if not got:
                        continue
                    # Прирост «израсходован» только со взятым замком: busy не
                    # должен терять эти 1500 байт навсегда (круг-2, Codex).
                    seen_bytes = size
                    query = "".join(llm.stream(
                        "Стенограмма идущей встречи (хвост):\n\n" + tail +
                        "\n\nНазови тему встречи и 6-8 ключевых терминов, "
                        "систем, имён. ОДНОЙ строкой, через запятую, без "
                        "пояснений.",
                        model=llm.small,
                        system="Ты выжимаешь поисковый запрос из стенограммы. "
                               "Отвечай одной короткой строкой.")).strip()[:300]
            except Exception:  # noqa: BLE001
                pass
            if not query:
                query = tail[-400:]

            # Сверка хвоста разговора с узлами графа (ревью 15.08): старые
            # договорённости видны В НИТИ строками ⏮, а не только в промпте.
            # Строгий режим: авто-вставка требует точности — ложный узел в
            # нити дороже пропущенного. Опознанные спикеры — только реально
            # прозвучавшие на встрече (не весь список людей графа). Выборка
            # контекста НЕ ограничена капом показа: кап стережёт нить, а не
            # невидимую память промпта (ревью ×3). Показанным узел считается
            # только после реально добавленной строки; уже показанный или
            # пустой верхний кандидат не блокирует следующего.
            node_hits = []
            if node_index is not None:
                try:
                    node_index.refresh()
                    # выборка шире капа показа: три показанных узла не должны
                    # навсегда заслонять четвёртого (ревью 15.08 ×4)
                    # только речь: метка времени «[10:41]» и подпись
                    # «Собеседник 1» давали коды «41» и «1» (№776)
                    node_hits = node_index.lookup(
                        tr.speech_tail(2500), strict=True,
                        known_names=_voice_names_snapshot(),
                        limit=NODE_CAP + 1)
                except Exception:  # noqa: BLE001
                    node_hits = []
            if auto_expand_on and len(shown_nodes) < NODE_CAP:
                for node in node_hits:
                    if node.name in shown_nodes:
                        continue
                    lines = node_index.digest(node)
                    if not lines:
                        continue
                    added = thread.add_archive(node.name, lines, into_current=True)
                    if not added:
                        continue
                    shown_nodes.add(node.name)
                    if not feed_on:
                        emit({"type": "thread", "text": thread.render()})
                    emit({"type": "status",
                          "text": f"⏮ из графа: {node.name} ({added})"})
                    append_hint(tr.path,
                                f"[{dt.datetime.now():%H:%M}] ⏮ авто: {node.name}",
                                "\n".join(lines))
                    break   # одна вставка за такт: нить не заливается

            try:
                mem = brain.search(brain.LIVE, query, cfg=cfg)
            except Exception:  # noqa: BLE001
                # память не прогрета — собирается из узлов графа (ревью
                # 15.08): деградация мягкая, а не «архива нет вовсе»
                mem = None
            # узлы графа и фрагменты памяти — одним блоком фасада: бюджет делится
            # по долям (узлы первыми под общий кап съедали фрагменты — DS I1 r4), шапка
            # и оговорка — из таблицы по статусу; не проверенные семантикой
            # фрагменты идут вместе с узлами, а не выбрасываются — на встрече с
            # занятой Ollama иначе глубокий контур системно терял фрагменты (DS критика 1 r3)
            fallback = "\n".join(
                ln for n in (node_hits or []) for ln in node_index.digest(n))
            v = brain.pack(brain.LIVE, mem, nodes=fallback).text
            if not v:
                continue   # ни памяти, ни узлов — не портим то, что есть
            llm.system = brain.live_system(system_base, v)
            topic = query.split(",")[0][:60]
            # не «архив подтянут»: индекс памяти архив встреч не читает (№295)
            emit({"type": "status", "text": f"🧠 Контекст по теме «{topic}»: память подтянута"})

    def autostop_loop():
        """Останавливает забытую запись: тишина или потолок длительности.

        17.08 запись шла 18 ч 25 мин в пустой комнате. Правило и пороги — в
        src/autostop.py (там же, почему считаем по распознанной речи, а не по
        громкости, и почему у встречи с двумя голосами порог втрое больше).

        Останавливаемся НЕ сами: просим приложение — событие `autostop`, оно
        отвечает командой `stop`, и дальше идёт ровно тот же путь, что по
        кнопке «Стоп» (финализация .pcm → .wav, пересборка, граф). Своим
        `stop.set()` пользуемся только без UI (запуск из терминала): старое
        приложение сочло бы самостоятельный выход демона крахом записи и
        подняло бы новую встречу — вместо одной забытой записи получились бы
        три пустых.
        """
        limits = autostop_rules.limits_from_cfg(cfg)
        if not limits.any_rule:
            return
        # Приложение подключает демона пайпом; терминал и /dev/null — это
        # запуск без UI, где команду `stop` слать некому. isatty() этого не
        # различает: `python daemon.py < /dev/null` — не терминал и не UI.
        try:
            ui_attached = stat.S_ISFIFO(os.fstat(sys.stdin.fileno()).st_mode)
        except OSError:
            ui_attached = False
        ACK_S = 90.0
        watch = autostop_rules.Watch(limits)
        logged = False
        while not stop.is_set():
            time.sleep(5)
            if stop.is_set():
                return
            now = time.monotonic()
            spoken_at = heard["at"]
            d = watch.tick(now=now,
                           age_s=time.time() - record_started_wall,
                           quiet_s=now - (spoken_at if spoken_at is not None else record_started),
                           spoke=bool(heard["spoke"]),
                           last_speech_at=spoken_at,
                           # Собеседников слышно не было ни разу. Признак
                           # канальный (не диаризация), но не абсолютный: он
                           # ставится по чанку с системного канала после гейта —
                           # по звуку, а не по факту, что канал существует.
                           # Тихий собеседник и отсутствующий канал захвата
                           # дадут ложное «я один»: для таких случаев порог и
                           # вынесен в `alone_minutes` (по умолчанию 10, см. autostop.py).
                           alone=owner_voice.alone(heard_by_channel),
                           farewells=int(heard["farewells"]))
            if not d:
                continue
            if d.action == "resumed":
                emit({"type": "status", "text": d.text})
                continue
            if d.action == "warn":
                emit({"type": "autostop_warning", "reason": d.reason,
                      "text": d.text, "seconds": round(d.seconds_left)})
                emit({"type": "status", "text": f"⏳ {d.text}"})
                continue
            if stop.is_set():
                return      # человек нажал «Стоп» между решением и просьбой
            emit({"type": "status", "text": f"⏹ Автостоп: {d.text}"})
            emit({"type": "autostop", "reason": d.reason, "text": d.text})
            if not logged:   # повторные просьбы лог не засоряют
                logged = True
                append_hint(tr.path, f"[{dt.datetime.now():%H:%M}] запрошен автостоп", d.text)
            if not ui_attached:
                time.sleep(3)   # дать событию уйти в stdout
                stop.set()
                return
            deadline = time.monotonic() + ACK_S
            while not stop.is_set() and time.monotonic() < deadline:
                time.sleep(1)
            if stop.is_set():
                return
            emit_error("автостоп: приложение не ответило (старая версия?) — "
                       "запись продолжается, остановите её кнопкой «Стоп»")

    # Поток Nemotron (№478, `sufler.live_nemotron`): свой процесс движка слушает
    # канал собеседников и пишет метки в журнал рядом с тем, что сделал живой
    # трекер; в тени (`shadow`) стенограмма не меняется, в `on` куски канала
    # собеседников подписываются метками потока (план `stream`). До слоёв:
    # распознавание видит поток с первого чанка (пока модель грузится — строка
    # «до старта потока»).
    nemotron_shadow = live_nemotron.NO_SHADOW
    try:
        nemotron_shadow = live_nemotron.start(
            cfg, root=_root(), stamp=tr.stamp, sr=hub.sr,
            labels={c.label for c in hub.captures},
            split_tracker=stt_runtime.has_split_tracker(spk_tracker),
            say=lambda text: emit({"type": "status", "text": text}))
        nemotron_shadow.attach(hub)
    except Exception as e:  # noqa: BLE001 — тень вспомогательна: встреча идёт без неё
        nemotron_shadow.stop()
        nemotron_shadow = live_nemotron.NO_SHADOW
        emit({"type": "status", "text": f"поток Nemotron не поднялся: {e}"})

    # Всё после подъёма тени — под `finally` (№549): сбой завода слоёв иначе уходил мимо
    # строки `end` журнала тени, `hub.stop()` и пересборки.
    try:
        # Слои встречи: имя у каждого своё, роль — одна на всех. Кортеж пар, а не
        # список потоков: имя нужно и реестру, и сторожу, а поток без имени
        # неотличим от чужого (№415).
        loops = (
            ("stt-loop", stt_loop),
            ("think-loop", think_loop),
            ("thread-loop", thread_loop),
            ("instant-loop", instant_loop),
            ("cloud-loop", cloud_loop),
            ("fast-trigger-loop", fast_trigger_loop),
            ("dialog-markup-loop", dialog_markup_loop),
            ("name-loop", name_loop),
            ("minutes-loop", minutes_loop),
            ("live-context-loop", live_context_loop),
            ("stdin-loop", stdin_loop),
            ("autostop-loop", autostop_loop),
        )
        blocked_loops = frozenset({"think-loop", "thread-loop", "instant-loop", "cloud-loop",
                                   "fast-trigger-loop", "dialog-markup-loop", "name-loop",
                                   "minutes-loop", "live-context-loop"})
        for имя, цикл in loops:
            grounded_skip = (имя in blocked_loops and
                             grounded_feed is not None and имя != "thread-loop")
            if grounded_skip:
                continue  # classic model layers stay off; thread-loop only drives source/feed
            threads.spawn(цикл, name=имя, role="meeting",
                          detached="поток слоя живёт до конца встречи")
        # Авто-подсказки — под именем и сторожем: 24.08 слой молчал три встречи
        # подряд, и мёртвый поток был неотличим от «нечего сказать». Сторож в
        # главном цикле перезапускает умершего и говорит об этом вслух.
        if grounded_feed is not None:
            # a sleeping placeholder keeps the watchdog calm without starting a model loop
            hint_state["thread"] = threads.spawn(
                stop.wait, name="auto-hint", role="meeting",
                detached="grounded unavailable: auto-hint is parked until stop")
        else:
            hint_state["thread"] = threads.spawn(
                auto_hint_loop, name="auto-hint", role="meeting",
                detached="слой авто-подсказок живёт до конца встречи, за ним следит сторож")
        last_hb = 0.0
        last_stt_stall_log = 0.0
        owner_pulse_at = [0.0]   # своя метка: пульс владельца — не слой подсказок
        while not stop.is_set():
            time.sleep(0.3)
            # heartbeat для watchdog UI: главный тред жив → hb каждые 30с;
            # тишина 100с при живом процессе = зависание, UI перезапустит демон
            now_mono = time.monotonic()
            if stt_runtime.heartbeat_due(now=now_mono, last=last_hb, every=MAIN_HB_EVERY):
                last_hb = now_mono
                stage, stage_age = stt_stage_snapshot()
                hb_event = {"type": "hb", "stt_stage": stage,
                            "stt_stage_age_seconds": round(stage_age, 1),
                            # Отдельный verdict, чтобы Swift не заводил второй
                            # порог и не расходился с stderr-диагностикой.
                            "stt_stalled": stt_runtime.stage_is_stalled(
                                stage_age_s=stage_age,
                                threshold=STT_STALL_THRESHOLD)}
                # О диске тоже судит сервер: recording_ok в stt_progress
                # замерзает вместе с STT — ровно когда отказ диска важнее
                # всего (круг-1 GLM, I1). Телеметрия не смеет ронять
                # main-loop (круг-2 DS, M3): исключение — hb без поля,
                # Swift терпит его по контракту совместимости.
                try:
                    snap = hub.health_snapshot()
                    hb_event["recording_ok"] = snap["recording_ok"]
                    # hb — канал, который замирает только с процессом: оба датчика
                    # потребителя сюда (stt_progress замирает вместе с STT — DS M4)
                    hb_event["pump_alive"] = snap["pump_alive"]
                    hb_event["pump_failures"] = snap["pump_failures"]
                except Exception:  # noqa: BLE001
                    pass
                emit(hb_event)
                # Давление — только на переходе уровня, не на каждом hb (№319).
                _note_memory(mem_notice)
                # Режим питания — тоже на переходе: шнур выдернули посреди
                # встречи — `pmset -g` уже отвечает за батарею (№783).
                _note_power(power_notice)
                # Сторож слоя авто-подсказок: умерший поток — перезапуск и
                # честная строка человеку (класс утреннего краша stt_loop:
                # 40 минут тишины без единого слова). Потолок — три
                # перезапуска: дальше причина системная, крутить бессмысленно.
                # Пульс владельца (№93): счётчики каналов и вердикт подписи
                # раз в минуту — следующая встреча объяснит «Собеседник N»
                # на репликах владельца цифрами, а не догадками.
                if now_mono - owner_pulse_at[0] > 60.0:
                    owner_pulse_at[0] = now_mono
                    try:
                        # Снимки ДО итерации (гонка со stt_loop не смеет
                        # ронять демон — DS+Codex, круг-1 #401) и ТОЛЬКО
                        # агрегаты: пер-голосовые секунды и id — производное
                        # голоса, а err-лог персистентен (PRIVACY: «ничего
                        # голосового на диск», GLM круг-1). signed — по
                        # ЖИВОМУ пути (ready + не-эховый mic-голос), а не по
                        # офлайн-функции с долей/отрывом: на гибридной
                        # встрече они расходятся (круг-3, DS).
                        hb = heard_by_channel
                        mic, bh = dict(hb.mic), dict(hb.bh)
                        echoed = set(hb.echoed)
                        mic_total = sum(mic.values())
                        top_share = (max(mic.values()) / mic_total
                                     if mic_total > 0 else 0.0)
                        pairs = sum(dict(hb._text_hits).values())  # noqa: SLF001
                        live_signed = hb.owner_ready and any(
                            v not in echoed and bh.get(v, 0.0) <= owner_voice.ECHO_SECONDS
                            for v in mic)
                        print(f"owner-pulse: call={hb.call} bh_heard={hb.bh_heard} "
                              f"ready={hb.owner_ready} "
                              f"mic_voices={len(mic)} bh_voices={len(bh)} "
                              f"top_share={top_share:.2f} "
                              f"echoed_n={len(echoed)} "
                              f"text_pairs={pairs} "
                              f"signed={live_signed} "
                              f"content_age_s={_content_age(hub)}",
                              file=sys.stderr, flush=True)
                    except Exception as e:  # noqa: BLE001
                        print(f"owner-pulse: сбой ({e})", file=sys.stderr, flush=True)
                # Затык ЖИВОГО потока (главный сценарий 24.08: висит в
                # модели/замке — is_alive() True, пульс из самого потока не
                # печатается, лог просто обрывается). Судим по возрасту
                # последнего пульса из главного цикла (круг-2 по #398, DS).
                pulse_age = now_mono - hint_state["pulse_mono"]
                if (grounded_feed is None and auto_hint_on and toggles["hints"]
                        and hint_state["thread"].is_alive()
                        and pulse_age > 2 * HINT_EVERY
                        and now_mono - hint_state.get("stall_said", 0.0) > 150.0):
                    hint_state["stall_said"] = now_mono
                    print(f"hint-stall: поток жив, но не тикает {pulse_age:.0f} с "
                          "(похоже, висит в генерации или на замке)",
                          file=sys.stderr, flush=True)
                # Слой сдался (потолок рестартов) — напоминание раз в 5 минут:
                # лог, открытый через час, не должен выглядеть здоровым.
                if (hint_state["restarts"] > hint_guard.RESTART_CAP
                        and not hint_state["thread"].is_alive()
                        and now_mono - hint_state.get("down_said", 0.0) > 300.0):
                    hint_state["down_said"] = now_mono
                    print("hint-guard: слой авто-подсказок лежит (после "
                          f"{hint_guard.RESTART_CAP} рестартов)",
                          file=sys.stderr, flush=True)
                if not stop.is_set():
                    action, hint_state["restarts"] = hint_guard.hint_guard_step(
                        hint_state["restarts"], hint_state["thread"].is_alive())
                    if action == "restart":
                        print(f"hint-guard: auto_hint_loop мёртв — перезапуск "
                              f"#{hint_state['restarts']}", file=sys.stderr, flush=True)
                        emit_error("слой авто-подсказок упал — перезапускаю "
                                   f"(#{hint_state['restarts']})")
                        hint_state["thread"] = threads.spawn(
                            auto_hint_loop, name="auto-hint", role="meeting",
                            detached="слой авто-подсказок живёт до конца встречи, за ним следит сторож")
                    elif action == "gave_up":
                        emit_error("слой авто-подсказок падает повторно — "
                                   "оставляю до конца встречи, минутки "
                                   "работают")
                # Пишет ГЛАВНЫЙ поток: если STT висит внутри ONNX, он сам не
                # способен оставить строку. 30с — только диагностика; решение
                # о рестарте остаётся за 100-секундным watchdog приложения.
                if stt_runtime.stall_log_due(stage_age_s=stage_age, now=now_mono,
                                             last=last_stt_stall_log,
                                             threshold=STT_STALL_THRESHOLD,
                                             every=STT_STALL_LOG_EVERY):
                    print(f"stt-health state=stalled stage={stage} "
                          f"stage_age_s={stage_age:.1f}",
                          file=sys.stderr, flush=True)
                    last_stt_stall_log = now_mono
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        # тень — сразу и без ожидания: её ребёнок держит модель, а пересборке
        # сейчас нужна машина; повисшего ребёнка таймер убьёт на первой секунде
        # выхода, раньше SIGKILL сторожа приложения (№533)
        try:
            nemotron_shadow.stop(grace=live_nemotron.EXIT_GRACE_S)
        except Exception as e:  # noqa: BLE001 — сбой тени не отнимает у встречи пересборку и hub.stop
            print(f"[daemon] остановка потока Nemotron: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        # Пересборка финальной стенограммы + граф — ПЕРВЫМ делом (Popen мгновенен,
        # живёт в своей сессии и переживает terminate от Swift; часовая встреча
        # 17.07 потерялась именно на этом). rebuild сам ждёт финализацию записей
        # (до 45с, при SIGKILL демона добивает .pcm сам) и по завершении зовёт
        # graph_updater по уже ЧИСТОЙ стенограмме; записей нет — просто граф по живой.
        # NB: никаких локальных `import subprocess` здесь — локальный импорт в main()
        # делает имя локальным для ВСЕГО скоупа и ломает cloud_loop (NameError).
        try:
            # живые данные — пересборке: сколько голосов реально звучало и какие
            # имена опознаны за встречу. Без них rebuild кластеризует аудио с нуля
            # (21.07: живьём 8 голосов и 4 имени → в финале 14 безымянных) и
            # заново гадает имена, выбрасывая всё, что демон выяснил за час.
            # Атомарно: по хешу в этом файле пересборка решает, трогать ли
            # минутки, а демона в этот момент может добивать watchdog — обрыв
            # write_text оставлял бы битый JSON (advisory GLM по #483).
            # Итог по каналам — до спавна пересборки: хвост переносится regex-ом,
            # строка должна лежать в файле к её чтению (№234)
            hub.end_channel_episodes()
            trace.close()
            # СЛИЯНИЕ, не дамп: во время встречи сайдкар уже пишет след канала,
            # и дамп одной строкой стирал бы его (Critical DS и GLM по №234)
            live_sidecar.merge(pathlib.Path(tr.path),
                               {"speakers": len(tracker_voices),
                                # голоса по каналам: speakers_mic — подсказка микрофону
                                # (с квотой №573 общий счёт на звонке доходит до 16);
                                # speakers_call пересборка пока не читает — он для замера
                                # подсказки каналу собеседников по его счёту (№572)
                                "speakers_call": len(heard_by_channel.bh_voices),
                                "speakers_mic": len(heard_by_channel.mic_voices),
                                "names": tr.names(),
                                "minutes_sha256": minutes_sha["v"],
                                # посекундный штамп встречи: после наката темы имя
                                # файла его теряет, а пересборке он нужен точно —
                                # иначе она ищет записи по минуте и может взять
                                # запись соседки (№164)
                                "stamp": tr.stamp}, bare=tr.stamp)
        except Exception:  # noqa: BLE001 — подсказка вспомогательна, не рушим финал
            pass
        debrief_handoff = None
        debrief_args = []
        try:
            if debrief_pipeline.enabled(cfg):
                debrief_handoff = debrief_pipeline.new_handoff(pathlib.Path(tr.path), tr.stamp)
                debrief_args = debrief_pipeline.arguments(debrief_handoff)
        except Exception as error:  # noqa: BLE001 — never delay or cancel the canonical child
            debrief_args = ["--refinement-unbound"]
            print(f"debrief handoff failed: {type(error).__name__}", file=sys.stderr)
        try:
            if grounded_feed is not None:
                grounded_feed.cancel_live_generation(timeout_s=2.0)
            statuses = MeetingStatusStore(_root())
            try:
                statuses.processing(tr.path, "waiting_for_audio")
            except Exception:  # noqa: BLE001 — статус вспомогателен; встречу всё равно обрабатываем
                pass
            with open(meeting_log(_root(), "graph", stem=pathlib.Path(tr.path).stem), "w") as glog:
                subprocess.Popen(
                    background_cmd(
                        [sys.executable, str(CODE / "src" / "rebuild_transcript.py"), str(tr.path)]
                        + debrief_args
                    ),
                    stdin=subprocess.DEVNULL,
                    stdout=glog, stderr=subprocess.STDOUT,
                    **background_popen_kwargs(),
                )
            # Не константа «2-4 мин»: живые встречи считаются и по пять минут,
            # и по двадцать — обещание расходилось с правдой в разы, и человек
            # шёл искать поломку там, где всё шло нормально. Берём медиану
            # прошлых обработок с этой самой машины; пока их мало — не обещаем.
            typical = None
            try:
                typical = statuses.typical_duration()
            except Exception:  # noqa: BLE001 — оценка не смеет мешать обработке
                pass
            how_long = (f"~{max(1, round(typical / 60))} мин" if typical
                        else "обычно несколько минут")
            emit({"type": "status",
                  "text": f"Финальная стенограмма и граф: фоном ({how_long})"})
        except Exception as e:  # noqa: BLE001 — UI должен показать, что фон не стартовал
            try:
                MeetingStatusStore(_root()).failed(tr.path, f"не удалось запустить обработку: {e}")
            except Exception as e2:  # noqa: BLE001 — статус отказа вспомогателен; запись финализируем всё равно
                print(f"статус отказа фона не записан: {e2}", file=sys.stderr)
        try:
            cut_stop_producers(hub, grounded_feed)  # hub.stop + bounded producer cutoff
            emit({"type": "status", "text": f"Стенограмма: {tr.path}"})
        finally:
            # тень — последней и даже если хаб упал: строка end журнала тени ждёт конца
            # отсрочки, отсчёт шёл с stop() выше; ребёнка при выходе добивает дверь (№533)
            try:
                nemotron_shadow.close(live_nemotron.STOP_GRACE_S)
            except Exception as error:  # noqa: BLE001 - never skip the grounded export
                print("nemotron shadow close failed: " + type(error).__name__, file=sys.stderr)
            export_complete = False
            if grounded_feed is not None:
                try:
                    export_complete = close_grounded_export(grounded_feed, tr)
                    if not export_complete:
                        emit_error("Не удалось полностью сохранить живую ленту. Проверьте итог сеанса.",
                                   reason="grounded_export_incomplete")
                        print("grounded feed export incomplete: accepted tail was not fully drained",
                              file=sys.stderr)
                except Exception as error:  # noqa: BLE001 - Stop must still finish
                    emit_error("Не удалось полностью сохранить живую ленту. Проверьте итог сеанса.",
                               reason="grounded_export_failed")
                    print(f"grounded feed export failed: {type(error).__name__}", file=sys.stderr)
            if debrief_handoff is not None:
                try:
                    debrief_pipeline.finish_stop(pathlib.Path(tr.path), debrief_handoff,
                                                 complete=export_complete)
                except Exception as error:  # noqa: BLE001 — child fails closed; canonical work continues
                    print(f"debrief Stop receipt failed: {type(error).__name__}", file=sys.stderr)


if __name__ == "__main__":
    # Код возврата уезжает наружу: `main()` голым вызовом выбрасывал его, и
    # процесс завершался нулём даже отказавшись стартовать — launchd с
    # KeepAlive и любой `&&`-скрипт видели успех (круг 1 по коду №332, обе
    # головы независимо)
    sys.exit(main())
