"""Диагностика должна отвечать на вопрос, который реально задают в сбой.

03.08 встречи перестали раскладываться по папкам. На выяснение ушёл час:
Ollama отвечала на `/api/tags` мгновенно, модель числилась загруженной, а
инференс стоял. Все нужные проверки уже были написаны — но лежали по разным
местам, и ни одна не собиралась в один ответ.

Здесь проверяется вторая половина doctor: та, что смотрит на работу, а не
на установку.
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import doctor  # noqa: E402
import charoite_paths  # noqa: E402


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    """Счётчик проблем глобальный — иначе тесты считают чужие ошибки."""
    monkeypatch.setattr(doctor, "issues", 0)
    yield


def _lines(capsys) -> str:
    return capsys.readouterr().out


def test_stalled_inference_is_reported_even_when_the_server_answers(capsys, monkeypatch):
    """Главный случай: сервер жив, список моделей отдаётся, инференс стоит."""
    import llm_health

    monkeypatch.setattr(llm_health, "probe", lambda cfg, timeout=None: False)
    monkeypatch.setattr(llm_health, "listener_path",
                        lambda url: "/opt/homebrew/opt/ollama/bin/ollama")

    doctor.check_llm_alive({"llm": {"base_url": "http://127.0.0.1:11434",
                                    "model": "qwen3.6:35b-a3b"}})

    out = _lines(capsys)
    assert "не отвечает на генерацию" in out
    assert "ollama" in out, "кто держит порт — это первое, что спрашиваешь в сбой"
    assert doctor.issues == 1, "вставший инференс — это ✗, а не пометка"


def test_live_model_is_not_alarming(capsys, monkeypatch):
    import llm_health

    monkeypatch.setattr(llm_health, "probe", lambda cfg, timeout=None: True)
    doctor.check_llm_alive({"llm": {"model": "qwen3.6:35b-a3b"}})

    assert "отвечает" in _lines(capsys)
    assert doctor.issues == 0


def test_stuck_meetings_are_named(capsys, monkeypatch, tmp_path):
    from meeting_processing import MeetingStatusStore

    store = MeetingStatusStore(tmp_path)
    store.directory.mkdir(parents=True, exist_ok=True)
    # корень подменяется публичной дверью канона: в процессе его уже назвала
    # обвязка, и переменную канон не услышал бы (сегодня)
    charoite_paths.use_data_root(tmp_path, replace=True)
    monkeypatch.setattr(MeetingStatusStore, "unfinished",
                        lambda self, **kw: [{"meeting_id": "2026-08-03_1030"}])
    monkeypatch.setattr(MeetingStatusStore, "typical_duration", lambda self, **kw: None)

    doctor.check_pipeline()

    out = _lines(capsys)
    assert "2026-08-03_1030" in out, "имя встречи важнее числа: с него начинается разбор"
    assert "rebuild_transcript" in out, "должна быть команда, а не только диагноз"
    # без корня скопированная команда получит отказ двери — подсказка повторяет
    # тот корень, которым запущен сам doctor (№340)
    assert f"CHAROITE_ROOT={shlex.quote(str(tmp_path.resolve()))} " in out


def test_clean_pipeline_says_so(capsys, monkeypatch, tmp_path):
    from meeting_processing import MeetingStatusStore

    (tmp_path / "logs" / "meeting-status").mkdir(parents=True)
    # корень подменяется публичной дверью канона: в процессе его уже назвала
    # обвязка, и переменную канон не услышал бы (сегодня)
    charoite_paths.use_data_root(tmp_path, replace=True)
    monkeypatch.setattr(MeetingStatusStore, "unfinished", lambda self, **kw: [])
    monkeypatch.setattr(MeetingStatusStore, "typical_duration", lambda self, **kw: 420.0)

    doctor.check_pipeline()

    out = _lines(capsys)
    assert "незавершённых встреч нет" in out
    assert "~7 мин" in out, "честное время — часть картины, а не украшение"


def test_all_clear_names_the_root_in_the_launch_command(capsys, monkeypatch, tmp_path):
    """«Всё на месте» подсказывает запуск — с тем корнем, который проверялся.

    Пробел в пути — чтобы кавычки были частью проверки: подсказку копируют в
    shell как есть."""
    root = tmp_path / "мой корень"
    root.mkdir()
    charoite_paths.use_data_root(root, replace=True)
    for name in ("check_python", "check_deps", "check_ollama", "check_stt", "check_models",
                 "check_llm_alive", "check_pipeline", "check_import_queue", "check_disk"):
        monkeypatch.setattr(doctor, name, lambda *a, **kw: None)
    monkeypatch.setattr(doctor, "check_config", lambda: {})
    monkeypatch.setattr(sys, "argv", ["doctor.py"])

    doctor.main()

    out = _lines(capsys)
    assert f"CHAROITE_ROOT={shlex.quote(str(root.resolve()))} .venv/bin/python src/main.py" in out
    assert "'" in out, "путь с пробелом уходит в shell в кавычках"


def test_import_folder_is_looked_up_where_the_app_keeps_it(monkeypatch):
    """Путь задают в приложении, config.yaml о нём не знает."""
    monkeypatch.setattr(doctor.subprocess, "run",
                        lambda *a, **kw: type("R", (), {"returncode": 0,
                                                        "stdout": "/tmp/Inbox\n"})())
    assert doctor._import_dir({}) == "/tmp/Inbox"


def test_config_wins_over_app_settings(monkeypatch):
    monkeypatch.setattr(doctor.subprocess, "run",
                        lambda *a, **kw: pytest.fail("конфиг уже ответил"))
    assert doctor._import_dir({"charoite": {"importDir": "/tmp/FromConfig"}}) == "/tmp/FromConfig"


def test_waiting_files_are_counted(capsys, tmp_path, monkeypatch):
    (tmp_path / "встреча.m4a").write_bytes(b"0")
    (tmp_path / "заметки.txt").write_text("текст", encoding="utf-8")
    (tmp_path / "done").mkdir()          # папки не считаем
    monkeypatch.setattr(doctor, "_import_dir", lambda cfg: str(tmp_path))
    charoite_paths.use_data_root(tmp_path, replace=True)

    doctor.check_import_queue({})

    out = _lines(capsys)
    assert "ждёт файлов: 2" in out
    assert f"CHAROITE_ROOT={shlex.quote(str(tmp_path.resolve()))} " in out, \
        "ручной скан без корня кончится отказом двери — подсказка называет корень"


def test_missing_import_folder_is_a_failure(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "_import_dir", lambda cfg: str(tmp_path / "нет-такой"))

    doctor.check_import_queue({})

    assert doctor.issues == 1, "папка настроена и не существует — это поломка"


def test_full_disk_is_a_failure(capsys, monkeypatch):
    """2 ГБ — по-прежнему отказ: пороги доктора 5 и 20 ГБ не сдвинулись."""
    monkeypatch.setattr(doctor, "free_bytes", lambda p: 2 * 10**9)
    doctor.check_disk()

    assert doctor.issues == 1
    assert "2.0 ГБ" in _lines(capsys)


def test_четыре_гб_для_доктора_отказ(capsys, monkeypatch):
    seen = []

    def measure(path):
        seen.append(path)
        return 4 * 10**9

    monkeypatch.setattr(doctor, "free_bytes", measure)
    doctor.check_disk()
    out = _lines(capsys)
    assert doctor.issues == 1
    assert f" {doctor.FAIL} на диске 4.0 ГБ" in out
    assert "записи и модели не поместятся — освободите место" in out
    assert seen == [doctor._root()]


def test_десять_гб_для_доктора_предупреждение(capsys, monkeypatch):
    monkeypatch.setattr(doctor, "free_bytes", lambda p: 10 * 10**9)
    doctor.check_disk()
    out = _lines(capsys)
    assert doctor.issues == 0
    assert f" {doctor.WARN} на диске 10.0 ГБ — хватит на несколько встреч" in out


def test_тридцать_гб_для_доктора_норма(capsys, monkeypatch):
    monkeypatch.setattr(doctor, "free_bytes", lambda p: 30 * 10**9)
    doctor.check_disk()
    out = _lines(capsys)
    assert doctor.issues == 0
    assert f" {doctor.OK} на диске 30 ГБ" in out
    assert "30.0" not in out


def test_free_bytes_общая_мера_свободных_байт(tmp_path, monkeypatch):
    """Тело меры — свободные байты тома. Доктор зовёт ту же функцию."""
    assert charoite_paths.free_bytes(tmp_path) >= 0
    with pytest.raises(FileNotFoundError):
        charoite_paths.free_bytes(tmp_path / "нет-каталога")

    class Usage:
        total = 9
        used = 4
        free = 5

    monkeypatch.setattr(charoite_paths.shutil, "disk_usage", lambda path: Usage())
    assert charoite_paths.free_bytes(tmp_path) == 5
    assert isinstance(charoite_paths.free_bytes(tmp_path), int)
    assert doctor.free_bytes is charoite_paths.free_bytes
    assert doctor.free_bytes(tmp_path) == 5


# ── дверь строгого JSON у доктора ─────────────────────────────────────────

def _cfg_строгого(engine: str = "ollama") -> dict:
    return {"llm": {"base_url": "http://127.0.0.1:11434", "engine": engine,
                    "model": "qwen3.6:35b-a3b"}}


def test_отвергнутый_адрес_молчит_о_строгом_json(capsys, monkeypatch):
    """Адрес отвергнут политикой — диагноз уже назван `llm_url`, второй
    строки нет; тем более её нет на mlx, где строгий JSON не спрашивают."""
    monkeypatch.setattr(doctor, "llm_url", lambda cfg: None)

    doctor.check_strict_json(_cfg_строгого("mlx-server"), True)

    assert _lines(capsys) == ""
    assert doctor.issues == 0


def test_проба_живости_не_дошла_молчит(capsys, monkeypatch):
    """`alive is None` — причина уже напечатана `check_llm_alive`."""
    monkeypatch.setattr(doctor, "llm_url", lambda cfg: "http://127.0.0.1:11434")

    doctor.check_strict_json(_cfg_строгого(), None)

    assert _lines(capsys) == ""
    assert doctor.issues == 0


def test_mlx_движок_не_проверяется(capsys, monkeypatch):
    import llm_health

    monkeypatch.setattr(doctor, "llm_url", lambda cfg: "http://127.0.0.1:8080")
    monkeypatch.setattr(llm_health, "strict_json",
                        lambda *a, **k: pytest.fail("на mlx строгий JSON не спрашивают"))

    doctor.check_strict_json(_cfg_строгого("mlx-server"), True)

    out = _lines(capsys)
    assert "строгий JSON не проверяется на движке mlx-server" in out
    assert doctor.issues == 0


def test_непроверенный_строгий_json_по_исходу(capsys, monkeypatch):
    """Модель занята / медлит / не найдена / не отвечает — запрос не шлём, а
    называем исход пробы живости."""
    import llm_health

    monkeypatch.setattr(doctor, "llm_url", lambda cfg: "http://127.0.0.1:11434")
    monkeypatch.setattr(llm_health, "strict_json",
                        lambda *a, **k: pytest.fail("при неживой модели проба не нужна"))

    for состояние, слово in ((llm_health.BUSY, "модель занята"),
                             (llm_health.SLOW, "модель отвечает медленно"),
                             (llm_health.MISSING, "модель не найдена"),
                             (False, "модель не отвечает")):
        doctor.check_strict_json(_cfg_строгого(), состояние)
        assert f"строгий JSON не проверен: {слово}" in _lines(capsys)
    assert doctor.issues == 0


def test_строгий_json_есть(capsys, monkeypatch):
    import llm
    import llm_health

    monkeypatch.setattr(doctor, "llm_url", lambda cfg: "http://127.0.0.1:11434")
    monkeypatch.setattr(llm_health, "strict_json", lambda base, model, **k: (llm.STRICT_YES, ""))

    doctor.check_strict_json(_cfg_строгого(), True)

    assert "строгий JSON: есть" in _lines(capsys)
    assert doctor.issues == 0


def test_строгий_json_нет_печатает_фразу_двери(capsys, monkeypatch):
    """`no` — та же строка, что и в stderr (`llm.strict_json_sentence`), плюс
    указатель на документацию; рецепта пересборки сервера нет."""
    import llm
    import llm_health

    monkeypatch.setattr(doctor, "llm_url", lambda cfg: "http://127.0.0.1:11434")
    monkeypatch.setattr(llm_health, "strict_json",
                        lambda base, model, **k: (llm.STRICT_NO, "structured output is unavailable"))

    doctor.check_strict_json(_cfg_строгого(), True)

    out = _lines(capsys)
    assert llm.strict_json_sentence("qwen3.6:35b-a3b", "http://127.0.0.1:11434",
                                    "structured output is unavailable") in out
    assert "docs/MODELS.md" in out
    assert "ollama pull" not in out
    assert doctor.issues == 0


def test_строгий_json_не_проверен_причиной(capsys, monkeypatch):
    import llm
    import llm_health

    monkeypatch.setattr(doctor, "llm_url", lambda cfg: "http://127.0.0.1:11434")
    monkeypatch.setattr(llm_health, "strict_json",
                        lambda base, model, **k: (llm.STRICT_UNKNOWN, "таймаут"))

    doctor.check_strict_json(_cfg_строгого(), True)

    assert "строгий JSON не проверен — таймаут" in _lines(capsys)
    assert doctor.issues == 0


def test_без_llm_нет_строки_о_строгом_json(capsys, monkeypatch):
    """`llm` не читается (нет requests) — строки о строгом JSON нет: доктор
    обязан работать и на машине, где зависимостей ещё нет."""
    import builtins

    настоящее = builtins.__import__

    def без_llm(name, *a, **k):
        if name in ("llm", "llm_health"):
            raise ImportError(name)
        return настоящее(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", без_llm)
    monkeypatch.setattr(doctor, "llm_url", lambda cfg: "http://127.0.0.1:11434")

    doctor.check_strict_json(_cfg_строгого(), True)

    assert _lines(capsys) == ""
    assert doctor.issues == 0


def test_check_llm_alive_возвращает_исход_пробы(capsys, monkeypatch):
    """Пин: каким бы ни был исход пробы, функция отдаёт его наружу — на нём
    строится решение `check_strict_json`."""
    import llm_health

    monkeypatch.setattr(doctor, "llm_url", lambda cfg: "http://127.0.0.1:11434")
    monkeypatch.setattr(llm_health, "listener_path", lambda url: None)
    for состояние in (True, llm_health.BUSY, llm_health.MISSING, llm_health.SLOW, False):
        monkeypatch.setattr(llm_health, "probe",
                            lambda cfg, timeout=None, _s=состояние: _s)
        assert doctor.check_llm_alive(_cfg_строгого()) is состояние


def test_check_llm_alive_облако_тоже_возвращает_исход(capsys, monkeypatch):
    """Облачная ветка — отдельный выход: и он отдаёт исход пробы наружу."""
    import llm_health
    import privacy

    for рубильник in privacy.KILL_SWITCHES:
        monkeypatch.delenv(рубильник, raising=False)
    cfg = {"sufler": {"cloud_engine": True},
           "llm": {"engine": "cloud", "model": "м",
                   "cloud_base_url": "https://cloud.example/v1"}}
    monkeypatch.setattr(llm_health, "probe", lambda cfg, timeout=None: False)

    assert doctor.check_llm_alive(cfg) is False


def test_main_передаёт_исход_пробы_в_строгую_дверь(capsys, monkeypatch, tmp_path):
    charoite_paths.use_data_root(tmp_path, replace=True)
    for name in ("check_python", "check_deps", "check_ollama", "check_stt",
                 "check_models", "check_pipeline", "check_import_queue", "check_disk"):
        monkeypatch.setattr(doctor, name, lambda *a, **kw: None)
    monkeypatch.setattr(doctor, "check_config", lambda: {})
    monkeypatch.setattr(doctor, "check_llm_alive", lambda cfg: "МЕТКА")
    seen: dict = {}
    monkeypatch.setattr(doctor, "check_strict_json",
                        lambda cfg, alive: seen.update(alive=alive))
    monkeypatch.setattr(sys, "argv", ["doctor.py"])

    doctor.main()

    assert seen["alive"] == "МЕТКА"


def test_the_engine_line_appears_only_when_nemotron_is_chosen(capsys, monkeypatch, tmp_path):
    """Строка движка — только если выбран не sherpa или мы не на Apple Silicon (№474);
    проба — дверью движка."""
    import foreign_python as fp
    asked = []
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "x86_64")
    doctor.check_engine({"sufler": {"diarize_backend": "sherpa"}})
    doctor.check_engine({})
    assert capsys.readouterr().out == "" and asked == []
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: asked.append(setting) or fp.Outcome(fp.OK, payload={"mlx_audio": "0.5.6"}))
    doctor.check_engine({"sufler": {"diarize_backend": "sherpa"}})
    out = capsys.readouterr().out
    assert "Nemotron-движок не стоит" in out and "install_engine.py" in out
    doctor.check_engine({"sufler": {"diarize_backend": "Nemotron", "nemotron_python": "/env/python"}})
    assert "✓ Nemotron: mlx-audio 0.5.6, веса на месте, интерпретатор /env/python" in capsys.readouterr().out
    assert asked == ["/env/python"]


def test_sherpa_on_apple_silicon_says_installed_but_off(capsys, monkeypatch, tmp_path):
    """Окружение и веса на месте, но ключ sherpa — информационная строка с шагом включения,
    а не молчание и не тревога (пробы тут нет: она была бы сетью/MLX в докторе)."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    installed = doctor.diarize_nemotron.engine_python(tmp_path)
    installed.parent.mkdir(parents=True)
    installed.write_text("#", encoding="utf-8")
    installed.chmod(0o755)
    d = doctor.diarize_nemotron.model_dir(tmp_path)
    d.mkdir(parents=True)
    (d / "config.json").write_text('{"model_type": "nemotron_diarization", "num_speakers": 8}',
                                   encoding="utf-8")
    (d / "model.safetensors").write_bytes(b"x" * doctor.diarize_nemotron.MIN_WEIGHTS_BYTES)
    issues = doctor.issues
    doctor.check_engine({"sufler": {"diarize_backend": "sherpa"}})
    out = capsys.readouterr().out
    assert "стоит, но не включён" in out and "sufler.diarize_backend: nemotron" in out
    assert doctor.issues == issues, "информационная строка не должна считаться проблемой"


def test_an_unknown_backend_key_gets_its_own_line_without_install_advice(capsys, monkeypatch, tmp_path):
    """Опечатка в `diarize_backend` — своя строка: не ветка sherpa и не совет ставить движок."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    issues = doctor.issues
    doctor.check_engine({"sufler": {"diarize_backend": "sherpaa"}})
    out = capsys.readouterr().out
    assert "ключ sufler.diarize_backend: 'sherpaa' неизвестен" in out
    assert "допустимые: sherpa, nemotron" in out
    assert "поставить" not in out and "включить" not in out
    assert doctor.issues == issues


def test_a_live_stream_without_a_working_engine_is_warned(capsys, monkeypatch, tmp_path):
    """Живой поток не off, а движок на этой машине не работает — предупреждение с советом
    выключить поток, но без команды установщика: на linux/x86_64 он отказывает кодом 1
    («только на Mac с Apple Silicon»), и команда была бы тупиком (№622 B2, часть 1)."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "linux")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "x86_64")
    doctor.check_engine({"sufler": {"diarize_backend": "sherpa", "live_nemotron": "shadow"}})
    out = capsys.readouterr().out
    assert "живой поток Nemotron включён (shadow), а движок на этой машине не работает" in out
    assert "sufler.live_nemotron: off" in out
    assert "install_engine.py" not in out


def test_a_live_stream_without_an_engine_on_apple_silicon_gets_the_install_command(capsys, monkeypatch, tmp_path):
    """Сосед предыдущего на darwin/arm64: движок там работает, поэтому совет — установщик."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    doctor.check_engine({"sufler": {"diarize_backend": "sherpa", "live_nemotron": "shadow"}})
    out = capsys.readouterr().out
    assert "живой поток Nemotron включён (shadow), а движок не готов" in out
    assert "install_engine.py" in out


def _good_weights(root):
    """Годный каталог весов Nemotron под корнем данных — для проверок готовности."""
    d = doctor.diarize_nemotron.model_dir(root)
    d.mkdir(parents=True)
    (d / "config.json").write_text('{"model_type": "nemotron_diarization", "num_speakers": 8}',
                                   encoding="utf-8")
    (d / "model.safetensors").write_bytes(b"x" * doctor.diarize_nemotron.MIN_WEIGHTS_BYTES)
    return d


def _named_interpreter(root):
    """Файл выбранного ключом интерпретатора — существует исполняемым, пакетов в нём нет."""
    python = root / "venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("#", encoding="utf-8")
    python.chmod(0o755)
    return python


def test_a_named_interpreter_with_weights_is_ready_without_the_environment(capsys, monkeypatch, tmp_path):
    """Первый сценарий: ключ задан, файл интерпретатора есть, веса на месте, окружения нет.
    Движок готов — пересборка и живой поток выбирают интерпретатор ключом, и каталог
    `engines/nemotron` им не нужен; строки «не готов» быть не должно (№622 B2, часть 1)."""
    import foreign_python as fp
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: fp.Outcome(fp.OK, payload={"mlx_audio": "0.5.6"}))
    python = _named_interpreter(tmp_path)
    _good_weights(tmp_path)
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron", "nemotron_python": str(python),
                                    "live_nemotron": "on"}})
    out = capsys.readouterr().out
    assert "✓ Nemotron: mlx-audio 0.5.6" in out and str(python) in out
    assert "не готов" not in out, "ключ главнее окружения: готов без engines/nemotron"
    assert not doctor.diarize_nemotron.engine_dir(tmp_path).exists()


def test_sherpa_with_a_key_and_no_environment_advises_the_key_not_the_installer(capsys, monkeypatch, tmp_path):
    """Второй сценарий: `sherpa`, ключ задан, arm64, окружения нет. Установщик ключ не
    заменит, поэтому «поставить: …» быть не должно — совет исправить или очистить ключ."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    _good_weights(tmp_path)
    doctor.check_engine({"sufler": {"diarize_backend": "sherpa", "nemotron_python": "/venv/bin/python"}})
    out = capsys.readouterr().out
    assert "Nemotron-движок не готов" in out
    assert "исправьте или очистите ключ sufler.nemotron_python" in out
    assert "поставить:" not in out and "install_engine.py" not in out


def test_a_key_that_points_at_a_missing_file_is_not_ready_with_that_reason(capsys, monkeypatch, tmp_path):
    """Ключ указывает на несуществующий файл — «не готов» с этой причиной, без команды
    установщика (реальная проба: интерпретатора на диске нет)."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    _good_weights(tmp_path)
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron",
                                    "nemotron_python": "/снесённый/venv/python"}})
    out = capsys.readouterr().out
    assert "Nemotron выбран, но не готов" in out and "нет интерпретатора /снесённый/venv/python" in out
    assert "исправьте или очистите ключ sufler.nemotron_python" in out


def test_engine_state_ready_and_ready_reason(tmp_path):
    """`engine_state` несёт `ready`/`ready_reason` — готовность по раскладке: выбранный
    интерпретатор есть исполняемым файлом и веса годны, а каталог окружения для готовности
    не нужен."""
    state = doctor.diarize_nemotron.engine_state(
        tmp_path, {"sufler": {"nemotron_python": "/venv/bin/python"}})
    assert state["ready"] is False and "нет файла интерпретатора /venv/bin/python" in state["ready_reason"]

    python = _named_interpreter(tmp_path)
    _good_weights(tmp_path)
    state = doctor.diarize_nemotron.engine_state(
        tmp_path, {"sufler": {"nemotron_python": str(python)}})
    assert state["environment"] is False and state["ready"] is True and state["ready_reason"] is None

    d = doctor.diarize_nemotron.model_dir(tmp_path)
    for f in d.iterdir():
        f.unlink()
    state = doctor.diarize_nemotron.engine_state(
        tmp_path, {"sufler": {"nemotron_python": str(python)}})
    assert state["ready"] is False and state["ready_reason"] == state["weights_reason"]

    state = doctor.diarize_nemotron.engine_state(tmp_path, {})
    assert state["ready"] is False and state["ready_reason"] == state["interpreter_reason"]


def test_the_engine_line_names_the_interpreter_the_door_chose(capsys, monkeypatch, tmp_path):
    """Заданный ключ главнее установленного окружения: доктор называет, чей интерпретатор
    в работе, — иначе старый venv в конфиге молча перекрывал бы поставленное окружение."""
    import foreign_python as fp
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: fp.Outcome(fp.OK, payload={"mlx_audio": "0.5.6"}))
    installed = doctor.diarize_nemotron.engine_python(tmp_path)
    installed.parent.mkdir(parents=True)
    installed.write_text("#", encoding="utf-8")
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron", "nemotron_python": " "}})
    assert f"интерпретатор {installed}\n" in capsys.readouterr().out
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron", "nemotron_python": "/venv/bin/python"}})
    assert "интерпретатор /venv/bin/python\n" in capsys.readouterr().out


def test_an_unready_engine_is_a_warning_with_one_install_command(capsys, monkeypatch, tmp_path):
    """Не готов — «–», не «✗»: пересборка уходит на sherpa с причиной в шапке. Совет — по
    тому, что выбрала дверь: окружения нет — команда одна, из отказа двери; окружение есть,
    но не работает — переставить; интерпретатора по ключу нет исполняемым файлом — установка
    ключ не заменит, ключ исправить."""
    import foreign_python as fp
    issues = doctor.issues
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron"}})
    out = capsys.readouterr().out
    assert out.startswith(" – Nemotron выбран, но не готов") and out.count("install_engine.py") == 1
    assert "не установлено" in out and doctor.issues == issues

    installed = doctor.diarize_nemotron.engine_python(tmp_path)
    installed.parent.mkdir(parents=True)
    installed.write_text("#", encoding="utf-8")
    installed.chmod(0o755)
    # Отказ движка «нечем работать» идёт настоящей пробой: команду установщика к нему
    # дописывает сторона вызывающего (`_with_remedy`), доктор второй не добавляет (№489).
    monkeypatch.setattr(doctor.diarize_nemotron.foreign_python, "run_json",
                        lambda *a, **k: fp.Outcome(fp.UNAVAILABLE, reason="нет каталога модели"))
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron"}})
    out = capsys.readouterr().out
    assert "нет каталога модели — окружение ставит: CHAROITE_ROOT=" in out and out.count("install_engine.py") == 1

    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: fp.Outcome(fp.FAILED, reason=f"нет интерпретатора {setting}"))
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron", "nemotron_python": "/снесённый/venv/python"}})
    out = capsys.readouterr().out
    assert "нет интерпретатора /снесённый/venv/python" in out
    assert "исправьте или очистите ключ sufler.nemotron_python" in out and doctor.issues == issues


def test_the_nemotron_branch_takes_the_setting_from_state_not_the_config(capsys, monkeypatch, tmp_path):
    """Форму конфига нормализует `engine_state`: строка вместо `sufler` не роняет
    ветку Nemotron — значение ключа приходит в состоянии (№622 B2, часть 1)."""
    import foreign_python as fp
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    cfg = {"sufler": "текст"}
    state = doctor.diarize_nemotron.engine_state(tmp_path, cfg)
    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: fp.Outcome(fp.FAILED, reason="нет интерпретатора"))
    doctor._check_nemotron_engine(cfg, tmp_path, state)   # не падает
    assert "Nemotron выбран, но не готов" in capsys.readouterr().out


def test_the_nemotron_branch_is_reached_through_the_real_entry(capsys, monkeypatch, tmp_path):
    """Реальный вход `check_engine` с `diarize_backend: nemotron` и непустым
    `nemotron_python` достигает ветки Nemotron и печатает совет про ключ —
    самодельное состояние мимо `check_engine` этого не проверяет (№622 B2,
    часть 1). Платформу подменяем, как соседние тесты доктора."""
    import foreign_python as fp
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: fp.Outcome(fp.FAILED, reason="нет интерпретатора"))
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron",
                                    "nemotron_python": "/venv/bin/python"}})
    out = capsys.readouterr().out
    assert "Nemotron выбран, но не готов" in out
    assert "исправьте или очистите ключ sufler.nemotron_python" in out


def test_sherpa_with_a_working_key_but_no_weights_advises_the_installer(capsys, monkeypatch, tmp_path):
    """Первый сценарий: `sherpa`, arm64, ключ на существующий исполняемый файл, весов нет.
    Не хватает весов — их докачает установщик, и заданный ключ ему не мешает; совет —
    команда установщика, а не правка ключа (№622 B2, часть 1)."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    python = _named_interpreter(tmp_path)
    doctor.check_engine({"sufler": {"diarize_backend": "sherpa", "nemotron_python": str(python)}})
    out = capsys.readouterr().out
    assert "Nemotron-движок не готов" in out
    assert "поставить:" in out and "install_engine.py" in out
    assert "исправьте или очистите ключ sufler.nemotron_python" not in out


def test_nemotron_with_a_working_key_but_no_weights_advises_the_installer(capsys, monkeypatch, tmp_path):
    """Второй сценарий: Nemotron выбран, ключ на существующий исполняемый файл, весов нет,
    проба подменена отказом. Совет берётся из `missing` — не хватает весов, значит команда
    установщика; правка ключа веса не принесёт (№622 B2, часть 1)."""
    import foreign_python as fp
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    python = _named_interpreter(tmp_path)
    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: fp.Outcome(fp.FAILED, reason="весов нет"))
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron", "nemotron_python": str(python)}})
    out = capsys.readouterr().out
    assert "Nemotron выбран, но не готов" in out
    assert "поставить:" in out and "install_engine.py" in out
    assert "исправьте или очистите ключ sufler.nemotron_python" not in out


def test_a_live_stream_with_a_broken_key_advises_the_key_in_both_lines(capsys, monkeypatch, tmp_path):
    """Третий сценарий: `sherpa`, arm64, ключ на несуществующий файл, `live_nemotron: shadow`.
    И строка движка, и предупреждение о живом потоке советуют ключ: установщик ключ не
    заменит, поэтому команды установщика в выводе нет (№622 B2, часть 1)."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    _good_weights(tmp_path)
    doctor.check_engine({"sufler": {"diarize_backend": "sherpa",
                                    "nemotron_python": "/снесённый/venv/python",
                                    "live_nemotron": "shadow"}})
    out = capsys.readouterr().out
    assert out.count("исправьте или очистите ключ sufler.nemotron_python") == 2
    assert "install_engine.py" not in out


def test_a_ready_layout_with_a_failing_probe_advises_the_key(capsys, monkeypatch, tmp_path):
    """Ключ на существующий исполняемый файл, веса годны — раскладка в порядке
    (`missing is None`), а проба упала. Значит, плох сам интерпретатор по ключу: остаётся
    прежний совет «ключ … главнее установленного окружения — исправьте или очистите его»."""
    import foreign_python as fp
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    python = _named_interpreter(tmp_path)
    _good_weights(tmp_path)
    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: fp.Outcome(fp.FAILED, reason="проба упала"))
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron", "nemotron_python": str(python)}})
    out = capsys.readouterr().out
    assert ("ключ sufler.nemotron_python главнее установленного окружения — исправьте или "
            "очистите его") in out
    assert "install_engine.py" not in out


def _unexecutable_installed_interpreter(root):
    """Установленный интерпретатор окружения — файл без бита исполнения. Ключ не задан,
    поэтому `engine_interpreter` выбирает его файлом, а раскладка видит негодным (№622 B2)."""
    installed = doctor.diarize_nemotron.engine_python(root)
    installed.parent.mkdir(parents=True)
    installed.write_text("#", encoding="utf-8")
    installed.chmod(0o644)
    return installed


@pytest.mark.parametrize("missing,python_set,key_advice", [
    ("environment", False, False),
    ("interpreter", True, True),
    ("interpreter", False, False),
    ("weights", True, False),
    ("weights", False, False),
])
def test_engine_advice_chooses_by_the_pair_of_missing_and_whose_interpreter(
        missing, python_set, key_advice, monkeypatch, tmp_path):
    """Единственное место выбора совета — пара «чего не хватает» и «чей интерпретатор»
    (№622 B2, часть 1): негоден интерпретатор, названный ключом, — совет править ключ; во
    всех остальных случаях, включая негодный интерпретатор установленного окружения при
    пустом ключе, — команда установщика."""
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    advice = doctor._engine_advice({"missing": missing, "nemotron_python_set": python_set}, tmp_path)
    if key_advice:
        assert advice == "исправьте или очистите ключ sufler.nemotron_python"
    else:
        assert "поставить:" in advice and "install_engine.py" in advice


def test_an_unexecutable_installed_interpreter_advises_the_installer(capsys, monkeypatch, tmp_path):
    """sherpa, arm64, ключ пуст, установленный интерпретатор — файл без бита исполнения,
    весов нет: ключа, который советовали бы править, не существует, лечит переустановка
    окружения — команда установщика (№622 B2, часть 1)."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверку бита исполнения")
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    installed = _unexecutable_installed_interpreter(tmp_path)
    try:
        doctor.check_engine({"sufler": {"diarize_backend": "sherpa"}})
        out = capsys.readouterr().out
        assert "Nemotron-движок не готов" in out
        assert "поставить:" in out and "install_engine.py" in out
        assert "исправьте или очистите ключ sufler.nemotron_python" not in out
    finally:
        installed.chmod(0o755)


def test_an_unexecutable_installed_interpreter_with_weights_names_the_reason(
        capsys, monkeypatch, tmp_path):
    """Тот же расклад, но веса годны: строка «не готов» (не «не стоит»), причина — про
    неисполняемый файл интерпретатора, совет — команда установщика (№622 B2, часть 1)."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверку бита исполнения")
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    _good_weights(tmp_path)
    installed = _unexecutable_installed_interpreter(tmp_path)
    try:
        doctor.check_engine({"sufler": {"diarize_backend": "sherpa"}})
        out = capsys.readouterr().out
        assert "Nemotron-движок не готов" in out and "не стоит" not in out
        assert "не исполняемый файл" in out
        assert "поставить:" in out and "install_engine.py" in out
        assert "исправьте или очистите ключ sufler.nemotron_python" not in out
    finally:
        installed.chmod(0o755)


def test_a_live_stream_with_an_unexecutable_installed_interpreter_advises_the_installer(
        capsys, monkeypatch, tmp_path):
    """Тот же расклад с `live_nemotron: shadow`: и строка движка, и строка живого потока
    дают команду установщика, а совета про несуществующий ключ нет (№622 B2, часть 1)."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверку бита исполнения")
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    installed = _unexecutable_installed_interpreter(tmp_path)
    try:
        doctor.check_engine({"sufler": {"diarize_backend": "sherpa", "live_nemotron": "shadow"}})
        out = capsys.readouterr().out
        assert "живой поток Nemotron включён (shadow), а движок не готов" in out
        assert "install_engine.py" in out
        assert "исправьте или очистите ключ sufler.nemotron_python" not in out
    finally:
        installed.chmod(0o755)


def _probe_answers(monkeypatch, tmp_path, versions):
    import foreign_python as fp
    monkeypatch.setattr(doctor, "_root", lambda: tmp_path)
    monkeypatch.setattr(doctor.sys, "platform", "darwin")
    monkeypatch.setattr(doctor.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(doctor.diarize_nemotron, "probe_in_env",
                        lambda setting, *, root: fp.Outcome(fp.OK, payload={"mlx_audio": versions[0]}))


def _other_branch(tested: str) -> str:
    """Другая ветка `major.minor` при любой поставке — с проверенной не совпадёт."""
    major, minor = (int(x) for x in tested.split(".")[:2])
    return f"{major}.{minor + 1}.0"


@pytest.mark.parametrize("key", ["", "/env/python"])
def test_a_probe_on_another_mlx_audio_branch_is_a_warning_with_advice(key, capsys, monkeypatch, tmp_path):
    """Проба отвечает и на другой ветке, а продукт проверен на MLX_AUDIO_VERSION: доктор
    говорит о расхождении «–», с советом по тому, чей интерпретатор в работе; на
    проверенной версии — тишина (№695, постфактум-2 по #800)."""
    tested = doctor.diarize_nemotron.MLX_AUDIO_VERSION
    version = _other_branch(tested)
    assert version != tested
    versions = [version]
    _probe_answers(monkeypatch, tmp_path, versions)
    cfg = {"sufler": {"diarize_backend": "nemotron", "nemotron_python": key}}
    doctor.check_engine(cfg)
    out = capsys.readouterr().out
    assert f"– Nemotron: mlx-audio {version}, продукт проверен на {tested}" in out
    advice = "ключа sufler.nemotron_python" if key else "install_engine.py"
    assert advice in out.split("продукт проверен на", 1)[1]
    versions[0] = tested
    doctor.check_engine(cfg)
    assert "проверен на" not in capsys.readouterr().out


@pytest.mark.parametrize("suffix", [".post1", ".dev0+g1a2b"])
@pytest.mark.parametrize("key", ["", "/env/python"])
def test_a_post_release_of_the_tested_branch_warns_without_reinstall_advice(key, suffix, capsys,
                                                                            monkeypatch, tmp_path):
    """`<проверенная>.post1` (и dev-сборка) при проверенной версии — та же ветка: пересборка
    идёт (`version_verdict`), доктор только предупреждает и не советует переставить
    окружение (№695, круг n695-p2, DS M1). Рецепт на случай отказа загрузки — по
    тому, чей интерпретатор: при заданном ключе установщик его не обновит, совет —
    окружение ключа (№695, круг n695-p3, DS I1)."""
    tested = doctor.diarize_nemotron.MLX_AUDIO_VERSION
    version = f"{tested}{suffix}"
    _probe_answers(monkeypatch, tmp_path, [version])
    issues = doctor.issues
    doctor.check_engine({"sufler": {"diarize_backend": "nemotron", "nemotron_python": key}})
    out = capsys.readouterr().out
    assert f"– Nemotron: mlx-audio {version}: стык проверен на {tested}, ветка та же" in out
    tail = out.split(f"mlx-audio {version}:", 1)[1]
    assert "→" not in tail
    assert "install_engine.py" not in out
    if key:
        assert "установщик" not in out
        assert f"откажет загрузка — обновите mlx-audio=={tested} в окружении ключа sufler.nemotron_python" in tail
    else:
        assert "обновите mlx-audio" not in out
        assert f"откажет загрузка — {doctor.diarize_nemotron.INSTALL_RECIPE}" in tail
    assert doctor.issues == issues


def test_main_skips_duplicate_llm_probe_when_local_ollama_unreachable(capsys, monkeypatch, tmp_path):
    """Если check_ollama вернул False для локальной Ollama, main() не дублирует пробой генерации ✗."""
    charoite_paths.use_data_root(tmp_path, replace=True)
    for name in ("check_python", "check_deps", "check_stt", "check_models",
                 "check_nli", "check_engine", "check_night_provider",
                 "check_pipeline", "check_import_queue", "check_disk"):
        monkeypatch.setattr(doctor, name, lambda *a, **kw: None)
    monkeypatch.setattr(doctor, "check_config", lambda: {"llm": {"model": "qwen3.5:4b"}})
    monkeypatch.setattr(doctor, "check_ollama", lambda cfg: False)
    called = False

    def _boom(cfg):
        nonlocal called
        called = True
        return False

    seen: dict = {}
    monkeypatch.setattr(doctor, "check_llm_alive", _boom)
    monkeypatch.setattr(doctor, "check_strict_json", lambda cfg, alive: seen.update(alive=alive))
    monkeypatch.setattr(sys, "argv", ["doctor.py"])

    doctor.main()
    assert not called
    assert seen == {"alive": None}


def test_should_probe_llm_still_true_for_cloud_and_mlx_when_ollama_tags_fail():
    """При активном cloud_engine или mlx-server проба генерации сохраняется; при выключенном cloud_engine — нет."""
    cloud_cfg = {
        "llm": {"engine": "cloud", "model": "qwen3.5:4b", "cloud_base_url": "https://api.example.com/v1"},
        "sufler": {"cloud_engine": True},
    }
    cloud_off_cfg = {
        "llm": {"engine": "cloud", "model": "qwen3.5:4b", "cloud_base_url": "https://api.example.com/v1"},
        "sufler": {"cloud_engine": False},
    }
    mlx_cfg = {
        "llm": {"engine": "mlx-server", "mlx_base_url": "http://127.0.0.1:8080", "model": "qwen3.5:4b"},
    }
    assert doctor._should_probe_llm(cloud_cfg, False) is True
    assert doctor._should_probe_llm(cloud_off_cfg, False) is False
    assert doctor._should_probe_llm(mlx_cfg, False) is True
    assert doctor._should_probe_llm({"llm": {"model": "qwen3.5:4b"}}, False) is False


def test_import_dir_prefers_app_defaults_over_audio_import_dir_fallback(monkeypatch):
    """Настройка приложения выигрывает у audio.import_dir; если её нет — берётся audio.import_dir."""
    monkeypatch.setattr(doctor.subprocess, "run",
                        lambda *a, **kw: type("R", (), {"returncode": 0, "stdout": "/tmp/AppInbox\n"})())
    assert doctor._import_dir({"audio": {"import_dir": "/tmp/AudioInbox"}}) == "/tmp/AppInbox"

    monkeypatch.setattr(doctor.subprocess, "run",
                        lambda *a, **kw: type("R", (), {"returncode": 1, "stdout": ""})())
    assert doctor._import_dir({"audio": {"import_dir": "/tmp/AudioInbox"}}) == "/tmp/AudioInbox"
    assert doctor._import_dir({"audio": {"import_dir": None}}) == ""


def test_check_config_explains_missing_pyyaml_instead_of_syntax_error(capsys, monkeypatch, tmp_path):
    """Запуск doctor.py системным python3 без PyYAML даёт рецепт про .venv, а не ложную ошибку YAML."""
    import builtins

    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("sufler:\n  user_name: Test\n", encoding="utf-8")
    charoite_paths.use_data_root(tmp_path, replace=True)

    real_import = builtins.__import__

    def _no_yaml(name, *args, **kwargs):
        if name == "yaml":
            raise ModuleNotFoundError("No module named 'yaml'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _no_yaml)
    assert doctor.check_config() == {}
    out = capsys.readouterr().out
    assert ".venv/bin/python scripts/doctor.py" in out
    assert "YAML-синтаксис" not in out


def test_main_cli_help_and_missing_config(tmp_path):
    """src/main.py --help работает без CHAROITE_ROOT; отсутствующий config.yaml даёт рецепт, а не traceback."""
    import subprocess

    help_res = subprocess.run(
        [sys.executable, str(ROOT / "src" / "main.py"), "--help"],
        capture_output=True, text=True, check=False,
        env={k: v for k, v in os.environ.items() if k != "CHAROITE_ROOT"},
    )
    assert help_res.returncode == 0, help_res.stderr
    assert "usage:" in help_res.stdout.lower()

    data_root = tmp_path / "my root"
    data_root.mkdir()
    env = dict(os.environ, CHAROITE_ROOT=str(data_root))
    miss_res = subprocess.run(
        [sys.executable, str(ROOT / "src" / "main.py")],
        capture_output=True, text=True, check=False, env=env,
    )
    assert miss_res.returncode == 2
    assert "Traceback" not in miss_res.stderr
    combined = miss_res.stdout + miss_res.stderr
    assert "config.example.yaml" in combined
    assert f"mkdir -p {shlex.quote(str(data_root / 'config'))}" in combined
    assert shlex.quote(str(data_root / "config" / "config.yaml")) in combined
