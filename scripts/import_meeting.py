#!/usr/bin/env python3
"""Импорт записанной встречи одним действием: файл → полный архив + граф.

Входы:
  аудио  .m4a .wav .mp3 .aif  — транскрибация GigaAM (src/transcribe_file)
  текст  .txt .md             — готовая расшифровка как есть
  сабы   .vtt .srt            — экспорт Zoom/Teams: таймкоды и ИМЕНА
                                спикеров сохраняются — диаризация не нужна

Дальше единый хвост конвейера: минутки+разбор+тезисы (retro_fill,
идемпотентно), обновление графа (graph_updater), раскладка в архив
встреч. Дата встречи — из самой записи (метаданные контейнера или штамп
в имени с телефона, src/media_meta), иначе из mtime файла; точнее —
--date/--time.

    CHAROITE_ROOT="$PWD" .venv/bin/python scripts/import_meeting.py запись.m4a --date 2026-07-15
    CHAROITE_ROOT="$PWD" .venv/bin/python scripts/import_meeting.py zoom.vtt --title "Планёрка"
    CHAROITE_ROOT="$PWD" .venv/bin/python scripts/import_meeting.py --scan -- ~/Charoite_inbox
    CHAROITE_ROOT="$PWD" .venv/bin/python scripts/import_meeting.py --prune -- ~/Charoite_inbox

Папка импорта (--scan): успешные файлы переезжают в done/ с сайдкаром
`.<имя>.imported.json` (когда импортирован, во что превратился, когда
удалить); сбойные остаются в корне с меткой `.<имя>.import-error` и больше
не пересканируются, пока метку не снимут (--retry-failed или кнопка
«Повторить» во вкладке «Внешняя запись»). Копия в done/ и аудио-«Исходник»
в архиве встречи удаляются через `audio.import_keep_days` (по умолчанию 2)
после импорта — --prune делает это отдельно, --scan — в конце каждого
прохода.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import os
import pathlib
import re
import signal
import subprocess
import sys
import time

# Код и данные — разные корни: CHAROITE_ROOT переносит ДАННЫЕ, а `src/`
# всегда лежит рядом с этим файлом. См. src/charoite_paths.py. Вставка —
# только чтобы импортировать сам канон.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))
import graphs  # noqa: E402
import meeting_stamp  # noqa: E402
import once  # noqa: E402
import deps  # noqa: E402
from charoite_paths import code_root, resolve_root  # noqa: E402

CODE = code_root(__file__)


def _root() -> pathlib.Path:
    """Resolve the data root at call time: configuration may change after import."""
    return resolve_root(__file__)


deps.explain_missing()      # запущено не из .venv — скажем рецепт, а не трейсбек

# ПОСЛЕ хука: config_loader тянет yaml, а рецепт вместо трейсбека обязан
# успеть встать до первого стороннего импорта (круг-1 по #418, DS+GLM+Codex).
from config_loader import load_user_or_example  # noqa: E402

import charoite_paths  # noqa: E402
from charoite_graph import safe_write  # noqa: E402
import media_meta  # noqa: E402
import voice_memos_bridge  # noqa: E402
import channel_trace  # noqa: E402
import live_sidecar  # noqa: E402
import privacy  # noqa: E402
import transcript_origin  # noqa: E402
from meeting_processing import STALE_PROCESSING, MeetingStatusStore, find_meeting_note  # noqa: E402
from exit_codes import EXIT_NO_GRAPH, EXIT_NO_SPEECH  # noqa: E402

AUDIO = {".m4a", ".wav", ".mp3", ".aif", ".aiff", ".caf"}
TEXT = {".txt", ".md"}
SUBS = {".vtt", ".srt"}


# Размеры, которыми потоковые писатели (ffmpeg в pipe, часть диктофонов)
# помечают «длину не знаю»: ноль и «все единицы».
RIFF_SIZE_UNKNOWN = {0, 0xFFFFFFFF}
# WAV без честного размера в заголовке готов, когда его перестали писать:
# столько секунд РАЗМЕР файла должен стоять на месте (аудит 16.08, п.4).
# Не mtime: провайдер синка трогает mtime без записи (файл завис бы
# навсегда), часы устройства впереди (то же), старый mtime сохранён при
# ещё идущем копировании (импорт половины) — круг-1 по PR #377, три головы.
# Память между сканами — скрытый сайдкар рядом с файлом.
WAV_SETTLE_SECONDS = 30

# Сколько дней копия исходника живёт в done/ после успешного импорта — и
# столько же аудио-«Исходник» в папке встречи. Срок отдельный от
# record_keep_days: внешняя запись (диктофон телефона, чужая запись звонка)
# приходит готовой, пересобирать её из done/ незачем, а держать вечно —
# нарушение обещания PRIVACY (карточка №166, 05.09).
IMPORT_KEEP_DAYS_DEFAULT = 2
# Потолок срока копии: ~100 тысяч лет — «хранить практически вечно», а в
# секундах (JSON сайдкара) число конечное. Огромный срок — не повод удалить
# через два дня (круг 4 по #809: на main 1e308 дней хранило копию бессрочно).
IMPORT_KEEP_DAYS_CEILING = 36_500_000.0
ERROR_MARKER_SUFFIX = ".import-error"
IMPORTED_SIDECAR_SUFFIX = ".imported.json"


def _seen_marker(path: pathlib.Path) -> pathlib.Path:
    return path.with_name(f".{path.name}.import-seen")


def _size_settled(path: pathlib.Path, size: int) -> bool:
    """Размер не менялся WAV_SETTLE_SECONDS с момента, когда его впервые
    увидели таким. Первое наблюдение (или рост) пишет сайдкар и отвечает
    «ещё нет»; следующий скан сравнивает."""
    marker = _seen_marker(path)
    now = time.time()
    try:
        prev_size, prev_t = marker.read_text(encoding="ascii").split()
        if int(prev_size) == size:
            return now - float(prev_t) >= WAV_SETTLE_SECONDS
    except (OSError, ValueError):
        pass
    try:
        # 0600 явно, не по umask: папка импорта — у человека, не у демона
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="ascii") as f:
            f.write(f"{size} {now:.0f}\n")
    except OSError:
        pass
    return False


def forget_seen_marker(path: pathlib.Path) -> None:
    """Файл импортирован или исчез — сайдкар больше не нужен."""
    try:
        _seen_marker(path).unlink()
    except OSError:
        pass


def error_marker(path: pathlib.Path) -> pathlib.Path:
    """Метка сбойного импорта рядом с файлом.

    Без неё сканер заново гонял STT по тому же файлу каждые две минуты,
    пока человек не уберёт его руками, а во вкладке не было чем отличить
    «ждёт» от «не вышло» (№166). Снимается --retry-failed или кнопкой
    «Повторить»; сам файл остаётся на месте — при ошибке ничего не удаляем.
    """
    return path.with_name(f".{path.name}{ERROR_MARKER_SUFFIX}")


def imported_sidecar(done_file: pathlib.Path) -> pathlib.Path:
    """Память о том, КОГДА файл импортирован и во что превратился.

    mtime у перенесённого файла — время записи (оно же штамп встречи), а
    ретеншну нужен момент импорта: по mtime вчерашняя запись, импортированная
    сегодня, улетела бы сразу.
    """
    return done_file.with_name(f".{done_file.name}{IMPORTED_SIDECAR_SUFFIX}")


def phone_manifest(audio: pathlib.Path) -> pathlib.Path:
    """Манифест остановки записи с телефона (№200): `<аудио>.json` рядом —
    имя задаёт компаньон (`Inbox.sidecar(for:)`), здесь только читаем. Едет
    в done/ и умирает в ретеншне ПАРОЙ с аудио: оставшись в синкаемой папке,
    он достался бы следующему файлу с тем же именем (Important DS и GLM
    входного круга)."""
    return audio.with_name(audio.name + channel_trace.MANIFEST_SUFFIX)


def manifest_owner(path: pathlib.Path) -> pathlib.Path | None:
    """Аудио, которому принадлежит манифест; None — это не манифест (скрытые
    сайдкары импорта тоже кончаются на .json)."""
    if path.suffix != channel_trace.MANIFEST_SUFFIX or path.name.startswith("."):
        return None
    owner = path.with_name(path.name[:-len(channel_trace.MANIFEST_SUFFIX)])
    return owner if owner.suffix.lower() in AUDIO else None


def _write_json(path: pathlib.Path, data: dict) -> None:
    safe_write.write_text(path, json.dumps(data, ensure_ascii=False, indent=1) + "\n")


def _read_json(path: pathlib.Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _report(path: str | None, data: dict) -> None:
    """Итог одного импорта для сканера (--result-json): штамп, стенограмма,
    копия исходника в архиве. Сканер кладёт это в сайдкар done/."""
    if path:
        _write_json(pathlib.Path(path), data)


def phone_event_for(src: pathlib.Path) -> dict | None:
    """Событие следа из манифеста рядом с исходником; None — манифеста нет,
    он мусор или стоп ручной."""
    manifest = _read_json(phone_manifest(src))
    return channel_trace.phone_event(manifest) if manifest is not None else None


def note_phone_stop(src: pathlib.Path, tpath: pathlib.Path) -> dict | None:
    """Причина и момент остановки записи с телефона — событием следа канала в
    сайдкар стенограммы (`channel_events`, JSON-строкой — контракт читателя
    `channel_trace.events_of`; слияние с событиями канала, не затирание). Строка
    итога в хвост «Ко-мышления» — через единственного писателя хвоста
    `channel_trace.sync_tail` (гейт expect: пересборка пишет тот же файл из
    другого процесса — Important DS и GLM круга 2). Формулировки здесь нет:
    конвертация — `channel_trace.phone_event`, слова — там же. Идемпотентно:
    событие телефона уже в сайдкаре — ничего не пишем. Возвращает событие,
    только если оно лежит в сайдкаре (Minor DS круга 2: возврат = «записано»)."""
    ev = phone_event_for(src)
    if ev is None:
        if phone_manifest(src).exists():
            print("манифест записи с телефона: остановка вручную или битый манифест — следа не нужно")
        return None
    existing = channel_trace.events_of(tpath)
    if not any(e.get("kind") == channel_trace.KIND_STOPPED for e in existing):
        if not live_sidecar.remember(tpath, channel_trace.SIDECAR_KEY,
                                     json.dumps([*existing, ev], ensure_ascii=False)):
            print("⚠️ причина остановки записи с телефона не записана: сайдкар стенограммы неоднозначен")
            return None
    channel_trace.sync_tail(tpath, log=print)
    print(f"запись с телефона: {channel_trace.render_phone(ev)}")
    return ev


def note_origin(src: pathlib.Path, tpath: pathlib.Path, kind: str) -> None:
    """«Откуда запись» (№262) — ключом `transcript_origin` в сайдкар стенограммы
    НОВОЙ встречи. Зовётся один раз, в общем хвосте трёх веток, где стенограмма
    уже названа: обещание — «импорт дошёл до хвоста». Повтор сюда не приходит
    (там стенограмма старой встречи), родитель-сканер — тоже (своей
    стенограммы у него нет). Отказ — не ошибка импорта: дедуп узнает повтор
    по шапке."""
    if not transcript_origin.remember(tpath, src.name, src.stat().st_size, kind):
        print("⚠️ откуда запись не записано: сайдкар стенограммы неоднозначен — повтор узнаётся по шапке")


PAIR_ORPHAN_AGE = 60     # манифест в done/ без аудио: аудио уже доехало и исчезло — ждать нечего,
#                          минута только на второго уборщика; в корне папки ждём TEMP_ORPHAN_AGE —
#                          аудио ещё может ехать (Критика 2 GLM круга 2: политика возраста именована)


def reconcile_manifests(folder: pathlib.Path, *, now: float | None = None) -> list[pathlib.Path]:
    """Инвариант «пара → событие в сайдкаре стенограммы» — сверкой при каждом
    скане, а не одноразовым чтением в момент импорта (Important GLM выходного
    круга): манифест, приехавший по синку ПОЗЖЕ аудио, лежит в корне без
    владельца — его аудио уже в done/; ретрай-ветка повтора; стенограмма,
    пересобранная до прихода манифеста. Три случая, один механизм:
    1) манифест в корне без аудио: владелец уже в done/ (по полю `source`
       сайдкара импорта) — воссоединить пару; иначе ждать час (iCloud везёт
       аудио дольше килобайта JSON) и убрать;
    2) манифест в done/ рядом с аудио: у сайдкара импорта есть путь стенограммы,
       события телефона в её сайдкаре нет — дописать (`note_phone_stop`
       идемпотентен);
    3) манифест в done/ без аудио: мусор старше минуты (второй уборщик мог не
       успеть).
    Одна политика возраста на все спутники; `prune_done` знает о манифесте
    только одно — удалить вместе с аудио."""
    now = time.time() if now is None else now
    touched: list[pathlib.Path] = []
    done = folder / "done"
    done_ok = done.is_dir() and not done.is_symlink()
    for p in folder.glob(f"*{channel_trace.MANIFEST_SUFFIX}"):
        owner = manifest_owner(p)
        try:
            if owner is None or owner.exists() or p.is_symlink() or not p.is_file():
                continue
            home = _done_copy_of(done, owner.name) if done_ok else None
            if home is not None and not phone_manifest(home).exists():
                p.replace(phone_manifest(home))
                touched.append(phone_manifest(home))
                print(f"импорт: манифест {p.name} догнал аудио в done/")
                continue
            if now - _newest_time(p.stat()) < TEMP_ORPHAN_AGE:
                continue
            p.unlink()
            touched.append(p)
            print(f"импорт: убран манифест записи без аудио — {p.name}")
        except OSError:
            continue
    if not done_ok:
        return touched
    for p in done.glob(f"*{channel_trace.MANIFEST_SUFFIX}"):
        owner = manifest_owner(p)
        if owner is None:
            continue
        try:
            if not owner.exists():
                if now - p.stat().st_mtime > PAIR_ORPHAN_AGE:
                    p.unlink(missing_ok=True)
                    touched.append(p)
                continue
            meta = _read_json(imported_sidecar(owner)) or {}
            tpath = pathlib.Path(str(meta.get("transcript") or ""))
            if not meta.get("transcript") or not tpath.is_file():
                continue
            if any(e.get("kind") == channel_trace.KIND_STOPPED for e in channel_trace.events_of(tpath)):
                continue
            if phone_event_for(owner) is None:
                continue        # ручной стоп или битый манифест: события не будет ни в одном проходе (Minor GLM)
            if note_phone_stop(owner, tpath) is not None:
                touched.append(p)
                print(f"импорт: причина остановки {owner.name} догнала стенограмму {tpath.name}")
        except OSError:
            continue
    return touched


def _done_copy_of(done: pathlib.Path, source_name: str) -> pathlib.Path | None:
    """Копия исходника в done/ по имени ДО уникализации (поле `source`
    сайдкара импорта): `X.caf` могла уехать как `X-1.caf`."""
    # прямое имя — тоже только по полю `source`: одноимённый файл в done/ мог
    # приехать от другой записи, и манифест лёг бы к чужой встрече (Minor DS круга 2)
    direct = done / source_name
    if direct.is_file() and (_read_json(imported_sidecar(direct)) or {}).get("source") == source_name:
        return direct
    for sc in done.glob(f".*{IMPORTED_SIDECAR_SUFFIX}"):
        meta = _read_json(sc)
        if meta and meta.get("source") == source_name:
            owner = done / sc.name[1:-len(IMPORTED_SIDECAR_SUFFIX)]
            if owner.is_file():
                return owner
    return None


def free_name(folder: pathlib.Path, name: str) -> pathlib.Path:
    """Свободное имя в done/: два Recording.m4a с телефона — две разные
    записи, и вторая не должна затирать копию первой (rename на POSIX
    перезаписывает молча)."""
    dest = folder / name
    stem, suffix = pathlib.Path(name).stem, pathlib.Path(name).suffix
    n = 1
    while dest.exists() or imported_sidecar(dest).exists():
        dest = folder / f"{stem}-{n}{suffix}"
        n += 1
    return dest


def _hint_keep_days_once(record_keep_days) -> None:
    """До 0.70.1 срок копии наследовался от record_keep_days — сказать в лог
    один раз на процесс, что теперь он свой; по значению, а не по строке:
    `2.0` — тот же дефолт (DS r2 по #499). Ключ общего реестра — само
    значение, нормализованное той же `float`, что и сверка: 14 и 30 скажут каждая
    своё, а 14 и 14.0 — один раз (круг 1 по #652, DS M1)."""
    if record_keep_days is None:
        return
    try:
        days = float(record_keep_days)
    except (TypeError, ValueError, OverflowError):
        return          # кривое значение — не о чем говорить «больше не влияет» (DS r3 M2, Opus по #809)
    if days == float(IMPORT_KEEP_DAYS_DEFAULT):
        return
    # `say` в stdout: сбой печати забывает ключ, как у всех строк реестра (DS M2)
    once.say(("import", f"keep_days:{days}"),
             f"import_keep_days не задан — копии импорта живут {IMPORT_KEEP_DAYS_DEFAULT} дн. "
             f"(record_keep_days={record_keep_days} на них больше не влияет; "
             f"задайте audio.import_keep_days явно)", stream=sys.stdout)


def import_keep_days(cfg: dict, override=None) -> float:
    """Срок жизни копии в done/ (`audio.import_keep_days`, дни).

    Не задан — 2, БЕЗ каскада из `record_keep_days`: каскад (круг 1 по #496)
    держался на «пересборка читает Исходник» — а она его не читает, зато
    чужая запись (диктофон, звонок) растягивалась бы до срока живых записей
    (14 дней в поле) вопреки просьбе владельца «удалять через два дня»
    (аудит GLM/DS 05.09). Кривое значение — не повод удалять сразу или не
    удалять никогда: говорим вслух и берём умолчание. Отрицательное конечное
    — отказ: «удалить до импорта» не бывает (−inf, как на main, — кривое).
    Ноль допустим — копия уходит первым же проходом. Срок больше потолка и
    +inf — потолок: в JSON сайдкара бесконечность не проходит, а умолчание
    удалило бы копию раньше просьбы владельца.
    """
    raw = override
    audio = cfg.get("audio") or {}
    if raw is None:
        raw = audio.get("import_keep_days")
    if raw is None:          # ключа нет или `import_keep_days:` пустой
        raw = IMPORT_KEEP_DAYS_DEFAULT
        _hint_keep_days_once(audio.get("record_keep_days"))
    try:
        # Целое сравнивается с потолком точно и зажимается до float(): 10**400 — потолок,
        # -10**400 — отрицательное, как -1 (отказ), а не OverflowError
        days = float(max(-1, min(raw, IMPORT_KEEP_DAYS_CEILING)) if isinstance(raw, int) else raw)
    except (TypeError, ValueError, OverflowError):
        print(f"import_keep_days: непонятное значение {_shown(raw, 60)} — беру {IMPORT_KEEP_DAYS_DEFAULT}")
        return float(IMPORT_KEEP_DAYS_DEFAULT)
    # bool (YAML off/on; на main давал 0 или 1 день), NaN и −inf — непонятное. Отрицательное
    # конечное — отказ до проверки секунд: иначе -1e308 (в секундах -inf) тихо
    # стал бы умолчанием (Haiku, круг 2 по #809)
    if isinstance(raw, bool) or math.isnan(days) or days == -math.inf:
        print(f"import_keep_days: непонятное значение {_shown(raw, 60)} — беру {IMPORT_KEEP_DAYS_DEFAULT}")
        return float(IMPORT_KEEP_DAYS_DEFAULT)
    if days < 0:
        sys.exit(f"import_keep_days не может быть отрицательным: {_shown(raw, 60)}")
    if days >= IMPORT_KEEP_DAYS_CEILING:
        return _keep_days_ceiling(raw)
    return days


def _shown(raw, width: int) -> str:
    """Значение конфига для строки лога. Целое длиннее 4300 цифр (YAML пускает его
    шестнадцатеричным) Python 3.11+ в строку не переводит — тогда только тип (Opus по #809)."""
    try:
        text = repr(raw)
    except ValueError:
        return f"<{type(raw).__name__}>"
    # срез помечен: префикс огромного числа иначе читается как само значение (DS, Sonnet, круг 9)
    return text[:width] + "…" if len(text) > width else text


def _keep_days_ceiling(raw) -> float:
    """Срок на потолке и за ним: копия живёт практически бессрочно — говорим вслух."""
    print(f"import_keep_days: {_shown(raw, 24)} на потолке или выше — храню {IMPORT_KEEP_DAYS_CEILING:.0f} дн. "
          f"(практически бессрочно)")
    return IMPORT_KEEP_DAYS_CEILING


def _archive_source_for(meta: dict, done_file: pathlib.Path,
                        graph: pathlib.Path | None) -> pathlib.Path | None:
    """Аудио-«Исходник» этой копии в архиве встречи.

    Путь пишет ребёнок в сайдкар; но ребёнок мог упасть после `cp -c` и до
    отчёта, а повтор импорта отчитывается без копии (GLM r1 по #496) — тогда
    ищем по штампу в графе, тем же поиском, что и импорт. Только аудио и
    только имя «Исходник…», которое писали сами.
    """
    if meta.get("repeat"):
        # Копия ПОВТОРА исходником архива не владеет: фолбэк по штампу ниже
        # находил папку первой встречи и ретеншн копии удалял её «Исходник»,
        # хотя с той встречей ничего не случилось (Critical DS/GLM r1 по #559).
        return None
    candidates: list[pathlib.Path] = []
    archive = meta.get("archive_source")
    if isinstance(archive, str):
        candidates.append(pathlib.Path(archive))
    # Путь — подсказка, не истина: переименование встречи переносит всю
    # папку архива, и сохранённый путь мёртв; штамп находит папку по
    # meeting_id манифеста (DS аудит 05.09)
    if graph is not None and isinstance(meta.get("stamp"), str):
        found = archive_folder_for(graph, meta["stamp"])
        if found is not None:
            candidates.append(found / f"Исходник{done_file.suffix.lower()}")
    for candidate in candidates:
        if (candidate.suffix.lower() in AUDIO and candidate.name.startswith("Исходник")
                and not candidate.is_symlink() and candidate.is_file()):
            return candidate
    return None


def prune_done(folder: pathlib.Path, keep_days: float, *, now: float | None = None,
               graph: pathlib.Path | None = None) -> list[pathlib.Path]:
    """Удалить из done/ копии, отслужившие срок, и их аудио-«Исходник» в архиве.

    Срок — от момента ИМПОРТА (поле delete_after сайдкара), не от mtime.
    Файл без сайдкара (импорт до этой версии) получает сайдкар «увидели
    сейчас» и живёт keep_days с этого момента: срок не зависит ни от ctime,
    ни от того, как файл попал в done/ (GLM r1 по #496). Сбойные файлы лежат
    в корне папки, а не в done/, — ретеншн их не видит по построению («при
    ошибке не удалять»). Текстовые исходники (txt/md/vtt/srt) в архиве не
    трогаем: чужая расшифровка, положенная человеком, голоса в ней нет.
    Два уборщика разом (хвост скана и --prune приложения) — норма: файл,
    исчезнувший из-под ног, просто пропускается и не считается.
    """
    done = folder / "done"
    if done.is_symlink() or not done.is_dir():
        return []
    now = time.time() if now is None else now
    removed: list[pathlib.Path] = []
    # Сайдкар без файла (копию убрали руками) — мусор, ничего не решает.
    # Моложе минуты не трогаем: скан пишет сайдкар ДО переноса, и второй
    # процесс (--prune приложения) успевал бы съесть живой (r3 по #496)
    for orphan in done.glob(f".*{IMPORTED_SIDECAR_SUFFIX}"):
        owner = done / orphan.name[1:-len(IMPORTED_SIDECAR_SUFFIX)]
        try:
            young = now - orphan.stat().st_mtime < 60
        except OSError:
            continue
        if not owner.exists() and not young:
            orphan.unlink(missing_ok=True)
    for f in sorted(done.iterdir()):
        if f.is_symlink() or not f.is_file() or f.name.startswith("."):
            continue
        if manifest_owner(f) is not None:
            continue        # манифест телефона (№200) — спутник аудио, не копия со своим сроком:
            #                 уходит вместе с владельцем ниже; сироты — у `reconcile_manifests`
        sidecar = imported_sidecar(f)
        meta = _read_json(sidecar)
        deadline = None
        if meta is not None:
            try:
                deadline = float(meta.get("delete_after"))
            except (TypeError, ValueError):
                deadline = None
        if deadline is None:
            # Первый взгляд новой версии на старую копию: срок с этого момента
            try:
                _write_json(sidecar, {"legacy": True, "imported_at": now,
                                      "keep_days": keep_days,
                                      "delete_after": now + keep_days * 86400})
            except OSError as e:
                print(f"ретеншн импорта: сайдкар для {f.name} не записался: {e}")
            continue
        if now < deadline:
            continue
        try:
            f.unlink()
        except FileNotFoundError:
            continue        # второй уборщик успел первым — не наш счёт
        except OSError as e:
            print(f"ретеншн импорта: {f.name} не удалился: {e}")
            continue
        removed.append(f)
        print(f"ретеншн импорта: удалена копия {f.name}")
        phone_manifest(f).unlink(missing_ok=True)
        src = _archive_source_for(meta or {}, f, graph)
        if src is not None:
            try:
                src.unlink()
                removed.append(src)
                print(f"ретеншн импорта: удалён аудио-исходник в архиве встречи {(meta or {}).get('stamp')}")
            except OSError as e:
                print(f"ретеншн импорта: исходник в архиве не удалился: {e}")
        try:
            sidecar.unlink()
        except OSError:
            pass
    return removed


def wav_complete(path: pathlib.Path, *, settle: bool = True) -> bool:
    """RIFF уже дописан до длины, объявленной в заголовке.

    Некоторые SAF/sync-провайдеры не умеют атомарный rename: тогда Android
    вынужден копировать запись сразу под конечным именем .wav. Первые 12 байт
    уже объявляют полный размер источника, поэтому растущий файл надёжно
    отличается от готового без таймеров и догадок по mtime.

    Заголовок без честного размера — не приговор файлу. Такие WAV читаются
    и импортировались годами; судить по их заголовку нельзя, а запирать
    запись в папке импорта навсегда — хуже, чем импортировать лишнее. Но и
    считать такой файл готовым в момент появления нельзя: пока его ещё
    копируют, импорт забрал бы половину записи (аудит 16.08). Критерий —
    покой размера между сканами (_size_settled); settle=False — для файла,
    который человек выбрал руками: он заведомо готов, ждать нечего.
    Оборотная сторона принята сознательно: писатель, замолчавший больше
    WAV_SETTLE_SECONDS посреди копирования, будет импортирован неполным —
    этого без его участия не отличить от готового файла.
    """
    try:
        st = path.stat()
        actual = st.st_size
        if actual < 44:
            return False
        with path.open("rb") as stream:
            header = stream.read(12)
    except OSError:
        return False
    if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        return False
    riff = int.from_bytes(header[4:8], "little")
    if riff in RIFF_SIZE_UNKNOWN:
        return _size_settled(path, actual) if settle else True
    declared = riff + 8
    return declared >= 44 and actual >= declared


def settled_enough(path: pathlib.Path, *, settle_all: bool) -> bool:
    """Готов ли файл к импорту с точки зрения «его ещё пишут?».

    WAV судится по заголовку (или по покою размера, если заголовок без
    длины). Остальные форматы полноту не объявляют: с `settle_all` (тик
    слежения) любой файл обязан 30 с не менять размер — Finder-копия
    большого m4a или материализация из iCloud иначе брались бы на середине
    (критика GLM/DS r3 по #496). Без флага (кнопка «Обработать сейчас»,
    скан после дропа — копии вкладки опубликованы атомарно) — сразу.
    """
    if path.suffix.lower() == ".wav":
        return wav_complete(path)
    if not settle_all:
        return True
    try:
        return _size_settled(path, path.stat().st_size)
    except OSError:
        return False


def scan_candidates(folder: pathlib.Path, *, skip_failed: bool = True,
                    settle_all: bool = False) -> list[pathlib.Path]:
    """Поддерживаемые и уже полностью опубликованные файлы папки импорта.

    Файл с меткой ошибки прошлого импорта не берём: он ждёт «Повторить».
    """
    out = []
    for path in sorted(folder.iterdir()):
        # Симлинк в папке импорта — чужой файл в графе и в LLM-конвейере:
        # is_file() разыменовывает ссылку, поэтому проверка отдельно
        # (аудит 16.08, п.3). Папка импорта — для файлов, не для ссылок.
        if path.is_symlink():
            print(f"импорт: симлинк пропущен — {path.name}")
            continue
        if not path.is_file() or path.suffix.lower() not in (AUDIO | TEXT | SUBS):
            continue
        if skip_failed and error_marker(path).exists():
            print(f"импорт: {path.name} — прошлый импорт не удался, ждёт «Повторить»")
            continue
        if not settled_enough(path, settle_all=settle_all):
            continue
        out.append(path)
    return out


def postponed_files(folder: pathlib.Path, *, settle_all: bool = False) -> list[pathlib.Path]:
    """Файлы, отложенные до следующего скана: копирование ещё идёт.

    Нужны только чтобы сказать о них вслух. Молчаливый пропуск человек
    читает как «запись потерялась», и следующий его шаг — искать её руками.
    """
    return [
        path
        for path in sorted(folder.iterdir())
        if not path.is_symlink() and path.is_file()
        and path.suffix.lower() in (AUDIO | TEXT | SUBS)
        and not settled_enough(path, settle_all=settle_all)
    ]


# Временные файлы моложе этого возраста считаются живыми: копия вкладки
# (`.<имя>.<uuid>.part`) и отчёт ребёнка (`.<имя>.import-result.json`)
# при живом процессе не живут дольше минут; час — запас на гигабайт из iCloud.
TEMP_ORPHAN_AGE = 3600


def _newest_time(st: os.stat_result) -> float:
    """Возраст временного файла — по самой свежей из отметок: mtime ИЛИ ctime.
    Вкладка переносит на `.part` mtime исходника (запись с телефона
    трёхдневной давности), и по одному mtime живая копия неотличима от
    брошенной три дня назад — свип снимал бы её из-под идущего копирования
    (Important DS r1 по №170). Время создания тут не спасает: APFS при
    переносе mtime в прошлое отматывает и birthtime (проверено 05.09). ctime
    ставит только ядро — на каждую запись и на сам перенос даты, — и у живой
    копии он всегда свежий; у сироты, которую никто не трогал, — старый."""
    return max(st.st_mtime, st.st_ctime)


def sweep_temporaries(folder: pathlib.Path, *, now: float | None = None) -> list[pathlib.Path]:
    """Убрать скрытые временные файлы без владельца.

    `.part` пишет вкладка (копия до атомарной публикации), отчёт ребёнка —
    скан; краш или Cmd-Q посреди копии оставляли их навсегда: скрытые, ни
    одним сканером не видимые гигабайты, при синкаемой папке — ещё и в
    iCloud (GLM/DS r3 по #496). Только по возрасту — и по самой свежей из
    отметок файла (см. _newest_time): живую копию не задеть.
    """
    now = time.time() if now is None else now
    removed: list[pathlib.Path] = []
    # `.part` компаньона (аудио и манифест) — не скрытые: `X.caf.part`, `X.caf.json.part`;
    # после гибели процесса посреди публикации без повторной попытки они висели бы
    # в синкаемой папке вечно (Minor DS и GLM выходного круга по №200)
    for p in list(folder.glob("*.part")) + list(folder.glob(".*.import-result.json")):
        try:
            if p.is_symlink() or not p.is_file() or now - _newest_time(p.stat()) < TEMP_ORPHAN_AGE:
                continue
            p.unlink()
            removed.append(p)
            print(f"импорт: убран временный файл без владельца — {p.name}")
        except OSError:
            continue
    return removed


def _cfg() -> dict:
    return load_user_or_example(_root())


def clean_time(value: str) -> str:
    """Время встречи → ЧЧММ, как его пишет весь конвейер.

    Справка говорит «ЧЧММ», но человек пишет время так, как привык, —
    `08:44`. Раньше значение уходило в имя файла как есть, и на диске
    появлялась стенограмма `2026-08-03_08:44.md`: штамп у неё уже не
    четырёхзначный, а двоеточие в имени ломает и разбор имени, и половину
    инструментов, которые с этим файлом работают.
    """
    digits = re.sub(r"\D", "", value)
    if len(digits) == 3:            # «8:44» — ведущий ноль человек опускает
        digits = "0" + digits
    if len(digits) != 4 or int(digits[:2]) > 23 or int(digits[2:]) > 59:
        sys.exit(f"время встречи непонятно: {value!r} — нужно ЧЧММ, например 0844")
    return digits


def clean_date(value: str) -> str:
    """Дата встречи → ГГГГ-ММ-ДД. Разделитель человек ставит любой."""
    digits = re.sub(r"\D", "", value)
    if len(digits) != 8:
        sys.exit(f"дата встречи непонятна: {value!r} — нужно ГГГГ-ММ-ДД, например 2026-08-03")
    day = f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    try:
        dt.date.fromisoformat(day)
    except ValueError:
        sys.exit(f"такой даты не бывает: {value!r}")
    return day


def parse_subs(text: str) -> list[tuple[str, str, str]]:
    """.vtt/.srt → [(HH:MM, спикер, реплика)]; спикер может быть пустым.

    Понимает `<v Имя>текст`, `Имя: текст` и голые строки; srt-номера и
    служебные заголовки vtt отбрасываются.
    """
    out: list[tuple[str, str, str]] = []
    cur_time = ""
    for line in text.splitlines():
        line = line.strip().lstrip("﻿")
        if not line or line == "WEBVTT" or line.startswith(("NOTE", "STYLE", "REGION")):
            continue
        if re.fullmatch(r"\d+", line):  # srt-номер блока
            continue
        m = re.match(r"(\d{1,2}):(\d{2}):(\d{2})[.,]\d{1,3}\s*-->", line)
        if m:
            cur_time = f"{int(m.group(1)):02d}:{m.group(2)}"
            continue
        speaker = ""
        vm = re.match(r"<v\s+([^>]+)>\s*(.*)", line)
        if vm:
            speaker, line = vm.group(1).strip(), vm.group(2).strip()
        else:
            sm = re.match(r"([A-ZА-ЯЁ][\w .\-]{1,30}):\s+(.+)", line)
            if sm:
                speaker, line = sm.group(1).strip(), sm.group(2).strip()
        line = re.sub(r"</?[^>]+>", "", line).strip()
        if line:
            out.append((cur_time, speaker, line))
    return out


def source_mark(name: str, size: int | None) -> str:
    """«Recording.m4a (123456 Б)» — исходник в шапке стенограммы импорта.

    Размер отличает две РАЗНЫЕ записи с одним именем: диктофон на телефоне
    экспортирует всё как Recording.m4a, и по одному имени вторая запись той
    же минуты считалась бы повтором первой (круг-1 по PR #388, Sonnet и
    DeepSeek)."""
    return f"{name} ({size} Б)" if size is not None else name


_SOURCE_HEAD_RE = re.compile(r"— (?:импорт|запись) (?P<tail>.+?)\s*$")


def same_origin(theirs: tuple[str, int | None], ours: tuple[str, int | None]) -> bool:
    """Одна запись? Единственное правило совпадения пары (имя, размер) — и
    для шапки, и для ключа `transcript_origin` (№262): два правила разошлись
    бы молча, и один и тот же файл был бы повтором по шапке и новой встречей
    по ключу. Имя равно; размер равен или неизвестен у одной из сторон."""
    (their_name, their_size), (name, size) = theirs, ours
    return their_name == name and (their_size is None or size is None or their_size == size)


def same_source(head: str, name: str, size: int | None) -> bool:
    """Шапка стенограммы — про этот исходник? Хвост шапки сравнивается с
    именем БЕЗ разбора регэкспом: имя вроде «memo (7 Б).m4a» иначе теряло
    хвост за «размер» (круг-2 по PR #388, Codex и Sonnet). Хвост равен имени
    (шапка без размера, до 23.08) — размер неизвестен; «имя (N Б)» — размер
    N. Дальше — общее правило `same_origin`."""
    m = _SOURCE_HEAD_RE.search(head)
    if not m:
        return False
    tail = m.group("tail")
    if tail == name:
        return same_origin((tail, None), (name, size))
    if not tail.startswith(name + " (") or not tail.endswith(" Б)"):
        return False
    theirs = tail[len(name) + 2:-3]
    return theirs.isdigit() and same_origin((name, int(theirs)), (name, size))


def subs_to_transcript(entries: list[tuple[str, str, str]], stamp: str, src: str) -> str:
    lines = [f"# Встреча {stamp} — импорт {src}", ""]
    prev_key = None
    for tm, sp, txt in entries:
        key = (tm, sp)
        if key != prev_key:
            head = f"**{sp or 'Голос'}** [{tm or '—'}]:"
            lines.append(head)
            prev_key = key
        lines.append(txt)
    return "\n".join(lines) + "\n"


def archive_folder_for(graph: pathlib.Path, stamp: str) -> pathlib.Path | None:
    """Папка архива ИМЕННО этой встречи — в этом графе или соседних графах vault.

    Имя папки: «ГГГГ-ММ-ДД ЧЧ-ММ — Тема» (meeting_archive) или старый формат
    «<штамп> — Тема». Раньше глоб шёл по одной дате и брал первую папку дня —
    исходник второй встречи ложился к первой, а при занятом имени молча не
    копировался вовсе (аудит DeepSeek 16.08).
    """
    # Время целиком («12-58 — », «12-58-12 — ») и meeting_id манифеста: минутный
    # глоб брал папку соседки той же минуты (круг-1 по PR #388, Codex).
    head = f"{stamp[:10]} {meeting_stamp.archive_time(stamp)}"
    patterns = (f"{head} — *", f"{stamp} — *")
    unowned: pathlib.Path | None = None
    for pat in patterns:
        for f in sorted(graph.parent.glob(f"*/Встречи-архив/{pat}")) + sorted(graph.glob(f"Встречи-архив/{pat}")):
            if not f.is_dir():
                continue
            try:
                owner = json.loads((f / "meeting.meta.json").read_text(encoding="utf-8")).get("meeting_id")
            except (OSError, ValueError, AttributeError):
                owner = None
            if owner == stamp:
                return f                 # своя по манифесту — сильнее безхозной
            if owner is None and unowned is None:
                unowned = f              # безхозная — кандидат, если своей не найдётся (GLM r1 M4 по #559)
    return unowned


def title_slug(title: str) -> str:
    """Тема импорта в имени файла — через тот же страховщик, что и конвейер:
    «Демо live» без него давал `…_Демо_live.md`, который stamp_of читает
    как копию `_live` (DS r4 по #455)."""
    slug = re.sub(r"[^\wА-Яа-яЁё-]+", "_", title).strip("_")[:40]
    return meeting_stamp.guard_slug(slug) if slug else slug


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file", help="аудио/текст/субтитры записанной встречи")
    ap.add_argument("--date", help="дата встречи ГГГГ-ММ-ДД, разделитель любой "
                                   "(по умолчанию mtime файла)")
    ap.add_argument("--time", help="время встречи ЧЧММ или ЧЧ:ММ "
                                   "(по умолчанию mtime файла)")
    ap.add_argument("--title", default="", help="тема встречи для архива")
    ap.add_argument("--scan", action="store_true",
                    help="файл = ПАПКА-вход: импортировать все поддерживаемые "
                         "файлы из неё, успешные переносить в done/")
    ap.add_argument("--retry-failed", action="store_true",
                    help="со --scan: снять метки ошибок и попробовать сбойные ещё раз")
    ap.add_argument("--settle-all", action="store_true",
                    help="со --scan: любой файл должен 30 с не менять размер "
                         "(тик слежения: чужие копии в папку не атомарны)")
    ap.add_argument("--prune", action="store_true",
                    help="файл = ПАПКА-вход: только удалить из done/ копии, "
                         "отслужившие import_keep_days")
    ap.add_argument("--keep-days", default=None,
                    help="срок жизни копии в done/ вместо audio.import_keep_days")
    ap.add_argument("--result-json", default=None,
                    help=argparse.SUPPRESS)   # служебный: итог импорта для сканера
    return ap


def find_repeat(tdir: pathlib.Path, minute: str, src_name: str,
                src_size: int | None) -> tuple[pathlib.Path | None, bool]:
    """Стенограмма той же записи в минуте `minute` и занята ли минута вообще.

    Сначала ключ `transcript_origin` сайдкара (№262), нет ключа — шапка:
    встречи, импортированные до ключа, узнаются только по ней, поэтому обход
    не сужается до стенограмм с сайдкаром."""
    taken = False
    if not tdir.is_dir():
        return None, taken
    sidecars = transcript_origin.sidecars_in(tdir, minute)
    for p in sorted(tdir.glob(f"{minute}*.md")):
        s = meeting_stamp.stamp_of(p.stem)
        if s is None or meeting_stamp.minute_of(s) != minute:
            continue
        origin = transcript_origin.of(p, sidecars)
        if origin is not None:
            if same_origin(origin[:2], (src_name, src_size)):
                return p, True
            taken = True
            continue
        try:
            with p.open(encoding="utf-8", errors="replace") as fh:
                head = fh.readline()
        except OSError:
            head = ""
        # Шапка текста/субтитров — «— импорт <файл> (<размер> Б)», аудио
        # (transcribe_file) — «— запись …»: повтор узнаём по обеим, с
        # размером, когда он есть.
        if same_source(head, src_name, src_size):
            return p, True
        taken = True
    return None, taken


def find_repeat_anywhere(tdir: pathlib.Path, src_name: str,
                         src_size: int | None) -> pathlib.Path | None:
    """Та же запись где угодно в папке — последний рубеж дедупа.

    Минута штампа у одного и того же файла может меняться: до 06.09 она
    бралась из mtime, теперь — из самой записи (media_meta), а mtime у
    повторно скопированного файла — момент копирования. Поэтому повтор
    ищется по шапке во всей папке, но только с РАЗМЕРОМ в шапке: телефон
    экспортирует всё как Recording.m4a, и без размера две разные записи
    склеились бы по имени. Ключ `transcript_origin` (№262) размер несёт
    всегда; нет ключа — шапка, как в `find_repeat`.
    """
    if src_size is None or not tdir.is_dir():
        return None
    sidecars = transcript_origin.sidecars_in(tdir)
    for p in sorted(tdir.glob("*.md")):
        if meeting_stamp.stamp_of(p.stem) is None:
            continue
        origin = transcript_origin.of(p, sidecars)
        if origin is not None:
            if same_origin(origin[:2], (src_name, src_size)):
                return p
            continue
        try:
            with p.open(encoding="utf-8", errors="replace") as fh:
                head = fh.readline()
        except OSError:
            continue
        m = _SOURCE_HEAD_RE.search(head)
        if m and m.group("tail").endswith(" Б)") and same_source(head, src_name, src_size):
            return p
    return None


def import_stamp(tdir: pathlib.Path, minute: str, src_name: str,
                 seconds: str, src_size: int | None = None) -> tuple[str, pathlib.Path | None]:
    """Штамп импорта и найденный повтор.

    Повтор — та же ЗАПИСЬ, а не та же минута: шапка стенограммы импорта
    хранит имя исходника («— импорт <файл>»), по нему и узнаём. Раньше
    повтором считалась любая встреча той же минуты — вторая запись с
    телефона в ту же минуту (или рядом со встречей демона) молча уезжала
    в done/ без импорта (аудит 17.08, карточка №41). Чужая встреча в этой
    минуте — импортируем под посекундным штампом (секунды — от mtime записи,
    «00» при времени от человека), как демон при крэш-рестарте: граф даст
    ей свой ключ (meeting_stamp.graph_key). Занятые секунды — суффикс «-N».

    Повтор — сначала в своей минуте (шапка с размером или без, как до
    06.09), потом по всей папке с размером (find_repeat_anywhere): минута
    того же файла могла быть другой, пока штамп брался из mtime.
    """
    found, taken = find_repeat(tdir, minute, src_name, src_size)
    if found is None:
        found = find_repeat_anywhere(tdir, src_name, src_size)
    if found is not None:
        return meeting_stamp.stamp_of(found.stem), found
    if not taken:
        return minute, None
    stamp = f"{minute}{seconds}"
    n = 1
    while any(meeting_stamp.stamp_of(p.stem) == stamp for p in tdir.glob(f"{stamp}*.md")):
        stamp = f"{minute}{seconds}-{n}"
        n += 1
    return stamp, None


# На сколько запись и mtime вправе расходиться, прежде чем верить записи:
# у честного файла они совпадают с точностью до секунд (телефон дописал —
# синк положил), сутки разницы — это скачивание, копирование или синк,
# тронувший mtime без записи.
MOMENT_DRIFT = dt.timedelta(minutes=2)
#: потолок одного импорта в дочернем процессе (см. _scan_one)
IMPORT_CHILD_TIMEOUT = 2 * 3600


def meeting_moment(src: pathlib.Path) -> tuple[dt.datetime, str | None]:
    """Момент встречи для штампа: сама запись, если она знает и расходится
    с mtime больше MOMENT_DRIFT, иначе mtime. Вторым — строка в лог, когда
    верим записи, а не файлу.
    """
    mt = dt.datetime.fromtimestamp(src.stat().st_mtime)
    rec = media_meta.recorded_at(src)
    if rec is None or abs(rec - mt) <= MOMENT_DRIFT:
        return mt, None
    return rec, (f"дата встречи — по самой записи {rec:%Y-%m-%d %H:%M}: mtime файла "
                 f"{mt:%Y-%m-%d %H:%M} сдвинут синком или копированием")


def main() -> None:
    # Импорт пишет стенограмму, записи и архивную папку — те же данные, что
    # демон, и с теми же правами: только владельцу (аудит DeepSeek 16.08).
    charoite_paths.harden_umask()
    # дети импорта (распознавание, граф, заметка) получают корень только если
    # его назвал этот процесс: приложение и демон передают CHAROITE_ROOT, ручной
    # запуск без него — рецепт и код 5, а не догадка, которую дети примут за
    # решение владельца (№340). ДО разбора аргументов: `file` обязателен, и
    # argparse выходил кодом 2 раньше двери — отказ без корня был недостижим
    # (круг 1 по коду, DS и GLM). Цена: --help без корня тоже даёт рецепт.
    from charoite_paths import name_data_root_or_exit
    name_data_root_or_exit(__file__)
    ap = build_parser()
    args = ap.parse_args()

    if args.prune:
        folder = pathlib.Path(args.file).expanduser()
        if not folder.is_dir():
            sys.exit(f"--prune ждёт папку: {folder}")
        cfg = _cfg()
        removed = prune_done(folder, import_keep_days(cfg, args.keep_days),
                             graph=graphs.graph_dir(cfg))
        copies = sum(1 for p in removed if p.parent.name == "done")
        print(f"ретеншн импорта: удалено копий — {copies}"
              + (f", аудио-исходников в архиве — {len(removed) - copies}" if len(removed) > copies else ""))
        temporaries = sweep_temporaries(folder)
        if temporaries:
            print(f"ретеншн импорта: + временных без владельца — {len(temporaries)}")
        # Машинный маркер целой строкой — для демона: проза выше может меняться
        # (падежи, локализация), маркер — нет (GLM r1 по №170), как postponed= у скана
        print(f"prune=copies:{copies},archive:{len(removed) - copies},temporaries:{len(temporaries)}")
        return

    if args.scan:
        folder = pathlib.Path(args.file).expanduser()
        if not folder.is_dir():
            sys.exit(f"--scan ждёт папку: {folder}")
        cfg = _cfg()
        keep_days = import_keep_days(cfg, args.keep_days)
        graph = graphs.graph_dir(cfg)
        if args.retry_failed:
            for marker in folder.glob(f".*{ERROR_MARKER_SUFFIX}"):
                marker.unlink(missing_ok=True)
        done = folder / "done"
        # done/ — только настоящий каталог: симлинк увёл бы импортированные
        # файлы в чужую папку, а битая ссылка ронила бы весь скан на
        # mkdir (круг-1 по PR #377, Codex).
        if done.is_symlink() or (done.exists() and not done.is_dir()):
            sys.exit(f"{done}: ожидается обычный каталог, а не ссылка или файл")
        done.mkdir(exist_ok=True)
        for marker in folder.glob(".*.import-seen"):
            if not (folder / marker.name[1:-len(".import-seen")]).exists():
                forget_seen_marker(folder / marker.name[1:-len(".import-seen")])
        # Метка ошибки без файла: человек убрал сбойный файл руками, и
        # следующий файл с тем же именем (диктофон зовёт всё Recording.m4a)
        # считался бы сбойным навсегда (GLM r1 по #496).
        for marker in folder.glob(f".*{ERROR_MARKER_SUFFIX}"):
            if not (folder / marker.name[1:-len(ERROR_MARKER_SUFFIX)]).exists():
                marker.unlink(missing_ok=True)
        sweep_temporaries(folder)
        reconcile_manifests(folder)
        # Мост из Диктофона: новые записи, синхронизированные iCloud на этот
        # Mac, копируются в папку импорта и идут тем же сканом. Сбой моста
        # не должен ронять импорт того, что уже лежит в папке.
        try:
            bridged = voice_memos_bridge.describe(voice_memos_bridge.bridge(cfg, folder, _root()))
        except Exception as e:  # noqa: BLE001
            bridged = f"Диктофон → импорт: сбой моста — {e}"
        if bridged:
            print(bridged)
        todo = scan_candidates(folder, settle_all=args.settle_all)
        postponed = postponed_files(folder, settle_all=args.settle_all)
        for waiting in postponed:
            print(f"ещё копируется, отложен до следующего скана: {waiting.name}")
        if postponed:
            # Машинный маркер для приложения (догон через 35 с): фраза выше —
            # для человека, и её правят; маркер — контракт (GLM r5 по #496)
            print(f"postponed={len(postponed)}")
        if not todo:
            print("готовых файлов нет — нечего импортировать")
            prune_done(folder, keep_days, graph=graph)
            return
        failed = 0
        for f in todo:
            print(f"=== импорт {f.name} ===")
            # Один файл, исчезнувший из-под ног во время транскрибации, или
            # полный том не должны ронять очередь и уборку (GLM r1 по #496)
            try:
                failed += 0 if _scan_one(f, done, keep_days) else 1
            except OSError as e:
                failed += 1
                print(f"импорт {f.name}: {e} — файл пропущен до следующего скана")
        prune_done(folder, keep_days, graph=graph)
        # Сбой хотя бы одного файла — ненулевой код: приложение судит по нему,
        # и «импорт завершён» при красной строке в списке — ложь (DS r1 по #496)
        if failed:
            sys.exit(1)
        return

    src = pathlib.Path(args.file).expanduser()
    if not src.exists():
        sys.exit(f"нет файла: {src}")
    # Прямой импорт: файл выбрал человек — ждать покоя размера незачем
    if src.suffix.lower() == ".wav" and not wav_complete(src, settle=False):
        sys.exit(f"WAV ещё дописывается или повреждён: {src}")

    # записи с телефона: note_*/diary_* — это НЕ встречи, а голосовые заметки
    # и дневник; транскрибируем и отдаём конвейеру заметок
    base = src.name.lower()
    if base.startswith(("note_", "diary_")) and src.suffix.lower() in AUDIO:
        # причина — свойство файла, не встречи: у заметки нет сайдкара стенограммы,
        # но факт «оборвана» остаётся хотя бы в логе импорта (Important DS выходного круга)
        ev = phone_event_for(src)
        if ev is not None:
            print(f"запись с телефона: {channel_trace.render_phone(ev)}")
        import_voice_note(src, diary=base.startswith("diary_"))
        _report(args.result_json, {"kind": "diary" if base.startswith("diary_") else "note",
                                   "source": src.name, "size": src.stat().st_size})
        return

    cfg = _cfg()
    tdir = _root() / cfg["log"]["transcripts_dir"]
    tdir.mkdir(parents=True, exist_ok=True)

    mt, moment_note = meeting_moment(src)
    if moment_note:
        print(moment_note)
    day = clean_date(args.date) if args.date else f"{mt:%Y-%m-%d}"
    hhmm = clean_time(args.time) if args.time else f"{mt:%H%M}"
    stamp, already = import_stamp(tdir, f"{day}_{hhmm}", src.name,
                                  f"{mt:%S}" if not args.time else "00",
                                  src.stat().st_size)
    ext = src.suffix.lower()
    state = None
    if already is not None and ext in AUDIO:
        if not already.is_file() or not already.stat().st_size:
            sys.exit("стенограмма отсутствует или повреждена, исходная запись сохранена")
        status = MeetingStatusStore(_root()).read_status(already)
        state = status.get("state")
        if state == "processing":
            try:
                age = time.time() - float(status.get("updated_at") or 0)
            except (TypeError, ValueError):
                sys.exit("не удалось определить время начала обработки записи")
            if age < STALE_PROCESSING:
                sys.exit("запись уже обрабатывается, дождитесь завершения")

    if already is not None and (ext not in AUDIO or state in ("ready", "empty")):
        # Do not register another archive_source on a repeat: pruning the copy
        # must never remove the original meeting's audio.
        print(f"встреча {already.name} уже импортирована — повтор не нужен")
        if state == "empty":
            _status("no_speech", already)
        elif state != "ready":
            _status("ready", already, _note_for(cfg, already))
        note_phone_stop(src, already)
        _report(args.result_json, {"kind": "meeting", "source": src.name,
                                   "size": src.stat().st_size, "repeat": True,
                                   "stamp": stamp, "transcript": str(already),
                                   "archive_source": None,
                                   **({"no_speech": True} if state == "empty" else {})})
        return
    if already is None and stamp != f"{day}_{hhmm}":
        print(f"в минуте {day}_{hhmm} уже есть другая встреча — импорт под штампом {stamp}")
    slug = title_slug(args.title)
    tpath = tdir / (f"{stamp}_{slug}.md" if slug else f"{stamp}.md")

    if already is not None:
        # A retry must finish the existing transcript, including any manual edits.
        tpath = already
        kind = transcript_origin.AUDIO
        print(f"встреча {already.name} не завершена — повторяю обработку")
    elif ext in AUDIO:
        kind = transcript_origin.AUDIO
        # транскрибация пишет transcripts/<stamp>.md сама; время отдаём
        # целиком — с секундами и суффиксом у соседки в занятой минуте,
        # иначе она ложилась в минутный файл поверх первой (круг-1 по
        # PR #388, DeepSeek).
        # Статуса до появления файла нет: ключ статуса по несуществующему пути
        # угадывался глобом минуты и мог перехватить json соседки (GLM r1 по
        # #502); отказ STT живёт меткой во вкладке импорта — скан повторит сам,
        # а кнопка «Повторить обработку» без стенограммы была бы мёртвой.
        r = subprocess.run([sys.executable, str(CODE / "src" / "transcribe_file.py"),
                            str(src), stamp[11:], day])
        if r.returncode != 0:
            sys.exit("транскрибация не удалась")
        tpath = tdir / f"{stamp}.md"
        if slug:
            titled = tdir / f"{stamp}_{slug}.md"
            tpath.rename(titled)
            tpath = titled
    elif ext in SUBS:
        kind = transcript_origin.SUBS
        from vocabulary import apply as vapply, compile_rules
        # Скраб до словаря: правило с тем же словом, что имя каталога,
        # переписало бы его между «/», и игла больше не совпала бы.
        subs_raw, _scrub = privacy.scrub_local_paths(
            src.read_text(encoding="utf-8", errors="ignore"))
        entries = parse_subs(vapply(subs_raw, compile_rules(cfg)))
        if not entries:
            sys.exit("в субтитрах не нашлось реплик")
        # Второй скраб не нужен: source_mark — имя файла и размер, игла
        # начинается с «/», тело уже без пути.
        subs_text = subs_to_transcript(
            entries, stamp, source_mark(src.name, src.stat().st_size))
        safe_write.write_text(tpath, subs_text)
        speakers = sorted({sp for _, sp, _ in entries if sp})
        print(f"стенограмма из субтитров: {tpath}"
              + (f" · спикеры: {', '.join(speakers)}" if speakers else ""))
    elif ext in TEXT:
        kind = transcript_origin.TEXT
        from vocabulary import apply as vapply, compile_rules
        raw_body = src.read_text(encoding="utf-8", errors="ignore").strip()
        # Скраб до словаря — та же причина, что у субтитров выше.
        scrubbed_body, _scrub = privacy.scrub_local_paths(raw_body)
        body = vapply(scrubbed_body, compile_rules(cfg))
        if len(body) < 200:
            sys.exit("текст слишком короткий для встречи")
        # Второй скраб не нужен: source_mark — имя файла и размер, игла
        # начинается с «/», тело уже без пути.
        imported = (
            f"# Встреча {stamp} — импорт {source_mark(src.name, src.stat().st_size)}\n\n{body}\n")
        safe_write.write_text(tpath, imported)
        print(f"стенограмма из текста: {tpath}")
    else:
        sys.exit(f"не понимаю формат {ext}: жду {sorted(AUDIO | TEXT | SUBS)}")

    # Манифест компаньона (№200) — в сайдкар стенограммы событием следа ДО графа
    # и хвоста: паспорт минуток хеширует речь вместе с оговоркой, событие после
    # retro_fill означало бы вторую генерацию (Important DS входного круга); до
    # ветки «пустая запись» — огрызок с причиной обрыва и есть искомый факт
    note_phone_stop(src, tpath)
    if already is None:
        note_origin(src, tpath, kind)
    # единый хвост: граф → минутки/разбор/тезисы/архив (идемпотентно)
    print("— обновляю граф…")
    _status("processing", tpath, "updating_graph")
    graph_run = subprocess.run(
        [sys.executable, str(CODE / "src" / "graph_updater.py"), str(tpath)])
    if graph_run.returncode == EXIT_NO_GRAPH and kind != transcript_origin.AUDIO:
        # graph_updater.EXIT_NO_GRAPH: модель не дала разбор — узлов графа нет,
        # архив со стенограммой собран. Хвост (минутки/разбор) всё равно
        # пробуем: retro_fill сам переживёт лежащую модель.
        print("⚠️ модель не дала разбор — граф не обновлён; архив собран, "
              "повторите обработку позже (rebuild_transcript или «Повторить обработку»)")
    if graph_run.returncode == EXIT_NO_SPEECH:
        # В записи нет речи — генерить минутки и разбор не из чего. Раньше
        # хвост шёл дальше, и retro_fill гонял LLM по всему бэклогу встреч
        # из-за трёхсекундной пустышки: импорт случайного обрывка стоил
        # минуты полной загрузки машины (найдено 06.08 на тестовом файле).
        print(f"готово: пустая запись {stamp} — стенограмма сохранена, конвейер не нужен")
        if kind == transcript_origin.AUDIO:
            _status("no_speech", tpath)
        else:
            _status("ready", tpath, None)
        _report(args.result_json, {"kind": "meeting", "source": src.name,
                                   "size": src.stat().st_size, "no_speech": True,
                                   "stamp": stamp, "transcript": str(tpath)})
        return
    if kind == transcript_origin.AUDIO and graph_run.returncode != 0:
        if graph_run.returncode == EXIT_NO_GRAPH:
            msg = "модель не дала разбор — граф не обновлён, повторите обработку"
        else:
            msg = f"graph_updater завершился {_exit_word(graph_run.returncode)} — повторите обработку"
        _status("failed", tpath, msg)
        sys.exit(msg)
    print("— догенерирую минутки/разбор/тезисы и раскладываю архив…")
    # только своя стенограмма: обход всех 302 звал archive_meeting и переиндексацию
    # архива на каждую (DS I4 по №309); догон чужих пропусков — ручной прогон без аргумента
    tail_run = subprocess.run([sys.executable, str(CODE / "src" / "retro_fill.py"), str(tpath)])
    if kind == transcript_origin.AUDIO and tail_run.returncode != 0:
        msg = f"хвост обработки (retro_fill) завершился {_exit_word(tail_run.returncode)} — повторите обработку"
        _status("failed", tpath, msg)
        sys.exit(msg)
    # исходник — рядом с материалами встречи (APFS-клон: без лишнего места)
    # без графа в конфиге — не Path("") (это «.», глоб от CWD демона; DS r2 M1 / GLM r2 M5 по #559)
    graph = graphs.graph_dir(cfg)
    folder = archive_folder_for(graph, stamp) if graph else None
    archived: pathlib.Path | None = None
    if folder is None:
        print(f"папка архива встречи {stamp} не найдена — исходник в архив не скопирован")
    else:
        dest = folder / f"Исходник{src.suffix.lower()}"
        if not dest.exists():
            subprocess.run(["cp", "-c", str(src), str(dest)],
                           capture_output=True)
        if dest.exists():
            archived = dest
    print(f"готово: встреча {stamp} в архиве и графе")
    if graph_run.returncode == EXIT_NO_GRAPH:
        # Список встреч показывает ошибку с кнопкой «Повторить обработку» —
        # тот же путь, что у демона, когда модель лежала
        _status("failed", tpath, "модель не дала разбор — граф не обновлён, повторите обработку")
    elif graph_run.returncode:
        # Любой другой ненулевой код — падение разбора (трейсбек, конфиг,
        # сигнал): «готово» тут было бы ложью, пересборка на тот же случай
        # пишет ошибку (Critical GLM r1 по #502)
        _status("failed", tpath, f"graph_updater завершился {_exit_word(graph_run.returncode)} — повторите обработку")
    elif tail_run.returncode:
        # Хвост (минутки/разбор/тезисы) упал: retro_fill глотает отказы модели
        # сам, ненулевой код — падение или конфиг; «готово» без минуток
        # висело бы навсегда (критика GLM r2 по #502)
        _status("failed", tpath, f"хвост обработки (retro_fill) завершился {_exit_word(tail_run.returncode)} — повторите обработку")
    else:
        _status("ready", tpath, _note_for(cfg, tpath))
    _report(args.result_json, {"kind": "meeting", "source": src.name,
                               "size": src.stat().st_size, "stamp": stamp,
                               "transcript": str(tpath),
                               "archive_source": str(archived) if archived else None})


def _status(method: str, transcript: pathlib.Path, *args) -> None:
    """Статус встречи для приложения — как у демона и пересборки: иначе
    импортированная встреча живёт только на вкладке импорта, а в списке
    встреч её нет (поле 05.09: две записи с телефона разобраны, разложены в
    граф и архив — и невидимы). Прогресс не смеет ронять импорт."""
    try:
        getattr(MeetingStatusStore(_root()), method)(transcript, *args)
    except Exception as e:  # noqa: BLE001
        print(f"статус встречи не записан ({type(e).__name__}: {e})")


def _exit_word(code: int) -> str:
    """Код возврата словами для человека: «сигналом 9», а не «кодом -9» (GLM r2 по #502)."""
    return f"сигналом {-code}" if code < 0 else f"с кодом {code}"


def _note_for(cfg: dict, transcript: pathlib.Path) -> pathlib.Path | None:
    try:
        return find_meeting_note(cfg, transcript)
    except Exception:  # noqa: BLE001 — статус важнее ссылки на заметку
        return None


def run_child(cmd: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    """Дочерний импорт в своей сессии процессов и с потолком времени.

    Ребёнок без потолка держал скан и воркер импорта приложения навсегда (аудит
    13.09, DS I1); трёхчасовая запись при RTF ~28x — минуты, два часа — потолок с
    запасом на диаризацию и граф. kill одного ребёнка оставлял внуков
    (transcribe_file, graph_updater) дописывать стенограмму после метки ошибки —
    поэтому своя сессия и killpg (DS/GLM r1 по #559). Шов для тестов: подменяют
    его, а не subprocess.run."""
    # байты и своё декодирование: `errors=` у Popen бракует semgrep (CI lint), а
    # UnicodeDecodeError на выводе ребёнка ронять скан не должен
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    limit = IMPORT_CHILD_TIMEOUT if timeout is None else timeout
    dec = lambda b: (b or b"").decode("utf-8", "replace")  # noqa: E731
    try:
        out, err = proc.communicate(timeout=limit)
        return subprocess.CompletedProcess(cmd, proc.returncode, dec(out), dec(err))
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            # потомок в непрерываемом read на сетевом маунте не отпустит трубу и после
            # SIGKILL — второй потолок, иначе скан висит навсегда (GLM r2 M1 по #559)
            out, err = proc.communicate(timeout=60)
        except subprocess.TimeoutExpired:
            for pipe in (proc.stdout, proc.stderr):
                if pipe:
                    pipe.close()
            out, err = b"", b""
        return subprocess.CompletedProcess(
            cmd, 124, dec(out),
            dec(err) + f"\nимпорт не уложился в {limit / 3600:.0f} ч — прерван вместе с потомками")


def _scan_one(f: pathlib.Path, done: pathlib.Path, keep_days: float) -> bool:
    """Один файл папки импорта: ребёнок → done/ с сайдкаром (True) или метка
    ошибки (False)."""
    result_path = f.with_name(f".{f.name}.import-result.json")
    result_path.unlink(missing_ok=True)
    try:
        # Вывод ребёнка собираем, а не пускаем в свой stdout целиком:
        # приложение читает наш stdout через трубу, и мегабайт логов
        # транскрибации подвесил бы импорт на полном буфере. Наружу —
        # хвост, в метку ошибки — тоже хвост.
        r = run_child([sys.executable, str(CODE / "scripts" / "import_meeting.py"),
                       str(f), "--result-json", str(result_path)])
        lines = [ln for ln in (r.stdout + "\n" + r.stderr).splitlines() if ln.strip()]
        for ln in lines[-8:]:
            print(f"  {ln}")
        if r.returncode == 0:
            dest = free_name(done, f.name)
            imported_at = time.time()
            meta = _read_json(result_path) or {}
            # Сайдкар ДО переноса: обрыв между ними оставлял копию без штампа,
            # и аудио-«Исходник» в архиве жил бы вечно; сайдкар без файла —
            # сирота, её убирает уборка (GLM r2 по #496)
            _write_json(imported_sidecar(dest), {
                **meta,
                "source": f.name,
                "imported_at": imported_at,
                "keep_days": keep_days,
                "delete_after": imported_at + keep_days * 86400,
            })
            f.rename(dest)
            manifest = phone_manifest(f)
            if manifest.exists():
                # пара едет в done/ вместе, под именем аудио ПОСЛЕ уникализации:
                # иначе манифест остался бы у следующего файла с тем же именем
                manifest.replace(phone_manifest(dest))
            forget_seen_marker(f)
            error_marker(f).unlink(missing_ok=True)
            return True
        _write_json(error_marker(f), {
            "failed_at": time.time(),
            "code": r.returncode,
            "message": (lines[-1] if lines else f"код {r.returncode}")[:300],
            "tail": lines[-20:],
        })
        # Маркер покоя размера НЕ трогаем: он и есть доказательство, что файл
        # отстоял свои 30 с; сброс заставлял «Повторить» ждать заново
        # (GLM r2 и DS r2 по #496 — против моей правки по DS r1)
        print(f"импорт {f.name} не удался (код {r.returncode}) — файл остаётся, "
              f"повтор: кнопка «Повторить» или --retry-failed")
        return False
    finally:
        result_path.unlink(missing_ok=True)


def import_voice_note(src: pathlib.Path, diary: bool) -> None:
    """Голосовая заметка/дневник с телефона → тот же конвейер, что диктовка.

    m4a → wav 16k (afconvert, штатный macOS) → STT → dictate_note --text:
    модель чистит, вытаскивает идеи и задачи, кладёт в граф или Дневник.
    """
    import subprocess as sp
    import tempfile

    sys.path.insert(0, str(CODE / "src"))
    import soundfile as sf
    from stt import STT

    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        wav = pathlib.Path(f.name)
    try:
        conv = sp.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1",
                       str(src), str(wav)], capture_output=True, text=True)
        if conv.returncode != 0:
            sys.exit(f"afconvert не смог: {conv.stderr.strip()[:200]}")
        audio, sr = sf.read(wav, dtype="float32")
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        text = STT(_cfg()).transcribe(audio, sr).strip()
    finally:
        wav.unlink(missing_ok=True)
    if len(text) < 3:
        sys.exit("в записи не расслышалось ни слова")
    # Момент — из записи (метаданные контейнера, как у встреч), а не время
    # импорта: заметка вчерашнего вечера иначе ложилась в сегодняшний дневник
    # под временем синка (аудит 13.09, GLM I3 / DS M4)
    moment, why = meeting_moment(src)
    if why:
        print(why)
    mode = ["--diary"] if diary else []
    r = sp.run([sys.executable, str(CODE / "src" / "dictate_note.py"), "--text",
                "--moment", f"{moment:%Y-%m-%d %H:%M}", *mode],
               input=text, text=True)
    if r.returncode != 0:
        sys.exit("конвейер заметки завершился с ошибкой")
    print(f"голосовая {'дневниковая ' if diary else ''}заметка обработана: {src.name}")


if __name__ == "__main__":
    main()
