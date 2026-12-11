"""Load shedding keeps text realtime while preserving full audio on disk."""
from __future__ import annotations

import ast
import pathlib
import sys

import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))

import stt_runtime  # noqa: E402


def decide(backlog: float, active: bool = False, chunk: float = 3.0) -> bool:
    return stt_runtime.should_shed_diarization(
        backlog_seconds=backlog,
        active=active,
        chunk_seconds=chunk,
    )


def test_normal_overlap_does_not_disable_diarization():
    assert decide(0.5) is False
    assert decide(5.9) is False


def test_two_chunks_of_backlog_choose_one_stt_job_over_live_diarization():
    assert decide(6.0) is True


def test_hysteresis_prevents_mode_flapping():
    assert decide(4.0, active=True) is True
    assert decide(1.6, active=True) is True
    assert decide(1.5, active=True) is False


def test_threshold_scales_with_non_default_chunk_size():
    assert decide(7.9, chunk=4.0) is False
    assert decide(8.0, chunk=4.0) is True


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan")])
def test_broken_telemetry_fails_safe_to_cheaper_path(bad):
    assert decide(bad) is True


def test_daemon_measures_and_sheds_before_positional_split():
    """Policy tests alone are theatre if the hot loop never applies it."""
    source = (REPO / "src" / "daemon.py").read_text(encoding="utf-8")
    loop = source[source.index("    def stt_loop():"):
                  source.index("    # Промпт и фильтр тезисов")]
    policy = loop.index("stt_runtime.should_shed_diarization")
    # вызов целиком: третий аргумент — подпись канала (`speaker`), а не метка захвата
    # `placed.seq[0]`; с ней квота мест микрофона (№573) молча вернулась бы к общему
    # лимиту (финальный Opus по №573, I2)
    split = loop.index("res, split_failed = stt_runtime.guarded_split(\n                            spk_tracker, chunk, speaker,")
    assert policy < split
    # Ветка разгрузки: план целиком из чистой функции, метка — константа, а
    # не литерал -1 (n=0 — валидный индекс голоса; ревью 21.08, DeepSeek).
    assert "stt_runtime.diarization_plan(" in loop[policy:split]
    # проводка аргументов без инверсии: `lagging=not lagging` прошёл бы
    # все строковые ассерты и чистые тесты (ревью 22.08, Codex)
    plan_call = loop[loop.index("stt_runtime.diarization_plan("):]
    plan_call = plan_call[:plan_call.index("))") + 2]
    assert "lagging=lagging," in plan_call
    assert "has_split=stt_runtime.has_split_tracker(spk_tracker)," in plan_call
    # метка захвата, а не подпись канала: `speaker` — «Собеседник», канал потока — «blackhole»
    # (выходной круг 1 №478 B, C1; поведение — тест на чанке настоящего хаба в test_live_nemotron)
    assert "channel=placed.seq[0], stream_channel=nemotron_shadow.stream_channel," in plan_call
    assert "stream_live=nemotron_shadow.live)" in plan_call
    assert 'if plan == "shed":' in loop[policy:split]
    assert "jobs = with_recon([(chunk, stt_runtime.CHANNEL_LABEL_ONLY, None)])" in loop[policy:split]
    assert 'elif plan in ("diarize", "stream"):' in loop[policy:split]
    assert "emit(stt_runtime.progress_event(" in loop, "событие прогресса собирается одной функцией (№311)"
    runtime_src = (pathlib.Path(__file__).resolve().parent.parent / "src" / "stt_runtime.py").read_text(encoding="utf-8")
    event = runtime_src[runtime_src.index("def progress_event("):]
    assert '"type": "stt_progress"' in event
    for metric in ("state", "stage", "stage_age_seconds", "backlog_seconds",
                   "diarization_ms", "transcription_ms", "input_age_seconds",
                   "recording_ok", "channels"):
        assert f'"{metric}"' in event
    assert "mark_stt_stage(\"diarization\")" in loop
    assert "mark_stt_stage(\"transcription\")" in loop
    assert "stt-health state=stalled" in source


def test_шестисекундный_этаж_входа_держится_при_мелком_чанке():
    """Докстринг обещает «не раньше шести секунд» — при chunk=2 порог обязан
    остаться 6.0, а не 2*chunk=4 (ревью 21.08, GLM: мутация 6.0→0 выживала,
    все прежние тесты звали функцию с chunk>=3, где этаж не работал)."""
    assert stt_runtime.should_shed_diarization(
        backlog_seconds=5.9, active=False, chunk_seconds=2.0) is False
    assert stt_runtime.should_shed_diarization(
        backlog_seconds=6.0, active=False, chunk_seconds=2.0) is True


def test_секундный_этаж_восстановления_держится_при_мелком_чанке():
    """recover = max(1.0, chunk/2): при chunk=1.5 порог — 1.0, не 0.75."""
    assert stt_runtime.should_shed_diarization(
        backlog_seconds=0.8, active=True, chunk_seconds=1.5) is False
    assert stt_runtime.should_shed_diarization(
        backlog_seconds=1.1, active=True, chunk_seconds=1.5) is True


def test_выбор_ветки_разгрузки_закреплён_поведением():
    """and→or в инлайновом условии выключал живую диаризацию навсегда при
    зелёных строковых ассертах (ревью 21.08, GLM) — теперь выбор ветки живёт
    чистой функцией и держится этими четырьмя случаями."""
    assert stt_runtime.use_positional_split(lagging=False, has_split=True) is True
    assert stt_runtime.use_positional_split(lagging=True, has_split=True) is False
    assert stt_runtime.use_positional_split(lagging=False, has_split=False) is False
    assert stt_runtime.use_positional_split(lagging=True, has_split=False) is False


# --- решения, вынесенные из замыканий daemon.main() (партия D, 22.08) -------
#
# Мутационный прогон 21.08: 53 из 53 мутантов daemon.py выжили — stt_loop,
# report_progress и главный цикл живут внутри main(), unit-тест их не видит.
# Каждая функция ниже держит инвариант, поломка которого стоила бы встречи.


def test_возраст_этапа_не_бывает_отрицательным():
    assert stt_runtime.stage_age(100.0, 90.0) == 10.0
    assert stt_runtime.stage_age(100.0, 105.0) == 0.0


def test_возраст_входа_для_телеметрии_хранит_none():
    """Приложение двигает lastAudioInputAt только по числу: «всегда null»
    выключал бы ветку «аудиопоток замер → перезапуск» навсегда."""
    assert stt_runtime.input_age_value(None) is None
    assert stt_runtime.input_age_value(1.2345) == 1.23
    assert stt_runtime.input_age_value(0) == 0.0


def test_принудительный_пульс_не_глушится_а_обычный_дросселируется():
    assert stt_runtime.progress_throttled(force=True, now=1.0, last=0.0, every=5.0) is False
    assert stt_runtime.progress_throttled(force=False, now=1.0, last=0.0, every=5.0) is True
    assert stt_runtime.progress_throttled(force=False, now=5.0, last=0.0, every=5.0) is False
    # last ≠ 0: с нулём `now - last` и `now + last` неотличимы — мутант
    # Sub→Add пережил первый прогон партии D
    assert stt_runtime.progress_throttled(force=False, now=10.0, last=8.0, every=5.0) is True
    assert stt_runtime.progress_throttled(force=False, now=13.0, last=8.0, every=5.0) is False


def test_лог_отставания_только_при_отставании_и_не_чаще_периода():
    assert stt_runtime.lag_log_due(lagging=False, now=100.0, last=0.0, every=30.0) is False
    assert stt_runtime.lag_log_due(lagging=True, now=29.0, last=0.0, every=30.0) is False
    assert stt_runtime.lag_log_due(lagging=True, now=30.0, last=0.0, every=30.0) is True
    assert stt_runtime.lag_log_due(lagging=True, now=100.0, last=90.0, every=30.0) is False
    assert stt_runtime.lag_log_due(lagging=True, now=120.0, last=90.0, every=30.0) is True


def test_переход_разгрузки_только_при_смене_состояния():
    assert stt_runtime.lag_transition(False, True) is True
    assert stt_runtime.lag_transition(True, False) is True
    assert stt_runtime.lag_transition(True, True) is False
    assert stt_runtime.lag_transition(False, False) is False


def test_догнал_только_при_живом_входе():
    """Мёртвый вход (None) и старые кадры — «жду кадров», а не «догнал»:
    ложный ✅ код уже чинил один раз (круг 3 по #362)."""
    assert stt_runtime.live_input_young_enough(None, 3.0) is False
    assert stt_runtime.live_input_young_enough(0.5, 3.0) is True
    assert stt_runtime.live_input_young_enough(3.0, 3.0) is False
    assert stt_runtime.live_input_young_enough(5.0, 3.0) is False


def test_план_диаризации_по_четырём_случаям():
    class WithSplit:
        def split(self, chunk, channel=None): ...

    assert stt_runtime.has_split_tracker(None) is False
    assert stt_runtime.has_split_tracker(object()) is False
    assert stt_runtime.has_split_tracker(WithSplit()) is True
    assert stt_runtime.diarization_plan(lagging=False, has_split=False) == "plain"
    assert stt_runtime.diarization_plan(lagging=True, has_split=False) == "plain"
    assert stt_runtime.diarization_plan(lagging=False, has_split=True) == "diarize"
    assert stt_runtime.diarization_plan(lagging=True, has_split=True) == "shed"
    assert stt_runtime.CHANNEL_LABEL_ONLY == -1, "0 — валидный индекс голоса"


@pytest.mark.parametrize("lagging, has_split, channel, stream_channel, live, plan", [
    (False, True, "blackhole", "blackhole", True, "stream"),
    (False, True, "mic", "blackhole", True, "diarize"),       # микрофон метку потока не ждёт (r2 GLM C1)
    (False, True, "blackhole", None, True, "diarize"),        # тень: поток не подписывает
    (False, True, "blackhole", "blackhole", False, "diarize"),  # до рукопожатия и после смерти
    (True, True, "blackhole", "blackhole", True, "shed"),     # очередь растёт — разгрузка важнее
    (False, False, "blackhole", "blackhole", True, "plain"),  # без трекера нет ни сверки, ни запаса
])
def test_план_stream_только_на_канале_потока_из_раскладки_и_при_живом_потоке(
        lagging, has_split, channel, stream_channel, live, plan):
    assert stt_runtime.diarization_plan(lagging=lagging, has_split=has_split, channel=channel,
                                        stream_channel=stream_channel, stream_live=live) == plan


def test_пульс_и_stalled_по_порогам():
    assert stt_runtime.heartbeat_due(now=30.0, last=0.0) is False
    assert stt_runtime.heartbeat_due(now=30.1, last=0.0) is True
    assert stt_runtime.heartbeat_due(now=100.0, last=80.0) is False
    assert stt_runtime.heartbeat_due(now=111.0, last=80.0) is True
    assert stt_runtime.stage_is_stalled(stage_age_s=29.9) is False
    assert stt_runtime.stage_is_stalled(stage_age_s=30.0) is True
    assert stt_runtime.stall_log_due(stage_age_s=29.9, now=100.0, last=0.0) is False
    assert stt_runtime.stall_log_due(stage_age_s=30.0, now=100.0, last=0.0) is True
    assert stt_runtime.stall_log_due(stage_age_s=30.0, now=100.0, last=80.0) is False
    # ровно период — пишем (>=), а не ждём ещё такт
    assert stt_runtime.stall_log_due(stage_age_s=30.0, now=130.0, last=100.0) is True


def test_main_heartbeat_exposes_stall_without_forging_stt_progress():
    """Главный поток видит native-hang, но событие остаётся `hb`.

    Назвать его `stt_progress` означало бы двигать Swift-якорь и навсегда
    спрятать зависший потребитель за живым main thread.
    """
    source = (REPO / "src" / "daemon.py").read_text(encoding="utf-8")
    main_loop = source[source.index("        while not stop.is_set():", source.index("last_hb =")):
                       source.index("    except KeyboardInterrupt:")]
    heartbeat = main_loop[main_loop.index('hb_event = {"type": "hb"'):
                          main_loop.index("# Сторож слоя авто-подсказок")]
    assert '"stt_stalled": stt_runtime.stage_is_stalled(' in heartbeat
    assert "threshold=STT_STALL_THRESHOLD" in heartbeat
    assert '"type": "stt_progress"' not in heartbeat
    # О диске судит тоже сервер: снапшот recording_ok в hb, потому что
    # stt_progress замерзает вместе с STT (круг-1 GLM по #431, I1);
    # вызов обёрнут — телеметрия не роняет main-loop (круг-2 DS, M3).
    # снапшот берётся один раз и отдаёт в hb и recording_ok, и pump_alive (№311)
    assert 'snap = hub.health_snapshot()' in heartbeat and 'hb_event["recording_ok"] = snap["recording_ok"]' in heartbeat
    assert 'hb_event["pump_alive"] = snap["pump_alive"]' in heartbeat
    assert 'hb_event["pump_failures"] = snap["pump_failures"]' in heartbeat
    assert heartbeat.index("try:") < heartbeat.index("hub.health_snapshot")


def test_статус_несёт_намерение_писателя_а_не_подстроку():
    """№310: липкость и окраска — поля `Status`, поставленные писателем; JSON
    собирает одна функция контрактного модуля. Подстрока маркера в тексте
    ключа не даёт никогда — мутация «вернуть классификатор» падает здесь."""
    plain = stt_runtime.status_event("👥 живая диаризация голосов включена")
    assert plain == {"type": "status", "text": "👥 живая диаризация голосов включена", "error": False}
    # текст с маркером, но без намерения — обычный статус: слой не трогает
    marker_only = stt_runtime.status_event(f"⚠️ {stt_runtime.MIC_ONLY_WARNING}: как подстрока")
    assert "sticky" not in marker_only and marker_only["error"] is False
    disk_text = stt_runtime.status_event("ЗАПИСЬ НА ДИСК ВЫКЛЮЧЕНА: как подстрока")
    assert disk_text["error"] is False and "sticky" not in disk_text

    warn = stt_runtime.Status("любой текст про всю встречу", sticky=True, topic=stt_runtime.TOPIC_CHANNEL)
    ev = stt_runtime.status_event(warn)
    assert ev["sticky"] is True and ev["topic"] == "channel_loss" and ev["error"] is False, "липкое — не отказ"
    back = stt_runtime.Status("канал ожил", sticky=False, topic=stt_runtime.TOPIC_CHANNEL)
    assert stt_runtime.status_event(back)["sticky"] is False, "отбой — явный false"
    disk = stt_runtime.Status("ЗАПИСЬ НА ДИСК ВЫКЛЮЧЕНА: диск полон", error=True, topic=stt_runtime.TOPIC_DISK)
    ev = stt_runtime.status_event(disk)
    assert ev["error"] is True and "sticky" not in ev, "отказ диска — error, не липкое: его держит heartbeat"
    assert ev["topic"] == "disk", "что писатель поставил, то и на проводе — тема без липкости не выбрасывается (круг по №310)"
    # Status — строка: CLI и уведомления печатают её как текст
    assert isinstance(warn, str) and f"{warn}" == "любой текст про всю встречу" and "всю встречу" in warn
    assert stt_runtime.as_status("x").sticky is None and stt_runtime.as_status(warn) is warn


def test_realtime_factor_turns_milliseconds_into_a_verdict():
    """«Транскрипция 3200 мс» без длины звука не значит ничего.

    Паспорт gigaam-v3 на этой машине — 28× (17,6 с звука за 0,63 с, замер
    16.07). Отставание при RTF около единицы означает, что модель работает не
    в том режиме, и лечится профилированием, а не придерживанием соседей по
    нагрузке (№105).
    """
    assert stt_runtime.realtime_factor(17.6, 630) == 27.94
    assert stt_runtime.realtime_factor(4.0, 3225) == 1.24
    # считать не из чего — молчим, а не выдумываем ноль
    assert stt_runtime.realtime_factor(0, 3225) is None
    assert stt_runtime.realtime_factor(4.0, 0) is None
    assert stt_runtime.realtime_factor(-1, 100) is None


def test_lag_line_carries_time_audio_and_rtf():
    """Без отметки времени эпизоды не разложить по нагрузке машины,
    без audio_s и rtf — не отличить медленную модель от большого куска."""
    src = (pathlib.Path(__file__).resolve().parent.parent / "src"
           / "daemon.py").read_text(encoding="utf-8")
    line = src[src.index('print(f"{dt.datetime.now():%H:%M:%S} stt-health'):]
    line = line[:line.index("file=sys.stderr")]
    for field in ("backlog_s=", "cycle_ms=", "diarization_ms=",
                  "transcription_ms=", "audio_s=", "rtf="):
        assert field in line, f"в строке отставания нет {field}"
    runtime_src = (pathlib.Path(__file__).resolve().parent.parent / "src" / "stt_runtime.py").read_text(encoding="utf-8")
    event = runtime_src[runtime_src.index('"type": "stt_progress"'):]
    event = event[:event.index("}")]
    assert '"audio_s"' in event and '"rtf"' in event, "событие без RTF"


def test_hint_pulse_names_the_reason_and_separates_waiting_from_work():
    """«fails=22» не отвечает на вопрос «почему», а одна цифра времени лжёт.

    27.08 подсказки отказали 22 раза подряд, а причину — упавшую Ollama —
    пришлось искать в логах руками (№91). Круг по PR #440 добавил к этому две
    поправки: ветка «замок занят» выходила до записи и оставляла в пульсе
    чужую причину от прошлой попытки (все три головы), а единая цифра времени
    смешивала ожидание чужой генерации с работой модели — замок держат и нить,
    и минутки, и ответ на вопрос (GLM).
    """
    src = (pathlib.Path(__file__).resolve().parent.parent / "src"
           / "daemon.py").read_text(encoding="utf-8")
    pulse = src[src.index('auto = hint_state.get("auto")'):]
    pulse = pulse[:pulse.index("file=sys.stderr")]
    for field in ("wait_ms=", "model_ms=", "reason="):
        assert field in pulse, f"пульс молчит о {field}"
    assert 'hint_state.get("auto")' in pulse or "hint_state.get('auto')" in pulse, \
        "пульс читает общее состояние — ручной запрос затрёт причину авто-цикла"

    # Выходы считаем по дереву, а не по подстрокам: `gen.count("_telemetry(")`
    # засчитывал и строку `def _telemetry(`, то есть гейт пропустил бы удаление
    # вызова из ветки (GLM, круг-2).
    tree = ast.parse(src)
    gen = next(n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == "gen_hint")

    def _is_telemetry(stmt) -> bool:
        return (isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call)
                and isinstance(stmt.value.func, ast.Name)
                and stmt.value.func.id == "_telemetry")

    unmarked: list[int] = []

    def _walk(body, seen: bool) -> None:
        """Пройти тело по порядку: к каждому выходу — со своей историей пути."""
        for stmt in body:
            if _is_telemetry(stmt):
                seen = True
                continue
            if isinstance(stmt, ast.Return):
                if not seen:
                    unmarked.append(stmt.lineno)
                continue
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue                       # сам _telemetry и прочие помощники
            # ветвления: каждая ветка идёт со своей копией истории
            for field in ("body", "orelse", "finalbody"):
                inner = getattr(stmt, field, None)
                if inner:
                    _walk(inner, seen)
            for handler in getattr(stmt, "handlers", []):
                _walk(handler.body, seen)

    _walk(gen.body, False)
    assert not unmarked, f"выход без записи исхода, строки: {unmarked}"

    assert 'hint_state["manual" if manual else "auto"]' in src, \
        "ручная и авто подсказки снова пишут в одно поле"


@pytest.mark.parametrize("manual", [False, True])
def test_grounded_hint_refusal_records_its_own_pulse_without_generation(manual):
    from types import SimpleNamespace

    tree = ast.parse((REPO / "src" / "daemon.py").read_text(encoding="utf-8"))
    gen = next(node for node in ast.walk(tree)
               if isinstance(node, ast.FunctionDef) and node.name == "gen_hint")
    state = {"auto": {"reason": "earlier auto"}, "manual": {"reason": "earlier manual"}}
    namespace = {
        "grounded_feed": object(),
        "hint_state": state,
        "time": SimpleNamespace(monotonic=lambda: 10.0),
    }
    # No generation/lock/event bindings: reaching those would fail this scenario.
    exec(compile(ast.Module(body=[gen], type_ignores=[]), "<hint-refusal>", "exec"), namespace)
    namespace["gen_hint"](manual=manual)
    selected, other = ("manual", "auto") if manual else ("auto", "manual")
    assert state[selected] == {"reason": "classic hints disabled for grounded feed",
                               "wait_ms": 0, "model_ms": 0}
    assert state[other] == {"reason": f"earlier {other}"}


def test_lag_line_carries_totals_because_the_lagging_cycle_never_splits():
    """Счётчик копится за всю запись, а не за цикл — иначе он мерит пустоту.

    Круг-1, GLM: строка `state=lagging` пишется ТОЛЬКО при отставании, а при
    отставании раскладка уходит в `shed` и отдаёт один кусок на чанк целиком.
    Значит в сохраняемой строке `calls` всегда равнялось бы числу каналов, а
    `shortest_s` — длине чанка, независимо от того, дробит ли конвейер звук в
    здоровых циклах. Гипотеза, ради которой всё затевалось, проверялась бы
    данными, где явление structurally отсутствует.
    """
    src = (pathlib.Path(__file__).resolve().parent.parent / "src"
           / "daemon.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    lag = src[src.index('stt-health state=lagging'):]
    lag = lag[:lag.index("file=sys.stderr")]
    for field in ("calls=", "shortest_s=", "rtf_total="):
        assert field in lag, f"строка отставания молчит о {field}"
    runtime_src = (pathlib.Path(__file__).resolve().parent.parent / "src" / "stt_runtime.py").read_text(encoding="utf-8")
    assert '"calls_total"' in runtime_src and '"rtf_total"' in runtime_src, (
        "итоги есть в логе, но не в stt_progress — приложение их не увидит"
    )

    # Ключевое: накопители НЕ обнуляются внутри цикла разбора батча.
    loop = next(n for n in ast.walk(tree)
                if isinstance(n, ast.While) and "cycle_audio_s" in ast.dump(n))
    # Ищем именно ОБНУЛЕНИЕ (присваивание константы), а не обновление
    # минимума `shortest_piece_s = piece_s` — оно как раз законно.
    reset_in_loop = [tgt.id for n in ast.walk(loop)
                     if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
                     for tgt in n.targets
                     if isinstance(tgt, ast.Name)
                     and tgt.id in ("total_stt_calls", "total_audio_s",
                                    "shortest_piece_s", "total_transcription_ms")]
    assert not reset_in_loop, (
        "итог обнуляется в цикле — снова получим цифры одного отстающего кадра"
    )


def test_the_call_counter_never_breaks_recognition():
    """Телеметрия падает — распознавание продолжается.

    Тот же контракт, что у подсчёта звука: деление на ноль или странный
    кусок не должны ронять поток STT.
    """
    src = (pathlib.Path(__file__).resolve().parent.parent / "src"
           / "daemon.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    guarded = False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Try):
            continue
        body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
        if "total_stt_calls" in body and "cycle_audio_s" in body:
            names = {n.id for h in node.handlers for n in ast.walk(h.type or ast.Name(id=""))
                     if isinstance(n, ast.Name)}
            assert {"TypeError", "ValueError", "ZeroDivisionError"} <= names, (
                f"счётчик вызовов прикрыт не теми исключениями: {names}"
            )
            guarded = True
    assert guarded, "счётчик вызовов не обёрнут вовсе"


def test_a_quiet_meeting_still_reports_stt_numbers():
    """Спокойная встреча тоже обязана оставить цифры.

    28.08: четыре встречи подряд прошли без единого отставания — и в логе не
    осталось ни одной цифры по STT, потому что строка `state=lagging`
    пишется только когда очередь растёт. Судить о конвейере пришлось бы по
    единственному плохому дню, когда машина была занята моими же прогонами.
    """
    src = (pathlib.Path(__file__).resolve().parent.parent / "src"
           / "daemon.py").read_text(encoding="utf-8")
    tree = ast.parse(src)

    assert "stt-summary" in src, "периодической сводки нет вовсе"
    block = src[src.index('f"{dt.datetime.now():%H:%M:%S} stt-summary '):]
    block = block[:block.index("file=sys.stderr")]
    for field in ("calls=", "audio_s=", "rtf=", "shortest_s=", "state="):
        assert field in block, f"сводка молчит о {field}"

    # Сводка НЕ под условием lagging: иначе она повторит прежнюю ошибку.
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        body = ast.dump(ast.Module(body=node.body, type_ignores=[]))
        if "stt-summary" not in body:
            continue
        test = ast.dump(node.test)
        assert "lag_log_due" not in test and "'lagging'" not in test, (
            "сводка спрятана под условие отставания — спокойные встречи снова молчат"
        )


def test_seam_goes_only_to_the_head_piece_and_only_on_label_change():
    assert stt_runtime.seam_for_rows("Собеседник", [("Собеседник 3", True), ("Собеседник 4", False)]) == [
        (True, "Собеседник"), (False, None)]
    assert stt_runtime.seam_for_rows("Собеседник 3", [("Собеседник 3", True)]) == [(True, None)]
    assert stt_runtime.seam_for_rows(None, [("Собеседник 3", True)]) == [(True, None)]
    assert stt_runtime.seam_for_rows("Собеседник", []) == []
    # первый кусок по звуку отсеян STT (пусто/шум): второй голос головой не становится
    assert stt_runtime.seam_for_rows("Собеседник", [("Собеседник 4", False)]) == [(False, None)]


def test_channel_label_follows_the_last_added_piece_or_stays():
    assert stt_runtime.next_channel_label("Собеседник", ["Собеседник 3", "Собеседник 4"]) == "Собеседник 4"
    assert stt_runtime.next_channel_label("Собеседник", []) == "Собеседник"
    assert stt_runtime.next_channel_label(None, []) is None



def test_демон_и_хаб_не_разбирают_статус_по_подстрокам():
    """№310: классификаторов по подстрокам в src/ нет; демон сериализует
    объект писателя одной функцией; у хаба одна дверь к on_status."""
    import pathlib as _p
    src = _p.Path(__file__).resolve().parent.parent / "src"
    daemon = (src / "daemon.py").read_text(encoding="utf-8")
    assert "hub.on_status = lambda s: emit(stt_runtime.status_event(s))" in daemon
    for name in ("is_sticky_status", "is_sticky_clear", "is_recording_failure", "STICKY_WARNINGS", "STICKY_CLEARS"):
        assert not any(name in (src / f).read_text(encoding="utf-8") for f in ("daemon.py", "audio.py", "stt_runtime.py", "main.py")), name
    audio = (src / "audio.py").read_text(encoding="utf-8")
    assert audio.count("self.on_status(") == 1, "к on_status ведёт одна дверь — _say"
    assert "def _emit(self, msg) -> None:" in audio and "self._say(msg)" in audio[audio.index("def _emit("):audio.index("def _emit(") + 400]


def test_темы_липких_слоёв_одинаковы_в_python_и_swift():
    """Два литерала в двух языках без гейта: переименование темы в Python
    прошло бы оба набора тестов, а слой в приложении сменил бы место (Minor DS
    круга по №310)."""
    import pathlib as _p
    swift = (_p.Path(__file__).resolve().parent.parent / "app" / "Sources" / "CharoiteApp" / "Services"
             / "SuflerService+Sticky.swift").read_text(encoding="utf-8")
    assert f'static let channelLoss = "{stt_runtime.TOPIC_CHANNEL}"' in swift
    assert 'static let capture = "capture"' in swift and 'static let notifications = "notifications"' in swift
    assert f'static let retention = "{stt_runtime.TOPIC_RETENTION}"' in swift
    assert f'static let power = "{stt_runtime.TOPIC_POWER}"' in swift
    # справка, а не проблема: без темы в stickyInfoTopics слой встал бы красным над живой строкой
    info = swift[swift.index("static let stickyInfoTopics"):]
    assert "StickyTopic.power" in info[:info.index("]")]


def test_дверь_статуса_пишет_в_stderr_только_недоставленный_отказ(capsys):
    """Minor GLM круга по №310: подписчик упал (приложение закрыто) — отказ
    диска оставляет след у двери, обычный статус — нет."""
    import audio as a
    hub = a.AudioHub({"audio": {"samplerate": 16000, "chunk_seconds": 3.0, "overlap_seconds": 0.5,
                                "vad_energy_db": -45.0, "record": False, "device": "auto"},
                      "log": {"recordings_dir": "recordings"}, "sufler": {"user_name": "Владелец"}}, captures=[])

    def broken(_):
        raise BrokenPipeError("приложение закрыто")
    hub.on_status = broken
    hub._say("обычный статус")
    hub._say(stt_runtime.Status("ЗАПИСЬ НА ДИСК ВЫКЛЮЧЕНА: диск полон", error=True, topic=stt_runtime.TOPIC_DISK))
    err = capsys.readouterr().err
    assert "не дошёл до подписчика" in err and "диск полон" in err and "обычный статус" not in err


def test_guarded_split_gives_the_result_or_none_with_the_failure():
    """Раскладка трекера из замыкания демона: упала — (None, True), трекер не зовётся
    второй раз; флаг сбоя идёт в строку тени (№478)."""
    calls = []

    class Tracker:
        def __init__(self, fail):
            self.fail = fail

        def split(self, chunk, channel):
            calls.append((chunk, channel))
            if self.fail:
                raise RuntimeError("упал")
            return ("разложил", chunk, channel)

    assert stt_runtime.guarded_split(Tracker(False), "чанк", "Собеседник") == (("разложил", "чанк", "Собеседник"), False)
    assert stt_runtime.guarded_split(Tracker(True), "чанк", "Собеседник") == (None, True)
    assert len(calls) == 2


def _drive_memory(monkeypatch, states):
    """Демонская дверь: мера — `memory_state`, провод — `emit`."""
    import daemon
    seq = iter(states)

    def measure():
        item = next(seq)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(daemon.live_nemotron, "memory_state", measure)
    sent: list = []
    monkeypatch.setattr(daemon, "emit", sent.append)
    return daemon, stt_runtime.MemoryNotice(), sent


def test_слой_памяти_на_проводе_несёт_липкость_и_тему():
    """`status_event` нового слоя несёт sticky и topic, снятие — тоже."""
    up = stt_runtime.status_event(stt_runtime.memory_layer(4))
    assert up["type"] == "status" and up["sticky"] is True and up["topic"] == "memory"
    assert up["error"] is True and "ПАМЯТЬ НА ИСХОДЕ" in up["text"]
    down = stt_runtime.status_event(stt_runtime.memory_layer(1))
    assert down["sticky"] is False and down["topic"] == "memory" and down["error"] is False
    assert down["text"]
    assert stt_runtime.memory_layer(2) is None


def test_давление_памяти_шлётся_только_на_переходе(monkeypatch, capsys):
    """1 → 2 → 4 → 4 → 1 → None → 4.

    Слой один раз на первой четвёрке, снятие один раз на единице и с темой
    memory, None ничего не шлёт, четвёрка после снятия ставит слой снова.
    Двойка — одна строка журнала, не статус.
    """
    states = [
        {"pressure": 1},
        {"pressure": 2},
        {"pressure": 4},
        {"pressure": 4},
        {"pressure": 1},
        None,
        {"pressure": 4},
    ]
    daemon, notice, sent = _drive_memory(monkeypatch, states)
    for _ in states:
        daemon._note_memory(notice)
    err = capsys.readouterr().err
    assert [e["sticky"] for e in sent] == [True, False, True]
    assert [e["topic"] for e in sent] == ["memory", "memory", "memory"]
    assert [e["error"] for e in sent] == [True, False, True]
    assert err.count("уровень 2") == 1
    assert "обычный фон" in err


def test_уровень_2_не_снимает_слой_и_четвёрка_не_повторяется(monkeypatch, capsys):
    """4 → 2 → 4: предупреждение не снимает слой, повторная четвёрка молчит.

    Снятие на двойке вернуло бы второй липкий слой на следующей четвёрке.
    """
    states = [{"pressure": 4}, {"pressure": 2}, {"pressure": 4}]
    daemon, notice, sent = _drive_memory(monkeypatch, states)
    for _ in states:
        daemon._note_memory(notice)
    assert [e["sticky"] for e in sent] == [True]
    assert sent[0]["topic"] == "memory"
    assert capsys.readouterr().err.count("уровень 2") == 1


def test_тихая_четвёрка_не_глотает_следующую_двойку(monkeypatch, capsys):
    """4 → 2 → 4 → 2: вторая двойка — новый переход, строка журнала есть.

    Четвёрка при уже поднятом слое ничего не шлёт, но запоминается. Если
    её забыть, вторая двойка выглядит повтором первой и пропадает из журнала.
    """
    states = [{"pressure": n} for n in (4, 2, 4, 2)]
    daemon, notice, sent = _drive_memory(monkeypatch, states)
    for _ in states:
        daemon._note_memory(notice)
    assert [e["sticky"] for e in sent] == [True]
    assert sent[0]["topic"] == "memory"
    assert capsys.readouterr().err.count("уровень 2") == 2


def test_пустое_давление_не_сбрасывает_слой(monkeypatch, capsys):
    """4 → None → 4 не шлёт слой заново. 2 → None → 2 не повторяет журнал."""
    daemon, notice, sent = _drive_memory(
        monkeypatch, [{"pressure": 4}, None, {"pressure": 4}])
    for _ in range(3):
        daemon._note_memory(notice)
    assert len(sent) == 1 and sent[0]["sticky"] is True and sent[0]["topic"] == "memory"

    daemon, notice, sent = _drive_memory(
        monkeypatch, [{"pressure": 2}, None, {"pressure": 2}])
    for _ in range(3):
        daemon._note_memory(notice)
    err = capsys.readouterr().err
    assert sent == []
    assert err.count("уровень 2") == 1


def test_сбой_меры_памяти_ничего_не_шлёт(monkeypatch, capsys):
    """Исключение меры не трогает слой: четвёрка стоит, единица потом снимает."""
    states = [{"pressure": 4}, OSError("sysctl refused"), {"pressure": 1}]
    daemon, notice, sent = _drive_memory(monkeypatch, states)
    daemon._note_memory(notice)
    assert len(sent) == 1 and sent[0]["sticky"] is True
    daemon._note_memory(notice)
    assert len(sent) == 1
    daemon._note_memory(notice)
    err = capsys.readouterr().err
    assert [e["sticky"] for e in sent] == [True, False]
    assert sent[1]["topic"] == "memory" and sent[1]["error"] is False
    assert "sysctl refused" in err and "давление памяти не измерено" in err


def test_нечитаемое_давление_не_меняет_слой(monkeypatch, capsys):
    """bool, дробное, нечисло и пустой ответ — не уровень.

    `True` — подкласс int, и без отказа от bool четвёрка снялась бы как
    единица. `2.5` без отказа от дроби стало бы журналом уровня 2.
    """
    states = [
        {"pressure": 4},
        {"pressure": True},
        {"pressure": False},
        {"pressure": 2.5},
        {"pressure": float("nan")},
        {"pressure": float("inf")},
        {"swap_used_mb": 1},
        "нет",
        [],
        {"pressure": 4},
    ]
    daemon, notice, sent = _drive_memory(monkeypatch, states)
    for _ in states:
        daemon._note_memory(notice)
    err = capsys.readouterr().err
    assert len(sent) == 1 and sent[0]["sticky"] is True and sent[0]["topic"] == "memory"
    assert "уровень 2" not in err
    assert "давление памяти:" not in err


def test_недоставленный_слой_памяти_повторяется(monkeypatch, capsys):
    """emit упал на постановке — следующий замер того же уровня 4 шлёт снова."""
    import daemon
    sent = []
    left = {"n": 1}

    def emit(obj):
        if left["n"]:
            left["n"] -= 1
            raise RuntimeError("провод оборван")
        sent.append(obj)

    monkeypatch.setattr(daemon, "emit", emit)
    monkeypatch.setattr(daemon.live_nemotron, "memory_state", lambda: {"pressure": 4})
    notice = stt_runtime.MemoryNotice()
    daemon._note_memory(notice)
    daemon._note_memory(notice)
    assert len(sent) == 1
    assert sent[0]["sticky"] is True and sent[0]["topic"] == "memory" and sent[0]["error"] is True
    assert "провод оборван" in capsys.readouterr().err


def test_недоставленное_снятие_слоя_памяти_повторяется(monkeypatch, capsys):
    """emit упал на снятии — следующий замер единицы шлёт снятие с темой memory."""
    import daemon
    sent = []
    fail = {"on": True}
    levels = iter([4, 1, 1])

    def emit(obj):
        if obj.get("sticky") is False and fail["on"]:
            fail["on"] = False
            raise RuntimeError("провод оборван")
        sent.append(obj)

    monkeypatch.setattr(daemon, "emit", emit)
    monkeypatch.setattr(daemon.live_nemotron, "memory_state",
                        lambda: {"pressure": next(levels)})
    notice = stt_runtime.MemoryNotice()
    for _ in range(3):
        daemon._note_memory(notice)
    assert [e["sticky"] for e in sent] == [True, False]
    assert sent[1]["topic"] == "memory"
    assert "провод оборван" in capsys.readouterr().err


def _drive_power(monkeypatch, modes):
    """Демонская дверь режима питания: мера — `read_low_power`, провод — `emit`."""
    import daemon
    seq = iter(modes)

    def measure():
        item = next(seq)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(daemon.machine_power, "read_low_power", measure)
    sent: list = []
    monkeypatch.setattr(daemon, "emit", sent.append)
    return daemon, stt_runtime.PowerNotice(), sent


def test_справка_энергосбережения_на_проводе_без_ошибки():
    """Справка — липкая, тема power, без error: запись цела (№783)."""
    up = stt_runtime.status_event(stt_runtime.power_layer(True))
    assert up["sticky"] is True and up["topic"] == "power" and up["error"] is False
    assert "Режим энергосбережения" in up["text"] and "Аккумулятор" in up["text"]
    assert "вдвое" not in up["text"]
    down = stt_runtime.status_event(stt_runtime.power_layer(False))
    assert down["sticky"] is False and down["topic"] == "power" and down["error"] is False


def test_режим_питания_шлётся_только_на_переходе(monkeypatch, capsys):
    """False → True → True → None → False → False → True.

    Обычная машина на старте ничего не шлёт (снятие без поднятого слоя —
    шум); None слой не трогает; строка журнала — на каждой смене режима.
    """
    modes = [False, True, True, None, False, False, True]
    daemon, notice, sent = _drive_power(monkeypatch, modes)
    for _ in modes:
        daemon._note_power(notice)
    err = capsys.readouterr().err
    assert [e["sticky"] for e in sent] == [True, False, True]
    assert {e["topic"] for e in sent} == {"power"}
    assert err.count("режим питания: энергосбережение") == 2
    assert err.count("режим питания: обычный") == 2


def test_сбой_чтения_режима_не_трогает_справку(monkeypatch, capsys):
    """Исключение меры: справка стоит, следующий False снимает её."""
    daemon, notice, sent = _drive_power(monkeypatch, [True, OSError("pmset пропал"), False])
    for _ in range(3):
        daemon._note_power(notice)
    assert [e["sticky"] for e in sent] == [True, False]
    assert "режим питания не прочитан" in capsys.readouterr().err


def test_недоставленная_справка_энергосбережения_повторяется(monkeypatch, capsys):
    """emit упал на постановке — следующий heartbeat в том же режиме шлёт снова."""
    import daemon
    sent = []
    left = {"n": 1}

    def emit(obj):
        if left["n"]:
            left["n"] -= 1
            raise RuntimeError("провод оборван")
        sent.append(obj)

    monkeypatch.setattr(daemon, "emit", emit)
    monkeypatch.setattr(daemon.machine_power, "read_low_power", lambda: True)
    notice = stt_runtime.PowerNotice()
    daemon._note_power(notice)
    daemon._note_power(notice)
    assert [e["sticky"] for e in sent] == [True]
    assert "провод оборван" in capsys.readouterr().err
