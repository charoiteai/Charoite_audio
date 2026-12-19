"""MCP-сервер должен подниматься на той версии mcp, которую ставит pip.

pyproject разрешает `mcp>=1.0`, а в 2.0 класс переехал: `FastMCP` из
`mcp.server.fastmcp` стал `MCPServer` в `mcp.server`. У нового пользователя
установка проходила успешно, а сервер падал на импорте — то есть проверять
надо не «объявлена ли зависимость», а «поднимается ли сервер здесь и сейчас».

Импорт намеренно прямой, без importorskip: пропущенный тест выглядит как
зелёный и молчит ровно в том случае, ради которого написан.
"""

from __future__ import annotations

import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import llm  # noqa: E402
import charoite_paths  # noqa: E402
import mcp_server  # noqa: E402


def test_server_is_up():
    assert mcp_server.mcp is not None


def test_server_keeps_the_api_the_file_relies_on():
    server = mcp_server.mcp
    # Эти два метода одинаковы в обеих ветках API — на них и держится файл.
    assert callable(getattr(server, "tool", None))
    assert callable(getattr(server, "run", None))


# ── Аудит 13.09, зона 4 ──────────────────────────────────────────────────

import subprocess  # noqa: E402

import pytest  # noqa: E402


def _transcripts(tmp_path, monkeypatch, name="2026-09-13_1200.md", text="# Встреча\nтело\n"):
    tdir = tmp_path / "transcripts"          # производная корня, а не подменяемая константа
    tdir.mkdir()
    (tdir / name).write_text(text, encoding="utf-8")
    charoite_paths.use_data_root(tmp_path, replace=True)
    return tdir


def test_latest_skips_a_file_removed_between_glob_and_stat(tmp_path, monkeypatch):
    """Ретеншн демона убирает файл между glob и stat — FileNotFoundError валил
    любой MCP-инструмент (GLM M3)."""
    tdir = _transcripts(tmp_path, monkeypatch)
    (tdir / "2026-09-13_1300.md").write_text("x", encoding="utf-8")
    real_stat = pathlib.Path.stat

    def stat(self, *a, **k):
        if self.name == "2026-09-13_1300.md":
            raise FileNotFoundError(2, "gone", str(self))
        return real_stat(self, *a, **k)

    monkeypatch.setattr(pathlib.Path, "stat", stat)
    assert mcp_server._latest().name == "2026-09-13_1200.md"


def test_live_transcript_keeps_dashes_inside_speech(tmp_path, monkeypatch):
    """Самодельный split("---") резал стенограмму на первом «---» в сказанном;
    граница заметок — transcript.notes_start (DS M4)."""
    head = mcp_server.transcript.NOTES_HEAD
    _transcripts(tmp_path, monkeypatch,
                 text="# Встреча\nсказали --- и продолжили\nещё реплика\n" + head + "заметка модели\n")
    out = mcp_server.sufler_live_transcript()
    assert "и продолжили" in out and "ещё реплика" in out
    assert "заметка модели" not in out
    tail = mcp_server.sufler_live_transcript(max_chars=0)     # 0 давал всю стенограмму (GLM M4)
    assert tail.startswith("[") and len(tail.split("\n", 1)[1]) == 1


def test_status_asks_the_shared_daemon_process_sign(tmp_path, monkeypatch):
    """Статус спрашивает процесс демона у live_gate — тот же ответ, что у
    сторожа миграции; таблица шаблона — в tests/test_live_gate.py."""
    _transcripts(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_server.live_gate, "daemon_process", lambda: "4242 python src/daemon.py")
    assert mcp_server.sufler_status().startswith("Демон: работает")
    monkeypatch.setattr(mcp_server.live_gate, "daemon_process", lambda: "")
    assert mcp_server.sufler_status().startswith("Демон: остановлен")


def test_make_minutes_fits_a_long_transcript_like_the_daemon(tmp_path, monkeypatch):
    """Инструмент собирал промпт с полной стенограммой при num_ctx 8192: Ollama
    молча обрезала начало, и усечённые минутки ложились поверх полных (GLM I1)."""
    tdir = _transcripts(tmp_path, monkeypatch, text="# Встреча\n" + "реплика\n" * 100)
    seen = {}

    class Fake:
        lang = "ru"
        recording_block = llm.LLM.recording_block
        document_model = llm.LLM.document_model          # боевая, а не заглушка: подмена модели должна быть видна
        engine, model, mlx_model = "ollama", "проба", ""

        def fit(self, transcript):
            return "[сжато: сводки частей]"

        def complete(self, prompt, **kw):
            seen["prompt"] = prompt
            return "- **Кто** — что — срок"

    monkeypatch.setattr(mcp_server, "_client", lambda: Fake())
    out = mcp_server.sufler_make_minutes()
    assert "[сжато: сводки частей]" in seen["prompt"] and "реплика\nреплика" not in seen["prompt"]
    assert "Минутки сохранены" in out and (tdir / "2026-09-13_1200_minutes.md").exists()


def _minutes_client(monkeypatch, answer):
    class Fake:
        lang = "ru"
        recording_block = llm.LLM.recording_block
        document_model = llm.LLM.document_model
        engine, model, mlx_model = "ollama", "проба", ""

        def fit(self, speech):
            return speech

        def complete(self, prompt, **kw):
            return answer()

    monkeypatch.setattr(mcp_server, "_client", lambda: Fake())


def test_mcp_minutes_take_the_owner_and_the_language_from_the_config(tmp_path, monkeypatch):
    """Владелец записан словом из `sufler.user_name`, чужое поручение помечено
    на языке `sufler.language`, а ответ инструмента несёт сами минутки. Четыре
    выживших мутанта вокруг `sufler_make_minutes` (`or` → `and` у конфига,
    user_name и language; `out[:2000]` → `out[:0]`) держатся ровно на этом:
    ни один тест не смотрел на конфиг суфлёра и на тело ответа (№663)."""
    tdir = _transcripts(tmp_path, monkeypatch,
                        text="# Встреча 2026-09-13_1200\n"
                             "**Инга** [10:21]:\nСмету пришлю к пятому.\n"
                             "**Марк** [10:22]:\nХорошо, жду.\n")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        "llm:\n  model: проба\n"
        "sufler:\n  role: р\n  user_name: Марк Ковалёв\n  language: en\n",
        encoding="utf-8")
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)
    answer = ("## Поручения\n"
              "- **Марку** — смета к пятому\n"
              "- **Сергею Орлову** — прислать договор\n"
              "## Риски\n- сроки\n")
    _minutes_client(monkeypatch, lambda: answer)

    out = mcp_server.sufler_make_minutes()

    doc = (tdir / "2026-09-13_1200_minutes.md").read_text(encoding="utf-8")
    assert "**Марк** — смета к пятому" in doc, doc
    assert "Марку" not in doc, "владелец — одним словом из user_name"
    assert "⚠ not a participant" in doc, doc
    assert "не участник" not in doc, "пометка — на языке конфига"
    assert "смета к пятому" in out, "ответ инструмента несёт сами минутки"


@pytest.mark.parametrize("existing", [False, True])
def test_mcp_minutes_keep_edits_made_during_generation(tmp_path, monkeypatch, existing):
    tdir = _transcripts(tmp_path, monkeypatch)
    live = tdir / "2026-09-13_1200.md"
    minutes = live.with_name(live.stem + "_minutes.md")
    if existing:
        minutes.write_text("прежние минутки", encoding="utf-8")
        assert mcp_server.live_sidecar.attest(live, "minutes", "прежние минутки", "1" * 64)
    passport = mcp_server.live_sidecar.read(live)
    prev = mcp_server.live_sidecar.prev_path(live, minutes)
    prev.parent.mkdir(parents=True, exist_ok=True)
    prev.write_text("прежняя резервная копия", encoding="utf-8")

    def answer():
        minutes.write_text("правка владельца во время генерации", encoding="utf-8")
        return "- Решение модели"

    _minutes_client(monkeypatch, answer)
    out = mcp_server.sufler_make_minutes()

    assert "файл изменился за время генерации" in out and "НЕ тронуты" in out
    assert minutes.read_text(encoding="utf-8") == "правка владельца во время генерации"
    assert prev.read_text(encoding="utf-8") == "прежняя резервная копия"
    assert mcp_server.live_sidecar.read(live) == passport


def test_mcp_minutes_keep_previous_version_and_attest_new_bytes(tmp_path, monkeypatch):
    tdir = _transcripts(tmp_path, monkeypatch)
    live = tdir / "2026-09-13_1200.md"
    minutes = live.with_name(live.stem + "_minutes.md")
    minutes.write_text("прежние минутки", encoding="utf-8")
    _minutes_client(monkeypatch, lambda: "- Решение модели")

    out = mcp_server.sufler_make_minutes()

    assert "Минутки сохранены" in out
    prev = mcp_server.live_sidecar.prev_path(live, minutes)
    assert prev.read_text(encoding="utf-8") == "прежние минутки"
    meta = mcp_server.live_sidecar.read(live)
    assert meta["minutes_sha256"] == mcp_server.live_sidecar.sha(minutes.read_text(encoding="utf-8"))
    assert meta["minutes_source_sha256"] == mcp_server.meeting_source.of(live, live.read_text(encoding="utf-8")).sha()


def test_mcp_minutes_survive_non_utf8_previous_version(tmp_path, monkeypatch):
    """Прежние минутки не в UTF-8 — штатное состояние, а не ошибка: писатель
    копирует их в `.prev` байтами, а не роняет инструмент `UnicodeDecodeError`
    мимо обработчиков (№663). Раньше владелец видел безликую ошибку инструмента."""
    tdir = _transcripts(tmp_path, monkeypatch)
    live = tdir / "2026-09-13_1200.md"
    minutes = live.with_name(live.stem + "_minutes.md")
    old = "прежние минутки в cp1251: сроки, суммы\n".encode("cp1251")
    minutes.write_bytes(old)
    _minutes_client(monkeypatch, lambda: "- **Кто** — что — срок")

    out = mcp_server.sufler_make_minutes()

    assert "Минутки сохранены" in out, out
    prev = mcp_server.live_sidecar.prev_path(live, minutes)
    assert prev.read_bytes() == old, "прежняя версия — байт в байт"
    doc = minutes.read_text(encoding="utf-8")        # новые минутки — UTF-8
    meta = mcp_server.live_sidecar.read(live)
    assert meta["minutes_sha256"] == mcp_server.live_sidecar.sha(doc), "паспорт выдан"


def test_mcp_minutes_report_backup_failure_without_replacing_the_file(tmp_path, monkeypatch):
    tdir = _transcripts(tmp_path, monkeypatch)
    live = tdir / "2026-09-13_1200.md"
    minutes = live.with_name(live.stem + "_minutes.md")
    minutes.write_text("прежние минутки", encoding="utf-8")
    assert mcp_server.live_sidecar.attest(live, "minutes", "прежние минутки", "1" * 64)
    passport = mcp_server.live_sidecar.read(live)
    prev = mcp_server.live_sidecar.prev_path(live, minutes)
    prev.parent.write_text("каталог резервных копий недоступен", encoding="utf-8")
    _minutes_client(monkeypatch, lambda: "- Решение модели")

    out = mcp_server.sufler_make_minutes()

    assert "предыдущая версия не сохранена" in out and "НЕ тронуты" in out
    assert minutes.read_text(encoding="utf-8") == "прежние минутки"
    assert mcp_server.live_sidecar.read(live) == passport


def test_update_graph_timeout_is_a_message_not_a_crash(tmp_path, monkeypatch):
    def run(*a, **k):
        raise subprocess.TimeoutExpired(cmd=a[0], timeout=mcp_server.GRAPH_UPDATE_TIMEOUT)

    monkeypatch.setattr(mcp_server.subprocess, "run", run)
    out = mcp_server.sufler_update_graph()
    assert "20 мин" in out and "прерван" in out


def test_правка_конфига_видна_без_перезапуска_сервера(tmp_path, monkeypatch):
    """Владелец сменил модель в приложении — следующий вызов инструмента знает.

    Сервер живёт столько же, сколько сессия Claude Code: сутками. Кэш конфига с
    ключом по одному корню сделал бы правку видимой только после перезапуска —
    поэтому в ключе есть время правки файла. Проверяется именно это свойство:
    кэш без канала отзыва — тот же снимок, от которого избавлена вся №329
    (круг 6 по коду, регрессия моей же правки круга 5).
    """
    конфиг = tmp_path / "config" / "config.yaml"
    конфиг.parent.mkdir(parents=True)
    конфиг.write_text("llm:\n  model: первая\n", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)

    assert mcp_server._llm_cfg()["model"] == "первая"
    старое = конфиг.stat().st_mtime
    конфиг.write_text("llm:\n  model: вторая\n", encoding="utf-8")
    os.utime(конфиг, (старое + 5, старое + 5))    # не полагаемся на разрешение часов ФС

    assert mcp_server._llm_cfg()["model"] == "вторая", (
        "конфиг перечитан не был — кэш стал снимком")


def test_конфиг_читается_один_раз_на_вызов_инструмента(tmp_path, monkeypatch):
    """Четыре чтения одного файла могли лечь по разные стороны правки."""
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(
        "llm:\n  model: проба\nsufler:\n  role: р\n", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)
    чтений = []
    настоящий = mcp_server.load_user_or_example
    monkeypatch.setattr(mcp_server, "load_user_or_example",
                        lambda к, **kw: (чтений.append(к), настоящий(к, **kw))[1])

    mcp_server._client()

    assert len(чтений) == 1, f"конфиг прочитан {len(чтений)} раза за одну сборку клиента"


def test_конфиг_без_модели_объясняет_отказ_а_не_падает(tmp_path, monkeypatch):
    """Владелец видит, какой файл чинить, а не «MCP error: 'model'».

    Сборка клиента стояла выше `try`, и три отказа конфига — битый YAML,
    пустой файл, конфиг без `llm.model` — летели наружу сырым исключением
    мимо всех веток «минутки НЕ тронуты» (круг 6 по коду №329, DS I2 = GLM I1).
    """
    tdir = tmp_path / "transcripts"
    tdir.mkdir()
    (tdir / "2026-09-13_1200.md").write_text("речь", encoding="utf-8")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("llm:\n  engine: ollama\n", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "_root", lambda: tmp_path)
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)

    out = mcp_server.sufler_make_minutes()

    assert "минутки НЕ тронуты" in out and "config.yaml" in out and "model" in out
    assert not (tdir / "2026-09-13_1200_minutes.md").exists(), "пустышка легла на диск"


@pytest.mark.корень_называет_тест
def test_mcp_without_a_root_starts_and_exits_clean_on_eof(tmp_path):
    """Клиент MCP может запустить сервер без CHAROITE_ROOT. Старт от этого не
    зависит: корень спрашивается на вызове инструмента, и отказ приходит ошибкой
    инструмента (`isError`, реестр ниже), а не падением процесса — stderr
    упавшего сервера клиент владельцу не показывает (№336). Процесс с закрытым вводом:
    stdio-сервер на EOF выходит нулём и без трейсбека."""
    import subprocess
    env = {k: v for k, v in os.environ.items() if k != "CHAROITE_ROOT"}
    прогон = subprocess.run([sys.executable, str(ROOT / "src" / "mcp_server.py")],
                            stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            env=env, cwd=tmp_path, timeout=60)
    assert прогон.returncode == 0, прогон.stderr[-400:]
    assert "Traceback" not in прогон.stderr, прогон.stderr[-400:]


# ── №336: без корня — ошибка инструмента с рецептом ─────────────────────

import asyncio  # noqa: E402


def _схема(инструмент) -> dict:
    """Схема параметров элемента `list_tools()`: 1.x — `inputSchema`, 2.x — `input_schema`."""
    схема = getattr(инструмент, "input_schema", None)
    return схема if схема is not None else инструмент.inputSchema


def _текст(ответ) -> str:
    """Текст ответа `call_tool`: 1.x — пара (список TextContent, словарь),
    2.x — `CallToolResult` с полем `content`."""
    содержимое = ответ.content if hasattr(ответ, "content") else ответ[0]
    return "".join(часть.text for часть in содержимое)


def _ошибка(ответ) -> bool:
    """Отказ инструмента от рабочего ответа: 1.x — `isError`, 2.x — `is_error`."""
    return bool(getattr(ответ, "isError", getattr(ответ, "is_error", None)))


async def _вызвать(имя: str):
    """Зов инструмента путём клиента MCP в том же процессе — как это видит владелец.

    Прямой `mcp_server.mcp.call_tool` для этого не годится: `isError` ставит
    обработчик сервера, а сам `call_tool` на 2.x исключение пробрасывает, и
    отказа в ответе не видно ни на одной ветке. 2.x принимает объект сервера
    прямо (`mcp.Client`), 1.x — сессию поверх низкоуровневого сервера, который
    FastMCP прячет в `_mcp_server` (в 2.x такого поля нет — по нему и развилка).
    """
    if not hasattr(mcp_server.mcp, "_mcp_server"):
        import mcp
        async with mcp.Client(mcp_server.mcp) as клиент:
            return await клиент.call_tool(имя, {})
    from mcp.shared.memory import create_connected_server_and_client_session
    async with create_connected_server_and_client_session(
            mcp_server.mcp._mcp_server) as сессия:
        return await сессия.call_tool(имя, {})


def _инструменты() -> list:
    return asyncio.run(mcp_server.mcp.list_tools())


def test_the_answer_helpers_read_the_installed_mcp():
    """Помощники выше — единственное, что в реестре зависит от версии `mcp`;
    на установленной они обязаны читать схему. Развилка `_вызвать` (есть ли
    `_mcp_server`) и развилка импорта продукта обязаны называть одну версию:
    два независимых детектора одной развилки иначе разошлись бы молча
    (Important DeepSeek по PR #639). Ответ читают тесты ниже."""
    схема = {и.name: _схема(и) for и in _инструменты()}["sufler_live_transcript"]
    assert isinstance(схема, dict) and "properties" in схема
    ветка_1x = mcp_server.FastMCP.__module__.startswith("mcp.server.fastmcp")
    assert hasattr(mcp_server.mcp, "_mcp_server") == ветка_1x, mcp_server.FastMCP.__module__


def _fake_home(tmp_path, monkeypatch):
    """Домашний каталог внутри tmp_path, отдельный от корня данных."""
    home = tmp_path / "дом"
    home.mkdir()
    monkeypatch.setattr(pathlib.Path, "home", lambda _cls=None: home)
    return home


def _no_machine_paths(out, root, home):
    assert str(root) not in out, out
    assert str(home) not in out, out
    assert os.path.realpath(root) not in out, out


def test_saved_minutes_answer_names_no_machine_path(tmp_path, monkeypatch):
    """Успех `sufler_make_minutes` говорит имя файла встречи, а не путь машины
    (№762): ответ уходит модели клиента MCP."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    tdir = _transcripts(root, monkeypatch)
    (root / "config").mkdir()
    (root / "config" / "config.yaml").write_text("llm:\n  model: проба\n", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)
    _minutes_client(monkeypatch, lambda: "## Темы\n- смета\n")

    out = mcp_server.sufler_make_minutes()

    assert out.startswith("Минутки сохранены: 2026-09-13_1200_minutes.md"), out
    assert (tdir / "2026-09-13_1200_minutes.md").exists()
    _no_machine_paths(out, root, home)


def test_unreadable_config_answer_names_no_machine_path(tmp_path, monkeypatch):
    """Отказ «конфиг не прочитан» зовёт файл по имени `config.yaml`, но не
    называет корень данных этой машины (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)
    (root / "config").mkdir()
    (root / "config" / "config.yaml").write_text("llm:\n  engine: ollama\n", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)

    out = mcp_server.sufler_make_minutes()

    assert "конфиг не прочитан" in out and "config.yaml" in out, out
    _no_machine_paths(out, root, home)


def test_update_graph_answer_scrubs_paths_printed_by_the_child(tmp_path, monkeypatch):
    """Ребёнок печатает путь под домом (в stdout и в stderr) — модель клиента
    видит `~` (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    charoite_paths.use_data_root(root, replace=True)

    def run(*a, **k):
        return subprocess.CompletedProcess(
            a[0], 0, stdout=f"узел записан: {home}/graph/a.md\n",
            stderr=f"Traceback: File \"{home}/code/src/graph_updater.py\", line 959\n")

    monkeypatch.setattr(mcp_server.subprocess, "run", run)

    out = mcp_server.sufler_update_graph()

    assert "~/graph/a.md" in out and "~/code/src/graph_updater.py" in out, out
    assert str(home) not in out, out


@pytest.mark.parametrize("под_домом", [False, True])
def test_update_graph_answer_names_the_graph_by_its_mark(tmp_path, monkeypatch, под_домом):
    """Граф вне дома и корня данных (внешний диск) — его путь в выводе ребёнка
    не узнала бы ни одна игла. Под домом «~/…» назвал бы сам граф. Оба раза
    модель видит метку (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)
    граф = (home if под_домом else tmp_path / "диск") / "Сфера_встреч"
    граф.mkdir(parents=True)
    monkeypatch.setenv("CHAROITE_GRAPH_DIR", str(граф))

    def run(*a, **k):
        return subprocess.CompletedProcess(a[0], 0, stdout=f"узел записан: {граф}/Люди/a.md\n", stderr="")

    monkeypatch.setattr(mcp_server.subprocess, "run", run)

    out = mcp_server.sufler_update_graph()

    assert out == f"узел записан: {mcp_server.privacy.GRAPH_MARK}/Люди/a.md", out
    assert "Сфера_встреч" not in out, out


def test_model_error_detail_is_cut_after_the_scrub(tmp_path, monkeypatch):
    """Подробность отказа модели режется после скраба: срез до него оставлял
    начало пути, которое игла уже не узнаёт (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)
    (root / "config").mkdir()
    (root / "config" / "config.yaml").write_text("llm:\n  model: проба\n", encoding="utf-8")
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)
    подробно = "x" * 190 + f"{home}/models/a.gguf"

    def отказ():
        raise llm.LLMHTTPError(500, подробно)

    _minutes_client(monkeypatch, отказ)

    out = mcp_server.sufler_make_minutes()

    assert out.endswith("x" * 190 + "~/models/a"), out
    assert str(home)[:10] not in out, out


@pytest.mark.parametrize("инструмент", ["sufler_live_transcript", "sufler_hints", "sufler_make_minutes"])
def test_answer_cut_lands_after_the_scrub(tmp_path, monkeypatch, инструмент):
    """Граница среза ответа попадает внутрь пути под домом: срез до скраба
    отдал бы конец пути с именем учётки, иглой не узнаваемый (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    хвост = f"{home}/doc.md"
    if инструмент == "sufler_live_transcript":
        _transcripts(root, monkeypatch, text=f"# Встреча\nтело {хвост}")
        out = mcp_server.sufler_live_transcript(max_chars=len("/doc.md") + 6)
    elif инструмент == "sufler_hints":
        tdir = _transcripts(root, monkeypatch)
        (tdir / "2026-09-13_1200_hints.md").write_text("x" * 5000 + хвост, encoding="utf-8")
        out = mcp_server.sufler_hints()
    else:
        _transcripts(root, monkeypatch)
        (root / "config").mkdir()
        (root / "config" / "config.yaml").write_text("llm:\n  model: проба\n", encoding="utf-8")
        monkeypatch.setattr(mcp_server, "_cfg_кэш", None)
        _minutes_client(monkeypatch, lambda: "## Темы\n" + "x" * 1990 + хвост)
        out = mcp_server.sufler_make_minutes()
    assert home.name not in out, out
    if инструмент != "sufler_make_minutes":
        assert out.endswith("~/doc.md"), out


def test_scrub_failure_inside_a_cut_is_a_refusal(tmp_path, monkeypatch):
    """Скраб падает только на полном тексте (в срезанном хвосте «/» нет) —
    клиент видит отказ, а не пометку рабочим ответом (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    _fake_home(tmp_path, monkeypatch)
    tdir = _transcripts(root, monkeypatch)
    (tdir / "2026-09-13_1200_hints.md").write_text("/a " + "x" * 4100, encoding="utf-8")

    def скраб(текст, **_):
        if "/" in текст:
            raise RuntimeError("x")
        return текст, 0

    monkeypatch.setattr(mcp_server.privacy, "scrub_local_paths", скраб)

    ответ = asyncio.run(_вызвать("sufler_hints"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert out.endswith(f"ответ не показан: {mcp_server._НЕ_ПРОВЕРЕНО}"), out


def test_real_scrub_without_stderr_keeps_the_answer(tmp_path, monkeypatch, capsys):
    """Настоящий скраб пишет число замен в stderr. Без stderr строка ушла бы в
    stdout (кадры протокола), сломанный stderr отнимал ответ (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)

    class Сломан:
        def write(self, _):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            raise BrokenPipeError(32, "Broken pipe")

    for поток in (None, Сломан()):
        monkeypatch.setattr(mcp_server.privacy.sys, "stderr", поток)
        assert mcp_server._чисто(f"файл {home}/a.md") == "файл ~/a.md"
    assert capsys.readouterr().out == ""
    # пустой текст — пустой срез, а не отказ
    assert mcp_server._срез("", slice(-4000, None)) == ""


def test_tool_exception_text_names_no_machine_path(tmp_path, monkeypatch):
    """Исключение тела инструмента — второй канал наружу: на mcp 1.x его текст
    доходит до клиента как есть (`[Errno 2] … '<путь>'`). Файл встречи пропал
    между `_latest` и чтением (ретеншн) — модель видит отказ с причиной, но без
    пути машины (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    tdir = _transcripts(root, monkeypatch)
    пропал = tdir / "2026-09-13_1200.md"
    пропал.unlink()
    monkeypatch.setattr(mcp_server, "_latest", lambda: пропал)

    ответ = asyncio.run(_вызвать("sufler_live_transcript"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert "FileNotFoundError" in out and "2026-09-13_1200.md" in out, out
    _no_machine_paths(out, root, home)


def test_no_root_refusal_scrubs_the_reason_but_keeps_the_recipe(monkeypatch, tmp_path):
    """Причина отказа без корня может назвать путь машины — она чистится;
    рецепт регистрации называет путь к коду сервера намеренно и остаётся (№762).
    Код и интерпретатор — под подставным домом: иначе скраб рецепта его бы не
    тронул, и тест не увидел бы «~» в команде, которую клиент не раскроет."""
    home = _fake_home(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_server, "CODE", home / "код")
    monkeypatch.setattr(mcp_server.sys, "executable", str(home / "код" / ".venv" / "bin" / "python"))

    def нет_корня():
        raise charoite_paths.RootNotNamed(f"корень данных {home}/Чароит.app/данные внутри бандла")

    monkeypatch.setattr(mcp_server, "_root", нет_корня)

    ответ = asyncio.run(_вызвать("sufler_status"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert "~/Чароит.app/данные внутри бандла" in out, out
    assert f"{home}/Чароит.app" not in out, out
    assert mcp_server._recipe() in out, out


@pytest.mark.корень_называет_тест
@pytest.mark.skipif(sys.version_info >= (3, 13),
                    reason="с 3.13 нестрогий resolve() петлю не бросает — сбоя нет")
def test_root_check_failure_passes_the_seam(monkeypatch, tmp_path):
    """Проверка корня может упасть не отказом, а сбоем: петля симлинков в
    `CHAROITE_ROOT` → `RuntimeError` с путём (до 3.13). Скраб спрашивает корень
    тем же путём и падает так же — наружу не уходит ни путь, ни сырое исключение
    мимо шва, а ошибка инструмента с типом сбоя (№762). Без версии интерпретатора
    тот же отказ скраба держит тест ниже."""
    петля = tmp_path / "петля"
    петля.mkdir()
    (петля / "a").symlink_to(петля / "b")
    (петля / "b").symlink_to(петля / "a")
    monkeypatch.setattr(charoite_paths, "_given", None)
    monkeypatch.setenv("CHAROITE_ROOT", str(петля / "a"))

    ответ = asyncio.run(_вызвать("sufler_status"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert "RuntimeError" in out, out
    assert str(петля) not in out, out


def _скраб_падает(текст, **_):
    raise RuntimeError(f"Symlink loop from {текст!r}")


def test_scrub_failure_hides_the_exception_text(tmp_path, monkeypatch, capsys):
    """Скраб упал на тексте исключения — наружу уходит тип сбоя и пометка
    «не проверено», ни слова исходного текста (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)

    def сбой():
        raise OSError(f"нет файла {home}/x.md")

    monkeypatch.setattr(mcp_server, "_latest", сбой)
    monkeypatch.setattr(mcp_server.privacy, "scrub_local_paths", _скраб_падает)

    ответ = asyncio.run(_вызвать("sufler_live_transcript"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert out.endswith(f"OSError: {mcp_server._НЕ_ПРОВЕРЕНО}"), out
    assert "нет файла" not in out and str(home) not in out, out
    журнал = capsys.readouterr().err
    assert "скраб не отработал: RuntimeError" in журнал, журнал
    assert str(home) not in журнал and "Symlink" not in журнал, журнал


def test_scrub_failure_survives_a_closed_stderr(tmp_path, monkeypatch, capsys):
    """Журнал сбоя скраба не роняет шов: без stderr строки нет совсем (не в
    stdout — там протокол), сломанный stderr молчит (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)
    monkeypatch.setattr(mcp_server.privacy, "scrub_local_paths", _скраб_падает)

    class Сломан:
        def write(self, _):
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self):
            raise BrokenPipeError(32, "Broken pipe")

    for поток in (None, Сломан()):
        monkeypatch.setattr(mcp_server.sys, "stderr", поток)
        assert mcp_server._чисто("текст") is None
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("канал", ["ToolError", "RootNotNamed", "ответ"])
def test_empty_refusal_text_is_not_marked_unchecked(tmp_path, monkeypatch, канал):
    """Пометка «не проверено» — только когда скраб упал; пустой текст отказа
    проверять нечего, он остаётся пустым (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)

    def отказ():
        raise mcp_server.ToolError("") if канал == "ToolError" else charoite_paths.RootNotNamed("")

    if канал == "ответ":
        # пустой рабочий ответ — раздел заметок есть, а в нём ничего: не отказ
        (tmp_path / "второй").mkdir()
        _transcripts(tmp_path / "второй", monkeypatch,
                     text=f"# Встреча\nтело\n\n## {mcp_server.transcript.NOTES_TITLE}\n")
        ответ = asyncio.run(_вызвать("sufler_notes"))
        assert not _ошибка(ответ), _текст(ответ)
        assert _текст(ответ) == ""
        return
    if канал == "ToolError":
        monkeypatch.setattr(mcp_server, "_latest", отказ)
    else:
        monkeypatch.setattr(mcp_server, "_root", отказ)

    ответ = asyncio.run(_вызвать("sufler_live_transcript"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert mcp_server._НЕ_ПРОВЕРЕНО not in out, out


def test_scrub_failure_hides_the_answer(tmp_path, monkeypatch):
    """Скраб упал на рабочем ответе — ответ не показан, отказ инструмента
    вместо непроверенного текста (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)
    monkeypatch.setattr(mcp_server.privacy, "scrub_local_paths", _скраб_падает)

    ответ = asyncio.run(_вызвать("sufler_live_transcript"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert out.endswith(f"ответ не показан: {mcp_server._НЕ_ПРОВЕРЕНО}"), out
    assert "тело" not in out and "2026-09-13_1200" not in out, out


def test_scrub_failure_hides_the_tool_error_text(tmp_path, monkeypatch):
    """Скраб упал на тексте отказа `ToolError` — наружу только пометка (№762)."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)

    def отказ():
        raise mcp_server.ToolError(f"встреча {home}/x.md занята")

    monkeypatch.setattr(mcp_server, "_latest", отказ)
    monkeypatch.setattr(mcp_server.privacy, "scrub_local_paths", _скраб_падает)

    ответ = asyncio.run(_вызвать("sufler_live_transcript"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert out.endswith(mcp_server._НЕ_ПРОВЕРЕНО) and "занята" not in out, out


def test_scrub_failure_hides_the_no_root_reason(tmp_path, monkeypatch):
    """Скраб упал на причине отказа без корня — причина скрыта, рецепт остаётся
    (№762)."""
    home = _fake_home(tmp_path, monkeypatch)

    def нет_корня():
        raise charoite_paths.RootNotNamed(f"корень данных {home}/Чароит.app/данные внутри бандла")

    monkeypatch.setattr(mcp_server, "_root", нет_корня)
    monkeypatch.setattr(mcp_server.privacy, "scrub_local_paths", _скраб_падает)

    ответ = asyncio.run(_вызвать("sufler_status"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert f"sufler_status не выполнен: {mcp_server._НЕ_ПРОВЕРЕНО}" in out, out
    assert "внутри бандла" not in out, out
    assert mcp_server._recipe() in out, out


def test_tool_error_from_the_body_keeps_its_text(tmp_path, monkeypatch):
    """Отказ, который тело адресует клиенту (`ToolError`), уходит своим текстом,
    чистым и без имени класса впереди (№762). Тип до клиента не доходит —
    транспорт несёт только текст и `isError`."""
    root = tmp_path / "данные"
    root.mkdir()
    home = _fake_home(tmp_path, monkeypatch)
    _transcripts(root, monkeypatch)

    def отказ():
        raise mcp_server.ToolError(f"встреча {home}/x.md занята")

    monkeypatch.setattr(mcp_server, "_latest", отказ)

    ответ = asyncio.run(_вызвать("sufler_live_transcript"))

    out = _текст(ответ)
    assert _ошибка(ответ), out
    assert "встреча ~/x.md занята" in out, out
    assert "ToolError:" not in out, out


@pytest.mark.корень_называет_тест
def test_without_a_root_every_tool_answers_with_the_recipe(monkeypatch):
    """Реестр по поведению, путём клиента MCP — то, что видит владелец. Без
    корня ни один инструмент не работает по догадке (корню кода): каждый
    отвечает ОШИБКОЙ инструмента (`isError`) с причиной и рецептом, и отказ
    приходит раньше модели и ребёнка (№336). Текст не сравниваем целиком:
    обёртки версий mcp ставят перед ним свой префикс."""
    monkeypatch.delenv("CHAROITE_ROOT", raising=False)

    def не_звать(*a, **k):
        raise AssertionError("инструмент без корня дошёл до работы")

    monkeypatch.setattr(mcp_server, "_client", не_звать)
    monkeypatch.setattr(mcp_server.subprocess, "run", не_звать)
    имена = {и.name for и in _инструменты()}
    # клиент владельца помнит инструменты по именам — счёт их не сторожит (DS M2 круга 1 по PR №628)
    assert имена == {"sufler_status", "sufler_live_transcript", "sufler_notes",
                     "sufler_make_minutes", "sufler_hints", "sufler_update_graph",
                     "sufler_search_memory", "sufler_dossier", "sufler_meetings",
                     "sufler_tasks", "sufler_node", "sufler_open_loops",
                     "sufler_timeline", "sufler_dossier_sections"}, имена
    for имя in sorted(имена):
        ответ = asyncio.run(_вызвать(имя))
        текст = _текст(ответ)
        assert _ошибка(ответ), (имя, текст[:300])
        assert "корень данных не назван" in текст, (имя, текст[:300])
        assert _команда(текст) == mcp_server._registration()[0], (имя, текст[:300])


def test_with_a_root_a_tool_answers_without_error():
    """С названным корнем (его даёт обвязка) тот же путь отвечает рабочим
    ответом, а не ошибкой: отказ по `isError` нормальную работу не задевает —
    `sufler_live_transcript` в пустом корне говорит «Стенограмм нет.»."""
    ответ = asyncio.run(_вызвать("sufler_live_transcript"))
    assert not _ошибка(ответ), _текст(ответ)[:300]
    assert _текст(ответ) == "Стенограмм нет."


def _команда(рецепт: str) -> list[str]:
    """Команда регистрации из текста рецепта — так, как её разберёт оболочка."""
    import shlex
    строки = [s.strip() for s in рецепт.splitlines() if s.strip().startswith("claude ")]
    assert len(строки) == 1, рецепт
    return shlex.split(строки[0])


def test_the_recipe_command_and_json_block_say_the_same():
    """Обе половины рецепта — одна регистрация. Команду владелец вставляет в
    терминал: она разбирается оболочкой ровно в argv, где после `-e` стоит
    `CHAROITE_ROOT`, а после `--` — тот же интерпретатор и сервер, что в JSON.
    Путь с пробелом команду не ломает (DS C1/I1 круга 1 по PR №628)."""
    import json
    argv, блок = mcp_server._registration()
    сервер = блок["mcpServers"]["sufler"]
    assert argv[:4] == ["claude", "mcp", "add", "sufler"], argv
    assert argv[argv.index("--") + 1:] == [сервер["command"], *сервер["args"]], argv
    env = dict(argv[i + 1].split("=", 1) for i, часть in enumerate(argv) if часть == "-e")
    assert env == сервер["env"] == {"CHAROITE_ROOT": mcp_server.DATA_PLACEHOLDER}
    assert сервер["args"] == [str(ROOT / "src" / "mcp_server.py")]
    рецепт = mcp_server._recipe()
    assert _команда(рецепт) == argv
    # JSON владелец вклеивает руками: он разбирается, читается без \u-экранов и
    # лежит по ключу на строку (мутатор: ensure_ascii и indent)
    текст = json.dumps(блок, ensure_ascii=False, indent=2)
    assert текст in рецепт and json.loads(текст) == блок
    assert f'"CHAROITE_ROOT": "{mcp_server.DATA_PLACEHOLDER}"' in текст, текст
    assert '\n  "mcpServers": {\n    "sufler": {' in текст, текст


def test_the_recipe_command_survives_a_path_with_spaces(monkeypatch):
    """Интерпретатор в каталоге с пробелом — обычное дело на macOS; склейка
    строк отдавала бы оболочке лишние слова вместо одного пути."""
    monkeypatch.setattr(mcp_server.sys, "executable", "/opt/My Apps/py env/bin/python")
    argv = _команда(mcp_server._recipe())
    assert argv[argv.index("--") + 1] == "/opt/My Apps/py env/bin/python", argv


def test_the_tool_schema_keeps_its_parameters():
    """Регистратор не прячет сигнатуру: без `functools.wraps` у
    `sufler_live_transcript` вместо `max_chars` были бы `*args, **kwargs`."""
    схема = {и.name: _схема(и) for и in _инструменты()}["sufler_live_transcript"]
    assert "max_chars" in схема["properties"], схема


def _minutes_with_cached_digests(tmp_path, monkeypatch, answer):
    """Сводки речи этой встречи и чужой лежат в кэше; минутки идут с ответом
    `answer` (строка или исключение)."""
    import meeting_source

    text = "# Встреча\n" + "реплика\n" * 100
    tdir = _transcripts(tmp_path, monkeypatch, text=text)
    speech = meeting_source.of(tdir / "2026-09-13_1200.md", text).speech
    llm._fit_cache_put((llm._fit_speech_id(speech), "ollama"), "сводки этой встречи")
    llm._fit_cache_put((llm._fit_speech_id("чужая встреча"), "ollama"), "сводки чужой")

    class Fake:
        lang = "ru"
        recording_block = llm.LLM.recording_block
        document_model = llm.LLM.document_model
        engine, model, mlx_model = "ollama", "проба", ""

        def fit(self, transcript):
            return "[сжато]"

        def complete(self, prompt, **kw):
            if isinstance(answer, Exception):
                raise answer
            return answer

    monkeypatch.setattr(mcp_server, "_client", lambda: Fake())
    return mcp_server.sufler_make_minutes(), speech


def test_saved_minutes_drop_the_digests_of_that_meeting_at_once(tmp_path, monkeypatch):
    """Повтор после успеха не нужен: сводки этой встречи уходят из памяти
    сразу, не дожидаясь 30 минут; чужие остаются (PRIVACY, №265)."""
    out, speech = _minutes_with_cached_digests(tmp_path, monkeypatch, "- **Кто** — что — срок")
    assert "Минутки сохранены" in out
    assert [k[0] for k in llm._fit_cache] == [llm._fit_speech_id("чужая встреча")]


@pytest.mark.parametrize("answer", ["", llm.LLMHTTPError(503, "занято")])
def test_failed_minutes_keep_the_digests_for_the_retry(tmp_path, monkeypatch, answer):
    """Упала главная генерация — ради повтора кэш и заведён: сводки остаются."""
    out, speech = _minutes_with_cached_digests(tmp_path, monkeypatch, answer)
    assert "НЕ тронуты" in out
    assert (llm._fit_speech_id(speech), "ollama") in llm._fit_cache


def test_write_refusal_drops_the_digests_of_that_meeting(tmp_path, monkeypatch):
    """Отказ записи (RACE) наступает ПОСЛЕ ответа модели: сводки этой встречи
    больше не нужны и уходят сразу, как при успехе; чужие остаются (№663).
    Раньше ранний возврат оставлял их до конца срока кэша свёртки."""
    import meeting_source

    text = "# Встреча\n" + "реплика\n" * 100
    tdir = _transcripts(tmp_path, monkeypatch, text=text)
    live = tdir / "2026-09-13_1200.md"
    minutes = live.with_name(live.stem + "_minutes.md")
    speech = meeting_source.of(live, text).speech
    llm._fit_cache_put((llm._fit_speech_id(speech), "ollama"), "сводки этой встречи")
    llm._fit_cache_put((llm._fit_speech_id("чужая встреча"), "ollama"), "сводки чужой")

    class Fake:
        lang = "ru"
        recording_block = llm.LLM.recording_block
        document_model = llm.LLM.document_model
        engine, model, mlx_model = "ollama", "проба", ""

        def fit(self, transcript):
            return "[сжато]"

        def complete(self, prompt, **kw):
            minutes.write_text("правка владельца во время генерации", encoding="utf-8")
            return "- **Кто** — что — срок"

    monkeypatch.setattr(mcp_server, "_client", lambda: Fake())
    out = mcp_server.sufler_make_minutes()

    assert "файл изменился за время генерации" in out and "НЕ тронуты" in out
    assert (llm._fit_speech_id(speech), "ollama") not in llm._fit_cache, \
        "отказ записи после ответа модели — сводки этой встречи из памяти ушли"
    assert (llm._fit_speech_id("чужая встреча"), "ollama") in llm._fit_cache, "чужие не тронуты"


def test_hints_of_a_meeting_with_after_call_record_are_not_given(tmp_path, monkeypatch):
    """M3 Opus по №733: подсказки встречи с записью после звонка (демон писал их и
    по быту) в чат не выдаются — правило `meeting_stamp.publishable`, как у архива."""
    root = tmp_path / "данные"
    root.mkdir()
    tdir = _transcripts(root, monkeypatch)
    (tdir / "2026-09-13_1200_hints.md").write_text("подсказка про ужин и мусор\n", encoding="utf-8")
    assert "ужин" in mcp_server.sufler_hints()
    (tdir / "2026-09-13_1200_после_звонка.md").write_text("# После звонка\n", encoding="utf-8")
    out = mcp_server.sufler_hints()
    assert "ужин" not in out and "после конца звонка" in out


def test_hints_stay_closed_when_the_after_call_file_is_deleted(tmp_path, monkeypatch):
    """I2 DS: строка среза в финале — признак, переживающий удаление файла хвоста."""
    import rebuild_transcript
    import transcript
    root = tmp_path / "данные"
    root.mkdir()
    final = transcript.append_note("# Встреча\n**Инга** [10:21]:\nсмета\n",
                                   rebuild_transcript.AFTER_CALL_CUT_NOTE.format(end="10:40", last="10:52"))
    tdir = _transcripts(root, monkeypatch, text=final)
    (tdir / "2026-09-13_1200_hints.md").write_text("подсказка про ужин\n", encoding="utf-8")
    assert "ужин" not in mcp_server.sufler_hints()


def test_hints_of_an_unreadable_final_name_the_real_reason(tmp_path, monkeypatch):
    """Minor 2 DS проверки правок Opus: финал не прочитался — подсказки закрыты,
    но причина названа своя, а не «запись после звонка»."""
    root = tmp_path / "данные"
    root.mkdir()
    tdir = _transcripts(root, monkeypatch, text="# Встреча\n")
    (tdir / "2026-09-13_1200.md").write_bytes("# Встреча\nужин\n".encode("cp1251"))
    (tdir / "2026-09-13_1200_hints.md").write_text("подсказка про ужин\n", encoding="utf-8")
    out = mcp_server.sufler_hints()
    assert "ужин" not in out and "не прочиталась" in out


# ── Read-only память, досье, встречи и задачи (№1243) ────────────────────

def _setup_graph_root(tmp_path, monkeypatch):
    """Изолированный корень данных и граф с конфигом без обращения к сети/Ollama."""
    root = tmp_path / "data_root"
    graph = tmp_path / "my_graph"
    (root / "config").mkdir(parents=True)
    (root / "transcripts").mkdir(parents=True)
    (graph / "Встречи").mkdir(parents=True)
    (graph / "Встречи-архив").mkdir(parents=True)
    (graph / "Досье").mkdir(parents=True)
    (root / "config" / "config.yaml").write_text(
        f"llm:\n  model: local-test\nsufler:\n  graph_dir: {graph}\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("CHAROITE_GRAPH_DIR", raising=False)
    monkeypatch.delenv("SUFLER_GRAPH_DIR", raising=False)
    charoite_paths.use_data_root(root, replace=True)
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)
    return root, graph


def test_mcp_exposes_readonly_memory_dossier_meetings_and_tasks_tools():
    names = {t.name for t in _инструменты()}
    assert {"sufler_search_memory", "sufler_dossier", "sufler_meetings", "sufler_tasks"} <= names


def test_search_memory_warms_index_returns_status_and_scrubs_paths(tmp_path, monkeypatch):
    root, graph = _setup_graph_root(tmp_path, monkeypatch)
    events: list[str] = []

    class _FakeMem:
        ready = False

        def refresh(self, force=False):
            events.append(f"refresh:{force}")
            self.ready = True
            return True

        def load_vectors(self):
            events.append("vectors")
            return 0

        def search(self, query, **kw):
            events.append(f"search:{query}:{kw['limit']}")
            from charoite_graph import graph_search
            return graph_search.Result(
                blocks=[f"[Встречи/2026-12-10] путь {root}/secret и {graph}/node"],
                total=1,
                status=graph_search.Verdict.UNVERIFIED,
                ready=True,
                dossiers=[],
                reason="векторы недоступны",
                skipped=("Встречи-архив",),
            )

    monkeypatch.setattr(mcp_server.llm_mod, "embedder", lambda cfg: object())
    monkeypatch.setattr(mcp_server.brain, "shared", lambda cfg, gdir, embedder: _FakeMem())

    out = mcp_server.sufler_search_memory("релиз", limit=3, max_chars=2000)
    assert events == ["refresh:False", "vectors", "search:релиз:3"]
    assert "лексический подбор" in out and "векторы недоступны" in out
    assert str(root) not in out and str(graph) not in out
    assert "Встречи/2026-12-10" in out


def test_search_memory_rejects_empty_query_and_handles_unconfigured_graph(tmp_path, monkeypatch):
    _transcripts(tmp_path, monkeypatch)
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)
    monkeypatch.setattr(mcp_server.graphs, "graph_dir", lambda cfg: None)

    with pytest.raises(mcp_server.ToolError, match="непустой"):
        mcp_server.sufler_search_memory("   ")
    assert "Граф не настроен" in mcp_server.sufler_search_memory("тема")


def test_dossier_lists_reads_exact_or_lookup_and_blocks_traversal(tmp_path, monkeypatch):
    import json
    _root, graph = _setup_graph_root(tmp_path, monkeypatch)
    ddir = graph / "Досье"
    (ddir / "Платформа.md").write_text("---\nотпечаток: abc\n---\n## Статус\nВсё стабильно.\n", encoding="utf-8")
    (ddir / "Биллинг.md").write_text("---\nотпечаток: def\n---\n## Статус\nВ работе.\n", encoding="utf-8")
    outside = tmp_path / "secret.md"
    outside.write_text("секрет вне досье", encoding="utf-8")
    (ddir / "Утечка.md").symlink_to(outside)
    (ddir / "_index.json").write_text(json.dumps({
        "версия": 1,
        "досье": [
            {"тема": "Платформа", "файл": "Платформа.md", "ключи": ["платформ", "релиз"], "обновлён": "2026-12-10", "источников": 5},
            {"тема": "Биллинг", "файл": "Биллинг.md", "ключи": ["биллинг", "оплат"], "обновлён": "2026-12-09", "источников": 3},
            {"тема": "Траверсал", "файл": "../secret.md", "ключи": ["траверсал"]},
        ],
    }, ensure_ascii=False), encoding="utf-8")

    listing = mcp_server.sufler_dossier()
    assert "Платформа (2026-12-10, источников: 5)" in listing
    assert "Биллинг" in listing

    exact = mcp_server.sufler_dossier("платформа")
    assert "[Платформа]" in exact and "Всё стабильно." in exact

    by_key = mcp_server.sufler_dossier("оплата счетов")
    assert "[Биллинг]" in by_key and "В работе." in by_key

    # Симлинк наружу и path traversal в индексе не попадают в листинг и не вызывают ложное «несколько досье»
    assert "Траверсал" not in listing
    assert "не найдено" in mcp_server.sufler_dossier("Утечка")
    assert "не найдено" in mcp_server.sufler_dossier("Траверсал")
    assert "не найдено" in mcp_server.sufler_dossier("../secret")
    assert "не найдено" in mcp_server.sufler_dossier("a\x00b")

    # Служебные и не-Markdown файлы через индекс тоже не читаются
    (ddir / "_index.json").write_text(json.dumps({
        "версия": 1,
        "досье": [
            {"тема": "Схема", "файл": "_index.json", "ключи": ["схема"]},
            {"тема": "Индекс", "файл": "_ИНДЕКС.md", "ключи": ["индекс"]},
        ],
    }, ensure_ascii=False), encoding="utf-8")
    (ddir / "_ИНДЕКС.md").write_text("# Индекс\n", encoding="utf-8")
    assert "не найдено" in mcp_server.sufler_dossier("Схема")
    assert "не найдено" in mcp_server.sufler_dossier("Индекс")


def test_dossier_fallback_without_index_skips_service_files(tmp_path, monkeypatch):
    _root, graph = _setup_graph_root(tmp_path, monkeypatch)
    ddir = graph / "Досье"
    (ddir / "Архитектура.md").write_text("Тело досье.\n", encoding="utf-8")
    (ddir / "служебное_черновик.md").write_text("Служебный файл.\n", encoding="utf-8")
    listing = mcp_server.sufler_dossier()
    assert "Архитектура" in listing and "служебное" not in listing


def test_search_memory_handles_missing_and_empty_graph_and_clamps_args(tmp_path, monkeypatch):
    root, graph = _setup_graph_root(tmp_path, monkeypatch)
    # 1) Невалидные типы для _clamp_int
    with pytest.raises(mcp_server.ToolError, match="целым числом"):
        mcp_server.sufler_search_memory("релиз", limit=True)
    with pytest.raises(mcp_server.ToolError, match="целым числом"):
        mcp_server.sufler_search_memory("релиз", max_chars="abc")

    # 2) Пустой граф (refresh=True, но ready=False) → явное «Граф пуст», а не «повторите позже»
    class _EmptyMem:
        ready = False

        def refresh(self, force=False):
            return True

        def load_vectors(self):
            return 0

    monkeypatch.setattr(mcp_server.llm_mod, "embedder", lambda cfg: object())
    monkeypatch.setattr(mcp_server.brain, "shared", lambda cfg, gdir, embedder: _EmptyMem())
    assert "Граф пуст" in mcp_server.sufler_search_memory("релиз")

    # 3) Отсутствующий на диске каталог графа
    missing = tmp_path / "no_such_graph"
    (root / "config" / "config.yaml").write_text(
        f"llm:\n  model: local-test\nsufler:\n  graph_dir: {missing}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mcp_server, "_cfg_кэш", None)
    assert "Каталог графа не найден" in mcp_server.sufler_search_memory("релиз")


def test_search_memory_empty_result_does_not_duplicate_reason(tmp_path, monkeypatch):
    _root, _graph = _setup_graph_root(tmp_path, monkeypatch)

    class _NoHitsMem:
        ready = True

        def search(self, query, **kw):
            from charoite_graph import graph_search
            return graph_search.Result(
                blocks=[], total=0, status=graph_search.Verdict.UNVERIFIED,
                ready=True, dossiers=[], reason="векторы недоступны", skipped=("Встречи-архив",),
            )

    monkeypatch.setattr(mcp_server.llm_mod, "embedder", lambda cfg: object())
    monkeypatch.setattr(mcp_server.brain, "shared", lambda cfg, gdir, embedder: _NoHitsMem())
    out = mcp_server.sufler_search_memory("несуществующее")
    assert out.count("векторы недоступны") == 1


def test_meetings_lists_graph_and_falls_back_to_transcripts_without_derived(tmp_path, monkeypatch):
    _root, graph = _setup_graph_root(tmp_path, monkeypatch)
    (graph / "Встречи" / "2026-12-10 Планирование.md").write_text("# План\n", encoding="utf-8")
    (graph / "Встречи" / "2026-12-11 Ретро.md").write_text("# Ретро\n", encoding="utf-8")
    (graph / "Встречи" / "служебное_заметка.md").write_text("# Служ\n", encoding="utf-8")
    (graph / "Встречи-архив" / "2026-01-01 Старое.md").write_text("# Старое\n", encoding="utf-8")

    out = mcp_server.sufler_meetings(limit=10)
    assert "2026-12-11 Ретро" in out and "2026-12-10 Планирование" in out
    assert out.index("2026-12-11 Ретро") < out.index("2026-12-10 Планирование")
    assert "Старое" not in out and "служебное" not in out

    filtered = mcp_server.sufler_meetings(query="ретро")
    assert "Ретро" in filtered and "Планирование" not in filtered

    # Фолбэк на transcripts/, если граф не настроен (без _minutes и _после_звонка)
    monkeypatch.setattr(mcp_server.graphs, "graph_dir", lambda cfg: None)
    tdir = _root / "transcripts"
    (tdir / "2026-12-11_1200.md").write_text("# Живая\n", encoding="utf-8")
    (tdir / "2026-12-11_1200_minutes.md").write_text("# Минутки\n", encoding="utf-8")
    (tdir / "2026-12-11_1200_после_звонка.md").write_text("# Быт\n", encoding="utf-8")
    fb = mcp_server.sufler_meetings()
    assert "2026-12-11_1200" in fb and "_minutes" not in fb and "после_звонка" not in fb


def test_tasks_parses_statuses_assignees_yo_fold_and_ignores_archive_and_mentions(tmp_path, monkeypatch):
    _root, graph = _setup_graph_root(tmp_path, monkeypatch)
    (graph / "Встречи" / "2026-12-11 Спринт.md").write_text(
        "# Спринт\n"
        "- [ ] **Анна** — проверить миграцию 📅 2026-12-15\n"
        "- [ ] **Борис** — согласовать с Анной сроки _(снято по сроку 01.12)_\n"
        "- [ ] **Артём** — подготовить стенд\n"
        "- [x] **Анна** — обновить схему ✅ 2026-12-10\n"
        "- [-] **Виктор** — отменённая задача ❌ 2026-12-09\n",
        encoding="utf-8",
    )
    (graph / "Встречи-архив" / "2025-01-01 Архив.md").write_text(
        "- [ ] **Анна** — архивная задача\n",
        encoding="utf-8",
    )

    open_tasks = mcp_server.sufler_tasks()
    assert "Анна" in open_tasks and "Борис" in open_tasks and "Артём" in open_tasks
    assert "обновить схему" not in open_tasks and "отменённая" not in open_tasks and "архивная" not in open_tasks

    # Задача Бориса с упоминанием Анны в тексте НЕ попадает в фильтр assignee="анна"
    anna_open = mcp_server.sufler_tasks(assignee="анна", status="open")
    assert "проверить миграцию" in anna_open and "Борис" not in anna_open

    # Свёртка ё→е для исполнителя
    artem = mcp_server.sufler_tasks(assignee="артем", status="open")
    assert "подготовить стенд" in artem and "Анна" not in artem

    done_tasks = mcp_server.sufler_tasks(status="done")
    assert "обновить схему" in done_tasks and "проверить миграцию" not in done_tasks

    closed_tasks = mcp_server.sufler_tasks(status="closed")
    assert "отменённая" in closed_tasks

    all_tasks = mcp_server.sufler_tasks(status="all")
    assert all(k in all_tasks for k in ("проверить миграцию", "согласовать с Анной", "обновить схему", "отменённая"))

    with pytest.raises(mcp_server.ToolError, match="Неизвестный статус"):
        mcp_server.sufler_tasks(status="bogus")

    # Вызов через протокол MCP при валидном корне
    resp = asyncio.run(_вызвать("sufler_meetings"))
    assert not _ошибка(resp) and "2026-12-11 Спринт" in _текст(resp)


def test_dossier_accepts_production_prefixed_index_and_blocks_symlinks(tmp_path, monkeypatch):
    """Индекс `dossier.refresh_index` хранит `файл: Досье/Тема.md`, а симлинки на
    `_index.json`, служебные и не-md файлы не должны раскрывать их содержимое."""
    import json

    _root, graph = _setup_graph_root(tmp_path, monkeypatch)
    ddir = graph / "Досье"
    (ddir / "Биллинг.md").write_text("---\nсобрано: 2026-12-11\n---\nТарифная сетка.\n", encoding="utf-8")
    (ddir / "internal.json").write_text('{"secret": "hidden"}', encoding="utf-8")
    (ddir / "_ИНДЕКС.md").write_text("# Индекс\nсекретный индекс\n", encoding="utf-8")
    (ddir / "AliasJson.md").symlink_to(ddir / "internal.json")
    (ddir / "AliasService.md").symlink_to(ddir / "_ИНДЕКС.md")
    (ddir / "_index.json").write_text(
        json.dumps({
            "версия": 1,
            "досье": [
                {"тема": "Биллинг", "файл": "Досье/Биллинг.md",
                 "источников": 3, "собрано": "2026-12-11", "ключи": ["тариф", "биллинг"]},
                {"тема": "Побег", "файл": "Досье/../secret.md",
                 "источников": 1, "собрано": "2026-12-11", "ключи": ["побег"]},
            ],
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    listing = mcp_server.sufler_dossier()
    assert "Биллинг (2026-12-11, источников: 3)" in listing
    assert "Побег" not in listing and "AliasJson" not in listing and "AliasService" not in listing

    by_kw = mcp_server.sufler_dossier("тариф")
    assert "Тарифная сетка." in by_kw
    assert "не найдено" in mcp_server.sufler_dossier("AliasJson")
    assert "не найдено" in mcp_server.sufler_dossier("AliasService")

    # Симлинк на внешний _index.json отклоняется — работает фолбэк по .md файлам
    outside = tmp_path / "ext_index.json"
    outside.write_text(
        json.dumps({"версия": 1, "досье": [
            {"тема": "ЧужаяТайна", "файл": "Досье/Биллинг.md", "ключи": ["тайна"]},
        ]}, ensure_ascii=False),
        encoding="utf-8",
    )
    (ddir / "_index.json").unlink()
    (ddir / "_index.json").symlink_to(outside)
    fallback_listing = mcp_server.sufler_dossier()
    assert "ЧужаяТайна" not in fallback_listing and "Биллинг" in fallback_listing


def test_meetings_uses_case_insensitive_folder_and_timestamp_order(tmp_path, monkeypatch):
    """Папка `meetings/` находится без учёта регистра, а утренняя встреча, правленная
    позже дневной, не обгоняет дневную при сортировке (и в графе, и в transcripts)."""
    import os

    _root, graph = _setup_graph_root(tmp_path, monkeypatch)
    (graph / "Встречи").rmdir()
    mdir = graph / "meetings"
    mdir.mkdir()
    morn = mdir / "2026-12-11_0900_Morning.md"
    aft = mdir / "2026-12-11_1400_Afternoon.md"
    morn.write_text("# Morning\n", encoding="utf-8")
    aft.write_text("# Afternoon\n", encoding="utf-8")
    os.utime(aft, (1_700_000_000, 1_700_000_000))
    os.utime(morn, (1_700_009_000, 1_700_009_000))

    top1 = mcp_server.sufler_meetings(limit=1)
    assert "2026-12-11_1400_Afternoon" in top1 and "Morning" not in top1

    # Тот же инвариант для фолбэка transcripts/
    monkeypatch.setattr(mcp_server.graphs, "graph_dir", lambda cfg: None)
    tdir = _root / "transcripts"
    tm = tdir / "2026-12-11_0900_Morn.md"
    ta = tdir / "2026-12-11_1400_Aft.md"
    tm.write_text("# M\n", encoding="utf-8")
    ta.write_text("# A\n", encoding="utf-8")
    os.utime(ta, (1_700_000_000, 1_700_000_000))
    os.utime(tm, (1_700_009_000, 1_700_009_000))
    fb1 = mcp_server.sufler_meetings(limit=1)
    assert "2026-12-11_1400_Aft" in fb1 and "Morn" not in fb1


def test_search_memory_empty_graph_stays_empty_within_refresh_window_and_reports_gaps(tmp_path, monkeypatch):
    """Повторный поиск по уже просканированному пустому графу (refresh() -> False)
    не говорит «не готов», а пропуски покрытия не маскируются под «граф пуст»."""
    _root, _graph = _setup_graph_root(tmp_path, monkeypatch)

    class _EmptyMem:
        ready = False
        _scans = 0
        _gaps: list[str] = []

        def refresh(self, force=False):
            self._scans += 1
            return self._scans == 1

        def load_vectors(self):
            return None

        def coverage_gaps(self):
            return list(self._gaps)

    mem = _EmptyMem()
    monkeypatch.setattr(mcp_server.llm_mod, "embedder", lambda cfg: object())
    monkeypatch.setattr(mcp_server.brain, "shared", lambda cfg, gdir, embedder: mem)

    first = mcp_server.sufler_search_memory("тест")
    second = mcp_server.sufler_search_memory("тест")
    assert "Граф пуст" in first and "Граф пуст" in second

    mem._gaps = ["Встречи-архив (исключено)"]
    with_gaps = mcp_server.sufler_search_memory("тест")
    assert "Проиндексированных заметок нет" in with_gaps and "Встречи-архив" in with_gaps


def test_tasks_reads_canonical_minutes_deduplicates_copies_and_matches_whole_assignee_word(tmp_path, monkeypatch):
    """Канонические `Встречи-архив/*/Минутки.md` — главный источник задач; копии
    в `Встречи/` и `Документация/Стенограммы встреч/` дедуплицируются, закрытие в
    каноне гасит открытую копию, а фильтр исполнителя ищет по целым словам."""
    _root, graph = _setup_graph_root(tmp_path, monkeypatch)
    canon_dir = graph / "Встречи-архив" / "2026-12-11 10-00 — Релиз"
    canon_dir.mkdir(parents=True)
    (canon_dir / "Минутки.md").write_text(
        "# Минутки\n"
        "- [ ] **Анна** — проверить миграцию\n"
        "- [ ] **Жанна** — обновить макет\n"
        "- [ ] **Маркус** — прогнать нагрузку\n"
        "- [x] **Анна** — согласовать план\n"
        "```markdown\n"
        "- [ ] **Анна** — пример внутри код-блока\n"
        "```\n",
        encoding="utf-8",
    )
    # Дубликат в заметке встречи и устаревшая открытая копия уже закрытой задачи
    (graph / "Встречи" / "2026-12-11_1000_Релиз.md").write_text(
        "- [ ] **Анна** — проверить миграцию\n"
        "- [ ] **Анна** — согласовать план\n"
        "- [ ] **Анна** — дописано вручную в заметку\n",
        encoding="utf-8",
    )
    docs_dir = graph / "Документация" / "Стенограммы встреч"
    docs_dir.mkdir(parents=True)
    (docs_dir / "2026-12-11_1000_Релиз.md").write_text(
        "- [ ] **Анна** — проверить миграцию\n",
        encoding="utf-8",
    )

    out_open = mcp_server.sufler_tasks(status="open")
    assert out_open.count("проверить миграцию") == 1
    assert "согласовать план" not in out_open
    assert "дописано вручную" in out_open
    assert "пример внутри код-блока" not in out_open

    # Целые слова исполнителя: «анна» не ловит «Жанна», «марк» не ловит «Маркус»
    anna = mcp_server.sufler_tasks(assignee="анна", status="open")
    assert "проверить миграцию" in anna and "Жанна" not in anna
    assert "Подходящих поручений не найдено" in mcp_server.sufler_tasks(assignee="марк", status="open")


def test_tasks_preserves_distinct_meetings_in_same_minute_and_same_day(tmp_path, monkeypatch):
    """Встречи с разными секундами одной минуты, суффиксом коллизии или без времени
    в один день не склеиваются при дедупе — закрытая задача одной не гасит открытую другой."""
    _root, graph = _setup_graph_root(tmp_path, monkeypatch)
    # 1) Две встречи в одну минуту (разные секунды)
    (graph / "Встречи" / "2026-12-11_100010.md").write_text("- [x] **Анна** — проверить стенд\n", encoding="utf-8")
    (graph / "Встречи" / "2026-12-11_100045.md").write_text("- [ ] **Анна** — проверить стенд\n", encoding="utf-8")
    # 2) Две встречи только с датой (без времени) в один день
    (graph / "Встречи" / "2026-12-11 Утро.md").write_text("- [x] **Борис** — сверить бюджет\n", encoding="utf-8")
    (graph / "Встречи" / "2026-12-11 Вечер.md").write_text("- [ ] **Борис** — сверить бюджет\n", encoding="utf-8")

    out_open = mcp_server.sufler_tasks(status="open")
    assert "2026-12-11_100045" in out_open and "проверить стенд" in out_open
    assert "2026-12-11 Вечер" in out_open and "сверить бюджет" in out_open
