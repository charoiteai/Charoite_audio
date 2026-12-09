"""Machine-readable state for the post-meeting pipeline.

The daemon exits before the expensive rebuild and graph update finish. This
module stays dependency-free so the daemon and tests can publish progress
without importing audio, STT, or diarization stacks.
"""
from __future__ import annotations

import contextlib
from file_locks import fcntl
import json
import math
import os
import pathlib
import re
import sys
import tempfile
import threading
import time
from typing import Any, Callable
from charoite_paths import replace_file
import graphs
import live_sidecar
import meeting_stamp


SCHEMA_VERSION = 1
STATUS_DIR = "meeting-status"
STATUS_KEEP_DAYS = 14
# Замок рядом со статусами. Имя не кончается на .json: `_prune`, `_stored_key_for`
# и `unfinished` читают каталог шаблоном `*.json` и не должны принимать замок
# за документ встречи.
_STATUS_LOCK_NAME = "status.lock"
# flock на файле замка сериализует писателей документов: конфликт между
# открытыми описателями, поэтому и между процессами, и между потоками
# одного процесса. Повторный вход того же потока второй описатель не
# открывает — его держит _held_dirs, иначе LOCK_EX ждал бы сам себя.
# Чужой держатель: LOCK_NB и опрос до STATUS_LOCK_WAIT_S от первой
# попытки. Срок вышел — TimeoutError, документ не читается и не пишется.
# Исход встречи (ready, failed, no_speech) и доставленная ревизия так не
# теряются: `_update` с terminal=True пишет их без замка, см. там.
STATUS_LOCK_POLL_S = 0.05
STATUS_LOCK_WAIT_S = 10.0
_HELD = threading.local()


# Исход встречи в поле state: готово, ошибка, речи нет.
_OUTCOME_STATES = ("ready", "error", "empty")


def _held_dirs() -> set[str]:
    held = getattr(_HELD, "dirs", None)
    if held is None:
        held = set()
        _HELD.dirs = held
    return held


def _review_is_stale(data: object, now: float, stale_after: float) -> bool:
    rv = data.get("review") if isinstance(data, dict) else None
    if not isinstance(rv, dict) or rv.get("state") not in ("running", "retrying"):
        return False
    try:
        age = now - float(rv.get("updated_at", 0) or 0)
    except (TypeError, ValueError):
        age = float("inf")
    return age >= stale_after


def _review_doc(state: str, note: str, now: float,
                result: dict[str, int] | None = None) -> dict[str, Any]:
    """Поле `review` для записи этапа: итог (`result`) — только той попытки,
    что его пишет. Любая запись этапа без итога его снимает: «running» новой
    ревизии не показывает число прошлой, «failed» без перенесённого — тоже
    (№779, n779-out2: опоздавший воркер прежней стенограммы и правило «ноль не
    вытесняет» держали чужое число через два прогона). Через границу прогона
    итог несёт `processing()`: повтор без новой стенограммы ревизию не
    перезапускает, и итог остаётся верным. `at` — когда итог записан: по нему
    исход прогона узнаёт стенограмму, переписанную после ревизии."""
    doc: dict[str, Any] = {"state": state, "note": str(note)[:300], "updated_at": now}
    if result is not None:
        doc["result"] = {"touched": int(result.get("touched", 0)),
                         "applied": int(result.get("applied", 0)), "at": now}
    return doc


def _review_outlived(review: dict[str, Any], final: pathlib.Path) -> dict[str, Any]:
    """`review` без итога, если стенограмма переписана после него: прогон
    пересобрал её, а ревизия не перезапустилась (облако выключено) или ещё
    ждёт замка графа — число прежней стенограммы карточка выдала бы за итог
    этой (n779-out3, DS I1 = Haiku I1). Тот же признак, что `fresh` в
    graph_updater: стенограмма новее ревизии. Не прочиталась — итог остаётся."""
    result = review.get("result")
    if not isinstance(result, dict):
        return review
    try:
        newer = final.stat().st_mtime > float(result.get("at", 0) or 0)
    except (OSError, TypeError, ValueError):
        return review
    if not newer:
        return review
    return {k: v for k, v in review.items() if k != "result"}


def _names_of(path: pathlib.Path):
    """Признак имён по файлу, который уже найден.

    None — файл не прочитался. Для новой записи `ready` это «потерь не видно»
    (пайплайн не роняем). Для пересчёта уже готового статуса это «не трогать»:
    сбой чтения не должен снимать стоящий признак (№501)."""
    import transcript
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return transcript.read_names_pending(text)


def _required(path: pathlib.Path | None) -> pathlib.Path:
    if path is None:
        raise RuntimeError("запись статуса не создала документ")
    return path

# Сколько раз возвращаемся к упавшей встрече. Три попытки покрывают типовую
# причину — вставшую или занятую LLM, — а дальше дело в самой встрече, и
# бесконечный круг только жёг бы машину и путал статусы.
RETRY_LIMIT = 3

# Статус `processing`, который не обновлялся дольше этого, — брошенный: процесс
# умер, не дописав ни ready, ни error. Час выбран с запасом на честную работу:
# полная пересборка часовой встречи со всеми моделями укладывается в минуты.
STALE_PROCESSING = 3600
# Этап облачной ревизии без исхода дольше этого — воркер мёртв (№240):
# прогон до 30 мин, пауза повтора 10, второй прогон, замок графа — с запасом.
REVIEW_STALE = 3 * 3600
_STAMP_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}_\d{4})")
# Производные файлы конвейера. Список обязан совпадать со Swift-стороной
# (MeetingProcessingService.title) и rename_meeting.SUFFIXES: пропущенный
# хвост здесь = файл разбора в transcript_path и тема «… разбор» в списке
# (инцидент 04.08 — «_разбор» был свежее стенограммы и выигрывал по mtime).
_AUX_SUFFIXES = meeting_stamp.AUX_SUFFIXES   # один список на все стороны (аудит 30.08, luna)


def short_stamp(transcript: pathlib.Path) -> str:
    """Graph notes use the minute stamp even when live files include seconds."""
    match = _STAMP_RE.match(transcript.stem)
    return match.group(1) if match else transcript.stem


def _looks_main(path: pathlib.Path) -> bool:
    """Главная стенограмма начинается с «# Встреча <штамп>»; разбор, минутки и
    подсказки — нет. Читаем первые байты, кандидатов единицы."""
    return meeting_stamp.first_line(path).startswith("# Встреча ")


def find_final_transcript(original: pathlib.Path) -> pathlib.Path:
    """Return the transcript even if graph_updater renamed it to its title.

    Живой файл — ровно `original.resolve()`, без глоба: глоб только для
    мёртвого пути (выход 4 №699, DS C1).
    """
    if original.exists():
        return original.resolve()
    # Сначала посекундное имя («…125812_Тема»), потом минутное: вторая
    # встреча той же минуты носит тему при посекундном штампе, и минутный
    # глоб находил бы файл соседки (карточка №39).
    bare = meeting_stamp.stamp_of(original.stem) or short_stamp(original)
    # Порядок ярусов: настоящие кандидаты обоих штампов (посекундный →
    # минутный) важнее ЛЮБОГО спасения копий; спасение — тем же порядком.
    rescues: list[tuple[str, list[pathlib.Path]]] = []
    for stamp in dict.fromkeys((bare, short_stamp(original))):
        candidates, live_copies = [], []
        # Глоб «<минута>_*.md» требует «_» сразу после штампа, поэтому
        # посекундные имена соседок («…141505_Тема») в минутную итерацию не
        # попадают по построению — №39 держится самим глобом. А минутного
        # главного «<минута>_Тема» по каталогу не отличить от чужого
        # владельца минуты (см. note_is_ours: «нет своего файла — мы и есть
        # переименованный владелец»): выбран минутный финал — это полевой
        # кейс каждой обычной встречи (31.08), а конфликт «две встречи в
        # минуту, у нашей остался только `_live`» отдаёт минуту владельцу;
        # смешение статусов там ограничено claimed/None-механикой стора.
        for path in original.parent.glob(f"{stamp}_*.md"):
            # По ХВОСТУ имени, как meeting_stamp.stamp_of и rename_meeting: проверка
            # подстрокой вычёркивала главный файл встречи «План_разбора» (тема со
            # словом «разбор» внутри) и статус получал несуществующий путь
            # (аудит DeepSeek 16.08).
            suffix = path.stem[len(stamp):].lower()
            if suffix.endswith("_live"):
                live_copies.append(path)   # копия или тема на «live» — решаем ниже
                continue
            if any(suffix.endswith(aux) for aux in _AUX_SUFFIXES) and not _looks_main(path):
                # тема встречи может сама кончаться на «разбор»: производный файл
                # отличаем по содержимому, а не только по имени (хвост 20.08, DS)
                continue
            candidates.append(path)
        if candidates:
            return max(candidates, key=lambda path: path.stat().st_mtime).resolve()
        rescues.append((stamp, live_copies))
    # Спасение «_live» — только когда НИ ОДИН штамп не дал настоящего файла:
    # запись с секундами зовут по минуте («0845_Тема» при исходной «084531»),
    # и спасённая на посекундном шаге копия закрывала бы настоящий финал
    # минутного шага — статус цеплялся за «_live», финальный гейт не видел
    # заметку, готовая встреча падала в error (первая живая встреча 31.08).
    # Ярус важнее шага: озаглавленный «…_Демо_live» минутного шага важнее
    # «<штамп>_live»-остатка посекундного — иначе отцепленная копия голого
    # черновика (write_final до ретитла) обгоняла бы настоящего владельца
    # минуты, и этот резолвер расходился с live_sidecar.owner_of (DS r11 по #489)
    tiers = []
    for stamp, live_copies in rescues:
        if not live_copies:
            continue
        # «_live» — дословная копия главного файла с тем же началом: рядом с
        # настоящим главным её спасать по содержимому нельзя, даже если она
        # моложе (DS по #455). А без главного тема встречи может сама
        # кончаться на «live» («Демо live») — тогда судим по содержимому,
        # как остальных (DS r2). Копия узнаётся по имени источника, а не
        # по mtime: `<штамп>_live` — копия голого штампа, `X_live` при
        # живом `X` — копия `X`; иначе тронутая синком копия обгоняла бы
        # главный (DS r3)
        # источники копий — все файлы с этим штампом в каталоге: «<штамп>_live»
        # — копия голого файла, «X_live» при живом X — копия X (GLM r1: множество
        # из одних live-копий делало средний ярус пустым)
        stems = {path.stem for path in original.parent.glob(f"{stamp}*.md")}
        mains = [path for path in live_copies if _looks_main(path)]
        # Уровень 0 (primary) — главные обоих родов: не-«<штамп>_live» без
        # живого источника («…_Демо_live» при переименованном голом файле) и
        # ровно «<штамп>_live», чья шапка называет тему «live» (главный
        # прежних версий, luna 30.08); уровень 1 (no_source) — только
        # «<штамп>_live»-остатки без голого рядом; уровень 2 — остальное.
        # mtime решает только внутри уровня (DS r13 M1 по #489).
        # «<штамп>_live» с темой «live» в шапке — встреча прежних версий, а не
        # остаток копии: тот же признак, что у live_sidecar (DS r12 по #489 —
        # иначе ярус-мажорный порядок отдавал посекундную вторую встречу
        # владельцу минуты)
        primary = [path for path in mains
                   if (path.stem[len(stamp):].lower() != "_live"
                       or meeting_stamp.named_after_header(path.stem, meeting_stamp.first_line(path)))
                   and path.stem[:-len("_live")] not in stems]
        no_source = [path for path in mains if path.stem[:-len("_live")] not in stems]
        tiers.append((primary, no_source, mains))
    for level in range(3):
        for tier in tiers:
            if tier[level]:
                return max(tier[level], key=lambda path: path.stat().st_mtime).resolve()
    return original.resolve()


def find_meeting_note(
    cfg: dict[str, Any],
    transcript: pathlib.Path,
    *,
    newer_than: float | None = None,
) -> pathlib.Path | None:
    """Find the exact note created in the configured graph or a project graph."""
    override = graphs.env_override() is not None
    configured = graphs.graph_dir(cfg)
    if configured is None:
        return None
    # Ключ заметки — как его выбрал graph_updater по ТЕКУЩЕМУ имени файла:
    # минутный у владельца минуты, посекундный у второй встречи той же
    # минуты (meeting_stamp.graph_key, карточка №39).
    current = find_final_transcript(transcript)
    roots = [configured]
    # graph_updater may route a meeting to ``configured.parent/<project>``.
    if not override:
        try:
            roots.extend(path for path in configured.parent.iterdir() if path.is_dir())
        except OSError:
            pass
    seen: set[pathlib.Path] = set()
    for root in roots:
        try:
            resolved = root.resolve()
        except OSError:
            resolved = root
        if resolved in seen:
            continue
        seen.add(resolved)
        stamp = meeting_stamp.graph_key(current.parent, current.stem, root)
        note = root / "Встречи" / f"{stamp}.md"
        try:
            if note.is_file() and (newer_than is None or note.stat().st_mtime >= newer_than):
                return note.resolve()
        except OSError:
            continue
    return None


class MeetingStatusStore:
    """Atomically publish one small status document per meeting."""

    def __init__(self, root: pathlib.Path, *, now=time.time):
        self.root = pathlib.Path(root)
        self.directory = self.root / "logs" / STATUS_DIR
        self._now = now
        self._keys = {}   # путь стенограммы → ключ статуса, на жизнь процесса
        self._keyed_alive: set[str] = set()   # ключ посчитан при живом файле — см. `_key`

    def processing(self, transcript: pathlib.Path, stage: str,
                   part: int | None = None, parts: int | None = None) -> pathlib.Path:
        """Текущий этап; для длинной стенограммы — ещё и какая часть из скольких.

        «Обновляю граф» на встрече в двадцать тысяч знаков висит минутами и
        ничем не отличается от зависшего процесса. Номер части — единственное,
        что отличает работу от смерти, не заглядывая в логи.
        """
        transcript = pathlib.Path(transcript)

        def mutate(current: dict[str, Any]) -> dict[str, Any]:
            now = float(self._now())
            payload = {
                "schema_version": SCHEMA_VERSION,
                "meeting_id": transcript.stem,
                "state": "processing",
                "stage": stage,
                "started_at": current.get("started_at", now),
                "updated_at": now,
                "transcript_path": str(find_final_transcript(transcript)),
                # Повтор всегда проходит через processing. Обнулять здесь счётчик
                # значило бы никогда не дойти до предела: встреча, падающая по
                # своей причине, каталась бы по кругу вечно.
                "attempts": int(current.get("attempts", 0)),
            }
            if part and parts:
                payload["part"] = int(part)
                payload["parts"] = int(parts)
            # Этап ревизии новый прогон снимает (его «ok» не должен глушить
            # ревизию пересобранной встречи), итог — оставляет. Ревизию заново
            # запускает тот же предикат, что и раньше (`fresh` в graph_updater:
            # стенограмма новее файла ревизии), и её первая же запись этапа
            # («running») итог снимает; без перезапуска итог относится к той же
            # стенограмме (№779, n779-out2: снятие здесь теряло его навсегда).
            prev = current.get("review")
            if isinstance(prev, dict) and isinstance(prev.get("result"), dict):
                payload["review"] = {"result": prev["result"]}
            self._prune(now)
            return payload

        return _required(self._update(transcript, mutate))

    def ready(self, transcript: pathlib.Path, note: pathlib.Path | None,
              skipped: str | None = None) -> pathlib.Path:
        """Встреча разобрана. Полнота имён — отдельное поле, не аргумент.

        note=None — заметки нет и не будет: на лёгком профиле граф знаний
        выключен (`sufler.graph: false`), стенограмма и минутки собраны, а
        узлов никто не строил. Это готовность, а не ошибка: повторять
        конвейер незачем. Поле `note_path` в таком статусе отсутствует —
        читатели уже умеют его не находить (в приложении оно опционально).

        12.08 модель молчала на разборе имён, стенограмма ушла с «Собеседник
        1..5», и статус был неотличим от полностью удачного. Готовность и
        полнота — разные вещи: граф обновлён (значит ready, повторять весь
        конвейер незачем), но человеку есть что доделать. Признак читается
        из файла, который сейчас находит `find_final_transcript` (после
        переименования шагом графа исходного пути уже нет): потеря — поля
        `names_pending: true` и `names_reason` (`silent` или `rejected`);
        потери нет — ни одного из двух ключей. `names_pending` остаётся
        логическим: вышедшее приложение читает его как Bool?.

        `skipped` — код устранимого отказа пересборки
        (`rebuild_transcript.RebuildSkipped`): граф построен по живому
        черновику, финал не пересобран. Пишется ключом `rebuild_skipped`;
        диск ради него не читается — решение принял конвейер (№500).
        """
        transcript = pathlib.Path(transcript)
        note_path = str(pathlib.Path(note).resolve()) if note is not None else None

        def mutate(current: dict[str, Any]) -> dict[str, Any]:
            now = float(self._now())
            final = find_final_transcript(transcript)
            info = _names_of(final)
            payload = {
                "schema_version": SCHEMA_VERSION,
                "meeting_id": transcript.stem,
                "state": "ready",
                "stage": "complete",
                "started_at": current.get("started_at", now),
                "updated_at": now,
                "transcript_path": str(final),
            }
            if note_path is not None:
                payload["note_path"] = note_path
            # Поля появляются только когда есть что сказать: старые читатели
            # статуса (и приложение до обновления) видят прежний документ.
            # Файл не прочитался — ключей нет: готовый документ без признака,
            # пайплайн не падает. При pending читатель даёт silent или rejected.
            if info is not None and info.pending:
                payload["names_pending"] = True
                payload["names_reason"] = info.reason
            if skipped:
                payload["rebuild_skipped"] = str(skipped)
            # Этап ревизии переживает готовность: воркер запускается ДО ready()
            # конвейера и успевал записать «running» раньше, чем тот собрал
            # документ заново без поля (DS r1 I1, GLM r1 I1 по #546)
            if isinstance(current.get("review"), dict):
                review = _review_outlived(current["review"], final)
                if review:
                    payload["review"] = review
            return payload

        return _required(self._update(transcript, mutate, terminal=True))

    def refresh_names(self, transcript: pathlib.Path) -> pathlib.Path | None:
        """Пересчитать признак имён у уже готовой встречи. Статуса нет —
        ничего не заводим. Состояние не `ready` — документ не трогаем:
        запись `ready` поверх чужого `processing` вернула бы встречу
        в «готово» посреди обработки. Потеря есть — оба поля; потери нет —
        оба ключа снимаются, а не пишутся как false.
        """
        transcript = pathlib.Path(transcript)
        if not self.directory.is_dir() or not self._path(transcript).is_file():
            return None

        def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
            if current.get("state") != "ready":
                return None
            final = find_final_transcript(transcript)
            info = _names_of(final)
            if info is None:
                return None
            updated = dict(current)
            if info.pending:
                reason = info.reason
                if updated.get("names_pending") is True and updated.get("names_reason") == reason:
                    return None
                updated["names_pending"] = True
                updated["names_reason"] = reason
                return updated
            if "names_pending" not in updated and "names_reason" not in updated:
                return None
            updated.pop("names_pending", None)
            updated.pop("names_reason", None)
            return updated

        return self._update(transcript, mutate)

    def track(self, transcript: pathlib.Path) -> None:
        """Запомнить ключ статуса встречи, пока файл под исходным именем.

        Новый процесс (graph_updater) иначе считал ключ уже после наката темы,
        по новому имени: две мёртвые записи той же минуты давали минутный
        ключ, и `repath` писал путь в чужой документ, а свой оставлял мёртвым
        (выход 1 №699, DS I1 = Sonnet I1 = Haiku I1). Под исходным именем своя
        запись — с живым путём и выигрывает у мёртвых (`_stored_key_for`).
        """
        self._key(transcript)

    def repath(self, transcript: pathlib.Path, moved_to: pathlib.Path) -> pathlib.Path | None:
        """Перевести путь стенограммы идущей обработки на её новое имя.

        Накат темы переименовывает файл посреди шага графа, а следующая
        запись статуса — только `ready`: до неё приложение видело мёртвый
        путь, отвечало «стенограммы нет на диске» и не давало повтор (№699,
        встреча 12.10 — 55 минут). Только при `processing`: этап, части,
        `updated_at` и попытки не трогаем — это не новый шаг, а то же место
        под новым именем. Статуса нет или путь прежний — не пишем.
        `transcript` — исходное имя (ключ — см. `_key`), `moved_to` — то,
        что вернул переименователь, без угадывания глобом (Sonnet M1).
        Это не исход, поэтому обычная запись под замком: без замка она
        откатывала бы чужую запись того же окна (выход 2 №699, DS I2). Замок
        занят дольше срока — TimeoutError. Следующей записи того же писателя
        до `ready` может не быть (короткая встреча), поэтому повторяет
        вызывающий (`graph_updater._repath`); сравнение с прочитанным в самой
        двери записи — долг №615. Порядок проверок: `moved_to` не файл или
        каталога статусов нет — писать нечего, None без отказа (выход 7);
        путь не отмечен в `_keyed_alive` (см. `_key`) — LookupError, не
        молчаливый None: по новому имени ключ угадывался бы, и путь мог лечь
        в чужой документ (выход 5 №699, DS C1; №729), а вызывающий должен
        сказать об отказе в лог (выход 6, DS I1); документа нет — None;
        дальше под замком `_update`: статус не `processing` или путь уже
        новый — None без записи (выход 9, Haiku M1).
        """
        transcript, moved_to = pathlib.Path(transcript), pathlib.Path(moved_to)
        if not moved_to.is_file() or not self.directory.is_dir():
            return None             # писать нечего — и отказа нет (выход 7, Haiku I2 = DS M2)
        if str(transcript) not in self._keyed_alive:
            raise LookupError("ключ статуса не посчитан под исходным именем")
        if not self._path(transcript).is_file():
            return None
        final = str(moved_to.resolve())     # путь переименователя, без глоба (выход 3, DS M1)

        def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
            if current.get("state") != "processing" or current.get("transcript_path") == final:
                return None
            updated = dict(current)
            updated["transcript_path"] = final
            return updated

        return self._update(transcript, mutate)

    def review(self, transcript: pathlib.Path, state: str, note: str = "", *,
               result: dict[str, int] | None = None) -> pathlib.Path | None:
        """Этап облачной ревизии — поле `review` поверх статуса, state и stage
        не трогаем: ревизия идёт отдельным воркером ПОСЛЕ «готово», и
        приложение показывало «готово» при идущей, повторяемой или упавшей
        ревизии (№240). `state` — running | retrying | ok | failed, `note` —
        последняя строка её лога. Статуса ещё нет (воркер запущен руками до
        разбора) — не заводим: запись без stage читалась бы как битая.
        `updated_at` самого статуса не сдвигается — по нему судят
        `unfinished` и `busy`, а ревизия не обработка. Документа ещё нет —
        не заводим ни его, ни каталог, ни файл замка. `result` —
        `{touched, applied}` по вердикту сверки, его читает карточка встречи
        (№779); не передан — этап остаётся без итога: итог принадлежит
        попытке, которая его пишет (`_review_doc`)."""
        transcript = pathlib.Path(transcript)
        if not self.directory.is_dir() or not self._path(transcript).is_file():
            return None

        def mutate(current: dict[str, Any]) -> dict[str, Any] | None:
            if not current:
                return None
            # «ok» терминален для чужих неудач: воркер, ушедший на чтение и упавший
            # на CLI, писал «failed»/«retrying» поверх «ok» соседа и стирал
            # доказательство доставки — вторая попытка шла платным прогоном поверх
            # доставленной ревизии (DS r1 Critical по #556). Проверка здесь, в той же
            # read-modify-write, а не отдельным чтением у вызывающего: между двумя
            # чтениями сосед успевал записать «ok» (GLM r2 по #556). «running» поверх
            # «ok» разрешён — осознанный повтор обработки.
            prev = current.get("review")
            if state in ("failed", "retrying") and isinstance(prev, dict) and prev.get("state") == "ok":
                return None
            updated = dict(current)
            updated["review"] = _review_doc(state, note, float(self._now()), result)
            return updated

        # «ok» — доставка, как исход встречи: потерянная, она оставила бы
        # «running», и повтор погнал бы второй платный прогон (DS I1 по #501)
        return self._update(transcript, mutate, terminal=state == "ok")

    def review_state(self, transcript: pathlib.Path) -> str | None:
        """Состояние этапа ревизии («running», «retrying», «ok», «failed») или
        None — статуса или этапа нет. Читает воркер ревизии: по «ok» соседа
        он отличает доставленную ревизию от файла, опубликованного воркером,
        убитым до доставки (критика DS по #550)."""
        rv = self._read(pathlib.Path(transcript)).get("review")
        state = rv.get("state") if isinstance(rv, dict) else None
        return str(state) if state else None

    def expire_reviews(self, *, stale_after: float = REVIEW_STALE) -> list[pathlib.Path]:
        """Этап `running`/`retrying`, который никто не закрыл, — в `failed`:
        воркер убит в паузе повтора или на живом гейте, и поле иначе висело
        бы в статусе навсегда (DS r1 I2, GLM r1 I3 по #546). Порог — дольше
        худшего честного пути (прогон 30 мин + пауза 10 + второй прогон
        + замок); живой воркер потом перепишет поле своим исходом.
        Возвращает переписанные файлы; зовётся из unfinished(). Весь проход
        под одним замком каталога: читается и пишется тот же файл. Замок не
        взят за срок — пустой список, документы не тронуты, и unfinished()
        идёт дальше без замка."""
        now = float(self._now())
        out: list[pathlib.Path] = []
        if not self.directory.is_dir():
            return out
        try:
            with self._locked():
                for path in sorted(self.directory.glob("*.json")):
                    try:
                        data = json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, ValueError):
                        continue
                    if not _review_is_stale(data, now, stale_after):
                        continue
                    data["review"] = _review_doc(
                        "failed", "воркер ревизии не завершил работу (этап устарел)", now)
                    try:
                        self._write_path(path, data)
                    except OSError:
                        continue
                    out.append(path)
        except (TimeoutError, OSError):
            # Уборка побочная: и занятый замок, и сбой его файла (каталог
            # без прав, диск) не роняют unfinished() и его вызывающих.
            # Уже переписанные файлы остаются в ответе.
            return out
        return out

    def failed(self, transcript: pathlib.Path, error: object) -> pathlib.Path:
        transcript = pathlib.Path(transcript)

        def mutate(current: dict[str, Any]) -> dict[str, Any]:
            now = float(self._now())
            payload = {
                "schema_version": SCHEMA_VERSION,
                "meeting_id": transcript.stem,
                "state": "error",
                "stage": "failed",
                "started_at": current.get("started_at", now),
                "updated_at": now,
                "transcript_path": str(find_final_transcript(transcript)),
                "error": str(error)[:2000],
                # Счётчик живёт в статусе, а не в памяти процесса: тот, кто будет
                # повторять, — уже другой процесс, запущенный после следующей встречи.
                "attempts": int(current.get("attempts", 0)) + 1,
            }
            if isinstance(current.get("review"), dict):
                review = _review_outlived(current["review"], pathlib.Path(payload["transcript_path"]))
                if review:
                    payload["review"] = review
            return payload

        return _required(self._update(transcript, mutate, terminal=True))

    def unfinished(self, *, stale_after: float = STALE_PROCESSING,
                   limit: int = RETRY_LIMIT) -> list[dict[str, Any]]:
        """Встречи, которые не доехали до готовности, — свежие первыми.

        03.08 разбор упал на вставшей LLM в 10:33, и встреча пролежала
        необработанной до вечера: повторять её было некому. Со стороны это
        читается как «программа перестала раскладывать встречи по папкам» —
        худший вид поломки, молчаливый.

        Берём два случая: явную ошибку и брошенный `processing` — процесс,
        который умер, не дописав ни ready, ни error (SIGKILL, перезагрузка,
        закрытая крышка).
        """
        self.expire_reviews()
        now = float(self._now())
        out: list[dict[str, Any]] = []
        # Одна встреча — один голос. Записи группируются по файлу, куда сегодня
        # ведёт их transcript_path: записи с мёртвым путём уступают живым (мёртвый
        # «error» соседки той же минуты не роняет и не угоняет чужой повтор), а
        # оставшиеся дедуплицируются по ключу — свежая перевешивает (DS r1 #456).
        by_file: dict[pathlib.Path, list[tuple[bool, float, str, dict[str, Any]]]] = {}
        for path in sorted(self.directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict):
                continue
            tp = str(data.get("transcript_path") or "")
            if not tp:
                continue
            raw = pathlib.Path(tp)
            current = find_final_transcript(raw)
            if not current.is_file():
                continue              # стенограмму удалили — повторять нечего
            key = str(data.get("key") or "") or self._key(raw)
            try:
                upd = float(data.get("updated_at", 0) or 0)
                attempts = int(data.get("attempts", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                continue              # повреждённая запись не должна ронять весь подбор (luna r1)
            if not math.isfinite(upd):
                continue              # json принимает Infinity/NaN, а сравнения с ними врут (luna r3)
            data = {**data, "attempts": attempts}
            by_file.setdefault(current, []).append((raw.is_file(), upd, key, data))
        latest: dict[str, tuple[float, pathlib.Path, dict[str, Any]]] = {}
        for current, group in by_file.items():
            alive = [g for g in group if g[0]]
            # Только мёртвые пути на файл: это либо своё окно между retitle и
            # следующей записью, либо соседка, удалённая руками мимо forget, чей
            # путь резолвится на чужой файл. По именам их не различить (DS r2);
            # выбрано первое — автоповтор дороже, чем один лишний прогон в
            # экзотике ручного удаления (копия до пересборки лежит в .prev).
            for _, upd, key, data in (alive or [max(group, key=lambda g: g[1])]):
                if key not in latest or upd > latest[key][0]:
                    latest[key] = (upd, current, data)
        for _, current, data in latest.values():
            # ready — сделано; empty — сделано и повторять нечего: тишину
            # можно разбирать хоть трижды, речи в ней не появится.
            if data.get("state") in ("ready", "empty"):
                continue
            if int(data.get("attempts", 0)) >= limit:
                continue
            if data.get("state") == "processing":
                if now - float(data.get("updated_at", 0)) < stale_after:
                    continue          # идёт прямо сейчас — не мешаем
            elif data.get("state") != "error":
                continue
            # путь — текущий: после retitle старый мёртв, а повтору нужен файл
            out.append({**data, "transcript_path": str(current)})
        return sorted(out, key=lambda d: float(d.get("updated_at", 0)), reverse=True)

    def busy(self, *, stale_after: float = STALE_PROCESSING) -> list[str]:
        """Встречи, которые обрабатываются прямо сейчас.

        Нужно ночному циклу: 12.08 он совпал с разбором встречи, и на 64 ГБ
        одновременно не поместились транскрипция, ревизия ядер и досье.
        Локальный сервер начал выгружать и грузить модели по кругу — 41 раз
        за прогон, — запросы стали висеть минутами, а потом он лёг совсем:
        258 тем ушли без разбора.

        Брошенный `processing` (процесс умер, не дописав итог) занятостью не
        считается — иначе одна мёртвая запись отменяла бы ночи навсегда.
        """
        now = float(self._now())
        out: list[str] = []
        for path in sorted(self.directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("state") != "processing":
                continue
            try:
                upd = float(data.get("updated_at", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                continue              # повреждённая запись — не занятость (GLM r2)
            if not math.isfinite(upd) or now - upd >= stale_after:
                continue
            out.append(str(data.get("stage") or path.stem))
        return out

    def typical_duration(self, *, minimum_samples: int = 3) -> float | None:
        """Сколько обычно занимает обработка — по прошлым встречам, в секундах.

        Приложение обещало «~2-4 минуты» константой, а живые встречи считались
        по пять и по тридцать минут: обещание расходилось с правдой в разы, и
        человек шёл искать поломку там, где всё шло нормально. Длительность
        прошлых обработок уже лежит в статусах — её достаточно, чтобы говорить
        правду и подстраиваться под машину.

        Медиана, а не среднее: одна встреча со вставшей LLM тянула тридцать
        минут и в среднем перевесила бы десяток нормальных. Пока готовых
        встреч мало, честнее не обещать ничего.
        """
        spans: list[float] = []
        for path in self.directory.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(data, dict) or data.get("state") != "ready":
                continue
            # Пересборка не завершилась — прогон короче обычного, обещание
            # по нему врало бы вниз (№500).
            if data.get("rebuild_skipped"):
                continue
            raw_start, raw_end = data.get("started_at"), data.get("updated_at")
            if isinstance(raw_start, bool) or isinstance(raw_end, bool):
                continue
            try:
                start, end = float(raw_start), float(raw_end)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(start) or not math.isfinite(end):
                continue
            span = end - start
            if span > 0:
                spans.append(span)
        if len(spans) < minimum_samples:
            return None
        spans.sort()
        mid = len(spans) // 2
        return spans[mid] if len(spans) % 2 else (spans[mid - 1] + spans[mid]) / 2

    def no_speech(self, transcript: pathlib.Path) -> pathlib.Path:
        """Запись есть, речи в ней нет.

        Отдельное состояние, а не ошибка: 03.08 сорокасекундная запись с
        одной тишиной получила «ошибку обработки» — и человек искал поломку
        там, где её не было, а конвейер собирался повторять разбор тишины.
        """
        transcript = pathlib.Path(transcript)

        def mutate(current: dict[str, Any]) -> dict[str, Any]:
            now = float(self._now())
            return {
                "schema_version": SCHEMA_VERSION,
                "meeting_id": transcript.stem,
                "state": "empty",
                "stage": "no_speech",
                "started_at": current.get("started_at", now),
                "updated_at": now,
                "transcript_path": str(find_final_transcript(transcript)),
                "attempts": int(current.get("attempts", 0)),
            }

        return _required(self._update(transcript, mutate, terminal=True))

    def has_transcript(self, transcript: pathlib.Path) -> bool:
        return find_final_transcript(pathlib.Path(transcript)).is_file()

    def _key(self, transcript: pathlib.Path) -> str:
        """Ключ файла статуса — штамп ИСХОДНОГО файла встречи, один на всю жизнь.

        graph_updater переименовывает стенограмму посреди прогона (retitle),
        а падение после этого писало «error» под старым стемом и указывало на
        новый файл: повтор шёл под новым ключом, старый json оставался
        «error» навсегда — и каждая тихая итерация заново пересобирала встречу
        из записей, затирая стенограмму (аудит 30.08, GLM Critical 2).

        Ключ считается один раз и запоминается: в процессе — по пути, на
        диске — полем `key` в самом статусе. Новый процесс (graph_updater,
        повтор по титулованному пути) находит запись той же встречи по тому,
        куда сегодня резолвится её `transcript_path`, и берёт ключ оттуда;
        записи с мёртвым путём уступают живым — мёртвый статус соседки той
        же минуты не угоняет чужой ключ (DS r1 по #456). Живой записи нет, а
        посекундный штамп встречи известен (`live_sidecar.meeting_key`: имя
        или `stamp` сайдкара после наката темы) — ключ он: повтор по
        титульному имени иначе получал минуту и писал в чужой документ
        (выход 2 №699, DS C1 = Sonnet I1 = Haiku I1). Ни `graph_key`, ни
        владения минутой здесь нет: имя статуса не обязано совпадать с именем
        заметки графа, ему достаточно быть неизменным.

        Путь попадает в `_keyed_alive`, только если ПЕРВЫЙ расчёт ключа по
        нему пришёлся на живой файл (`track`, `processing`, `ready` — любой
        вызов). Первый расчёт по мёртвому имени кэшируется без отметки, и
        путь не отмечается и потом, даже если файл под этим именем вернётся;
        `repath` по нему не пишет (выходы 6–8 №699).
        """
        transcript = pathlib.Path(transcript)
        tp = str(transcript)
        cached = self._keys.get(tp)
        if cached:
            return cached
        current = find_final_transcript(transcript)
        own = current if current.exists() else transcript
        exact = live_sidecar.meeting_key(own)
        key = self._stored_key_for(current, exact) or exact or own.stem
        key = re.sub(r"[^\w.-]+", "_", key)
        self._keys[tp] = key
        if transcript.exists():
            self._keyed_alive.add(tp)
        return key

    def _stored_key_for(self, current: pathlib.Path, exact: str | None = None) -> str | None:
        """Ключ уже существующей записи, чей transcript_path ведёт к этому файлу.

        `exact` — штамп встречи по `live_sidecar.meeting_key`; посекундный
        берёт верх над записями, у которых путь мёртвый.
        """
        best: tuple[int, float, int, str] | None = None
        candidates = 0
        for path in self.directory.glob("*.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            key = data.get("key") if isinstance(data, dict) else None
            tp = str(data.get("transcript_path") or "") if isinstance(data, dict) else ""
            if not key or not tp:
                continue
            raw = pathlib.Path(tp)
            if find_final_transcript(raw) != current:
                continue
            candidates += 1
            # живой путь → свежесть → запись, названная своим ключом (первичная)
            try:
                upd = float(data.get("updated_at", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                upd = 0.0
            if not math.isfinite(upd):
                upd = 0.0
            rank = (1 if raw.is_file() else 0, upd, 1 if path.stem == str(key) else 0, str(key))
            if best is None or rank[:3] > best[:3]:
                best = rank
        if best is None:
            return None
        if best[0] == 0 and exact and meeting_stamp.minute_of(exact) != exact:
            # точный ключ встречи (секунды или суффикс коллизии) — её собственный
            return exact
        if best[0] == 0 and candidates > 1:
            # только мёртвые пути и их несколько: свежесть — не признак владения,
            # соседка той же минуты угнала бы ключ и meeting_id (GLM r2) —
            # не гадаем, дальше — минутный `exact` или стем текущего файла;
            # встреча без `stamp` с одной мёртвой записью соседки — №729
            return None
        return best[3]

    def _path(self, transcript: pathlib.Path) -> pathlib.Path:
        return self.directory / f"{self._key(transcript)}.json"

    def read_status(self, transcript: pathlib.Path) -> dict[str, Any]:
        """Прочитать текущий JSON-статус встречи (или пустой словарь, если файла нет)."""
        return self._read(transcript)

    def _read(self, transcript: pathlib.Path) -> dict[str, Any]:
        try:
            data = json.loads(self._path(transcript).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _update(self, transcript: pathlib.Path,
                mutate: Callable[[dict[str, Any]], dict[str, Any] | None], *,
                terminal: bool = False) -> pathlib.Path | None:
        """Дверь записи для писателей конвейера: замок, чтение, mutate, запись.

        Два режима. Обычная запись (этап, ревизия в работе, пересчёт имён)
        замок обязана взять: занят дольше срока — TimeoutError, файл замка
        не годится — его OSError; запись пропускается, следующая запись
        того же писателя обычно придёт; у `repath` её может не быть, и
        повторяет вызывающий. `terminal=True` — исход встречи
        (ready, failed, no_speech) и доставленная ревизия (`review` «ok»):
        он обязан лечь. Иначе документ остаётся в `processing`, приложение
        через полчаса рисует ошибку, `unfinished()` через час заново гонит
        STT готовой встречи, а недоставленная по статусу ревизия — второй
        платный прогон. На базе эти записи шли без замка и ложились всегда.
        Поэтому, только если замок не взят за срок или не берётся вовсе
        (приём `file_locks.graph_lock`), такая запись идёт один раз без
        него: та же атомарная `_write_path`, читатели видят старый или
        новый документ целиком. Записано без замка — строка в stderr.
        Чтобы держатель замка не вернул такой исход назад, `_apply`
        перечитывает документ перед записью (см. там).

        Переименование и забывание встречи пока пишут мимо
        (`scripts/rename_meeting.py` переписывает `transcript_path`,
        `scripts/forget_meeting.py` удаляет документы); их перенос в стор
        вне этой задачи. `mutate` возвращает None — документ не пишем
        (ревизии нечего менять, пересчёт имён не про эту встречу). Внутри
        mutate нет ожидания пересборки и сети: только чтение стенограммы
        и сборка словаря. Повторный _update в том же потоке замок не берёт
        второй раз.
        """
        transcript = pathlib.Path(transcript)
        with self._locked(best_effort=terminal) as missed:
            written = self._apply(transcript, mutate)
        if missed is not None and written is not None:
            print(f"статус встречи: {missed}; исход записан без замка", file=sys.stderr)
        return written

    @contextlib.contextmanager
    def _locked(self, *, best_effort: bool = False):
        """Общий замок каталога статусов. Даёт None, если замок взят.

        flock сериализует писателей между процессами и между потоками:
        конфликт идёт по открытым описателям файла замка. Повторный вход
        того же потока проходит без второго flock, через `_held_dirs` —
        новый описатель ждал бы уже взятый этим потоком. Иначе опрос
        `LOCK_NB` каждые `STATUS_LOCK_POLL_S` до `STATUS_LOCK_WAIT_S`
        с первой попытки (`time.monotonic`). Срок вышел — `TimeoutError`,
        в тексте имя файла замка и срок; каталог или файл замка не
        открылся, flock отказал не занятостью (ENOLCK) — их `OSError`.
        Документ при этом не читается и не пишется. `best_effort=True` —
        как `file_locks.graph_lock`: «занято» и «замок не годен» не авария,
        вместо исключения тело идёт без замка, а контекст даёт строку
        причины. Описатель закрывается при любом исходе.
        """
        try:
            key = str(self.directory.resolve())
        except OSError:
            key = str(self.directory)
        if key in _held_dirs():
            yield None
            return
        lock_path = self.directory / _STATUS_LOCK_NAME
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
        except OSError as e:
            if not best_effort:
                raise
            yield f"замок {lock_path} не открыт ({e})"
            return
        missed = None
        try:
            deadline = time.monotonic() + STATUS_LOCK_WAIT_S
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        error = TimeoutError(
                            f"замок {lock_path} не взят за {STATUS_LOCK_WAIT_S} с")
                        if not best_effort:
                            raise error from None
                        missed = str(error)
                        break
                    time.sleep(STATUS_LOCK_POLL_S)
                except OSError as e:       # ENOLCK и прочее — не «занято»
                    if not best_effort:
                        raise
                    missed = f"замок {lock_path} не взят ({e})"
                    break
            if missed is not None:
                yield missed
                return
            _held_dirs().add(key)
            try:
                yield None
            finally:
                _held_dirs().discard(key)
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass   # os.close ниже всё равно снимает flock
        finally:
            os.close(fd)

    def _apply(self, transcript: pathlib.Path,
               mutate: Callable[[dict[str, Any]], dict[str, Any] | None]) -> pathlib.Path | None:
        """Чтение, mutate, запись. Перед записью документ перечитывается.

        Под замком документ меняет только исход встречи, записанный без
        замка (`_update`, terminal). Изменился с нашего чтения и это исход —
        mutate ещё раз по нему, в той же read-modify-write, как «ok» у
        `review`: ревизия и пересчёт имён ложатся поверх исхода, а этап
        (`processing`) исход назад не возвращает. Документ не менялся —
        гейта нет: осознанная пересборка готовой встречи пишет
        `processing` поверх `ready`, как раньше.
        """
        current = self._read(transcript)
        updated = mutate(current)
        if updated is None:
            return None
        landed = self._read(transcript)
        outcome = landed.get("state")
        if landed != current and outcome in _OUTCOME_STATES:
            updated = mutate(landed)
            if updated is None:
                return None
            if updated.get("state") not in _OUTCOME_STATES and updated.get("state") != outcome:
                return self._path(transcript)
        return self._write(transcript, updated)

    def _write(self, transcript: pathlib.Path, payload: dict[str, Any]) -> pathlib.Path:
        """Запись без замка: зовётся только из `_apply`, уже под `_locked`.

        Второй flock на новом описателе ждал бы держателя в этом же процессе,
        поэтому замок здесь не берётся.
        """
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self._path(transcript)
        # meeting_id не меняется за жизнь встречи: приложение принимает итог
        # повтора только при точном совпадении id, а retitle посреди прогона
        # давал бы новый стем (luna r1 по #456). Тема для карточки берётся из
        # transcript_path, не из id.
        previous = self._read(transcript).get("meeting_id")
        payload = {**payload, "key": self._key(transcript),
                   "meeting_id": previous or payload.get("meeting_id")}
        self._write_path(target, payload)
        return target

    def _write_path(self, target: pathlib.Path, payload: dict[str, Any]) -> None:
        """Атомарная запись документа статуса по готовому пути (ключ и
        meeting_id уже в payload): tmp → fsync → replace."""
        fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=self.directory)
        tmp = pathlib.Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            replace_file(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)

    def _prune(self, now: float) -> None:
        if not self.directory.is_dir():
            return
        cutoff = now - STATUS_KEEP_DAYS * 86400
        for path in self.directory.glob("*.json"):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
            except FileNotFoundError:
                continue
