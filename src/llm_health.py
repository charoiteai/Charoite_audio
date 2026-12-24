"""Живость локальной LLM: проба, перезапуск, ожидание.

Ollama умеет вставать так, что снаружи она выглядит здоровой: HTTP-сервер
отвечает, `/api/tags` возвращает список моделей мгновенно, модель числится
загруженной — а инференс стоит. `llama-server` на нуле процента, запрос висит
до таймаута и уходит с ReadTimeout.

03.08 это стоило разбора встречи целиком: запрос к модели провисел десять
минут, `graph_updater` упал, а вместе с ним не выполнилось НИЧЕГО из
пост-процессинга — ни заметки встречи, ни ядер, ни разбора, ни архивной папки.
Со стороны это выглядело так, будто программа «перестала раскладывать встречи
по папкам»: молчание вместо результата, без единой заметной ошибки.

Отсюда два правила, которые держит этот модуль:

1. **Проверять до, а не выяснять после.** Дешёвая проба генерацией стоит
   секунду на живой модели и ловит вставший инференс до того, как в него уйдёт
   стенограмма и следом десять минут ожидания.
2. **Чинить, а не рапортовать.** Вставшую локальную Ollama перезапускаем сами:
   человек в этот момент занят встречей, а не чтением логов.

Перезапуск делается ТОЛЬКО для loopback-адреса. Чужая машина в `llm.base_url` —
не наша собственность: там может быть общий сервер, и «починка» означала бы
уронить его соседям.

Движка два (privacy.llm_engine). У mlx-server симптоматика своя, но правила
те же: проба — генерацией одного токена через /v1/chat/completions, починка —
перезапуск. Супервизора у mlx-сервера нет (у Ollama это brew/launchd или
GUI-приложение), поэтому чинит его ЭТОТ модуль: убивает владельца порта и
поднимает `python -m mlx_lm server` дочерним процессом, лог —
logs/mlx_server.log. Загрузка 20+ ГБ весов занимает десятки секунд —
ожидание после перезапуска это учитывает.
"""

from __future__ import annotations

import os
import pathlib
import platform
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path

import requests

import model_lease

import privacy
from charoite_paths import resolve_root, secure_dir, trim_log
from llm import DEFAULT_MLX_MODEL, chat_keep_alive, is_busy_status, named_root


def _root() -> pathlib.Path:
    """Resolve the data root at call time: configuration may change after import."""
    return resolve_root(__file__)

# Проба должна пережить холодный старт: 23-гигабайтная модель поднимается с
# диска десятки секунд, и принять это за поломку значило бы перезапускать
# Ollama ровно тогда, когда она честно работает.
PROBE_TIMEOUT = 120

# Сколько ждём, пока перезапущенная Ollama начнёт отвечать.
RESTART_WAIT = 180

# Пауза между пробами в ожидании после перезапуска.
RESTART_POLL = 5
#: Режим лога сервера моделей: только владелец. Одно имя на создание и на починку
#: существующего файла — литерал в двух местах давал эквивалентного мутанта.
_LOG_MODE = 0o600

MAC_APP = Path("/Applications/Ollama.app")


def _base_url(cfg: dict) -> str:
    """Адрес живого движка: у mlx-server свой порт, у cloud — чужой шлюз."""
    engine = privacy.llm_engine(cfg)
    if engine == "mlx-server":
        return privacy.mlx_base_url(cfg)
    if engine == "cloud" and privacy.cloud_engine_enabled(cfg):
        return privacy.cloud_llm_url(cfg)
    return privacy.llm_base_url(cfg)


def is_local(cfg: dict) -> bool:
    """Живёт ли LLM на этой машине — то есть вправе ли мы её трогать."""
    try:
        url = _base_url(cfg)
    except RuntimeError:
        return False
    return privacy.is_loopback_url(url)


# Ответ пробы «сервер жив, но модель занята другим запросом»: Ollama 0.32 с
# MLX-раннером отдаёт 503 за четверть секунды вместо очереди (факт 18.08).
# Это НЕ повод перезапускать сервер — перезапуск убил бы ровно ту генерацию,
# которая его и занимает (так граф 12.08 трижды ронял Ollama под соседней
# пересборкой: «LLM не отвечает на пробу — перезапускаю»).
BUSY = "busy"
MISSING = "missing"   # сервер ответил 404: модели из конфига на нём нет — перезапуск не лечит (DS I2)
SLOW = "slow"         # сервер на связи, генерация не ответила за таймаут: очередь или зависание (GLM I2)


def _mlx_prefill_step_size(cfg: dict, *, direct: bool = False) -> int | None:
    """Validate startup intent without IO; inactive engines retain their existing paths.

    A direct MLX restart explicitly selects that backend. Public health entry
    points validate only when their canonical effective engine is MLX.
    """
    if not direct:
        try:
            if privacy.llm_engine(cfg) != "mlx-server":
                return None
        except RuntimeError:
            return None  # preserve the existing caller's handling of invalid engine/privacy settings
    llm = cfg.get("llm") or {}
    if "mlx_prefill_step_size" in llm:
        value = llm["mlx_prefill_step_size"]
        if type(value) is not int or value <= 0:
            raise ValueError("llm.mlx_prefill_step_size must be a positive integer when supplied")
        return value
    return 128 if (cfg.get("sufler") or {}).get("live_feed", False) else None


def probe(cfg: dict, timeout: float = PROBE_TIMEOUT) -> bool | str:
    """Отвечает ли модель хоть чем-нибудь.

    Именно генерация, а не `/api/tags` (или `/v1/models` у mlx): у вставшего
    сервера список моделей отдаётся мгновенно, и проба по нему говорит
    «здорова» ровно в том случае, который мы ловим.

    True — ответила; False — не ответила (сеть, HTTP-ошибка);
    BUSY — сервер жив, но модель занята (503/429): не чинить, а подождать;
    MISSING — сервер ответил 404: модели с таким именем нет, перезапуск не
    поможет (аудит 13.09, DS I2); SLOW — соединение есть, а ответа за таймаут
    нет: у Ollama так выглядит и очередь за длинной генерацией, и зависание —
    решать перезапуском сразу нельзя (аудит 13.09, GLM I2).
    """
    _mlx_prefill_step_size(cfg)
    try:
        if privacy.cloud_engine_active(cfg):
            # Облачный шлюз пробуем самым дешёвым запросом. Ключ читается тем
            # же путём, что в llm.py; нет ключа или адреса — это не «модель
            # встала», а неверная настройка: чинить перезапуском нечего.
            # Условие с cloud_engine_enabled обязательно: договор «двух
            # ключей» значит, что без разрешения к шлюзу не ходят ВООБЩЕ,
            # включая пробу здоровья — иначе адрес без тумблера всё равно
            # получал бы наш ключ (круг-2 DS, I1).
            import llm as _llm  # локальный импорт: llm_health зовут и без llm
            key = _llm.cloud_key(cfg)
            if not key:
                return False
            url = privacy.cloud_llm_url(cfg) + "/chat/completions"
            r = requests.post(
                url,
                json={"model": str((cfg.get("llm") or {}).get("cloud_model") or ""),
                      "messages": [{"role": "user", "content": "ok"}],
                      "stream": False, "max_tokens": 1},
                headers={"Authorization": f"Bearer {key}"},
                timeout=timeout,
                **privacy.proxies_for(url),
            )
        elif privacy.llm_engine(cfg) == "mlx-server":
            url = privacy.mlx_base_url(cfg) + "/v1/chat/completions"
            r = requests.post(
                url,
                json={
                    "model": str((cfg.get("llm") or {}).get("mlx_model")
                                 or DEFAULT_MLX_MODEL),
                    "messages": [{"role": "user", "content": "ok"}],
                    "stream": False,
                    "max_tokens": 1,
                    "chat_template_kwargs": {"enable_thinking": False},
                },
                timeout=timeout,
                **privacy.proxies_for(url),
            )
        else:
            from llm import LLM
            url = privacy.llm_base_url(cfg) + "/api/generate"
            model_tag = cfg["llm"]["model"]
            LLM.validate_local_model_tag(model_tag)
            r = requests.post(
                url,
                json={
                    "model": model_tag,
                    "prompt": "ok",
                    "stream": False,
                    "think": False,
                    # проба — тоже последний писатель срока модели (№725)
                    "keep_alive": chat_keep_alive(named_root(), url),
                    "options": {"num_predict": 1},
                },
                timeout=timeout,
                **privacy.proxies_for(url),
            )
    except privacy.PrivacyRefused:
        raise
    except requests.ReadTimeout:
        return SLOW
    except (requests.RequestException, RuntimeError, KeyError):
        return False
    if is_busy_status(r.status_code):
        return BUSY
    if r.status_code == 404:
        return MISSING
    return r.status_code == 200


def strict_json(base: str, model: str, *, timeout: float = 90) -> tuple[str, str]:
    """Спрашивает у сервера строгий JSON дешёвой пробой и говорит вердикт.

    Проба идёт на тот же `/api/chat`, что у боевого вызова, но с
    `format: "json"`, одним предсказанным токеном и без стрима: сервер без
    грамматики отвечает отказом, который классифицирует дверь
    `llm.strict_json_verdict` по статусу и телу. Возвращает (исход, причина).

    Сеть и таймаут — не вердикт о грамматике, а `unknown` с причиной: ответа
    сервера не было, и «строгого JSON нет» по ним не сказать. Импорт `llm` —
    внутри функции: модуль зовут и там, где `llm` ещё не импортирован (как в
    облачной ветке `probe`).
    """
    from llm import LLM, STRICT_UNKNOWN, strict_json_probe_body, strict_json_verdict
    LLM.validate_local_model_tag(model)
    try:
        url = base + "/api/chat"
        body = strict_json_probe_body(model, chat_keep_alive(named_root(), base))
        r = requests.post(url, json=body, timeout=timeout, **privacy.proxies_for(url))
    except requests.Timeout:
        return STRICT_UNKNOWN, "таймаут"
    except requests.RequestException as e:
        return STRICT_UNKNOWN, f"сеть: {type(e).__name__}"
    return strict_json_verdict(r.status_code, r.text)


def listener_path(url: str) -> str | None:
    """Путь к процессу, который реально слушает порт LLM.

    Без этого вопроса перезапуск бьёт мимо. На машине владельца стоят ОБА
    способа запуска — `/Applications/Ollama.app` и brew-сервис, — а порт держит
    brew. Эвристика «есть Ollama.app → перезапускаем приложение» убивала бы
    GUI, не трогая того, кто завис, и рапортовала бы об успехе: первый живой
    тест сторожа прошёл именно так — ложноположительно.
    """
    port = urllib.parse.urlsplit(url).port or 11434
    try:
        out = subprocess.run(["lsof", "-nP", f"-i:{port}", "-sTCP:LISTEN", "-Fn"],
                             capture_output=True, text=True, timeout=10).stdout
        pids = [ln[1:] for ln in out.splitlines() if ln.startswith("p")]
        if not pids:
            return None
        return subprocess.run(["ps", "-o", "comm=", "-p", pids[0]],
                              capture_output=True, text=True,
                              timeout=10).stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def restart_commands(system: str, listener: str | None, has_app: bool,
                     has_brew: bool, has_systemctl: bool) -> list[list[str]]:
    """Чем перезапускать Ollama на этой системе.

    Главный сигнал — кто держит порт, а не что установлено: обе установки
    прекрасно уживаются на одной машине, и лечить надо ту, что отвечает на
    запросы. Наличие файлов — только запасной путь, когда владельца порта
    выяснить не вышло (например, сервер уже упал).
    """
    if listener:
        if "Ollama.app" in listener:
            return _gui_restart()
        if "homebrew" in listener or "Cellar" in listener:
            return [["brew", "services", "restart", "ollama"]]
    if system == "Darwin" and has_app:
        return _gui_restart()
    if has_brew:
        return [["brew", "services", "restart", "ollama"]]
    if has_systemctl:
        return [["systemctl", "--user", "restart", "ollama"]]
    return []


def _gui_restart() -> list[list[str]]:
    # pkill по пути внутрь бандла, а не по слову «ollama»: иначе под нож
    # попадает и сам вызывающий процесс, если он запущен из папки проекта.
    return [["pkill", "-f", "Ollama.app/Contents"], ["open", "-a", "Ollama"]]


_sensor_reported = False
_sensor_broken = False
_sensor_worked = False        # хоть раз прочитали каталог аренд: с этого момента его отказ — не «никого»


def busy_with_ours(cfg: dict, *, now: float | None = None,
                   log: Callable[[str], None] | None = None) -> list[dict] | None:
    """Живые аренды НАШИХ клиентов на сервер, который собираемся трогать.

    Аренда висящая (без прогресса дольше своего порога) — работу не щадят;
    сирота (процесс умер) — не считается. Адрес — тот же, что у пробы и
    перезапуска: аренда облачного шлюза не должна держать перезапуск
    локальной Ollama (I6 DS). `None` — сенсор недоступен (каталог не
    читается, ошибка внутри читателя): это не «никого», и решающий обязан
    сказать об этом в лог хотя бы раз — молча выключенная защита неотличима
    от честной пустоты (выходной круг DS I3 по №264). Решающий различает
    два отказа: сенсор не работал ни разу (перезапуск как прежде, до аренд)
    и работал, а потом перестал (каталог снесён, права сменились) — тогда
    перезапуск держится до ручного `--restart-llm`: иначе каждый цикл SLOW
    кончался бы перезапуском под живую работу (круг 2 GLM, критика 1)."""
    global _sensor_reported, _sensor_broken, _sensor_worked
    try:
        leases = model_lease.live(_root(), server=_base_url(cfg), now=now)
    except Exception as exc:  # noqa: BLE001 — мусор в служебной папке не роняет решение о перезапуске
        _sensor_broken = True
        if log is not None and not _sensor_reported:
            _sensor_reported = True
            log(f"LLM: аренды модели не прочитались ({model_lease.lease_dir(_root())}: "
                f"{type(exc).__name__}: {exc}) — "
                + ("перезапуск держится до ручного --restart-llm: сенсор работал и перестал"
                   if _sensor_worked else "перезапуск решается как прежде, без них"))
        return None
    _sensor_worked = True
    _sensor_broken = False
    _sensor_reported = False
    return [x for x in leases if not x.get("stalled")]


def sensor_broke() -> bool:
    """Сенсор аренд работал в этом процессе и перестал — kill без него не наш ход."""
    return _sensor_worked and _sensor_broken


def _spare(cfg: dict, log: Callable[[str], None], *, force: bool) -> bool:
    """Страховка перед kill: сервер не наш или у него живая аренда — перезапуск не наш ход.

    Стоит в самом перезапуске, а не только в ensure_alive: любой будущий путь
    к kill наследует защиту (входной круг GLM по №264). Инвариант модуля
    «перезапуск — только для loopback-адреса» держался единственным
    вызывающим, и `--restart-llm` на облачной установке убил бы локальную
    Ollama с эмбеддером (круг 2 DS I1) — поэтому он тоже здесь. `force` —
    ручной аварийный перезапуск, когда застрявшее надо убрать из-под аренд;
    чужой сервер он не трогает."""
    if not is_local(cfg):
        log("LLM: адрес сервера не локальный — перезапускать нечего и не наше дело")
        return True
    if force:
        return False
    live = busy_with_ours(cfg, log=log)
    if live is None and sensor_broke():
        return True                       # работал и перестал — под слепым сенсором не убиваем
    if not live:
        return False                      # никого — или сенсор не работал ни разу (сказано в лог)
    log("LLM: перезапуск отложен — модель занята живой работой: "
        + model_lease.describe(live))
    return True


def force_restart(cfg: dict, log: Callable[[str], None] = print) -> bool:
    """Ручной аварийный перезапуск ПОВЕРХ живых аренд — единственный
    вызывающий `force=True` (`scripts/doctor.py --restart-llm`). Человек
    решил, что застрявшее надо убрать; аренды, которые при этом умрут,
    называются в лог до kill (выходной круг DS I2 / GLM M4 по №264)."""
    _mlx_prefill_step_size(cfg)
    live = busy_with_ours(cfg, log=log) or []
    if live:
        log("LLM: перезапуск поверх живой работы: " + model_lease.describe(live))
    mlx = privacy.llm_engine(cfg) == "mlx-server"
    return _restart_mlx(cfg, log, force=True) if mlx else _restart(cfg, log, force=True)


def _restart(cfg: dict, log: Callable[[str], None], *, force: bool = False) -> bool:
    if _spare(cfg, log, force=force):
        return False
    try:
        listener = listener_path(privacy.llm_base_url(cfg))
    except RuntimeError:
        listener = None
    cmds = restart_commands(
        platform.system(),
        listener,
        MAC_APP.exists(),
        shutil.which("brew") is not None,
        shutil.which("systemctl") is not None,
    )
    if not cmds:
        log("LLM: перезапустить нечем — ни Ollama.app, ни brew, ни systemctl")
        return False
    log(f"LLM: перезапуск через {' '.join(cmds[-1])}"
        + (f" (порт держит {listener})" if listener else " (владелец порта не определён)"))
    for cmd in cmds:
        try:
            subprocess.run(cmd, check=False, timeout=30,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as e:
            # pkill возвращает 1, когда убивать нечего, — это не ошибка;
            # а вот отсутствующий бинарь стоит назвать вслух.
            log(f"LLM: {' '.join(cmd)} не выполнилась ({type(e).__name__}: {e})")
            return False
    return True


def _mlx_listener_pid(url: str) -> int | None:
    """PID процесса, который держит порт mlx-сервера (None — порт свободен)."""
    port = urllib.parse.urlsplit(url).port or 8080
    try:
        out = subprocess.run(["lsof", "-nP", f"-i:{port}", "-sTCP:LISTEN", "-Fp"],
                             capture_output=True, text=True, timeout=10).stdout
        pids = [int(ln[1:]) for ln in out.splitlines() if ln.startswith("p")]
        return pids[0] if pids else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


_PYTHON_BIN_RE = re.compile(r"^python(\d+(\.\d+)*)?(\.exe)?$")


def _is_mlx_server_command(command: str) -> bool:
    """Проверяет по разобранной командной строке, что запускается именно сервер mlx_lm.

    Сопоставляет только команду запуска сервера (прямой бинарь, python `-m`,
    либо python со скриптом `mlx_lm.server`/`mlx_lm server`), а не произвольную
    подстроку в аргументах вроде `python -m http.server --directory mlx_lm.server`.
    """
    tokens = command.strip().split()
    if not tokens:
        return False

    def _base(tok: str) -> str:
        return tok.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()

    def _matches_module(mod: str, next_idx: int) -> bool:
        if mod == "mlx_lm.server":
            return True
        return mod == "mlx_lm" and next_idx < len(tokens) and tokens[next_idx].lower() == "server"

    head = _base(tokens[0])
    if head in ("mlx_lm.server", "mlx-lm.server"):
        return True
    if head in ("mlx_lm", "mlx-lm"):
        return len(tokens) >= 2 and tokens[1].lower() == "server"
    if not _PYTHON_BIN_RE.match(head):
        return False

    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-", "--"):
            return False
        if tok == "-c" or tok.startswith("-c"):
            return False
        if tok == "-m":
            if i + 1 >= len(tokens):
                return False
            return _matches_module(tokens[i + 1].lower(), i + 2)
        if tok.startswith("-m") and len(tok) > 2:
            return _matches_module(tok[2:].lower(), i + 1)
        if tok in ("-W", "-X", "--check-hash-based-pycs"):
            i += 2
            continue
        if tok.startswith("-"):
            if not tok.startswith("--"):
                flags = tok[1:]
                for pos, ch in enumerate(flags):
                    if ch == "c":
                        return False
                    if ch == "m":
                        rest = flags[pos + 1:]
                        if rest:
                            return _matches_module(rest.lower(), i + 1)
                        if i + 1 >= len(tokens):
                            return False
                        return _matches_module(tokens[i + 1].lower(), i + 2)
                    if ch in ("W", "X"):
                        if pos + 1 == len(flags):
                            i += 1
                        break
            i += 1
            continue
        script = _base(tok)
        if script in ("mlx_lm.server", "mlx-lm.server"):
            return True
        if script in ("mlx_lm", "mlx-lm"):
            return i + 1 < len(tokens) and tokens[i + 1].lower() == "server"
        return False
    return False


def _is_mlx_server_pid(pid: int) -> bool:
    """Проверяет по командной строке, что PID принадлежит mlx_lm.server, а не чужому сервису."""
    try:
        out = subprocess.run(
            ["ps", "-p", str(pid), "-o", "command="],
            capture_output=True, text=True, timeout=3, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if out.returncode != 0:
        return False
    return _is_mlx_server_command(out.stdout)


def _restart_mlx(cfg: dict, log: Callable[[str], None], *, force: bool = False) -> bool:
    """Перезапуск mlx_lm.server: снять владельца порта, поднять свой процесс.

    Убиваем ТОЛЬКО подтверждённый процесс `mlx_lm` на loopback-порту из конфига;
    чужой процесс на порту не трогаем. SIGTERM, пауза, повторная сверка PID, SIGKILL.
    Новый сервер — отдельная сессия (переживает смерть демона), лог в
    logs/mlx_server.log: молча умерший сервер без лога — это снова «молчание
    вместо результата».
    """
    prefill_step_size = _mlx_prefill_step_size(cfg, direct=True)
    if _spare(cfg, log, force=force):
        return False
    url = privacy.mlx_base_url(cfg)
    pid = _mlx_listener_pid(url)
    if pid is not None:
        if not _is_mlx_server_pid(pid):
            log(f"mlx-server: порт занят чужим процессом (pid {pid}) — не убиваю")
            return False
        log(f"mlx-server: снимаю владельца порта (pid {pid})")
        try:
            os.kill(pid, signal.SIGTERM)
            time.sleep(3)
            os.kill(pid, 0)          # ещё жив?
            if not _is_mlx_server_pid(pid):
                log(f"mlx-server: pid {pid} после ожидания больше не mlx_lm.server — SIGKILL отменён")
                return False
            os.kill(pid, getattr(signal, "SIGKILL", signal.SIGTERM))
        except (OSError, ProcessLookupError):
            pass                     # умер сам — то, чего и добивались
    model = str((cfg.get("llm") or {}).get("mlx_model") or DEFAULT_MLX_MODEL)
    port = urllib.parse.urlsplit(url).port or 8080
    log_path = secure_dir(_root() / "logs") / "mlx_server.log"
    trim_log(log_path)   # потолок append-лога
    # Режим — при открытии, а не маской процесса: лог и каталог, созданные до
    # маски (0644/0755), так бы и остались открытыми — доктор зовёт это место
    # и при лежащем демоне, который один чинит права (Important DS, круг 2 по PR #634)
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, _LOG_MODE)
    os.fchmod(fd, _LOG_MODE)     # режим в os.open действует только при создании файла
    logf = os.fdopen(fd, "a")
    try:
        command = [sys.executable, "-m", "mlx_lm", "server", "--model", model, "--port", str(port)]
        if prefill_step_size is not None:
            command += ["--prefill-step-size", str(prefill_step_size)]
        subprocess.Popen(
            command,
            start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log(f"mlx-server: не запустился ({type(e).__name__}: {e})")
        return False
    finally:
        logf.close()                 # у потомка своя копия дескриптора
    log(f"mlx-server: поднимаю {model} на порту {port}")
    return True


def _missing_msg(cfg: dict) -> str:
    llm_cfg = cfg.get("llm") or {}
    key = "mlx_model" if privacy.llm_engine(cfg) == "mlx-server" else "model"
    return (f"сервер отвечает, но модели «{llm_cfg.get(key) or '?'}» на нём нет (HTTP 404) — "
            f"перезапуск не поможет: установите модель или поправьте llm.{key}")


def ensure_alive(cfg: dict, log: Callable[[str], None] = print,
                 wait: float = RESTART_WAIT) -> bool:
    """Убедиться, что модель отвечает; вставшую локальную — перезапустить.

    Возвращает False честно: вызывающий должен знать, что дальше идти незачем,
    а не выяснять это через таймаут на длинном запросе.

    Занятая модель (BUSY) — не поломка: ждём до `wait` секунд, пока она
    освободится, и НЕ перезапускаем. Не дождались — всё равно True: сервер
    жив, а очередь за занятой моделью вызывающий отстоит сам (busy_wait в
    llm.complete/stream).
    """
    _mlx_prefill_step_size(cfg)
    state = probe(cfg)
    if state is True:
        return True
    if state == MISSING:
        if privacy.cloud_engine_active(cfg):
            log("шлюз ответил 404 — проверьте llm.cloud_model; иду за ним самим запросом")
            return True
        log(_missing_msg(cfg))
        return False
    if state == BUSY and privacy.cloud_engine_active(cfg):
        # 429/503 шлюза — это лимит или очередь на чужой стороне, а не
        # занятая своя модель: ждать её освобождения 180 с бессмысленно,
        # у вызова есть ретраи и локальный запас (круг-2 DS, I3).
        log("шлюз ответил «занято» — иду за ним самим запросом")
        return True
    if state == BUSY:
        log("LLM занята другим запросом — жду, не перезапускаю")
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            time.sleep(RESTART_POLL)
            state = probe(cfg, timeout=min(60, wait))
            if state is True:
                log("LLM освободилась")
                return True
            if state == MISSING:
                log(_missing_msg(cfg))
                return False
            if state is False:
                break          # была занята, а теперь молчит — дальше обычный путь
        else:
            log(f"LLM всё ещё занята после {int(wait)} с — иду в очередь за ней")
            return True
    if privacy.cloud_engine_active(cfg):
        # Облако не «встало» — оно либо занято, либо недоступно сию секунду.
        # Блокировать из-за пробы весь разбор встречи нельзя: у самого вызова
        # есть и ретраи, и запас на локальной модели, а «граф не обновлён»
        # из-за одной неудачной пробы — это молчание вместо результата
        # (круг-1: GLM Critical, DS Important).
        log("облачный шлюз не ответил на пробу — иду за ним самим запросом: "
            "у вызова свои ретраи и локальный запас")
        return True
    if not is_local(cfg):
        log("LLM не отвечает, но адрес не локальный — перезапуск не наше дело")
        return False
    if state == SLOW:
        # Сервер на связи, а генерация не ответила за PROBE_TIMEOUT: у Ollama
        # очередь за длинной генерацией (разбор графа, минутки) выглядит ровно
        # как зависание, и перезапуск по одной пробе убивал ту самую работу,
        # что занимала сервер (инцидент 12.08; аудит 13.09, GLM I2). Даём
        # `wait` секунд: ответила — перезапуск не нужен, молчит и дальше —
        # зависание подтверждено (03.08: HTTP жив, llama-server на нуле).
        log(f"LLM не ответила на пробу за {int(PROBE_TIMEOUT)} с, но сервер на связи — "
            f"жду до {int(wait)} с, не перезапускаю")
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            time.sleep(RESTART_POLL)
            state = probe(cfg, timeout=min(60, wait))
            if state is True or state == BUSY:
                log("LLM ответила — перезапуск не нужен")
                return True
            if state == MISSING:
                log(_missing_msg(cfg))
                return False
            if state is False:
                break          # теперь и сервер молчит — перезапуск
        else:
            # Грейс истёк, сервер на связи, а пробу так и не пропустили. Прежде
            # чем убивать, спросить своих: держит ли кто-то из наших процессов
            # живую аренду модели (model_lease). Держит — это очередь за длинной
            # работой, а не зависание: перезапуск убил бы ту работу, ради
            # которой грейс завели (инцидент 12.08; №264). Вызывающий встанет в
            # очередь своим busy_wait, как при BUSY. Аренда без прогресса дольше
            # своего порога (model_lease.stall_for от read-таймаута запроса)
            # живой не считается — тогда перезапуск, как прежде
            live = busy_with_ours(cfg, log=log)
            if live:
                log(f"LLM молчит {int(wait)} с, но модель занята живой работой — "
                    f"иду в очередь за ней: {model_lease.describe(live)}")
                return True
            log(f"LLM молчит {int(wait)} с при живом сервере — перезапускаю")
    mlx = privacy.llm_engine(cfg) == "mlx-server"
    log("LLM не отвечает на пробу — перезапускаю "
        + ("mlx_lm.server" if mlx else "Ollama"))
    if not (_restart_mlx(cfg, log) if mlx else _restart(cfg, log)):
        # перезапуск отложен ради аренды, появившейся между проверкой и kill, —
        # это очередь за живой работой, как в ветке BUSY, а не «не оживили»
        # (круг 2 DS M2); отказ по другой причине — честный False
        if busy_with_ours(cfg, log=log):
            log("LLM: перезапуск отложен ради живой работы — иду в очередь за ней")
            return True
        return False

    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        time.sleep(RESTART_POLL)
        state = probe(cfg, timeout=min(60, wait))
        if state is True or state == BUSY:      # сервер поднялся
            log("LLM ожила после перезапуска")
            return True
        if state == MISSING:
            log(_missing_msg(cfg))
            return False
    log(f"LLM не ответила за {int(wait)} с после перезапуска")
    return False
