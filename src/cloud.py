"""Какая облачная модель работает на каком шаге. Одно место вместо литералов.

Разрешение на облако выдаёт src/privacy.py, здесь — только выбор модели, когда
разрешение уже есть. Разделение не косметическое: у тумблера цена — приватность,
у модели — качество и время ответа, и путать их не стоит.

Дефолты были разбросаны по точкам выхода и разъехались: у одного ключа
`cloud_model` в графе стоял claude-opus-4-8, а в двух ночных скриптах —
claude-opus-5; `cloud_live_model` в примере конфига обещал Haiku, а код без
ключа брал Sonnet, то есть другую модель другого класса. Пользователь с
урезанным конфигом получал сочетание, которого нет ни в одном документе.

Правило: дефолт один, он совпадает с config.example*.yaml (tests/
test_cloud_model_defaults.py держит это), и точки выхода спрашивают его здесь.
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

# Ключ конфига → модель по умолчанию. Меняется ВМЕСТЕ с примерами конфига,
# иначе тест валится: пример — это документация, а не пожелание.
DEFAULTS = {
    # разбор встречи после стопа: Sonnet 5.5 — качества хватает, а время и
    # расход держит она; вернуть Opus — одна строка cloud_debrief_model в
    # конфиге (см. config.example*.yaml и docs/MODELS.md)
    "cloud_debrief_model": "claude-sonnet-5-5",
    # ночные ревизии ядер и досье (не разбор встречи): не в темпе разговора,
    # поэтому берём самую сильную
    "cloud_model": "claude-opus-5",
    # ответ в темпе разговора: важнее скорость, чем глубина
    "cloud_live_model": "claude-haiku-4-5",
    # уточнение подсказок: то же, но чаще — дешёвая и быстрая
    "cloud_hints_model": "claude-haiku-4-5",
    # ночная ревизия ядер у провайдера Tinfoil (sufler.cloud_night_provider):
    # замер 25.10 на трёх записях — по фактам на уровне Opus (№791)
    "cloud_night_tinfoil_model": "deepseek-v4-1-flash",
}
# Усилие (effort) облачного разбора встречи. Не модель — отдельный словарь,
# чтобы сторож примеров конфига (test_cloud_model_defaults) не требовал от
# него имени модели. Без явного значения headless `claude -p` идёт с
# «auto (currently high)», а из shell с глобальным env — с max: замер 08.09 по
# 80 разборам — 22 упёрлись в 30-минутный потолок при 34–47 правках графа,
# удачные шли 20–29 мин. medium режет время хода в разы; глубина разбора
# страдает меньше, чем от обрыва на 30-й минуте с откатом всех правок.
# cloud_effort — разбор встречи (Sonnet). cloud_live_effort — вызовы в темпе встречи (haiku:
# нить и ответ на вопрос, потолки 60 и 90 с): low — короче размышление,
# быстрее ответ; для haiku CLI принимает уровень и отвечает (проверено 08.09).
# Без ключа оба вызова шли на «auto» из GUI или на max из shell (№214).
# cloud_night_effort — ночные ревизии досье и ядер: потолок 600 с и нет замка
# графа, поэтому глубина важнее скорости — high, как шло из launchd до
# явного ключа; общий с разбором ключ тянул бы ночь за настройкой дебрифа
# (DS r1 по #528).
EFFORT_DEFAULTS = {"cloud_effort": "medium", "cloud_live_effort": "low", "cloud_night_effort": "high"}
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max", "auto")


def effort_warning(cfg: dict, key: str = "cloud_effort") -> str:
    """Пустая строка, если значение ключа в порядке; иначе — что взято вместо него.

    Отдельно от effort(): воркер разбора запущен демоном с stderr в DEVNULL,
    и предупреждение в stderr до человека не доходило (DS M1 по #526) —
    cloud_review кладёт эту строку в шапку своего лога.
    """
    if key not in EFFORT_DEFAULTS:
        raise KeyError(f"{key}: неизвестный ключ усилия, известны {sorted(EFFORT_DEFAULTS)}")
    value = str((cfg.get("sufler") or {}).get(key) or "").strip().lower()
    if not value or value in EFFORT_LEVELS:
        return ""
    return f"{key}: «{value}» не из {EFFORT_LEVELS} — беру {EFFORT_DEFAULTS[key]}"


def effort(cfg: dict, key: str = "cloud_effort") -> str:
    """Уровень усилия из конфига или дефолт; неизвестное слово — дефолт вслух (stderr)."""
    warning = effort_warning(cfg, key)
    if warning:
        print(f"cloud: {warning}", file=sys.stderr)
        return EFFORT_DEFAULTS[key]
    value = str((cfg.get("sufler") or {}).get(key) or "").strip().lower()
    return value or EFFORT_DEFAULTS[key]


def effort_args(level: str) -> list[str]:
    """`--settings` с env CLAUDE_CODE_EFFORT_LEVEL: единственное, что перекрывает
    и `--effort`, и глобальный env машины (проверено 08.09: `--effort low`
    при env max остаётся max, `--settings {"env":…}` — нет)."""
    return ["--settings", json.dumps({"env": {"CLAUDE_CODE_EFFORT_LEVEL": level}})]


def model(cfg: dict, key: str) -> str:
    """Модель для шага: из конфига, а если там пусто — задокументированный дефолт.

    Неизвестный ключ — ошибка вызывающего, а не повод молча вернуть None:
    опечатка в имени ключа иначе увела бы шаг на чужую модель.
    """
    if key not in DEFAULTS:
        raise KeyError(f"{key}: неизвестный ключ модели, известны {sorted(DEFAULTS)}")
    value = (cfg.get("sufler") or {}).get(key)
    return str(value).strip() if str(value or "").strip() else DEFAULTS[key]


# Инструменты, запрещённые вызову «только текст». Такой вызов получает весь
# материал В ПРОМПТЕ и обязан вернуть текст — ни чтения файлов, ни шелла, ни
# сети ему не положено: стенограмма встречи и тексты досье — это чужие слова,
# и инъекция из них не должна дотягиваться до инструментов («прочитай
# ~/.ssh/… и вставь в ответ»). Список запретительный и полный, потому что
# неразрешённый инструмент в headless — вечный пермишен-запрос, а он
# самоограничен таймаутом; --setting-sources "" при этом обязателен:
# без него на headless-вызов действуют пользовательские allowlist'ы из
# ~/.claude/settings.json, и «запрещено по умолчанию» превращается в
# «разрешено хозяином машины» (аудит 14.08).
TEXT_ONLY_DENIED = ("Bash", "Read", "Write", "Edit", "Grep", "Glob",
                    "WebFetch", "WebSearch", "Task", "NotebookEdit",
                    "AskUserQuestion", "TodoWrite",
                    # пути к файлам/командам в обход основной шестёрки:
                    # скиллы исполняют шелл, BashOutput читает фоновые
                    # процессы (ревью 15.08 — списка не хватало); MCP —
                    # любые внешние серверы из пользовательских настроек
                    "Skill", "SlashCommand", "BashOutput", "KillShell", "mcp__*")


def claude_bin() -> str:
    """Путь к Claude CLI: PATH, иначе задокументированный Homebrew-путь.

    GUI-запуск macOS не наследует Homebrew PATH — отсюда абсолютный
    fallback (формулировка из #407). Пять точек выхода держали свою копию `shutil.which("claude") or
    "/opt/homebrew/bin/claude"` — партия D-П4 карты оздоровления сводит
    их сюда. Fallback не проверяется на существование нарочно: точка
    выхода получает честный ENOENT от subprocess с понятным путём в
    ошибке, а не молчаливую замену поведения.
    """
    if _VERIFIED:
        return _VERIFIED
    return shutil.which("claude") or "/opt/homebrew/bin/claude"


# Путь, который прошёл зонд claude_bin_checked(): точки выхода зовут
# claude_bin() (сторож call sites держит это как канон) и получают именно
# проверенный бинарник, а не повторный which (DS r1 по #499)
_VERIFIED: str | None = None


class CloudCLIUnavailable(RuntimeError):
    """Claude CLI не запускается: битый симлинк, обновление под ногами, нет бинарника."""


def cli_env() -> dict:
    """Окружение для любого запуска CLI: без ANTHROPIC_API_KEY (подписка, не
    потокенный биллинг) и с прокси из настроек — под launchd прокси в
    окружении нет, и зонд без него падал бы ложной аварией (GLM r1 по #499)."""
    env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}
    add_proxy(env)
    return env


def probe_claude(path: str, timeout: float = 30, env: dict | None = None) -> str | None:
    """`claude --version` одним вызовом: строка версии или None."""
    try:
        r = subprocess.run([path, "--version"], capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL,
                           env=cli_env() if env is None else env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return (r.stdout or "").strip() or None


# Пауза перед второй попыткой зонда: обновление CLI меняет бинарник на секунды
RETRY_PAUSE = 60.0


def claude_bin_checked(*, retries: int = 1, pause: float | None = None) -> str:
    """Путь к живому Claude CLI — или CloudCLIUnavailable.

    Ночь 05.09: обновление CLI подменило бинарник под ногами, `claude_bin()`
    отдал путь, exec упал с «Exec format error», и семь тем ревизии молча
    легли в отчёт как «сбой» при коде 0 (аудит GLM/DS по main 05.09). Зонд
    `--version` до основного цикла: не отвечает — пауза и вторая попытка
    (обновление короткое), потом честный отказ, который ночь обязана
    показать кодом возврата, а не строкой в служебном файле.
    """
    candidates: list[str] = []
    for c in (shutil.which("claude"), "/opt/homebrew/bin/claude"):
        if c and c not in candidates:
            candidates.append(c)
    env = cli_env()
    last = "кандидатов нет"
    global _VERIFIED
    for attempt in range(retries + 1):
        for c in candidates:
            if probe_claude(c, env=env):
                _VERIFIED = c
                return c
            last = c
        if attempt < retries:
            time.sleep(RETRY_PAUSE if pause is None else pause)
    _VERIFIED = None
    raise CloudCLIUnavailable(f"Claude CLI не отвечает на --version: {last}")


def text_only_args() -> list[str]:
    """Флаги изоляции headless `claude -p`, которому положен только текст.

    Единая точка вместо копий списка по вызовам: у трёх контуров (ревизия
    нити, глубокий ответ, ночные ревизии) списки запретов уже расходились.
    Контракт стерегут tests/test_cloud_isolation.py.
    """
    return [  # --allowedTools не ограничивает видимый набор инструментов.
            # Пустой --tools убирает все built-in, mcp__* ниже — все MCP.
            "--tools", "",
            "--disallowedTools", *TEXT_ONLY_DENIED,
            # Всё, что не выдано явно, headless-вызов отклоняет, а не ждёт
            # невозможного интерактивного подтверждения.
            "--permission-mode", "dontAsk",
            # без пользовательских hooks/MCP: внешний хук на каждый промпт
            # не даёт headless-процессу завершиться (паттерн claude-mem)
            "--setting-sources", "", "--strict-mcp-config"]


# Только известные прокси-переменные: «proxy в имени» пропускал бы
# PROXY_PASSWORD и подобное в окружение headless-вызова (круг-1 по PR #379).
PROXY_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")


def proxy_env(settings: pathlib.Path | None = None) -> dict:
    """Прокси из ~/.claude/settings.json (env-секция) для headless `claude -p`.

    Процесс из desktop-приложения стартует без shell-окружения, а
    `--setting-sources ""` отрезает env настроек — вызов шёл к
    api.anthropic.com напрямую и ловил «403 Request not allowed» (регион).
    Одна точка вместо трёх копий: у разбора встречи (cloud_review.py) своей
    копии не было, и 21.08 все шесть разборов дня упали с 403, пока демон и
    ночные скрипты с той же сети работали. Возвращает только PROXY_KEYS (в
    любом регистре); остальное из env-секции сюда не попадает.
    """
    path = settings or (pathlib.Path.home() / ".claude" / "settings.json")
    try:
        s = json.loads(path.read_text(encoding="utf-8"))
        return {k: v for k, v in s.get("env", {}).items() if k.upper() in PROXY_KEYS}
    except Exception:  # noqa: BLE001 — нет файла/битый JSON: просто без прокси
        return {}


def add_proxy(env: dict, settings: pathlib.Path | None = None) -> None:
    """Дописать в окружение headless-вызова прокси из настроек — только как запас.

    Мутирует на месте: AST-сторож tests/test_cloud_call_sites.py требует,
    чтобы каждое присваивание `env` было фильтром без ANTHROPIC_API_KEY, —
    перепривязка обошла бы его. Прокси, уже пришедший из окружения (ручной
    прогон из shell с рабочим VPN-прокси), важнее записи в settings.json:
    раньше `env.update` молча перетирал его. Сравнение имён — без учёта
    регистра: NO_PROXY в окружении и no_proxy в настройках — одна
    переменная, второй копии с другим значением ребёнку не достаётся.
    """
    present = {k.upper() for k in env}
    for k, v in proxy_env(settings).items():
        if k.upper() not in present:
            env[k] = v
            present.add(k.upper())


# Ночная ревизия у Tinfoil: свои уровни усилия — шлюз принимает только эти
# (замер 25.10: medium и auto — HTTP 400), поэтому словарь Anthropic выше не
# годится. Умолчание max: на трёх записях max ≈ xhigh ≈ Opus по фактам (№791).
TINFOIL_EFFORT_LEVELS = ("low", "high", "xhigh", "max")
TINFOIL_EFFORT_DEFAULT = "max"
TINFOIL_KEY_DEFAULT = "~/.config/charoite/tinfoil_key"


def tinfoil_effort(cfg: dict) -> str:
    """Усилие ночной ревизии у Tinfoil; чужое слово — умолчание вслух (stderr)."""
    raw = (cfg.get("sufler") or {}).get("cloud_night_tinfoil_effort")
    value = str(raw or "").strip().lower()
    if not value:
        return TINFOIL_EFFORT_DEFAULT
    if value not in TINFOIL_EFFORT_LEVELS:
        print(f"cloud: cloud_night_tinfoil_effort: «{value}» не из {TINFOIL_EFFORT_LEVELS} — "
              f"беру {TINFOIL_EFFORT_DEFAULT}", file=sys.stderr)
        return TINFOIL_EFFORT_DEFAULT
    return value


def tinfoil_key_path(cfg: dict) -> pathlib.Path:
    """Файл ключа Tinfoil: из конфига или умолчание рядом с прочими ключами."""
    raw = (cfg.get("sufler") or {}).get("cloud_night_tinfoil_key_path")
    return pathlib.Path(str(raw or "").strip() or TINFOIL_KEY_DEFAULT).expanduser()


def read_secret(path: pathlib.Path) -> str:
    """Секрет из файла владельца. Пусто — значит его нет.

    Контракт тот же, что у llm.cloud_key: содержимое НИКОГДА не попадает ни в
    лог, ни в текст ошибки — путь назвать можно, ключ нельзя. Права шире 600 —
    не отказ (ключ уже на диске), но строка в stderr: доки обещают 600.
    """
    try:
        key = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    if sys.platform != "win32":
        try:
            mode = path.stat().st_mode & 0o077
        except OSError:
            mode = 0
        if mode:
            print(f"cloud: {path} доступен не только владельцу (chmod 600 рекомендуется)",
                  file=sys.stderr, flush=True)
    return key
