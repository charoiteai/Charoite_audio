"""Где лежат рабочие данные Чароита.

Раньше каждый модуль выводил корень из собственного положения:

    ROOT = pathlib.Path(__file__).resolve().parent.parent

Пока код и данные жили в одной папке (склонированный репозиторий), это
работало. С вложенным в приложение python-контуром код переехал внутрь
бандла — а бандл подписан и доступен только на чтение. Писать записи,
стенограммы и логи туда нельзя, да и не нужно: код принадлежит поставке,
данные — человеку.

`CHAROITE_ROOT` разводит одно и другое. Приложение указывает рабочую папку
явно; МОДУЛЬ, спрашивающий корень, без переменной по-прежнему получает его
из положения файла.

Точка ВХОДА — другое дело: она корень называет, а не спрашивает, и делает
это через `require_data_root()`, который без явного источника отказывает.
Переспросить канон и выдать его догадку за решение владельца нельзя: ответ
лёг бы в состояние процесса и уехал детям в окружении (№332).

Корней ДВА, и путать их нельзя:

* `resolve_root()` — корень ДАННЫХ: `transcripts/`, `recordings/`, `logs/`,
  `config/config.yaml`. Слушается `CHAROITE_ROOT`.
* `code_root()` — корень КОДА: `src/`, `scripts/`. Считается один раз, от
  положения самого канона, и переменную не слушает — код лежит там, где лежит.

Половину контракта знал только Swift-слой, и это стоило дорого: 26 мест
в python ходили за кодом через корень данных (`ROOT / "src" / …`). В
репозитории оба корня совпадают, поэтому дефект был невидим; во вложенной
установке `src/` в папке данных нет, и всё это молча умирало — включая
восстановление оборванной встречи, после чего ретеншн добивал её запись
(аудит 0.46.0, P0-2 и P0-8).
"""
from __future__ import annotations

try:
    import fcntl
except ImportError:  # Windows: F_GETPATH / F_FULLFSYNC отсутствуют
    fcntl = None  # type: ignore[assignment]
import contextlib
import dataclasses
import errno
import hashlib
import os
import pathlib
import shutil
import sys
import threading
import time
import typing


#: Корень данных, НАЗВАННЫЙ точкой входа. Пока не назван — выводится, как
#: раньше. Владелец здесь, а не у потребителя: корень один на процесс, и
#: спрашивают его все слои. Пока сеттер стоял в графовом модуле, процесс мог
#: разъехаться сам с собой — граф читал названный корень, а слой моделей
#: выводил свой из положения файла (круг 1 по коду №327, DS C2).
_given: pathlib.Path | None = None

#: ОТКУДА взялся действующий корень: «назвал владелец» или «вывели догадкой».
#: Значение само по себе этого не помнит, а разница существенная: догадку
#: точка входа не вправе принять молча за решение человека — ровно поэтому
#: `use_data_root(resolve_root(__file__))` и был дефектом (круг 2 по коду
#: №332, DS C2).
_origin: str | None = None

#: Проверка «корень уже назван?» и запись — одно действие. Потоки у демона
#: есть, и два вызова без замка оба увидели бы «не назван»: победил бы
#: последний, ровно тот тихий второй корень, который отказ и запрещает
#: (круг 2 по коду №327, DS M1).
_lock = threading.Lock()

#: Публикация корня для детей — пара «опубликовать/отозвать», а не отметка
#: «моё значение». Отличать своё эхо ПО ЗНАЧЕНИЮ нельзя: приложение ставит
#: переменную до старта, канон записывает туда же нормализованный тот же
#: путь, и дальше они равны по построению — маскируя эхо, сброс выбрасывал
#: заодно решение владельца, и процесс уходил на корень КОДА, то есть в
#: бандле на подписанный read-only `.app` (круг 5 по коду №327, DS C1).
#: Поэтому помним ДВЕ вещи: опубликовали ли мы что-нибудь и что лежало в
#: переменной до первой публикации.
_published: str | None = None
_before_env: str | None = None


def normalize_root(path) -> pathlib.Path:
    """Значение от человека → абсолютный корень данных. Пусто — отказ.

    Одно правило нормализации на проект. Пустая и пробельная строка — не
    путь: `pathlib.Path("").resolve()` это текущий каталог процесса, а
    `Path(" ")` — подкаталог с пробелом в имени. Обе догадки молча уводят
    записи, стенограммы и граф туда, откуда запустили, — ровно дефект
    карточки №36, из-за которого граф писался в одно место, а искался в
    другом. Отказ громче ошибки в пути (круг 1 по коду №327, обе головы).

    Вырожденная точка отсекается отдельно, и это не перестраховка:
    `pathlib.Path("")` — это уже `PosixPath('.')`, объект истинный, и до
    проверки «пусто» доезжает строка `"."`. То есть пустое значение,
    завёрнутое в `Path` где-то по дороге (типовая форма для скриптов:
    `Path(os.environ.get("CHAROITE_ROOT", ""))`), проходило гейт, который
    для той же пустой строки отказывал (круг 2 по коду №327, GLM I1).
    """
    s = str(path or "").strip()
    if not s or s == ".":
        raise ValueError(
            "корень данных не задан: пустое значение — не путь, а текущий "
            "каталог процесса")
    return pathlib.Path(s).expanduser().resolve()


def inside_app_bundle(path) -> bool:
    """Лежит ли путь внутри бандла приложения: сам `X.app` или глубже.

    В бандле только код — подписанный и доступный на чтение. Корень данных там
    ломает подпись первой же записью, а под App Translocation не пишется вовсе
    (№489). Бандл — каталог `*.app` с `Contents/` внутри, а не любое имя с таким
    суффиксом: папка «Journal.app», выбранная человеком под данные, бандлом не
    является (выходной круг 1 по №489, M2). Регистр суффикса не важен: файловая
    система macOS его не различает."""
    p = pathlib.Path(path)
    return any(a.name.lower().endswith(".app") and (a / "Contents").is_dir() for a in (p, *p.parents))


def use_data_root(path, *, replace: bool = False, origin: str = "owner") -> pathlib.Path:
    """Точка входа называет корень данных процесса.

    Пока код и данные лежали в одном дереве, корень можно было вывести из
    положения файла. Отдельно поставленный пакет так не может: рядом с ним
    `site-packages`, а не чужие встречи и конфиг. Выведенный оттуда путь —
    не ошибка в вычислении, а ответ на другой вопрос: где лежит КОД.

    Корень уезжает и в окружение: дети процесса (ночные скрипты, индексатор,
    облачный воркер) считают его сами и иначе судили бы о живой встрече по
    чужому `logs/daemon.lock`. Окружение — единственный канал, общий с
    детьми (круг 1 по коду №327, DS I2).

    Второй вызов с ДРУГИМ корнем — отказ, а не тихая перезапись: объекты,
    собранные до него, продолжают писать в старый каталог, а собранные
    после — читать новый. Писатель в одном месте, читатель в другом — тот
    же класс, что и №36. Повтор с тем же значением безвреден и разрешён.

    Действующим корень делает не только эта запись: `CHAROITE_ROOT` ставит
    приложение ещё до старта, и от неё уже посчитаны пути в модулях, которые
    импортировались раньше. Сравнивать только со своей записью мало — при
    пустой записи второй корень проходил молча, и процесс получал два
    (круг 2 по коду №327, DS C2).

    `replace=True` — смена без окна: снятие старого и запись нового идут под
    одним замком, поэтому состояния «корня нет вовсе» не возникает ни на миг
    (промежуток между «забыть» и «назвать» отвечал бы корнем КОДА — в
    бандловой установке это подписанный read-only `.app`, куда ребёнок из
    этого окна попробовал бы писать; круг 3 по коду №327, DS I1).

    Ключ — для тестов и будущего реплея стадий (№324), и в тексте отказа он
    НЕ упомянут сознательно: рецепт в сообщении об ошибке читается как
    разрешение, и разработчик, наткнувшийся на охранник, обходит его вместо
    того, чтобы понять, почему корень уже назван. Объекты, собранные до
    смены, продолжают писать по старому пути — охранник заведён ровно от
    этого (круг 4 по коду №327, DS I1).

    Корень внутри бандла приложения — отказ `RootNotNamed`, как ненайденный:
    приложение его туда не кладёт никогда, а человек, пошедший по рецепту
    «cd в бандл», легко называет `CHAROITE_ROOT=$PWD` — и установщик движка
    писал бы сотни мегабайт в подписанный `.app` (входной круг 2 по №489, I2).
    Правило здесь, при рождении корня, а не у каждого писателя.
    """
    root = normalize_root(path)
    if inside_app_bundle(root):
        raise RootNotNamed(
            f"корень данных {root} лежит внутри бандла приложения — там только код, "
            "подписанный и доступный на чтение. Передайте CHAROITE_ROOT=/путь/к/данным: "
            "папку данных (в приложении — «Папка данных» в Настройках)")
    with _lock:
        global _given
        действующий = None if replace else (_given or _from_env())
        if действующий is not None and действующий != root:
            raise RuntimeError(
                f"корень данных процесса уже назван ({действующий}), второй "
                f"({root}) разошёлся бы с уже отведёнными путями")
        global _published, _before_env
        if _published is None:                 # первая публикация в процессе
            _before_env = os.environ.get("CHAROITE_ROOT")
        global _origin
        _given = root
        _origin = origin
        _published = str(root)
        os.environ["CHAROITE_ROOT"] = _published
    return root


def forget_data_root() -> None:
    """Отозвать публикацию корня: переменная — как до неё, процесс — без корня.

    Дверь для тех, кто следом называет корень заново или заканчивает работу:
    тест между прогонами, утилита на выходе. Штатная смена корня идёт не
    через неё, а через `use_data_root(..., replace=True)` — там окна без
    корня не бывает.

    Дверь отзывает ПУБЛИКАЦИЮ: в переменной снова оказывается то, что лежало
    там до первой записи канона — решение приложения, если оно было, и ничего,
    если его не было. Это и есть возврат мира в состояние до вызова:

    * процесс, которому корень назвало приложение, после сброса продолжает
      отвечать корнем приложения — а не корнем КОДА, куда его уводила
      прежняя попытка маскировать своё эхо по значению (круг 5, DS C1);
    * процесс, назвавший корень сам, после сброса не знает его — и волен
      назвать заново (круг 4, DS C1);
    * если между публикацией и отзывом в переменную записал кто-то третий,
      его значение остаётся, и процесс отвечает им: дверь возвращает СВОЮ
      запись, а не откатывает переменную вслепую (круг 6, DS I1; круг 7,
      DS I3 — это выбор, а не побочный эффект, и он закреплён таблицей
      переходов в тестах);
    * дети в обоих случаях получают то же, что получили бы без нашей
      публикации (круг 3, DS I1).
    """
    global _given, _published
    with _lock:
        _given = None
        global _origin
        _origin = None
        if _published is not None:
            # Возвращаем только СВОЮ запись: если между публикацией и отзывом
            # в переменную положил кто-то третий, его значение — не наше дело.
            # Безусловный откат выбрасывал бы чужую запись (при пустом
            # `_before_env` — вовсе), а это новый класс «чужое пропало»
            # (круг 6 по коду №327, DS I1).
            if os.environ.get("CHAROITE_ROOT") == _published:
                if _before_env is None:
                    os.environ.pop("CHAROITE_ROOT", None)
                else:
                    os.environ["CHAROITE_ROOT"] = _before_env
            _published = None


def _from_env() -> pathlib.Path | None:
    """Корень из окружения; пусто и пробельное — не задан.

    Что лежит в переменной — то и действует: пока публикация канона не
    отозвана, там его значение, после отзыва — то, что было до неё.
    Различать своё и чужое ПО ТЕКСТУ невозможно, и попытка это делать стоила
    круга (DS C1 круга 5).
    """
    env = (os.environ.get("CHAROITE_ROOT") or "").strip()
    return pathlib.Path(env).expanduser().resolve() if env else None


class RootNotNamed(RuntimeError):
    """Точка входа не сказала, где данные, а догадываться за неё нельзя.

    Отдельный тип, а не текст: отказ переживает границу процесса (приложение
    перезапускает демона и читает его вывод), и отличать «корень не назван»
    от любого другого падения по подстроке — тот же класс, что причина отказа
    записи строкой вместо значения (№277).
    """


def require_data_root(module_file: str, *, guess_from_code: bool = False) -> pathlib.Path:
    """Назвать корень данных процесса — вызов для ТОЧКИ ВХОДА, не для модуля.

    Разница с `resolve_root` принципиальная. Модуль СПРАШИВАЕТ корень и
    вправе получить ответ. Точка входа его НАЗЫВАЕТ, и источник у названия
    должен быть явный: окружение (его ставит приложение детям, launchd-агент
    и рецепт запуска) — либо осознанное «возьми корень кода», выписанное в
    самом вызове.

    Почему не `use_data_root(resolve_root(__file__))`, как делал демон: этот
    вызов не называет корень, а УЗАКОНИВАЕТ догадку. Ответ третьего пункта
    канона (положение файла) ложится в `_given` и публикуется в окружение —
    дети читают догадку как решение владельца, а `_given` сильнее переменной,
    то есть любой позднейший отказ в каноне до этого процесса уже не
    доберётся (входной круг по №332, DS C1).

    `guess_from_code=True` — та же догадка, но названная вслух: ручной прогон
    из checkout, бенчмарк, разовая миграция. Она видна в строке вызова, а не
    прячется в библиотеке; машинной проверки на неё пока нет — правило гейта
    «исполнимый файл, спрашивающий канон, обязан назвать корень» живёт
    карточкой №338, и до неё это граница на совести вызывающего.

    Порядок источников: сначала СОСТОЯНИЕ канона, потом переменная. Наоборот
    нельзя: `use_data_root` публикует своё значение в `CHAROITE_ROOT`, и
    конструктор, спрашивающий только окружение, принял бы собственное эхо
    канона за решение владельца — а при расхождении `_given` с переменной
    вернул бы наружу голый `RuntimeError` мимо `RootNotNamed` (круг 1 по коду
    №332, DS I1).
    """
    if _given is not None:
        if _origin == "guess" and not guess_from_code:
            # корень процессу уже дали, но ДОГАДКОЙ — принять её за решение
            # владельца значит вернуть ровно тот дефект, от которого заведён
            # этот конструктор (круг 2 по коду №332, DS C2)
            raise RootNotNamed(
                f"корень данных этого процесса ({_given}) выведен догадкой, а не назван. "
                f"Передайте CHAROITE_ROOT=/путь/к/данным или назовите догадку явно")
        return _given                      # корень этого процесса уже назван владельцем
    из_окружения = _from_env()
    if из_окружения is not None:
        return use_data_root(из_окружения)
    if guess_from_code:
        return use_data_root(code_root(module_file), origin="guess")
    raise RootNotNamed(
        "корень данных не назван: где лежат записи, стенограммы и граф — "
        "знает тот, кто запускает, а не этот файл. Передайте "
        "CHAROITE_ROOT=/путь/к/данным в окружении процесса "
        f"(запуск: {pathlib.Path(module_file).name})")



def name_data_root_or_exit(module_file: str, *, guess_from_code: bool = False) -> pathlib.Path:
    """Дверь ТОЧКИ ВХОДА без своего канала к приложению: назвать корень данных
    или выйти кодом `EXIT_ROOT_UNNAMED` с рецептом в stderr.

    `require_data_root` отказывает исключением — его ловит демон, у которого к
    приложению свой канал (`status` с `error: True`). Остальным входам нужен
    один исход, который прочитают приложение, launchd и проба приёмки: строка
    с рецептом и код отказа. Копия try/except в каждом хвосте — десять мест
    (девять модулей и импорт встречи), где текст и код разъедутся; дверь одна (№340).

    Коды выхода берутся на вызове, а не на импорте: канон тянут все слои, и
    платить за импорт `exit_codes` должен только тот, кто отказывает.
    """
    try:
        return require_data_root(module_file, guess_from_code=guess_from_code)
    except RootNotNamed as отказ:
        import sys
        from exit_codes import EXIT_ROOT_UNNAMED
        имя, текст = pathlib.Path(module_file).name, str(отказ)
        # имя входа — один раз: рецепт конструктора обычно уже его называет
        print(текст if имя in текст else f"{имя}: {текст}", file=sys.stderr)
        raise SystemExit(EXIT_ROOT_UNNAMED) from None


def root_is_named() -> bool:
    """Известен ли процессу корень данных: назван точкой входа или `CHAROITE_ROOT`,
    либо явно взят из кода (`--угадай-корень` демона кладёт его в `_given`).

    Корень, который `resolve_root` молча вывел из положения файла, — не
    известен: он верен только для данных в дереве кода, и по нему нельзя судить
    о чужом процессе, например об идущей встрече (№725).
    """
    return _given is not None or _from_env() is not None


def resolve_root(module_file: str) -> pathlib.Path:
    """Корень ДАННЫХ для модуля.

    Порядок: названный точкой входа → `CHAROITE_ROOT` → корень кода.
    Названный сильнее переменной: он единственный не догадка. Корень кода
    остаётся последним и верен, только пока данные лежат в том же дереве,
    что и код (запуск из склонированного репозитория).

    Третий ответ — `code_root`, а не свой подъём от `module_file`: своя
    копия правила «две ступени вверх» жила здесь отдельно от `code_root` и
    для модуля, переехавшего в `src/<пакет>/<модуль>.py`, молча дала бы
    корнем данных каталог пакета, а не корень дерева (входной круг №331, обе
    головы; одна пакетная форма — №424).
    Пустое значение переменной считаем незаданным: `CHAROITE_ROOT=` в
    окружении иначе увёл бы все пути в текущий каталог.
    """
    if _given is not None:
        return _given
    из_окружения = _from_env()
    if из_окружения is not None:
        return из_окружения
    return code_root(module_file)


#: Где канон лежит в корне кода. Корень выводится из этого места один раз и
#: сверяется с ним же: переезд канона (фаза core перевода в пакеты) без правки
#: этой строки — отказ на импорте, а не тихо съехавший корень. То же место
#: знает модель раскладки (`ENV_ROOT_OWNER` в `scripts/layout_map.py`); что оба
#: описания совпадают и что форма плоская, держит тест канона.
_CANON_IN_CODE_ROOT = ("src", "charoite_paths.py")


def _code_root_of_canon() -> pathlib.Path:
    """Корень КОДА по месту самого канона — единственный вывод на процесс.

    Сверок две. Канон лежит в `<корень>/src/charoite_paths.py`, и рядом с его
    `src/` есть `scripts/` — это определение корня кода, а не догадка: одного
    имени родителя мало, в модуле с родителем `src` внутри пакета
    (`<корень>/src/<пакет>/src/charoite_paths.py`) оно тоже `src`, и корнем
    молча стал бы каталог пакета (круг 1 по коду №331, Opus I1; форма — №424).
    """
    сам = pathlib.Path(__file__).resolve()
    корень = сам.parents[len(_CANON_IN_CODE_ROOT) - 1]
    if корень.joinpath(*_CANON_IN_CODE_ROOT) != сам or not (корень / "scripts").is_dir():
        raise RuntimeError(
            f"канон корней лежит в {сам}, а не в <корень кода>/"
            f"{'/'.join(_CANON_IN_CODE_ROOT)} рядом со scripts/: корень кода отсюда "
            "не выводится. Переносите канон вместе с _CANON_IN_CODE_ROOT")
    return корень


#: Корень кода: `CODE_ROOT / "src"`, `CODE_ROOT / "scripts"`. Один на процесс:
#: каждый вход кладёт в `sys.path` свой `src/` и берёт канон оттуда, так что
#: канон и вызывающие лежат в одном дереве.
CODE_ROOT = _code_root_of_canon()


def code_root(module_file: str) -> pathlib.Path:
    """Корень КОДА для модуля: папка, в которой лежат `src/` и `scripts/`.

    `CHAROITE_ROOT` здесь не спрашивается сознательно: путь к соседнему модулю
    или скрипту обязан вести в дерево кода, а не в папку с данными
    пользователя.

    Корень не выводится из `module_file`. Раньше каждый вызывающий получал
    `parent.parent` от своего файла, и это держалось, пока все они лежали на
    одну ступень ниже корня (`src/*.py`, `scripts/*.py`). Модуль пакета лежит
    глубже (`src/<пакет>/x.py`), и тот же подъём дал бы каталог пакета
    (входной круг №331; одна пакетная форма — №424). Файл вызывающего только
    сверяется: лежит вне дерева, из которого загружен канон, — значит, процесс
    собран из двух деревьев, и отказ громче, чем пути к соседям из чужой копии.

    Граница сверки названа честно: она проверяет «файл внутри дерева канона», а
    не «файл из того же checkout». Дерево, вложенное в корень (рабочее дерево
    git внутри репозитория, пакет в `.venv`), проходит и получает внешний
    корень. Сегодня туда никто не попадает — каждый вход кладёт первым свой
    `src/` (круг 1 по коду №331, Opus M1).
    """
    файл = pathlib.Path(module_file).resolve()
    if not файл.is_relative_to(CODE_ROOT):
        raise RuntimeError(
            f"{файл} лежит вне дерева кода {CODE_ROOT}, из которого загружен "
            "канон корней: процесс собран из двух деревьев, и пути к соседним "
            "модулям вели бы в чужую копию")
    return CODE_ROOT


#: Маска прав для всего, что пишет конвейер: владельцу — всё, остальным — ничего.
DATA_UMASK = 0o077

#: Каталоги данных, которые обязаны быть закрыты (относительно корня данных).
PRIVATE_DIRS = ("transcripts", "recordings", "logs", "data", "config", "backups")

#: Имя каталога со снимками графов внутри корня данных.
BACKUPS_DIR = "backups"

#: Имя каталога с моделями внутри корня ДАННЫХ. Модели — не поставка: `/models/`
#: стоит в .gitignore, в подписанный бандл они не попадают, качает их скрипт
#: моделей при первом запуске. Развилка «модели — данные или код» решается здесь
#: один раз: пока её не было, диаризация искала их от корня данных, а NLI-слой от
#: корня кода, и во вложенной установке второй молча не находил ничего.
MODELS_DIR = "models"


def harden_umask() -> int:
    """Закрыть от посторонних всё, что процесс создаст дальше.

    Стенограмма встречи — это и есть чувствительные данные продукта, а
    штатный umask 022 отдавал их с правами 0644: на машине с несколькими
    учётками любой второй пользователь читал чужие переговоры целиком
    (аудит 16.08). Маска ставится один раз в точке входа и действует на
    всё, что процесс откроет потом, — включая файлы, которые создают
    сторонние библиотеки (кэши моделей, индексы).

    Возвращает прежнюю маску — на случай, если вызывающему нужно вернуть.
    """
    return os.umask(DATA_UMASK)


def secure_dir(path: pathlib.Path) -> pathlib.Path:
    """Создать каталог данных и убедиться, что он закрыт (0700).

    `mkdir(mode=)` не помогает для уже существующего каталога, а именно
    такие остались у всех, кто ставил Чароит до этой правки, — поэтому
    права выставляются всегда, а не только при создании.
    """
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass  # каталог может лежать на ФС без прав (iCloud, сетевой том)
    return path


#: Виды служебных копий графа и их раскладка: вид → каталог зеркала графа внутри прогона
#: («» — сам прогон: `<прогон>/<путь в графе>`; «files» — `<прогон>/files/<путь в графе>`),
#: None — своя раскладка, её обход живёт у забывания отдельно (облачный карантин).
#: «Забыть встречу» обходит ВСЕ виды реестра; вид без записи здесь `graph_backups` не
#: выдаёт вовсе. Пока виды перечислялись у забывания руками, копии разовой правки поручений,
#: уборки копий и контроля задач переживали «забыть» — вместе с текстом поручений в
#: манифестах (Opus I1 круга 2 по коду №366).
GRAPH_BACKUP_KINDS: dict[str, str | None] = {
    "cloud_backup": "",
    "cloud_quarantine": None,
    "dedup_copies": "",
    "fix_action_items": "",
    "tasks_control": "files",
}


def legacy_graph_backups(graph: pathlib.Path, kind: str = "cloud_backup",
                  root: pathlib.Path | None = None) -> pathlib.Path:
    """Куда класть служебные снимки графа — ВНЕ синхронизируемой папки.

    Раньше снимок ложился внутрь самого графа (`<граф>/.cloud_backup/`), а
    граф живёт в iCloud. Каждая облачная правка копирует граф целиком, и к
    21.08 в хранилище Обсидиана лежало 48 122 служебных файла на 1.7 ГБ —
    из 58 260 файлов и 1.9 ГБ всего архива. Синхронизировать этот балласт
    круглосуточно пытались `fileproviderd` (127% CPU), `bird`, `fseventsd`
    и `filecoordination`: больше двух ядер уходило в никуда, а живой записи
    в это время не хватало процессора — стенограмма отставала и рвалась.

    Снимок — служебные данные конвейера, ему место рядом с `logs` и `data`:
    те же права 0700, никакой отправки в облако. Имя графа берём у самой
    папки, чтобы снимки разных графов не смешались.

    Вид — только из `GRAPH_BACKUP_KINDS`: незнакомый вид — ValueError, чтобы новая копия
    графа не родилась мимо забывания.
    """
    _check_graph_backup_kind(kind)
    return _graph_backups_resolved(pathlib.Path(graph).resolve(), kind, root)


def _check_graph_backup_kind(kind: str) -> None:
    if kind not in GRAPH_BACKUP_KINDS:
        raise ValueError(f"вид копий графа {kind!r} не в GRAPH_BACKUP_KINDS — "
                         "впишите его с раскладкой, иначе «забыть встречу» его не обойдёт")


def _graph_backups_resolved(graph: pathlib.Path, kind: str = "cloud_backup",
                            root: pathlib.Path | None = None) -> pathlib.Path:
    """Exact legacy layout for an already established spelling; no graph IO."""
    _check_graph_backup_kind(kind)
    digest = hashlib.sha256(str(graph).encode("utf-8")).hexdigest()[:8]
    base = (root or resolve_root(__file__)) / BACKUPS_DIR / f"{graph.name}-{digest}"
    return base / kind


def _physical_graph_win32(graph: pathlib.Path) -> tuple[pathlib.Path, tuple[int, int]]:
    """Windows-ветка physical_graph: хэндл каталога, финальный путь и (st_dev, st_ino)."""
    import ctypes
    from ctypes import wintypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class _BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", _FILETIME),
            ("ftLastAccessTime", _FILETIME),
            ("ftLastWriteTime", _FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    get_final = kernel32.GetFinalPathNameByHandleW
    get_final.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    get_final.restype = wintypes.DWORD
    get_info = kernel32.GetFileInformationByHandle
    get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_BY_HANDLE_FILE_INFORMATION)]
    get_info.restype = wintypes.BOOL
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [wintypes.HANDLE]
    close_handle.restype = wintypes.BOOL

    invalid = ctypes.c_void_p(-1).value
    handle = create_file(str(graph), 0, 7, None, 3, 0x02000000, None)
    if not handle or handle == invalid:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = _BY_HANDLE_FILE_INFORMATION()
        if not get_info(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not (info.dwFileAttributes & 0x10):
            raise NotADirectoryError(errno.ENOTDIR, "Not a directory", str(graph))
        buf = ctypes.create_unicode_buffer(4096)
        n = get_final(handle, buf, len(buf), 0)
        if n >= len(buf):
            buf = ctypes.create_unicode_buffer(n + 1)
            n = get_final(handle, buf, len(buf), 0)
        if n == 0 or n >= len(buf):
            raise ctypes.WinError(ctypes.get_last_error())
        raw_path = buf.value
        if raw_path.startswith("\\\\?\\UNC\\"):
            raw_path = "\\\\" + raw_path[8:]
        elif raw_path.startswith("\\\\?\\"):
            raw_path = raw_path[4:]
        representative = pathlib.Path(raw_path)
        estale = getattr(errno, "ESTALE", errno.EINVAL)
        if not representative.is_absolute():
            raise OSError(estale, "physical graph path is not absolute", str(graph))
        identity = (info.dwVolumeSerialNumber, (info.nFileIndexHigh << 32) | info.nFileIndexLow)
        for candidate in (graph, representative):
            current = candidate.stat()
            if (current.st_dev, current.st_ino) != identity:
                raise OSError(estale, "graph identity changed", str(graph))
        return representative, identity
    finally:
        close_handle(handle)


def physical_graph(graph: pathlib.Path) -> tuple[pathlib.Path, tuple[int, int]]:
    """Existing directory proved against an open fd; never guess after failure.

    The inode pair is a transient identity witness, not a persistent storage key.
    No case or Unicode folding: distinct directories must stay distinct.
    """
    graph = pathlib.Path(graph)
    if sys.platform == "win32":
        return _physical_graph_win32(graph)
    fd = os.open(graph, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        seen = os.fstat(fd)
        if sys.platform == "darwin":
            raw = fcntl.fcntl(fd, getattr(fcntl, "F_GETPATH", 50), b"\0" * 1024)
            representative = pathlib.Path(os.fsdecode(raw.split(b"\0", 1)[0]))
        elif sys.platform.startswith("linux"):
            representative = pathlib.Path(os.readlink(f"/proc/self/fd/{fd}"))
        else:
            raise OSError(errno.ENOTSUP, "physical graph identity is unsupported", str(graph))
        if not representative.is_absolute():
            raise OSError(errno.ESTALE, "physical graph path is not absolute", str(graph))
        identity = (seen.st_dev, seen.st_ino)
        for candidate in (graph, representative):
            current = candidate.stat()
            if (current.st_dev, current.st_ino) != identity:
                raise OSError(errno.ESTALE, "graph identity changed", str(graph))
        return representative, identity
    finally:
        os.close(fd)


def graph_backups(graph: pathlib.Path, kind: str = "cloud_backup",
                  root: pathlib.Path | None = None) -> pathlib.Path:
    """Calculate the physical primary; absent graphs keep the pure legacy API.

    This calculator is also used by read-only/text-only callers. Writers must
    separately capture and lock strict ``graph_addresses``; they never use the
    missing-path compatibility result as mutation authority.
    """
    try:
        graph, _ = physical_graph(graph)
    except FileNotFoundError:
        return legacy_graph_backups(graph, kind, root)
    return _graph_backups_resolved(graph, kind, root)


@dataclasses.dataclass(frozen=True)
class GraphAddresses:
    graph: pathlib.Path
    observed: tuple[int, int]
    aliases: tuple[pathlib.Path, ...]
    primary: pathlib.Path
    lock_dirs: tuple[pathlib.Path, ...]

    def backup_root(self, kind: str) -> pathlib.Path:
        """A destination from this capture, without another filesystem lookup."""
        if kind not in GRAPH_BACKUP_KINDS:
            raise ValueError(f"unknown graph backup kind: {kind}")
        return self.primary / kind

    def bind(self, path: pathlib.Path) -> pathlib.Path:
        """Map an owned lexical path onto this physical graph, without resolving."""
        path = pathlib.Path(path).absolute()
        for alias in sorted(self.aliases, key=lambda p: len(p.parts), reverse=True):
            if path.is_relative_to(alias):
                relative = path.relative_to(alias)
                if ".." not in relative.parts:
                    return self.graph / relative
        raise ValueError(f"path is outside the captured graph: {path}")

    def mirrors(self, kind: str) -> tuple[pathlib.Path, ...]:
        if kind not in GRAPH_BACKUP_KINDS:
            raise ValueError(f"unknown graph backup kind: {kind}")
        return tuple(base / kind for base in self.lock_dirs)

    def revalidate(self) -> None:
        for alias in self.aliases:
            if physical_graph(alias) != (self.graph, self.observed):
                raise OSError(errno.ESTALE, "graph alias changed", str(alias))


def graph_addresses(graph: pathlib.Path, *, root: pathlib.Path | None = None,
                    aliases: typing.Iterable[pathlib.Path] = ()) -> GraphAddresses:
    """Strict mutation identity and only proven legacy addresses; no config IO.

    The selected argument is required evidence. Optional caller-supplied aliases
    are admitted only after proving they name that same open directory. Once
    captured, every admitted spelling becomes required revalidation evidence.
    Unknown directories and combinations of historical spellings are not scanned.
    """
    selected = pathlib.Path(graph).absolute()
    representative, observed = physical_graph(selected)
    proven = {selected, representative}
    legacy_inputs = {selected}
    for raw in aliases:
        alias = pathlib.Path(raw).absolute()
        try:
            physical, identity = physical_graph(alias)
        except (FileNotFoundError, NotADirectoryError):
            continue
        if (physical, identity) == (representative, observed):
            proven.add(alias)
            legacy_inputs.add(alias)
    primary = _graph_backups_resolved(representative, root=root).parent
    bases = {primary}
    for alias in legacy_inputs:
        resolved = alias.resolve(strict=True)
        if physical_graph(resolved) != (representative, observed):
            raise OSError(errno.ESTALE, "legacy spelling changed graph identity", str(alias))
        proven.add(resolved)
        bases.add(_graph_backups_resolved(resolved, root=root).parent)
    result = GraphAddresses(representative, observed, tuple(sorted(proven)), primary,
                            tuple(sorted(bases | {primary})))
    result.revalidate()
    return result


@contextlib.contextmanager
def graph_lock_group(group: GraphAddresses, wait: float, **kwargs):
    """Acquire the complete bounded address group, then prove it again."""
    import file_locks
    try:
        for directory in group.lock_dirs:
            secure_dir(directory)
    except OSError as e:
        kwargs.get("log", print)(f"graph lock unavailable: {e}")
        yield False
        return
    with file_locks.graph_locks(group.lock_dirs, wait, **kwargs) as taken:
        if not taken:
            yield False
            return
        try:
            group.revalidate()
        except OSError as e:
            kwargs.get("log", print)(f"graph identity unavailable: {e}")
            yield False
            return
        yield True


def graph_lock_dir(graph: pathlib.Path, root: pathlib.Path | None = None) -> pathlib.Path:
    """Каталог `cloud.lock` графа — один адрес для всех, кто берёт замок графа
    (`file_locks.graph_lock`): разбор встречи, ночь и ревизия досье, «забыть встречу»,
    разовые утилиты. Формула жила копией в шести местах (Haiku M3 n841-opus-fix2, №853):
    сменись она в одном — писатели разошлись бы по разным замкам молча.

    Без побочных эффектов: создать каталог с правами 0700 — `secure_dir` у вызывающего,
    там же решается, что делать с `OSError` (план «забыть» каталогов не создаёт)."""
    return graph_backups(graph, "cloud_backup", root=root).parent


#: Каталог журналов внутри корня данных.
LOGS_DIR = "logs"


class LogKind(typing.NamedTuple):
    """Вид файла в `logs/`: как его называют писатели и как с ним обходятся читатели.

    `stem` — префикс имени (`graph_` → `graph_<часть><суффикс>`) или, при `whole`, имя
    целиком без суффикса (`graph_unlinked` → `graph_unlinked.log`). `role`: `meeting` —
    файл одной встречи, «Забыть» стирает его по штампу правила `rule`; `shared` — общий
    файл, «Забыть» его не трогает; `lock` — замок, его не трогает и ретеншн. `sweep`:
    ретеншн стирает по сроку записей (`record_keep_days`); `any_suffix` — глоб ретеншна
    без суффикса (журнал тени и stderr её ребёнка — один вид, №478 A2)."""
    stem: str
    role: str
    rule: str | None
    suffixes: tuple[str, ...]
    sweep: bool
    whole: bool = False
    any_suffix: bool = False


#: Правила штампа журнала встречи — каким штампом писатель называет файл, а «Забыть»
#: его ищет: `minute` — `stem[:15]` (финал демона и приложение, журнал общий у двух
#: встреч минуты); `stem` — полный стем файла встречи; `graph_key` — ключ графа встречи
#: (`meeting_stamp.graph_key`), его писатель передаёт готовым.
LOG_STAMP_RULES = ("minute", "stem", "graph_key")

#: Реестр имён `logs/` (№514). Пока виды жили у писателей, ретеншна и «Забыть» тремя
#: копиями, каждый новый журнал (`recover_` №495, `nemotron_live_` №478) правил все три,
#: и копии расходились: «Забыть» искало журналы повтора минутой, а писатель называл их
#: полным стемом (круг 1 по №514, C1). Имя файла — только `meeting_log` / `log_path`.
LOG_KINDS: dict[str, LogKind] = {
    "graph": LogKind("graph_", "meeting", "minute", (".log",), sweep=True),
    "cloud_review": LogKind("cloud_review_", "meeting", "graph_key", (".log",), sweep=True),
    "retry": LogKind("retry_", "meeting", "stem", (".log",), sweep=True),
    "recover": LogKind("recover_", "meeting", "stem", (".log",), sweep=True),
    "nemotron_live": LogKind("nemotron_live_", "meeting", "stem", (".jsonl", ".err"), sweep=True,
                             any_suffix=True),
    # общий журнал графовых решений: строки несут ссылку на встречу, построчная
    # вычистка при «Забыть» — №527; ротация в .old — одно поколение. `.log` покрывает
    # и глоб вида `graph` (`graph_*.log`): политика срока у них одна, и так обязано
    # остаться (тест пересечения глобов)
    "graph_unlinked": LogKind("graph_unlinked", "shared", None, (".log", ".old"), sweep=True,
                              whole=True),
    # вывод уборки папки импорта: имя — папка владельца
    "import_prune": LogKind("import_prune-", "shared", None, (".log",), sweep=True),
    # журнал рассуждённых мутантов (№469): файл на долю прогона, строка на мутанта;
    # по нему `mutate_check --resume <ключ>` судит только несуждённых. Ретеншн по
    # сроку записей — окно возобновления, дальше журнал «истёк» и прогон с нуля
    "mutation_run": LogKind("mutation_run-", "shared", None, (".jsonl",), sweep=True),
    # отметка «пересборка идёт» под flock: unlink по имени снял бы замок прогона,
    # стартовавшего следом (mark_running); подметание под замком — №528
    "rebuild_pid": LogKind("rebuild-", "lock", None, (".pid",), sweep=False),
    # итоги бенча памяти по профилям и принятые базы (№629 ч. 2): только дописывается,
    # тревога ночи сравнивает с базой — ретеншн не трогает, иначе база пропала бы
    "memory_bench_baseline": LogKind("memory_bench_baseline", "shared", None, (".jsonl",), sweep=False,
                                     whole=True),
    # тревога бенча памяти для утреннего брифа: переписывается ночью, ретеншн не трогает
    "memory_bench_alert": LogKind("memory_bench_alert", "shared", None, (".json",), sweep=False, whole=True),
    # исход гейта слотов ночи (№630): единственная запись, почему ночь не шла — ретеншн не трогает
    "nightly_gate": LogKind("nightly_gate", "shared", None, (".json",), sweep=False, whole=True),
    # журнал вызовов модели по потребителям (№807): файл на день, только дописывается —
    # срока у него пока нет; общий ретеншн судит по mtime и сроку записи звука и стёр бы
    # журнал после двух суток простоя
    "model_calls": LogKind("model_calls-", "shared", None, (".jsonl",), sweep=False),
    # агрегированные счётчики последнего прогона шага досье без текста источников (№990):
    # перезаписывается прогоном, ретеншн не трогает
    "dossier_telemetry": LogKind("dossier_telemetry", "shared", None, (".json",), sweep=False, whole=True),
    # состояние и замок карантина повторяющихся отказов ночного досье (№1137):
    # только SHA-256 ключи и закрытые коды отказов, ретеншн не трогает
    "dossier_quarantine": LogKind("dossier_quarantine", "shared", None, (".json",), sweep=False, whole=True),
    "dossier_quarantine_lock": LogKind("dossier_quarantine", "lock", None, (".lock",), sweep=False, whole=True),
    # общие журналы, состояние и замок контроля/ревизора поручений (№998): тел поручений и
    # тем встреч не хранят, ретеншн звуковых логов их не стирает
    "tasks_control_log": LogKind("tasks_control", "shared", None, (".log",), sweep=False, whole=True),
    "task_reviser_log": LogKind("task_reviser", "shared", None, (".log",), sweep=False, whole=True),
    "task_reviser_state": LogKind("task_reviser_state", "shared", None, (".json",), sweep=False, whole=True),
    "task_reviser_lock": LogKind("task_reviser", "lock", None, (".lock",), sweep=False, whole=True),
}


def _log_kind(kind: str, suffix: str | None) -> tuple[LogKind, str]:
    if kind not in LOG_KINDS:
        raise ValueError(f"вид журнала {kind!r} не в LOG_KINDS — впишите его, иначе ретеншн "
                         "и «забыть встречу» его не увидят")
    entry = LOG_KINDS[kind]
    suffix = entry.suffixes[0] if suffix is None else suffix
    if suffix not in entry.suffixes:
        raise ValueError(f"у журнала {kind!r} нет суффикса {suffix!r} (есть {entry.suffixes})")
    return entry, suffix


def meeting_log(root: pathlib.Path, kind: str, *, stem: str | None = None,
                key: str | None = None, suffix: str | None = None) -> pathlib.Path:
    """Имя журнала встречи в `logs/` — единственный способ его назвать.

    Правило `minute` и `stem` получают стем файла встречи (`stem`), `graph_key` —
    готовый ключ графа (`key`). Только называет: каталог не создаёт, файл не открывает."""
    entry, suffix = _log_kind(kind, suffix)
    if entry.role != "meeting":
        raise ValueError(f"журнал {kind!r} — не журнал встречи ({entry.role}): его называет log_path")
    if entry.rule == "graph_key":
        if key is None or stem is not None:
            raise ValueError(f"журнал {kind!r} называется ключом графа: key=, без stem=")
        part = key
    else:
        if stem is None or key is not None:
            raise ValueError(f"журнал {kind!r} называется стемом встречи: stem=, без key=")
        part = stem[:15] if entry.rule == "minute" else stem
    return pathlib.Path(root) / LOGS_DIR / f"{entry.stem}{part}{suffix}"


def log_path(root: pathlib.Path, kind: str, part: str | None = None,
             suffix: str | None = None) -> pathlib.Path:
    """Имя общего журнала или замка в `logs/`: `whole` — без части, иначе префикс + часть."""
    entry, suffix = _log_kind(kind, suffix)
    if entry.role == "meeting":
        raise ValueError(f"журнал {kind!r} — журнал встречи: его называет meeting_log")
    if entry.whole != (part is None):
        raise ValueError(f"журнал {kind!r}: " + ("имя целиком, part не нужен" if entry.whole
                                                 else "нужна часть имени part="))
    return pathlib.Path(root) / LOGS_DIR / f"{entry.stem}{part or ''}{suffix}"


def sweep_globs(entry: LogKind) -> tuple[str, ...]:
    """Глобы ретеншна вида: пусто — ретеншн вид не трогает."""
    if not entry.sweep:
        return ()
    if entry.whole:
        return tuple(entry.stem + s for s in entry.suffixes)
    if entry.any_suffix:
        return (entry.stem + "*",)
    return tuple(f"{entry.stem}*{s}" for s in entry.suffixes)


def harden_existing(root: pathlib.Path | None = None) -> int:
    """Закрыть уже созданные данные: каталоги 0700, файлы 0600.

    Разовая миграция для установок, живших со старой маской. Считает,
    сколько путей поправила; ошибки прав на отдельных файлах не должны
    ронять запуск — встреча важнее.
    """
    base = root or resolve_root(__file__)
    fixed = 0
    for name in PRIVATE_DIRS:
        d = base / name
        if not d.exists():
            continue
        for p in [d, *d.rglob("*")]:
            try:
                want = 0o700 if p.is_dir() else 0o600
                if (p.stat().st_mode & 0o777) != want:
                    p.chmod(want)
                    fixed += 1
            except OSError:
                continue
    return fixed


# Бессрочные append-логи (mlx_server.log, daemon.err.log) росли без потолка:
# у долгоживущей установки это гигабайты кусков стенограмм на диске (аудит
# 16.08, п.7). Потолок — при старте, хвост сохраняется: именно он нужен для
# диагноза последнего сбоя.
LOG_MAX_BYTES = 20 * 1024 * 1024
LOG_KEEP_BYTES = 2 * 1024 * 1024


def trim_log(path: pathlib.Path, max_bytes: int = LOG_MAX_BYTES,
             keep_bytes: int = LOG_KEEP_BYTES) -> bool:
    """Усечь лог до хвоста, если он перерос max_bytes. True — усекали.

    Хвост режется по границе строки, чтобы первая строка не была
    обрывком; права файла не трогаются (он уже 0600). Ошибки — не повод
    ронять запуск: лог важнее отсутствия лога, но встреча важнее лога.
    """
    try:
        size = path.stat().st_size
    except OSError:
        return False
    if size <= max_bytes:
        return False
    try:
        with path.open("rb") as f:
            f.seek(size - keep_bytes)
            tail = f.read()
        cut = tail.find(b"\n")
        if 0 <= cut < len(tail) - 1:
            tail = tail[cut + 1:]
        # Через временный файл и rename: упасть между truncate и записью —
        # остаться без хвоста, ради которого всё и затевалось (круг-1 по
        # PR #377, qwen). Права — 0600 явно, не по umask вызывающего.
        tmp = path.with_name(path.name + ".trim")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)   # режим в os.open действует только при создании
        with os.fdopen(fd, "wb") as f:
            f.write(f"[лог усечён при старте: было {size} байт]\n".encode("utf-8"))
            f.write(tail)
        os.replace(tmp, path)
        return True
    except OSError:
        return False


def free_bytes(path) -> int:
    """Свободные байты тома, на котором лежит `path`.

    Одна мера на проект. Доктор спрашивает её про модели (пороги 5 и 20 ГБ),
    запись перед стартом — про эту встречу. Две независимые `disk_usage`
    молча разъехались бы.
    """
    return int(shutil.disk_usage(path).free)


def _flush_to_disk(fd: int) -> bool:
    """Данные дескриптора — на носитель; True — только если сброс прошёл. На
    macOS `os.fsync` отдаёт их только диску, а его кэш при пропаже питания
    теряется: нужен `F_FULLFSYNC`; `os.fsync` — там, где его нет. Любой отказ
    (том не умеет, EIO) — False: гарантии нет, чем бы ни кончилось."""
    full = getattr(fcntl, "F_FULLFSYNC", None) if fcntl is not None else None
    try:
        if full is not None:
            fcntl.fcntl(fd, full)
        else:
            os.fsync(fd)
    except OSError:
        return False
    return True


def flush_file(path: pathlib.Path) -> bool:
    """Файл или каталог `path` — на носитель; True — только если сброс прошёл.
    Не открылся — тоже False: гарантии нет.

    На Windows (`win32`): `FlushFileBuffers` на файле требует права записи
    (`O_RDWR`, поэтому для read-only файлов вернётся `False`), а для каталога
    без прав администратора WinAPI отказывает — проверяется существование
    каталога (NTFS журналирует операции метаданных)."""
    if sys.platform == "win32":
        p = pathlib.Path(path)
        if p.is_dir():
            return True
        try:
            fd = os.open(p, os.O_RDWR)
        except OSError:
            return False
        try:
            return _flush_to_disk(fd)
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return False
    try:
        return _flush_to_disk(fd)
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


_WIN_REPLACE_RETRIES = 7
_WIN_REPLACE_PAUSE_S = 0.025


def replace_file(tmp: pathlib.Path, target: pathlib.Path) -> None:
    """Атомарная замена `target` файлом `tmp` с ретраем при PermissionError на Windows."""
    if sys.platform != "win32":
        os.replace(tmp, target)
        return
    for _ in range(_WIN_REPLACE_RETRIES):
        try:
            os.replace(tmp, target)
            return
        except PermissionError:
            time.sleep(_WIN_REPLACE_PAUSE_S)
    os.replace(tmp, target)


def background_cmd(argv: list[str]) -> list[str]:
    """Команда фонового воркера с пониженным приоритетом (`nice` только на POSIX)."""
    return list(argv) if sys.platform == "win32" else ["nice", "-n", "10", *argv]


def background_popen_kwargs() -> dict[str, typing.Any]:
    """Параметры отвязки и приоритета фонового процесса для `subprocess.Popen/run`."""
    if sys.platform != "win32":
        return {"start_new_session": True}
    import subprocess
    flags = (
        getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )
    return {"creationflags": flags}


def background_popen_args(argv: list[str]) -> tuple[list[str], dict[str, typing.Any]]:
    """Аргументы фонового воркера с пониженным приоритетом без `nice` на Windows."""
    return (background_cmd(argv), background_popen_kwargs())


def durable_replace(tmp: pathlib.Path, target: pathlib.Path) -> bool:
    """Опубликовать готовый `tmp` под именем `target`: данные — на носитель,
    затем `replace`, затем каталог. Данные до имени — как у
    `MeetingStatusStore._write_path`; там `os.fsync` и каталог не
    сбрасывается (№572). Возвращает «данные на носителе»: True — только если
    оба сброса прошли.

    Публикует всегда, как база до №728: сбой сброса не исключение и не
    откат имени. Вызывающий снимает исходник (`.pcm`) только при True — без
    этого после краха питания под `.wav` бывал усечённый файл или нули, а
    `.pcm` рядом уже снят (opusfix8). Ошибка самого `replace` — исключение."""
    data = flush_file(tmp)
    replace_file(tmp, target)
    return flush_file(target.parent) and data
