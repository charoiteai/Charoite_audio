"""Установщик окружения движка (№474): что он проверяет, что копирует, как меняет каталог.

Сеть, pip и настоящий интерпретатор здесь подменены: установка целиком — прогон на
Mac с сетью (сверка в PR). Здесь держится то, что ломается тихо: какой лок читается,
что уходит в копию интерпретатора, что остаётся на диске при отказе посреди установки.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import pathlib
import shlex
import shutil
import signal
import subprocess
import sys
import textwrap
import time
import urllib.parse
import wave

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "src"))

import install_engine as ie  # noqa: E402
import diarize_nemotron as nem  # noqa: E402
import foreign_python as fp  # noqa: E402
import get_models  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_swap_flag():
    """Признак фиксации — на процесс: тесты, зовущие `swap_in` напрямую, не должны
    оставлять его взведённым следующему (иначе `_cancel` молчал бы до установки)."""
    ie._SWAP_COMMITTED = False
    yield
    ie._SWAP_COMMITTED = False


@pytest.fixture(autouse=True)
def _roomy_disk(monkeypatch):
    """Свободное место — не свойство машины, на которой идёт прогон: гейт диска
    установки (`disk_need`) по умолчанию видит 1 ТБ. Тесты гейта подменяют
    `ie.free_bytes` своим значением поверх этого."""
    monkeypatch.setattr(ie, "free_bytes", lambda _path: 1 << 40)


def _raise(exc):
    """Шаг, который падает заданным исключением — подмена install/check в main."""
    def step(*_a, **_k):
        raise exc
    return step


def _lock(tmp_path: pathlib.Path, head: str) -> pathlib.Path:
    p = tmp_path / "requirements-nemotron.lock"
    p.write_text(head + "mlx-audio==0.5.6 \\\n    --hash=sha256:00\n", encoding="utf-8")
    return p


def test_the_platform_comes_from_the_lock_that_is_installed():
    """Версия Python и min-macos — из шапки настоящего лока, а не из констант установщика."""
    assert ie.lock_platform(ie.ENGINES["nemotron"].lock) == ("3.12", "14.0")


@pytest.mark.parametrize("head", [
    "# min-macos: 14.0\n",                                                     # нет команды uv
    "#    uv pip compile x.in --generate-hashes --python-version 3.12 -o x.lock\n",  # нет min-macos
])
def test_a_lock_without_its_platform_is_refused(tmp_path, head):
    with pytest.raises(ie.Refused, match="min-macos"):
        ie.lock_platform(_lock(tmp_path, head))
    with pytest.raises(ie.Refused, match="lock_runtime_deps.py nemotron"):
        ie.lock_platform(tmp_path / "нет.lock")


def test_an_unreadable_lock_is_a_refusal_not_a_trace(tmp_path, monkeypatch, capsys):
    """Лок без прав на чтение — детерминированный отказ кодом 1 с причиной, а не трасса
    мимо `main`: `lock.read_text` бросает `OSError`, и без перевода он печатался бы
    трассировкой (№622 B2, часть 1)."""
    if os.geteuid() == 0:
        pytest.skip("root читает любой файл")
    _main_root(tmp_path, monkeypatch)
    events = []
    _, spec = _spec(tmp_path, events)
    lock = tmp_path / "read-protected.lock"
    lock.write_text(LOCK_HEAD, encoding="utf-8")
    lock.chmod(0)
    monkeypatch.setitem(ie.ENGINES, "nemotron", dataclasses.replace(spec, lock=lock))
    try:
        assert ie.main(["nemotron"]) == 1
        err = capsys.readouterr().err
        assert "не поставлено" in err and "не читается" in err
        assert "Traceback" not in err
    finally:
        lock.chmod(0o600)


def test_a_lock_with_undecodable_bytes_is_a_refusal_not_a_trace(tmp_path, monkeypatch, capsys):
    """Лок с байтами не в UTF-8: `read_text` бросает `UnicodeDecodeError`, а он не
    `OSError`; без перевода установка печатала бы трассу мимо `main` (№622 B2, часть 1)."""
    _main_root(tmp_path, monkeypatch)
    events = []
    _, spec = _spec(tmp_path, events)
    lock = tmp_path / "broken-bytes.lock"
    lock.write_bytes(b"\xff\xfe\x00" + LOCK_HEAD.encode("utf-8"))
    monkeypatch.setitem(ie.ENGINES, "nemotron", dataclasses.replace(spec, lock=lock))
    assert ie.main(["nemotron"]) == 1
    err = capsys.readouterr().err
    assert "не поставлено" in err and "не читается" in err
    assert "Traceback" not in err


@pytest.fixture
def machine(monkeypatch):
    """Годная машина: Apple Silicon, macOS 15, Python 3.12, python-build-standalone."""
    monkeypatch.setattr(ie.sys, "platform", "darwin")
    monkeypatch.setattr(ie.platform, "machine", lambda: "arm64")
    monkeypatch.setattr(ie.platform, "mac_ver", lambda: ("15.1", ("", "", ""), "arm64"))
    monkeypatch.setattr(ie.sys, "version_info", (3, 12, 13, "final", 0))
    monkeypatch.setattr(ie.sysconfig, "get_config_var", lambda name: "/install" if name == "prefix" else None)
    return monkeypatch


LOCK_HEAD = "# min-macos: 14.0\n#    uv pip compile x.in --generate-hashes --python-version 3.12 -o x.lock\n"


@pytest.mark.parametrize("mac", ["14.0", "14.0.1", "26.0"])
def test_a_fitting_machine_passes(machine, tmp_path, mac):
    """Граница включительно: macOS ровно той версии, что в шапке лока, годится."""
    machine.setattr(ie.platform, "mac_ver", lambda: (mac, ("", "", ""), "arm64"))
    assert ie.check_machine(_lock(tmp_path, LOCK_HEAD)) is None


@pytest.mark.parametrize("patch,why", [
    (lambda m: m.setattr(ie.platform, "machine", lambda: "x86_64"), "Apple Silicon"),
    (lambda m: m.setattr(ie.platform, "mac_ver", lambda: ("13.6", ("", "", ""), "arm64")),
     "macOS 13.6, а колёса mlx собраны начиная с 14.0"),
    (lambda m: m.setattr(ie.platform, "mac_ver", lambda: ("", ("", "", ""), "")), r"macOS \?, а колёса"),
    (lambda m: m.setattr(ie.sys, "version_info", (3, 13, 1, "final", 0)), "3.13"),
    (lambda m: m.setattr(ie.sysconfig, "get_config_var", lambda n: "/opt/homebrew/opt/python@3.12"),
     "python-build-standalone"),
])
def test_an_unfitting_machine_is_refused_with_the_reason(machine, tmp_path, patch, why):
    patch(machine)
    with pytest.raises(ie.Refused, match=why):
        ie.check_machine(_lock(tmp_path, LOCK_HEAD))


def test_the_copy_keeps_pip_and_drops_the_app_packages(tmp_path):
    site = tmp_path / "lib" / "python3.12" / "site-packages"
    ignore = ie.copy_ignore(site)
    names = ["pip", "pip-26.2.1.dist-info", "numpy", "numpy-2.5.2.dist-info", "_cffi_backend.so", "pipx"]
    assert ignore(str(site), names) == {"numpy", "numpy-2.5.2.dist-info", "_cffi_backend.so", "pipx"}
    assert ignore(str(tmp_path / "lib" / "python3.12"), ["site-packages", "os.py"]) == set()


def test_the_copy_is_a_real_tree_without_app_packages(tmp_path, monkeypatch):
    base = tmp_path / "base"
    site = base / "lib" / "python3.12" / "site-packages"
    (site / "pip").mkdir(parents=True)
    (site / "numpy").mkdir()
    (base / "bin").mkdir()
    (base / "bin" / "python3.12").write_text("#", encoding="utf-8")
    (base / "bin" / "python3").symlink_to("python3.12")
    monkeypatch.setattr(ie.sys, "base_prefix", str(base))
    python = ie.copy_interpreter(tmp_path / "copy")
    assert python == tmp_path / "copy" / "bin" / "python3" and python.is_symlink()
    assert sorted(p.name for p in (tmp_path / "copy" / "lib" / "python3.12" / "site-packages").iterdir()) == ["pip"]


def test_the_swap_replaces_the_old_env_and_leaves_nothing_behind(tmp_path):
    home = tmp_path / "engines" / "nemotron"
    home.mkdir(parents=True)
    (home / "old").write_text("", encoding="utf-8")
    new = tmp_path / "engines" / ".nemotron.new-1"
    new.mkdir()
    (new / "new").write_text("", encoding="utf-8")
    ie.swap_in(new, home)
    assert [p.name for p in home.iterdir()] == ["new"]
    assert sorted(p.name for p in home.parent.iterdir()) == ["nemotron"]


def test_a_failed_swap_brings_the_old_env_back(tmp_path, monkeypatch):
    home = tmp_path / "engines" / "nemotron"
    home.mkdir(parents=True)
    (home / "old").write_text("", encoding="utf-8")
    new = tmp_path / "engines" / ".nemotron.new-1"
    new.mkdir()
    real, calls = os.rename, []

    def rename(src, dst):
        calls.append(pathlib.Path(dst).name)
        if len(calls) == 2:
            raise OSError("диск")
        real(src, dst)
    monkeypatch.setattr(ie.os, "rename", rename)
    with pytest.raises(OSError):
        ie.swap_in(new, home)
    assert [p.name for p in home.iterdir()] == ["old"]


def _spec(tmp_path, events, *, probe_ok=True):
    """Движок с подменёнными шагами: копия — каталог с python3, pip и веса — отметки."""
    def copy(dest):
        (dest / "bin").mkdir(parents=True)
        (dest / "bin" / "python3").write_text("#", encoding="utf-8")
        events.append("copy")
        return dest / "bin" / "python3"

    def diarize(setting, wav, *, root, timeout):
        events.append(("probe", pathlib.Path(setting).name, wav.name, root))
        return fp.Outcome(fp.OK, payload=[]) if probe_ok else fp.Outcome(fp.FAILED, reason="упал")
    lock = _lock(tmp_path, "#    uv pip compile x.in --generate-hashes --python-version 3.12 -o x.lock\n"
                           "# min-macos: 14.0\n")
    return copy, ie.EngineSpec(
        lock=lock, home=nem.engine_dir, python=nem.engine_python, weights=nem.model_dir,
        fetch_weights=lambda dest: events.append(("weights", dest)),
        probe=lambda *a, **k: pytest.fail("установка не зовёт пробу --probe"), diarize=diarize)


def test_install_copies_installs_fetches_probes_then_swaps(tmp_path, monkeypatch, capsys):
    events = []
    copy, spec = _spec(tmp_path, events)
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    monkeypatch.setattr(ie, "check_machine", lambda lock: events.append(("check", lock)))
    monkeypatch.setattr(ie, "copy_interpreter", copy)
    monkeypatch.setattr(ie, "pip_install", lambda python, lock: events.append(("pip", python.name, lock)))
    monkeypatch.setattr(ie, "ensure_voice_set", lambda root: events.append(("voice", root)))
    assert ie.install("nemotron", tmp_path) == 0
    # порядок: набор голосов sherpa → окружение → веса → проба → замена
    assert events == [("check", spec.lock), ("voice", tmp_path), "copy",
                      ("pip", "python3", spec.lock),
                      ("weights", nem.model_dir(tmp_path)), ("probe", "python3", "probe.wav", tmp_path)]
    assert nem.engine_python(tmp_path).is_file()
    assert sorted(p.name for p in nem.engine_dir(tmp_path).iterdir()) == ["python"]   # проба не осталась
    assert sorted(p.name for p in nem.engine_dir(tmp_path).parent.iterdir()) == [".nemotron.install.lock", "nemotron"]
    assert "sufler.diarize_backend: nemotron" in capsys.readouterr().out, "финал называет шаг включения"


def test_a_failed_probe_keeps_the_old_env_and_cleans_the_staging(tmp_path, monkeypatch):
    home = nem.engine_dir(tmp_path)
    home.mkdir(parents=True)
    (home / "прежнее").write_text("", encoding="utf-8")
    events = []
    copy, spec = _spec(tmp_path, events, probe_ok=False)
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)
    monkeypatch.setattr(ie, "copy_interpreter", copy)
    monkeypatch.setattr(ie, "pip_install", lambda python, lock: None)
    monkeypatch.setattr(ie, "ensure_voice_set", lambda root: None)
    with pytest.raises(ie.Refused, match="проба не прошла"):
        ie.install("nemotron", tmp_path)
    assert [p.name for p in home.iterdir()] == ["прежнее"]
    assert sorted(p.name for p in home.parent.iterdir()) == [".nemotron.install.lock", "nemotron"]


def _mocked_steps(tmp_path, monkeypatch, events):
    copy, spec = _spec(tmp_path, events)
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)
    monkeypatch.setattr(ie, "copy_interpreter", copy)
    monkeypatch.setattr(ie, "pip_install", lambda python, lock: None)
    monkeypatch.setattr(ie, "ensure_voice_set", lambda root: None)


def test_leftovers_of_an_interrupted_install_are_swept(tmp_path, monkeypatch):
    """Закрытый терминал посреди pip оставляет `.new-*` (finally не выполняется на SIGHUP):
    следующая установка убирает его, как и `.old-*` при живом окружении."""
    home = nem.engine_dir(tmp_path)
    home.mkdir(parents=True)
    (home.parent / ".nemotron.new-99" / "python").mkdir(parents=True)
    (home.parent / ".nemotron.old-98").mkdir()
    _mocked_steps(tmp_path, monkeypatch, [])
    assert ie.install("nemotron", tmp_path) == 0
    assert sorted(p.name for p in home.parent.iterdir()) == [".nemotron.install.lock", "nemotron"]


def test_the_old_env_comes_back_when_the_swap_was_cut_between_renames(tmp_path):
    """Процесс умер между двумя переименованиями `swap_in`: каталога нет, прежнее — в `.old-*`."""
    home = nem.engine_dir(tmp_path)
    old = home.with_name(".nemotron.old-98")
    old.mkdir(parents=True)
    (old / "прежнее").write_text("", encoding="utf-8")
    ie.sweep(home)
    assert [p.name for p in home.iterdir()] == ["прежнее"] and not old.exists()


def test_a_second_install_is_busy_not_a_plain_refusal(tmp_path, monkeypatch):
    """Замок установки занят — «занято» до любой работы: временный каталог соседки цел,
    а исход отличим снаружи своим кодом (`EXIT_INSTALL_BUSY`)."""
    events = []
    _mocked_steps(tmp_path, monkeypatch, events)
    home = nem.engine_dir(tmp_path)
    home.parent.mkdir(parents=True)
    neighbour = home.with_name(".nemotron.new-7")
    neighbour.mkdir()
    with ie.one_install(home):
        with pytest.raises(ie.InstallBusy, match="другая установка"):
            ie.install("nemotron", tmp_path)
    assert events == [] and neighbour.is_dir()


def test_check_reports_without_the_network(tmp_path, monkeypatch, capsys):
    events = []
    _, spec = _spec(tmp_path, events)
    probe = []
    spec = ie.EngineSpec(**{**spec.__dict__, "probe": lambda setting, *, root: probe.append((setting, root)) or
                            fp.Outcome(fp.OK, payload={"mlx_audio": nem.MLX_AUDIO_VERSION})})
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    assert ie.check("nemotron", tmp_path) == 1
    assert "окружения движка нет" in capsys.readouterr().out and probe == []
    nem.engine_python(tmp_path).parent.mkdir(parents=True)
    nem.engine_python(tmp_path).write_text("#", encoding="utf-8")
    nem.engine_python(tmp_path).chmod(0o755)   # окружение установщика исполняемое, как в бою
    assert ie.check("nemotron", tmp_path) == 0
    assert f"mlx-audio {nem.MLX_AUDIO_VERSION}" in capsys.readouterr().out and probe == [("", tmp_path)]


def _check_with(tmp_path, monkeypatch, version, *, key=None, probed=None):
    """`check` на подставной пробе с ответом `version`; `key` — `sufler.nemotron_python`."""
    events = []
    _, spec = _spec(tmp_path, events)
    probed = [] if probed is None else probed
    spec = ie.EngineSpec(**{**spec.__dict__, "probe": lambda setting, *, root: probed.append(setting) or
                            fp.Outcome(fp.OK, payload={"mlx_audio": version})})
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    if key is not None:
        (tmp_path / "config").mkdir(exist_ok=True)
        (tmp_path / "config" / "config.yaml").write_text(
            f"sufler:\n  diarize_backend: sherpa\n  nemotron_python: {key}\n", encoding="utf-8")
    return ie.check("nemotron", tmp_path)


def test_check_warns_when_the_installed_env_is_a_patch_behind(tmp_path, monkeypatch, capsys):
    """Выкат поднял MLX_AUDIO_VERSION, окружение установщика осталось на прежнем патче:
    `--check` говорит «окружение не совпадает с продуктом» с командой установщика, код 0 — пересборка на
    той же ветке идёт (`version_verdict`), выход 0.5.6/0.5.9 совпал 6/6 (№758, №756)."""
    monkeypatch.setattr(nem, "MLX_AUDIO_VERSION", "0.5.9")
    nem.engine_python(tmp_path).parent.mkdir(parents=True)
    nem.engine_python(tmp_path).write_text("#", encoding="utf-8")
    nem.engine_python(tmp_path).chmod(0o755)   # окружение установщика исполняемое, как в бою
    assert _check_with(tmp_path, monkeypatch, "0.5.6") == 0
    out = capsys.readouterr().out
    assert "окружение не совпадает с продуктом: mlx-audio 0.5.6: стык проверен на 0.5.9" in out
    assert f"переставьте: {nem.install_command(tmp_path)}" in out
    assert _check_with(tmp_path, monkeypatch, "0.5.9") == 0
    assert "не совпадает" not in capsys.readouterr().out


def test_check_probes_the_interpreter_of_the_key_not_the_installer_env(tmp_path, monkeypatch, capsys):
    """«Включить» зовёт `--check` и при заданном `sufler.nemotron_python`: проба судит
    интерпретатор ключа, а не окружение установщика, которого может не быть (№758, вход
    in1: H C3 — «окружения движка нет» и код 1 при рабочем ключе)."""
    monkeypatch.setattr(nem, "MLX_AUDIO_VERSION", "0.5.9")
    key = tmp_path / "venv" / "bin" / "python"
    key.parent.mkdir(parents=True)
    key.write_text("#", encoding="utf-8")
    key.chmod(0o755)
    probed = []
    assert _check_with(tmp_path, monkeypatch, "0.5.9", key=key, probed=probed) == 0
    assert probed == [str(key)]
    assert "окружения движка нет" not in capsys.readouterr().out
    assert _check_with(tmp_path, monkeypatch, "0.5.8", key=key) == 0
    out = capsys.readouterr().out
    assert "в окружении ключа sufler.nemotron_python" in out and "install_engine.py" not in out


def test_check_refuses_another_branch_and_a_missing_key_file_with_code_one(tmp_path, monkeypatch, capsys):
    """Отказ `version_verdict` (другая ветка) — код 1, а не строка при коде 0 (№758, out1
    DS M5). Файла ключа нет — его причина одной строкой без пробы, а не «окружение есть,
    но движку нечем работать» (out1 S M2)."""
    monkeypatch.setattr(nem, "MLX_AUDIO_VERSION", "0.5.9")
    key = tmp_path / "venv" / "bin" / "python"
    key.parent.mkdir(parents=True)
    key.write_text("#", encoding="utf-8")
    key.chmod(0o755)
    assert _check_with(tmp_path, monkeypatch, "0.4.0", key=key) == 1
    assert "окружение не совпадает с продуктом: mlx-audio 0.4.0" in capsys.readouterr().out
    # Ключ пуст, python установщика без бита исполнения — та же строка, совет — установщик (out2 S M1).
    other = tmp_path / "пустой"
    nem.engine_python(other).parent.mkdir(parents=True)
    nem.engine_python(other).write_text("#", encoding="utf-8")
    probed = []
    assert _check_with(other, monkeypatch, "0.5.9", probed=probed) == 1
    out = capsys.readouterr().out
    assert "не исполняемый файл" in out and nem.install_command(other) in out and probed == []
    gone = tmp_path / "нет" / "python"
    probed = []
    assert _check_with(tmp_path, monkeypatch, "0.5.9", key=gone, probed=probed) == 1
    out = capsys.readouterr().out
    assert f"нет файла интерпретатора {gone}" in out and "нечем работать" not in out and probed == []


def test_check_without_the_key_and_the_env_names_the_installer(tmp_path, monkeypatch, capsys):
    probed = []
    assert _check_with(tmp_path, monkeypatch, "0.5.9", key="''", probed=probed) == 1
    assert "окружения движка нет" in capsys.readouterr().out and probed == []


def test_check_with_a_broken_config_is_one_line_and_code_one(tmp_path, monkeypatch, capsys):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("sufler: [", encoding="utf-8")
    probed = []
    assert _check_with(tmp_path, monkeypatch, "0.5.9", probed=probed) == 1
    assert "конфиг не прочитан" in capsys.readouterr().out and probed == []


def test_main_answers_help_before_any_work(capsys):
    with pytest.raises(SystemExit) as e:
        ie.main(["--help"])
    assert e.value.code == 0 and "--check" in capsys.readouterr().out


def test_the_engine_table_cannot_be_changed_in_place():
    """Таблица движков — общая на процесс: правка поля в одном вызове меняла бы лок или
    раскладку всем следующим."""
    with pytest.raises(dataclasses.FrozenInstanceError):
        ie.ENGINES["nemotron"].lock = pathlib.Path("/чужой.lock")


def _fake_python(tmp_path: pathlib.Path, code: int) -> pathlib.Path:
    """«Интерпретатор», который пишет свои аргументы в args.txt, настройки pip, которые
    видит, — в env.txt и выходит с кодом `code`."""
    exe = tmp_path / "python3"
    exe.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/args.txt"\n'
                   f'printf "%s\\n" "$PIP_CONFIG_FILE" "$NETRC" "$VIRTUAL_ENV" "$PIP_PYTHON" > "{tmp_path}/env.txt"\n'
                   f'exit {code}\n',
                   encoding="utf-8")
    exe.chmod(0o755)
    return exe


def test_pip_installs_exactly_the_lock_with_hashes(tmp_path, monkeypatch):
    lock = tmp_path / "x.lock"
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "чужой-venv"))
    monkeypatch.setenv("PIP_PYTHON", str(tmp_path / "чужой-python"))
    assert ie.pip_install(_fake_python(tmp_path, 0), lock) is None
    args = (tmp_path / "args.txt").read_text(encoding="utf-8").split()
    assert args[:3] == ["-I", "-m", "pip"] and args[-2:] == ["-r", str(lock)]
    assert {"install", "--isolated", "--require-hashes", "--no-deps"} <= set(args)
    # через дверь pip (№484): ни файлов настроек pip, ни ~/.netrc, ни venv и PIP_PYTHON родителя
    assert (tmp_path / "env.txt").read_text(encoding="utf-8").splitlines() == [os.devnull, os.devnull, "", ""]


def test_a_failed_pip_is_refused_with_its_code(tmp_path):
    with pytest.raises(ie.Refused, match="код 3") as refused:
        ie.pip_install(_fake_python(tmp_path, 3), tmp_path / "x.lock")
    assert "не читаются намеренно" in str(refused.value)   # причина: настройки pip человека выключены нарочно


@pytest.mark.parametrize("seconds,duration", [(None, 1.0), (0.5, 0.5)])
def test_the_probe_is_silence_of_the_asked_length(tmp_path, seconds, duration):
    """Проба — тишина формата пересборки: моно, 16 бит, частота движка; по умолчанию секунда."""
    path = ie.silence(tmp_path / "p.wav") if seconds is None else ie.silence(tmp_path / "p.wav", seconds)
    with wave.open(str(path), "rb") as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, nem.SAMPLE_RATE)
        assert w.getnframes() == round(nem.SAMPLE_RATE * duration)


def _stubborn_rmtree(monkeypatch):
    """rmtree, который не может удалить: без ignore_errors — ошибка, с ним — тихо."""
    def rmtree(path, ignore_errors=False, **kw):
        if not ignore_errors:
            raise OSError(f"занят: {path}")
    monkeypatch.setattr(ie.shutil, "rmtree", rmtree)


def test_an_old_env_that_cannot_be_removed_does_not_undo_the_swap(tmp_path, monkeypatch):
    """Уборка прежнего окружения — после замены: её сбой не повод объявлять установку упавшей."""
    home = tmp_path / "engines" / "nemotron"
    home.mkdir(parents=True)
    new = tmp_path / "engines" / ".nemotron.new-1"
    (new / "new").mkdir(parents=True)
    _stubborn_rmtree(monkeypatch)
    ie.swap_in(new, home)
    assert [p.name for p in home.iterdir()] == ["new"]


def test_a_leftover_that_cannot_be_removed_does_not_stop_the_install(tmp_path, monkeypatch):
    home = nem.engine_dir(tmp_path)
    home.mkdir(parents=True)
    (home.parent / ".nemotron.new-99").mkdir()
    (home.parent / ".nemotron.old-98").mkdir()
    _stubborn_rmtree(monkeypatch)
    ie.sweep(home)
    assert home.is_dir()


def test_install_creates_a_data_root_that_is_not_there_yet(tmp_path, monkeypatch):
    root = tmp_path / "новый корень"
    _mocked_steps(tmp_path, monkeypatch, [])
    assert ie.install("nemotron", root) == 0 and nem.engine_python(root).is_file()


def test_check_says_when_the_env_is_there_but_the_engine_cannot_work(tmp_path, monkeypatch, capsys):
    events = []
    _, spec = _spec(tmp_path, events)
    spec = ie.EngineSpec(**{**spec.__dict__, "probe": lambda setting, *, root:
                            fp.Outcome(fp.UNAVAILABLE, reason="нет каталога весов")})
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    nem.engine_python(tmp_path).parent.mkdir(parents=True)
    nem.engine_python(tmp_path).write_text("#", encoding="utf-8")
    nem.engine_python(tmp_path).chmod(0o755)   # окружение установщика исполняемое, как в бою
    assert ie.check("nemotron", tmp_path) == 1
    assert "движку нечем работать (unavailable): нет каталога весов" in capsys.readouterr().out


@pytest.mark.parametrize("argv,called", [(["nemotron"], "install"), (["nemotron", "--check"], "check")])
def test_main_returns_the_code_of_the_step_it_ran(tmp_path, monkeypatch, argv, called):
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)
    monkeypatch.setattr(ie, "install", lambda name, root: 7 if (name, root) == ("nemotron", tmp_path) else 0)
    monkeypatch.setattr(ie, "check", lambda name, root: 5 if (name, root) == ("nemotron", tmp_path) else 0)
    assert ie.main(argv) == {"install": 7, "check": 5}[called]


def test_main_turns_a_refusal_into_code_one_and_a_reason(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)

    def refuse(name, root):
        raise ie.Refused("машина не та")
    monkeypatch.setattr(ie, "install", refuse)
    assert ie.main(["nemotron"]) == 1
    assert "не поставлено: машина не та" in capsys.readouterr().err


def test_a_process_group_refusal_is_code_one_without_a_trace(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)
    monkeypatch.setattr(ie, "enter_process_group", _raise(ie.Refused("группа не далась")))
    assert ie.main(["nemotron"]) == 1
    assert "не поставлено: группа не далась" in capsys.readouterr().err


def test_the_network_lines_reach_a_pipe_before_pip_writes(tmp_path):
    """В канале (`| tee`, лог) строки «сеть: …» доходят до читателя раньше вывода pip, который
    пишет в тот же дескриптор мимо буфера Python. Без строчной буферизации stdout они приходили
    после всего вывода pip (выкатка №474, 29.09; №481)."""
    driver = textwrap.dedent(f"""
        import os, pathlib, sys
        sys.path[:0] = [{str(ROOT / "scripts")!r}, {str(ROOT / "src")!r}]
        import foreign_python as fp
        import install_engine as ie

        def copy(dest):
            (dest / "bin").mkdir(parents=True)
            (dest / "bin" / "python3").write_text("#", encoding="utf-8")
            return dest / "bin" / "python3"

        ie.check_machine = lambda lock: None
        ie.copy_interpreter = copy
        ie.ensure_voice_set = lambda root: None
        ie.pip_install = lambda python, lock: os.write(1, b"PIP\\n")   # как pip: мимо буфера Python
        spec = ie.ENGINES["nemotron"]
        ie.ENGINES["nemotron"] = ie.EngineSpec(**{{**spec.__dict__, "fetch_weights": lambda dest: None,
                                                   "diarize": lambda *a, **k: fp.Outcome(fp.OK, payload=[])}})
        ie.name_data_root_or_exit = lambda _file: pathlib.Path({str(tmp_path)!r})
        sys.exit(ie.main(["nemotron"]))
    """)
    # Окружение задаёт тест, а не раннер: белый список, а не «всё, кроме PYTHONUNBUFFERED». Доли мутатора
    # ставят PYTHONUNBUFFERED=1 (mutate_check), и с ним тест не отличал правку от её отсутствия; любая
    # другая переменная раннера, меняющая вывод, так же не просочится (круг 2 по коду №481).
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    out = subprocess.run([sys.executable, "-c", driver], capture_output=True, text=True, timeout=120, env=env)
    assert out.returncode == 0, out.stderr
    lines = out.stdout.splitlines()
    assert lines.index("сеть:") < lines.index("PIP"), lines


def test_check_reads_the_lock_like_install(tmp_path, monkeypatch, capsys):
    """`--check` читает лок тем же `lock_platform`, что установка: бандл без лока
    отвечал «окружения нет — поставьте», а установка по этой команде падала на
    «нет лока» (входной круг 1 по №489, C3)."""
    events = []
    _, spec = _spec(tmp_path, events)
    spec = ie.EngineSpec(**{**spec.__dict__, "lock": tmp_path / "нет.lock"})
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    with pytest.raises(ie.Refused, match="нет лока"):
        ie.check("nemotron", tmp_path)


def _staged_bundle(tmp_path: pathlib.Path) -> pathlib.Path:
    """Код, разложенный тем же `app/stage_code.sh`, что зовёт сборка, — в дерево формы бандла."""
    code = tmp_path / "Мой Mac" / "Charoite.app" / "Contents" / "Resources" / "charoite"
    subprocess.run(["bash", str(ROOT / "app" / "stage_code.sh"), str(code)], check=True, timeout=120)
    return code


def _listing(tree: pathlib.Path) -> set[str]:
    return {str(p.relative_to(tree)) for p in tree.rglob("*")}


def _check_from(code: pathlib.Path, env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(code / "scripts" / "install_engine.py"), "nemotron", "--check"],
                          capture_output=True, text=True, timeout=120, env=env)


def test_the_bundle_code_installs_nothing_into_the_bundle(tmp_path):
    """Установщик из кода бандла (№489): без корня и с корнем внутри `.app` — отказ двери
    кодом `EXIT_ROOT_UNNAMED` с рецептом, и в бандле не появляется ничего; с корнем снаружи
    `--check` проходит лок (он теперь едет в бандле) и доходит до «окружения нет»."""
    sys.path.insert(0, str(ROOT / "src"))
    import exit_codes
    code = _staged_bundle(tmp_path)
    app = code.parents[2]
    before = _listing(app)
    # Байткод не выключается окружением теста: приложение в /Applications принадлежит
    # человеку, и `__pycache__` из запуска в Терминале ложится в бандл — след считается
    # весь (предрелизный прогон 0.88.1, Opus C1: прежний тест прятал ровно это).
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path / "дом")}
    for root in (None, str(code), str(app)):
        out = _check_from(code, env if root is None else {**env, "CHAROITE_ROOT": root})
        assert out.returncode == exit_codes.EXIT_ROOT_UNNAMED, (root, out.returncode, out.stderr[-300:])
        assert "CHAROITE_ROOT" in out.stderr and "Traceback" not in out.stderr, out.stderr[-300:]
    assert _listing(app) == before, "отказ оставил след внутри бандла"
    data = tmp_path / "Application Support" / "Charoite"
    data.mkdir(parents=True)
    out = _check_from(code, {**env, "CHAROITE_ROOT": str(data)})
    assert out.returncode == 1 and "окружения движка нет" in out.stdout, (out.stdout, out.stderr[-300:])
    assert f"CHAROITE_ROOT={shlex.quote(str(data.resolve()))}" in out.stdout
    assert _listing(app) == before


def test_the_staged_bundle_carries_the_lock_the_installer_reads(tmp_path):
    """Дифференциал к тесту выше: тот же `--check` из того же дерева без лока отказывает
    «нет лока» — значит, зелёный прогон выше держится именно на локе в бандле."""
    code = _staged_bundle(tmp_path)
    (code / "requirements-nemotron.lock").unlink()
    data = tmp_path / "данные"
    data.mkdir()
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path / "дом"), "CHAROITE_ROOT": str(data)}
    out = _check_from(code, env)
    assert out.returncode == 1 and "нет лока" in out.stderr, (out.stdout, out.stderr[-300:])


def test_the_doctor_from_the_bundle_writes_no_bytecode_into_it(tmp_path):
    """Доктор python бандла из Терминала — без PYTHONPYCACHEPREFIX приложения: его
    импорты не оставляют `__pycache__` в `.app` (Opus C1, 0.88.1)."""
    code = _staged_bundle(tmp_path)
    app = code.parents[2]
    before = _listing(app)
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path / "дом"),
           "CHAROITE_ROOT": str(tmp_path / "данные")}
    (tmp_path / "данные").mkdir()
    out = subprocess.run([sys.executable, str(code / "scripts" / "doctor.py"), "--help"],
                         capture_output=True, text=True, timeout=120, env=env)
    assert out.returncode == 0, out.stderr[-300:]
    assert _listing(app) == before, sorted(_listing(app) - before)


# ---- Исход установщика: занято, отмена, отказ (№622 B2) ----------------------


def _main_root(tmp_path, monkeypatch):
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "enter_process_group", lambda env=None: False)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)


def test_the_cancel_handler_raises_a_base_exception():
    """Отмена — `BaseException`, не `SystemExit`: `get_models` ловит SystemExit вокруг
    загрузки набора, и отмена на этом шаге прочиталась бы ошибкой загрузки (код 1)."""
    with pytest.raises(ie.InstallCancelled):
        ie._cancel(signal.SIGTERM, None)
    assert issubclass(ie.InstallCancelled, BaseException)
    assert not issubclass(ie.InstallCancelled, Exception)


def test_main_translates_cancellation_into_its_code(tmp_path, monkeypatch, capsys):
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "install", _raise(ie.InstallCancelled("получен сигнал 15")))
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_CANCELLED
    assert "отменено: получен сигнал 15" in capsys.readouterr().err


def test_main_translates_a_keyboard_interrupt_into_cancellation(tmp_path, monkeypatch, capsys):
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "install", _raise(KeyboardInterrupt()))
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_CANCELLED
    assert "отменено:" in capsys.readouterr().err


def test_a_signal_ignored_by_inheritance_is_not_overridden():
    """SIGHUP, унаследованный как `SIG_IGN` (`nohup`, фон неинтерактивного shell),
    `install_signals` не трогает: он остаётся `SIG_IGN`, в возвращённом словаре его
    нет, а SIGTERM получает `_cancel`. Прежние обработчики возвращаем руками, как в
    `test_the_reset_survives_a_raising_restore_signals`: тест живёт в процессе pytest,
    и унаследованное `SIG_IGN` не должно пережить его."""
    previous = {s: signal.getsignal(s) for s in ie.CANCEL_SIGNALS}
    try:
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        restored = ie.install_signals()
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
        assert signal.SIGHUP not in restored, "заменёнными объявляем только реально заменённые"
        assert signal.getsignal(signal.SIGTERM) is ie._cancel
        assert restored[signal.SIGTERM] is previous[signal.SIGTERM]
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


def test_a_terminal_close_does_not_cancel_an_install_that_ignores_the_signal(tmp_path):
    """Поведением, в дочернем процессе: SIGHUP в нём унаследован как `SIG_IGN` до
    `main`, шаг установки подменён и шлёт себе SIGHUP. Человек явно попросил сигнал
    игнорировать (`nohup`), поэтому установка доходит до конца — код 0. Пока
    `install_signals` перекрывал унаследованное `SIG_IGN`, тот же прогон давал 13."""
    driver = textwrap.dedent(f"""
        import pathlib, signal, sys
        sys.path[:0] = [{str(ROOT / "scripts")!r}, {str(ROOT / "src")!r}]
        signal.signal(signal.SIGHUP, signal.SIG_IGN)   # до main: как у nohup и фона
        import install_engine as ie
        ie.harden_umask = lambda: None
        ie.enter_process_group = lambda env=None: False
        ie.name_data_root_or_exit = lambda _file: pathlib.Path({str(tmp_path)!r})
        def fake_install(name, root):
            signal.raise_signal(signal.SIGHUP)     # закрыли терминал посреди установки
            return 0
        ie.install = fake_install
        sys.exit(ie.main(["nemotron"]))
    """)
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    out = subprocess.run([sys.executable, "-c", driver], capture_output=True, text=True,
                         timeout=120, env=env)
    assert out.returncode == 0, out.stderr
    assert "отменено" not in out.stderr


def test_a_signal_during_the_voice_set_cancels_with_its_code(tmp_path, monkeypatch, capsys):
    """Отмена на шаге набора голосов: обработчик бросает `InstallCancelled` мимо
    `except SystemExit` загрузчика, и `main` отдаёт код отмены, а не 1."""
    _mocked_steps(tmp_path, monkeypatch, [])
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "ensure_voice_set", lambda root: signal.raise_signal(signal.SIGTERM))
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_CANCELLED
    assert "отменено:" in capsys.readouterr().err


def test_install_does_not_start_while_the_machine_is_busy(tmp_path, monkeypatch):
    """Непустой `busy_now` — «занято» до любой работы; каталог установки даже не создаётся.
    Годность машины подменена: она детерминированный отказ и стоит ДО занятости, а
    здесь проверяется именно занятость."""
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)
    monkeypatch.setattr(ie, "busy_now", lambda root: ["живая запись"])
    with pytest.raises(ie.InstallBusy, match="живая запись"):
        ie.install("nemotron", tmp_path)
    assert not nem.engine_dir(tmp_path).exists()


def test_main_translates_busy_into_its_code(tmp_path, monkeypatch, capsys):
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "install", _raise(ie.InstallBusy("идёт разбор встречи")))
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_BUSY
    assert "занято: идёт разбор встречи" in capsys.readouterr().err


def test_a_running_night_makes_the_installer_busy(tmp_path, monkeypatch, capsys):
    """Свежий logs/nightly.json со state=running: код 12 и «ночной цикл» в тексте —
    установщик видит идущую ночь общим вердиктом `busy_signals.machine_busy`."""
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)   # годность машины — до занятости
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "nightly.json").write_text(json.dumps({"state": "running"}), encoding="utf-8")
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_BUSY
    err = capsys.readouterr().err
    assert "ночной цикл" in err and "дождитесь конца и повторите установку" in err


def test_a_processed_meeting_names_its_stage_words(tmp_path, monkeypatch, capsys):
    """Стадия разбора встречи уходит читателю словами: «разбор встречи (<стадия>)»."""
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)   # годность машины — до занятости
    d = tmp_path / "logs" / "meeting-status"
    d.mkdir(parents=True)
    (d / "встреча.json").write_text(
        json.dumps({"state": "processing", "stage": "transcribe", "updated_at": time.time()}),
        encoding="utf-8")
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_BUSY
    err = capsys.readouterr().err
    assert "разбор встречи (transcribe)" in err


def test_machine_fitness_is_decided_before_the_machine_being_busy(tmp_path, monkeypatch, capsys):
    """Машина не arm64 и машина занята — детерминированный отказ (код 1, текст про
    машину), а не «занято» (12): после ночи повтор всё равно упрётся в машину, и
    кнопка приложения ждала бы впустую (№622 B2, часть 1)."""
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "busy_now", lambda root: ["ночной цикл"])
    monkeypatch.setattr(ie.sys, "platform", "linux")
    monkeypatch.setattr(ie.platform, "machine", lambda: "x86_64")
    assert ie.main(["nemotron"]) == 1
    err = capsys.readouterr().err
    assert "Apple Silicon" in err and "занято" not in err


def test_a_broken_config_is_a_refusal_not_busy(tmp_path, monkeypatch, capsys):
    """Сломанный конфиг корня данных (раздел `llm` скаляром) — отказ кодом 1 с адресом
    конфига, а не «занято» (12): ждать его конца нечего, повтор упрётся в тот же
    конфиг (№595 out4, DeepSeek I1)."""
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text("llm: ollama\n", encoding="utf-8")
    assert ie.main(["nemotron"]) == 1
    err = capsys.readouterr().err
    assert "раздел llm не словарь" in err and "почините" in err and "занято" not in err
    assert not nem.engine_dir(tmp_path).exists()


def test_a_free_machine_lets_the_install_proceed(tmp_path, monkeypatch):
    """Свободная машина — занятости нет, установка идёт (общий вердикт её не выдумывает)."""
    _mocked_steps(tmp_path, monkeypatch, [])
    assert ie.busy_now(tmp_path) == []
    assert ie.install("nemotron", tmp_path) == 0


def test_a_volume_without_flock_is_a_refusal_with_code_one(tmp_path, monkeypatch):
    """Том без flock — не «занято»: отказ со своим текстом и кодом 1."""
    monkeypatch.setattr(ie.file_locks, "acquire_outcome", lambda f, *a, **k: ie.file_locks.NO_FLOCK)
    home = nem.engine_dir(tmp_path)
    home.parent.mkdir(parents=True)
    with pytest.raises(ie.Refused, match="flock"):
        with ie.one_install(home):
            pass


@pytest.mark.parametrize("code", [None, 0])
def test_a_loader_exit_without_a_reason_is_code_one(tmp_path, monkeypatch, capsys, code):
    """`SystemExit(0|None)` из шага внутри `try` — отказ кодом 1, а не «поставлено»:
    argparse с `--help` стоит выше `try` и сюда не попадает."""
    _mocked_steps(tmp_path, monkeypatch, [])
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "ensure_voice_set", _raise(SystemExit(code)))
    assert ie.main(["nemotron"]) == 1
    assert "загрузчик вышел без причины" in capsys.readouterr().err


def test_a_get_models_refusal_becomes_code_one(tmp_path, monkeypatch, capsys):
    """`SystemExit` с текстом из `get_models.download` — «не поставлено» кодом 1."""
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "install", _raise(SystemExit("не скачалось: сеть")))
    assert ie.main(["nemotron"]) == 1
    assert "не поставлено: не скачалось: сеть" in capsys.readouterr().err


def test_the_voice_set_is_checked_and_fetched_in_process(tmp_path, monkeypatch):
    """Набор голосов sherpa ставится функциями `get_models` в этом же процессе: годное
    не трогаем, недостающее качаем."""
    calls = []
    monkeypatch.setattr(ie.get_models, "check",
                        lambda dest, min_bytes: None if dest.name == "embedding.onnx" else "нет")
    monkeypatch.setattr(ie.get_models, "download",
                        lambda url, dest, size, sha256="": calls.append((dest.name, url)))
    ie.ensure_voice_set(tmp_path)
    assert calls == [("segmentation.onnx", get_models.SEGMENTATION[get_models.SEG_DEFAULT].url)]


@pytest.mark.parametrize("step", ["voice_set", "weights"])
def test_a_busy_download_target_is_code_busy(tmp_path, monkeypatch, capsys, step):
    """«Цель качает другой процесс» у загрузчика — подкласс `SystemExit`; `main` ловит
    его раньше общего `SystemExit` и отвечает кодом «занято», а не отказом с кодом 1 —
    из набора голосов и из весов Nemotron одинаково (выход №643, Haiku M2 и M4):
    настоящие `ensure_voice_set` и `fetch_nemotron`, подменена только загрузка."""
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie.get_models, "check", lambda dest, min_bytes: "нет")

    def busy(url, dest, *a, **k):          # noqa: ANN002, ANN003
        raise get_models.DownloadBusy(f"идёт другая загрузка {dest.name}")

    monkeypatch.setattr(ie.get_models, "download", busy)
    run = (lambda root: ie.ensure_voice_set(root)) if step == "voice_set" \
        else (lambda root: get_models.fetch_nemotron(root / "weights"))
    monkeypatch.setattr(ie, "install", lambda name, root: run(root))
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_BUSY
    assert "занято: идёт другая загрузка" in capsys.readouterr().err


def test_a_cancel_inside_the_real_voice_set_download_is_code_13(tmp_path, monkeypatch, capsys):
    """Отмена посреди настоящей загрузки набора голосов: подменённый `urlopen` бросает
    `InstallCancelled`, загрузчик ловит только `URLError`/`OSError` — отмена доходит до
    `main` кодом 13, а не читается отказом загрузки."""
    events = []
    copy, spec = _spec(tmp_path, events)
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)
    monkeypatch.setattr(ie, "copy_interpreter", copy)
    monkeypatch.setattr(ie, "pip_install", lambda python, lock: None)
    _main_root(tmp_path, monkeypatch)

    def cancelled(req, timeout=None):
        raise ie.InstallCancelled("получен сигнал 15")
    monkeypatch.setattr(ie.get_models.urllib.request, "urlopen", cancelled)
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_CANCELLED
    assert "отменено:" in capsys.readouterr().err


def test_the_license_is_printed_in_the_network_block(tmp_path, monkeypatch, capsys):
    """Лицензия весов — строка в блоке сети, до соединения (и до вывода pip)."""
    _mocked_steps(tmp_path, monkeypatch, [])
    ie.install("nemotron", tmp_path)
    out = capsys.readouterr().out
    assert get_models.NEMOTRON_LICENSE[0] in out and get_models.NEMOTRON_LICENSE[1] in out
    assert out.index("сеть:") < out.index(get_models.NEMOTRON_LICENSE[0])


# ---- Группа процессов (№622 B2) ---------------------------------------------


def test_the_process_group_changes_only_on_the_app_signal(monkeypatch):
    calls = []
    monkeypatch.setattr(ie.os, "setpgid", lambda *a: calls.append(a))
    # не лидер группы: иначе проверка «уже лидер» увела бы вызов setpgid
    monkeypatch.setattr(ie.os, "getpgrp", lambda: 0)
    assert ie.enter_process_group({}) is False
    assert calls == [], "группа сменилась без признака от приложения — Ctrl-C не дойдёт"
    assert ie.enter_process_group({ie.NEW_PGROUP_ENV: "1"}) is True
    assert calls == [(0, 0)]


def test_an_already_group_leader_is_not_touched(monkeypatch):
    """Лидер сессии всегда и лидер группы: `setpgid(0, 0)` на нём бросил бы EPERM."""
    calls = []
    monkeypatch.setattr(ie.os, "setpgid", lambda *a: calls.append(a))
    monkeypatch.setattr(ie.os, "getpgrp", lambda: os.getpid())
    assert ie.enter_process_group({ie.NEW_PGROUP_ENV: "1"}) is True
    assert calls == []


def test_a_failed_setpgid_is_a_refusal(monkeypatch):
    monkeypatch.setattr(ie.os, "getpgrp", lambda: 0)

    def deny(*_a):
        raise OSError("EPERM")
    monkeypatch.setattr(ie.os, "setpgid", deny)
    with pytest.raises(ie.Refused, match="лидером группы"):
        ie.enter_process_group({ie.NEW_PGROUP_ENV: "1"})


_ENTER_DRIVER = textwrap.dedent(f"""
    import os, sys
    sys.path[:0] = [{str(ROOT / "scripts")!r}, {str(ROOT / "src")!r}]
    import install_engine as ie
    print(ie.enter_process_group())
    print(os.getpgrp(), os.getpid())
""")


def _run_enter_driver(*, new_session=False, with_var=True):
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    if with_var:
        env[ie.NEW_PGROUP_ENV] = "1"
    return subprocess.run([sys.executable, "-c", _ENTER_DRIVER], capture_output=True, text=True,
                          timeout=60, env=env, start_new_session=new_session)


def test_a_child_with_the_variable_gets_its_own_group():
    out = _run_enter_driver()
    assert out.returncode == 0, out.stderr
    words = out.stdout.split()
    assert words[0] == "True"
    pgrp, pid = int(words[1]), int(words[2])
    assert pgrp == pid and pgrp != os.getpgrp()


def test_a_session_leader_with_the_variable_does_not_fail():
    """Ребёнок — лидер сессии (и группы): `setpgid` на нём дал бы EPERM, а не 0 и «True»."""
    out = _run_enter_driver(new_session=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split()[0] == "True"


def test_without_the_variable_the_group_stays_the_parents():
    out = _run_enter_driver(with_var=False)
    assert out.returncode == 0, out.stderr
    words = out.stdout.split()
    assert words[0] == "False"
    assert int(words[1]) == os.getpgrp()


def test_check_enters_the_process_group_but_plan_does_not(tmp_path, monkeypatch):
    """`--check` зовёт `spec.probe`, а та запускает интерпретатор движка дочерним
    процессом: при признаке приложения он обязан войти в группу, чтобы SIGKILL
    группе погасил и пробу. `--plan` ничего не запускает — группу не трогает
    (№622 B2, часть 1)."""
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)
    monkeypatch.setenv(ie.NEW_PGROUP_ENV, "1")
    monkeypatch.setattr(ie.os, "getpgrp", lambda: 0)   # не лидер группы
    calls = []
    monkeypatch.setattr(ie.os, "setpgid", lambda *a: calls.append(a))

    # окружения нет — `check` отдаёт код 1, но группу уже сменил первой строкой
    assert ie.main(["nemotron", "--check"]) == 1
    assert calls == [(0, 0)], "--check запускает пробу дочерним процессом и обязан войти в группу"

    calls.clear()
    assert ie.main(["nemotron", "--plan"]) == 0
    assert calls == [], "--plan обязан выдать одну строку JSON, не меняя группу"


def test_a_process_group_refusal_in_check_is_code_one(tmp_path, monkeypatch, capsys):
    """В `--check` ничего не ставилось: отказ группы — это «проверка не выполнена»
    кодом 1, а не «не поставлено» (№622 B2, часть 1, правка по проверке p4)."""
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)
    monkeypatch.setattr(ie, "enter_process_group", _raise(ie.Refused("группа не далась")))
    assert ie.main(["nemotron", "--check"]) == 1
    assert capsys.readouterr().err == "проверка не выполнена: группа не далась\n"


def test_a_process_group_refusal_in_install_is_code_one(tmp_path, monkeypatch, capsys):
    """Тот же отказ группы в установке остаётся «не поставлено» кодом 1: слово
    отказа задаёт режим, и установка по-прежнему ставит (№622 B2, часть 1)."""
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)
    monkeypatch.setattr(ie, "enter_process_group", _raise(ie.Refused("группа не далась")))
    assert ie.main(["nemotron"]) == 1
    assert capsys.readouterr().err == "не поставлено: группа не далась\n"


def test_a_loader_exit_in_check_says_the_check_failed(tmp_path, monkeypatch, capsys):
    """`SystemExit` с текстом в `--check` — «проверка не выполнена: <текст>» кодом 1:
    слово отказа то же, что у `Refused`, и тоже выбирается режимом (№622 B2, часть 1)."""
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)
    monkeypatch.setattr(ie, "check", _raise(SystemExit("проба не запустилась")))
    assert ie.main(["nemotron", "--check"]) == 1
    assert capsys.readouterr().err == "проверка не выполнена: проба не запустилась\n"


# ---- --plan: одна строка JSON без сети (№622 B2) -----------------------------


def test_plan_is_one_json_line_even_when_the_machine_is_refused(tmp_path, monkeypatch, capsys):
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "check_machine", _raise(ie.Refused("движок только на Apple Silicon")))
    assert ie.main(["nemotron", "--plan"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, (lines, "отказ машины обязан не ломать JSON")
    payload = json.loads(lines[0])
    assert payload["machine"] == {"ok": False, "reason": "движок только на Apple Silicon"}
    assert len(payload["network"]) == len(ie.NETWORK) >= 4
    seg_host = ie._net_host(get_models.SEGMENTATION[get_models.SEG_DEFAULT].url)
    assert any(line.split(" — ", 1)[0] == seg_host for line in payload["network"]), "сегментация названа"
    assert payload["sizes_mb"]["environment"] > 0 and payload["sizes_mb"]["weights"] > 0
    assert payload["sizes_mb"]["voice_set"] > 0
    assert payload["license"]["name"] and payload["license"]["url"].startswith("https://")
    assert payload["engine"]["backend"] in ("sherpa", "nemotron")
    # контракт кнопки (№622 ч. 2): место, память и одно решение — в той же строке
    assert set(payload["disk"]) == {"free_mb", "reclaimable_mb", "need_mb", "ok", "reason"}
    assert set(payload["memory"]) == {"total_mb", "warn", "reason"}
    assert payload["offer"]["install"] == {"allowed": False, "reason": "движок только на Apple Silicon"}
    assert set(payload["offer"]) == {"state", "reason", "install", "enable", "disable", "warnings"}


def _user_config(root, text):
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "config.yaml").write_text(text, encoding="utf-8")


def test_plan_survives_a_broken_user_config(tmp_path, monkeypatch, capsys):
    """Битый YAML пользовательского конфига: не трасса, а поле `error` в единственной строке."""
    _main_root(tmp_path, monkeypatch)
    _user_config(tmp_path, "sufler: [битый\n")
    assert ie.main(["nemotron", "--plan"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["engine"]["error"].startswith("конфиг не прочитан")
    assert payload["machine"]["ok"] in (True, False)


def test_plan_treats_a_non_dict_sufler_as_empty(tmp_path, monkeypatch, capsys):
    """`sufler: "текст"` читается как пустой словарь — `--plan` не падает на `.get`."""
    _main_root(tmp_path, monkeypatch)
    _user_config(tmp_path, 'sufler: "текст"\n')
    assert ie.main(["nemotron", "--plan"]) == 0
    payload = json.loads(capsys.readouterr().out.splitlines()[0])
    assert payload["engine"]["backend"] == "sherpa"


def test_plan_treats_a_config_list_as_empty(tmp_path, monkeypatch, capsys):
    """Конфиг-список (не словарь) тоже читается как пустой."""
    _main_root(tmp_path, monkeypatch)
    _user_config(tmp_path, "- раз\n- два\n")
    assert ie.main(["nemotron", "--plan"]) == 0
    payload = json.loads(capsys.readouterr().out.splitlines()[0])
    assert "error" not in payload["engine"] and payload["engine"]["backend"] == "sherpa"


def test_plan_reports_an_unreadable_lock_in_one_line(tmp_path, monkeypatch, capsys):
    """Лок без прав на чтение — причина в `machine`, а не исключение мимо JSON."""
    if os.geteuid() == 0:
        pytest.skip("root читает любой файл")
    _main_root(tmp_path, monkeypatch)
    events = []
    _, spec = _spec(tmp_path, events)
    lock = tmp_path / "read-protected.lock"
    lock.write_text(LOCK_HEAD, encoding="utf-8")
    lock.chmod(0)
    monkeypatch.setitem(ie.ENGINES, "nemotron", dataclasses.replace(spec, lock=lock))
    try:
        assert ie.main(["nemotron", "--plan"]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert len(lines) == 1
        payload = json.loads(lines[0])
        assert payload["machine"]["ok"] is False and payload["machine"]["reason"]
    finally:
        lock.chmod(0o600)


def test_plan_turns_an_engine_state_crash_into_one_line(tmp_path, monkeypatch, capsys):
    """Последний рубеж вокруг `--plan`: непредвиденное исключение — одна строка и код 1."""
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie.diarize_nemotron, "engine_state", _raise(RuntimeError("бум")))
    assert ie.main(["nemotron", "--plan"]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0]) == {"error": "RuntimeError: бум"}


_CFG_BYTES = b'{"model_type": "nemotron_diarization", "num_speakers": 8}'
# веса не меньше MIN_WEIGHTS_BYTES: каталог обязан быть годен и по форме, иначе
# тест «сумма не та» не отличал бы проверку суммы от проверки структуры
_MODEL_BYTES = b"\0" * nem.MIN_WEIGHTS_BYTES


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _nemotron_table(monkeypatch, config_sha: str, model_sha: str) -> None:
    """Таблица весов с заданными суммами: тест решает, что «на месте» по сумме.

    `nemotron_missing` читает таблицу модуля на каждом вызове, поэтому подмена
    видна и плану, и `fetch_nemotron`."""
    monkeypatch.setattr(get_models, "NEMOTRON_FILES", (
        ("config.json", "https://example.test/config.json", 1, config_sha),
        ("model.safetensors", "https://example.test/model.safetensors", 190, model_sha),
    ))


def _write_weights(weights: pathlib.Path, *names: str) -> None:
    """Записать файлы весов с содержимым, суммы которого кладёт `_nemotron_table`."""
    weights.mkdir(parents=True, exist_ok=True)
    for name in names:
        (weights / name).write_bytes(_CFG_BYTES if name == "config.json" else _MODEL_BYTES)


def test_plan_sizes_count_only_what_is_missing(tmp_path, monkeypatch, capsys):
    """Размеры в `--plan` — по машине: что уже стоит, в загрузку не идёт, но
    окружение — всегда полный размер: установка пересобирает его всегда
    (`copy_interpreter` и `pip_install` без проверки «уже стоит»), и ноль обещал
    бы кнопке 0 МБ, а установка снова тянула бы ~600 МБ (№622 B2, часть 1)."""
    _main_root(tmp_path, monkeypatch)
    assert ie.main(["nemotron", "--plan"]) == 0
    empty = json.loads(capsys.readouterr().out)["sizes_mb"]
    assert empty == {
        "environment": ie.ENVIRONMENT_MB,
        "weights": sum(size for _n, _u, size, _s in get_models.NEMOTRON_FILES),
        "voice_set": (get_models.MODELS[get_models.DEFAULT].size_mb
                      + get_models.SEGMENTATION[get_models.SEG_DEFAULT].size_mb),
    }
    # набор голосов и веса на месте с верными суммами — они дают 0; окружение же
    # всегда полное
    for dest, min_bytes in ((get_models.diar_target(tmp_path), get_models.MIN_BYTES),
                            (get_models.seg_target(tmp_path), get_models.SEG_MIN_BYTES)):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(get_models.ONNX_MAGIC + b"\0" * min_bytes)
    _write_weights(nem.model_dir(tmp_path), "config.json", "model.safetensors")
    _nemotron_table(monkeypatch, _sha(_CFG_BYTES), _sha(_MODEL_BYTES))
    nem.engine_python(tmp_path).parent.mkdir(parents=True)
    nem.engine_python(tmp_path).write_text("#", encoding="utf-8")
    assert ie.main(["nemotron", "--plan"]) == 0
    present = json.loads(capsys.readouterr().out)["sizes_mb"]
    assert present == {"environment": ie.ENVIRONMENT_MB, "weights": 0, "voice_set": 0}


def test_plan_keeps_the_environment_full_when_it_is_in_place(tmp_path, monkeypatch, capsys):
    """Интерпретатор окружения на месте — `environment` всё равно полный размер:
    проверки «уже стоит», которой 0 означал бы «качать нечего», у установки нет
    (№622 B2, часть 1)."""
    _main_root(tmp_path, monkeypatch)
    nem.engine_python(tmp_path).parent.mkdir(parents=True)
    nem.engine_python(tmp_path).write_text("#", encoding="utf-8")
    assert ie.main(["nemotron", "--plan"]) == 0
    assert json.loads(capsys.readouterr().out)["sizes_mb"]["environment"] == ie.ENVIRONMENT_MB


def test_plan_weighs_the_weights_by_digest_not_by_catalog_shape(tmp_path, monkeypatch, capsys):
    """Структура каталога верна, но сумма `model.safetensors` не та: план считает
    его размер, а `fetch_nemotron` его качает. `check_model_dir` смотрит только
    форму и пропустила бы битый файл — тогда план обещал бы 0, а установка
    тянула 190 МБ (№622 B2, часть 1)."""
    _main_root(tmp_path, monkeypatch)
    weights = nem.model_dir(tmp_path)
    _write_weights(weights, "config.json", "model.safetensors")
    _nemotron_table(monkeypatch, _sha(_CFG_BYTES), _sha(b"other weights"))

    assert ie.main(["nemotron", "--plan"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["sizes_mb"]["weights"] == 190, "битая сумма — файл идёт в план"

    fetched = []
    monkeypatch.setattr(get_models, "download",
                        lambda url, dest, size, **kw: fetched.append(pathlib.Path(dest).name))
    get_models.fetch_nemotron(weights)
    assert fetched == ["model.safetensors"], "качаем ровно то, что план посчитал"


def test_plan_weights_are_zero_and_fetch_downloads_nothing_when_digests_match(tmp_path, monkeypatch, capsys):
    """Оба файла с верной суммой: план 0, `fetch_nemotron` не качает ничего."""
    _main_root(tmp_path, monkeypatch)
    weights = nem.model_dir(tmp_path)
    _write_weights(weights, "config.json", "model.safetensors")
    _nemotron_table(monkeypatch, _sha(_CFG_BYTES), _sha(_MODEL_BYTES))

    assert ie.main(["nemotron", "--plan"]) == 0
    assert json.loads(capsys.readouterr().out)["sizes_mb"]["weights"] == 0

    monkeypatch.setattr(get_models, "download", lambda *a, **k: pytest.fail("качать нечего"))
    get_models.fetch_nemotron(weights)


def test_plan_counts_only_a_missing_config(tmp_path, monkeypatch, capsys):
    """Нет только `config.json` — в план идёт его размер (1 МБ)."""
    _main_root(tmp_path, monkeypatch)
    weights = nem.model_dir(tmp_path)
    _write_weights(weights, "model.safetensors")
    _nemotron_table(monkeypatch, _sha(_CFG_BYTES), _sha(_MODEL_BYTES))

    assert ie.main(["nemotron", "--plan"]) == 0
    assert json.loads(capsys.readouterr().out)["sizes_mb"]["weights"] == 1


def test_plan_survives_a_directory_where_a_voice_model_should_be(tmp_path, monkeypatch, capsys):
    """Каталог на месте `embedding.onnx`: проверка набора голосов отдаёт причину,
    а не `IsADirectoryError`, и `--plan` печатает полный план с ненулевым
    `voice_set` и кодом 0, а не `{"error": …}` (№622 B2, часть 1)."""
    _main_root(tmp_path, monkeypatch)
    get_models.diar_target(tmp_path).mkdir(parents=True)   # каталог, а не файл
    assert ie.main(["nemotron", "--plan"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, (lines, "нечитаемая модель не смеет ломать строку JSON")
    payload = json.loads(lines[0])
    assert payload["sizes_mb"]["voice_set"] > 0


def test_every_host_the_install_downloads_is_named_in_the_block_and_plan(tmp_path, monkeypatch, capsys):
    """Хосты скачанных адресов входят и в печатный блок «сеть:», и в `network` у --plan:
    список — из адресов самого пути установки, а не из ручных строк."""
    urls = []

    def download(url, dest, size, **kw):
        urls.append(url)
        dest = pathlib.Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")

    monkeypatch.setattr(ie.get_models, "download", download)
    monkeypatch.setattr(ie.get_models, "check", lambda dest, min_bytes=None: "нет")
    events = []
    copy, spec = _spec(tmp_path, events)
    spec = ie.EngineSpec(**{**spec.__dict__, "fetch_weights": lambda dest:
                            download(get_models.NEMOTRON.url, dest / "model.safetensors", 190)})
    monkeypatch.setitem(ie.ENGINES, "nemotron", spec)
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)
    monkeypatch.setattr(ie, "copy_interpreter", copy)
    monkeypatch.setattr(ie, "pip_install", lambda python, lock: None)
    _main_root(tmp_path, monkeypatch)

    assert ie.main(["nemotron"]) == 0
    install_out = capsys.readouterr().out
    hosts = {urllib.parse.urlsplit(u).hostname for u in urls}
    assert hosts == {"huggingface.co", "github.com"}, urls
    for host in hosts:
        assert any(host in line for line in install_out.splitlines()), (host, install_out)

    assert ie.main(["nemotron", "--plan"]) == 0
    payload = json.loads(capsys.readouterr().out.splitlines()[-1])
    network = "\n".join(payload["network"])
    for host in hosts:
        assert host in network, (host, network)


def test_plan_does_not_enter_a_process_group(tmp_path, monkeypatch, capsys):
    """`--plan` ничего не запускает: отказ `setpgid` при признаке приложения не
    смеет превращать план в «не поставлено» с пустым stdout — контракт «ровно одна
    строка JSON» (№622 B2, часть 1)."""
    monkeypatch.setattr(ie, "harden_umask", lambda: None)
    monkeypatch.setattr(ie, "name_data_root_or_exit", lambda _file: tmp_path)
    monkeypatch.setenv(ie.NEW_PGROUP_ENV, "1")
    # не лидер группы: иначе проверка «уже лидер» увела бы вызов setpgid
    monkeypatch.setattr(ie.os, "getpgrp", lambda: os.getpid() + 1)

    def deny(*_a):
        raise OSError("нет прав")
    monkeypatch.setattr(ie.os, "setpgid", deny)
    assert ie.main(["nemotron", "--plan"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, (lines, "отказ setpgid не смеет ломать единственную строку JSON")
    assert json.loads(lines[0])["machine"]


# ---- Откат замены на любом исключении (№622 B2) ------------------------------


def test_a_signal_between_the_renames_brings_the_old_env_back(tmp_path, monkeypatch):
    """Откат — на любом исключении, а не только OSError: Ctrl-C между двумя
    переименованиями иначе оставил бы окружение в `.old`, а `home` пустым."""
    home = tmp_path / "engines" / "nemotron"
    home.mkdir(parents=True)
    (home / "old").write_text("", encoding="utf-8")
    new = tmp_path / "engines" / ".nemotron.new-1"
    new.mkdir()
    (new / "new").write_text("", encoding="utf-8")
    real, calls = os.rename, []

    def rename(src, dst):
        calls.append(pathlib.Path(dst).name)
        if len(calls) == 2:
            raise KeyboardInterrupt()
        real(src, dst)
    monkeypatch.setattr(ie.os, "rename", rename)
    with pytest.raises(KeyboardInterrupt):
        ie.swap_in(new, home)
    assert [p.name for p in home.iterdir()] == ["old"]


# ---- Точка фиксации замены окружения (№622 B2, часть 1) ---------------------


def _old_home(tmp_path):
    """Каталог окружения с прежним содержимым — для установки поверх него."""
    home = nem.engine_dir(tmp_path)
    home.mkdir(parents=True)
    (home / "прежнее").write_text("", encoding="utf-8")
    return home


def test_a_cancel_after_the_first_rename_finishes_the_swap(tmp_path, monkeypatch, capsys):
    """Отмена сразу после настоящего первого переименования откладывается маской и
    приходит уже после фиксации: замена доходит до конца, код 0, `.old-*` не остаётся."""
    home = _old_home(tmp_path)
    _mocked_steps(tmp_path, monkeypatch, [])
    _main_root(tmp_path, monkeypatch)
    real, calls = os.rename, []

    def rename(src, dst):
        real(src, dst)
        calls.append(pathlib.Path(dst).name)
        if len(calls) == 1:
            signal.raise_signal(signal.SIGTERM)
    monkeypatch.setattr(ie.os, "rename", rename)
    assert ie.main(["nemotron"]) == 0
    assert sorted(p.name for p in home.iterdir()) == ["python"]
    assert not list(home.parent.glob(".nemotron.old-*"))
    assert "отменено" not in capsys.readouterr().err


def test_a_cancel_during_the_old_env_cleanup_still_finishes_with_ready(tmp_path, monkeypatch, capsys):
    """Отмена во время уборки прежнего окружения, когда замена уже удалась: движок
    поставлен, уборка доходит до конца — код 0 и «готово», а не 13."""
    home = _old_home(tmp_path)
    _mocked_steps(tmp_path, monkeypatch, [])
    _main_root(tmp_path, monkeypatch)
    real = shutil.rmtree

    def rmtree(path, ignore_errors=False, **kw):
        if ".old-" in pathlib.Path(path).name:
            signal.raise_signal(signal.SIGTERM)
        real(path, ignore_errors=ignore_errors, **kw)
    monkeypatch.setattr(ie.shutil, "rmtree", rmtree)
    assert ie.main(["nemotron"]) == 0
    assert sorted(p.name for p in home.iterdir()) == ["python"]
    out = capsys.readouterr()
    assert "готово" in out.out
    assert "после замены" in out.err


def test_a_cancel_after_the_commit_leaves_the_key_to_the_caller(tmp_path, monkeypatch, capsys):
    """Отмена после фиксации — код 0 (контракт `EXIT_INSTALL_CANCELLED`): установщик
    ключ движка не пишет, и `--plan` после такого прогона при `sherpa` показывает
    «поставлен, не включён». Решение о ключе — за вызывающим, который сам просил
    отмену (№622 ч. 2, правка 4).

    `ready_engine` — потому что подменённая копия оставляет неисполняемый `"#"`, а
    веса — только событие: без неё план честно сказал бы `broken`."""
    _old_home(tmp_path)
    _mocked_steps(tmp_path, monkeypatch, [])
    _main_root(tmp_path, monkeypatch)
    real = shutil.rmtree

    def rmtree(path, ignore_errors=False, **kw):
        if ".old-" in pathlib.Path(path).name:
            signal.raise_signal(signal.SIGTERM)
        real(path, ignore_errors=ignore_errors, **kw)
    monkeypatch.setattr(ie.shutil, "rmtree", rmtree)
    assert ie.main(["nemotron"]) == 0
    assert "после замены" in capsys.readouterr().err
    monkeypatch.setattr(ie.shutil, "rmtree", real)
    ready_engine(tmp_path)
    _user_config(tmp_path, "sufler:\n  diarize_backend: sherpa\n")
    assert ie.main(["nemotron", "--plan"]) == 0
    offer = json.loads(capsys.readouterr().out)["offer"]
    assert offer["state"] == "ready_off"
    assert offer["enable"] == {"allowed": True, "reason": ""}


def test_a_cancel_at_the_pip_step_keeps_the_old_env(tmp_path, monkeypatch, capsys):
    """Отмена до фиксации: прежнее окружение цело, временного каталога нет, код 13."""
    home = _old_home(tmp_path)
    _mocked_steps(tmp_path, monkeypatch, [])
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "pip_install", lambda python, lock: signal.raise_signal(signal.SIGTERM))
    assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_CANCELLED
    assert [p.name for p in home.iterdir()] == ["прежнее"]
    assert sorted(p.name for p in home.parent.iterdir()) == [".nemotron.install.lock", "nemotron"]
    assert "отменено:" in capsys.readouterr().err


class TestTheCommitFlagIsResetByMain:
    """Без autouse-фикстуры сброса: проверяем именно то, что `main` сбрасывает
    признак фиксации сам — иначе второй `main` в том же процессе унаследовал бы
    «замена зафиксирована» и не бросил бы отмену (№622 B2, часть 1)."""

    @pytest.fixture
    def _reset_swap_flag(self):
        # Та же фикстура модуля, выключенная для этого класса: сброс обязан
        # случиться внутри `main`, а не в обвязке теста.
        yield

    def test_two_mains_in_one_process_do_not_inherit_the_commit(self, tmp_path, monkeypatch, capsys):
        home = _old_home(tmp_path)
        _mocked_steps(tmp_path, monkeypatch, [])
        _main_root(tmp_path, monkeypatch)
        real_restore = ie.restore_signals
        seen: list[bool] = []

        def restore(previous):
            seen.append(ie._SWAP_COMMITTED)
            real_restore(previous)
        monkeypatch.setattr(ie, "restore_signals", restore)

        # первый проход: замена доходит до фиксации и `main` обязан сбросить признак
        assert ie.main(["nemotron"]) == 0
        assert seen == [True], "признак сбрасывают уже после возврата обработчиков"
        assert ie._SWAP_COMMITTED is False

        # второй проход в том же процессе: отмена ДО замены обязана броситься
        monkeypatch.setattr(ie, "pip_install",
                            lambda python, lock: signal.raise_signal(signal.SIGTERM))
        assert ie.main(["nemotron"]) == ie.EXIT_INSTALL_CANCELLED
        assert [p.name for p in home.iterdir()] == ["python"], "прежнее окружение цело"
        assert "отменено:" in capsys.readouterr().err

    def test_the_reset_survives_a_raising_restore_signals(self, tmp_path, monkeypatch):
        """`restore_signals`, бросающий исключение, не оставляет признак фиксации
        взведённым: сброс стоит в `finally` вокруг возврата обработчиков, а не
        следом за ним (№622 B2, часть 1).

        Прежние обработчики возвращаем руками: подменённый `restore_signals` их
        не вернёт, и `_cancel` остался бы на SIGTERM/SIGHUP/SIGINT до конца
        процесса pytest — Ctrl-C в любом следующем тесте уронил бы его
        `InstallCancelled` (№622 B2, часть 1, правка по проверке p4)."""
        ie._SWAP_COMMITTED = False   # чистый процесс, как у второго запуска main
        _old_home(tmp_path)
        _mocked_steps(tmp_path, monkeypatch, [])
        _main_root(tmp_path, monkeypatch)
        previous = {s: signal.getsignal(s) for s in ie.CANCEL_SIGNALS}

        def boom(restored):
            raise RuntimeError("обработчики не вернулись")
        monkeypatch.setattr(ie, "restore_signals", boom)

        try:
            with pytest.raises(RuntimeError, match="обработчики"):
                ie.main(["nemotron"])
            assert ie._SWAP_COMMITTED is False
        finally:
            for s, handler in previous.items():
                signal.signal(s, handler)


# ---- Гейт диска установки (№622 ч. 2, правка 1) -------------------------------

_MIB = 1024 * 1024


def _free(mb):
    """Подмена `ie.free_bytes`: «свободно `mb` МБ» и путь, о котором спросили."""
    asked = []

    def free_bytes(path):
        asked.append(pathlib.Path(path))
        return mb * _MIB
    return free_bytes, asked


def _sparse(path: pathlib.Path, mb: int) -> pathlib.Path:
    """Файл нужного размера без записи сотен МБ — разреженный, через `truncate`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.truncate(mb * _MIB)
    return path


_EMPTY_SIZES = {"environment": 687, "weights": 191, "voice_set": 47}
_READY_SIZES = {"environment": 687, "weights": 0, "voice_set": 0}


def test_plan_sizes_on_an_empty_root_are_pinned(tmp_path, monkeypatch, capsys):
    """Пин чисел, от которых считается гейт: окружение 687, веса 191 (1 + 190), набор 47."""
    _main_root(tmp_path, monkeypatch)
    assert ie.main(["nemotron", "--plan"]) == 0
    assert json.loads(capsys.readouterr().out)["sizes_mb"] == _EMPTY_SIZES


def test_disk_need_counts_a_full_reinstall_without_the_old_env(tmp_path, monkeypatch):
    """Нужно = новая копия окружения + колёса pip + недостающие веса и набор. Прежнее
    окружение не считается: оно уже занимает место, а не просит свободного."""
    free, _ = _free(10_000)
    monkeypatch.setattr(ie, "free_bytes", free)
    first = ie.disk_need(tmp_path, _EMPTY_SIZES)
    assert first["need_mb"] == 2 * ie.ENVIRONMENT_MB + _EMPTY_SIZES["weights"] + _EMPTY_SIZES["voice_set"] == 1612
    _old_home(tmp_path)
    again = ie.disk_need(tmp_path, _READY_SIZES)
    assert again["need_mb"] == 1374
    assert again == {"free_mb": 10_000, "reclaimable_mb": 0, "need_mb": 1374, "ok": True, "reason": ""}


def test_disk_need_refuses_a_tight_volume_with_both_numbers(tmp_path, monkeypatch):
    free, _ = _free(1000)
    monkeypatch.setattr(ie, "free_bytes", free)
    disk = ie.disk_need(tmp_path, _READY_SIZES)
    assert disk["ok"] is False and disk["free_mb"] == 1000
    assert "1000 МБ" in disk["reason"] and "1374 МБ" in disk["reason"]


def test_leftovers_that_sweep_removes_count_as_free(tmp_path, monkeypatch):
    """`.new-*` после SIGKILL по сроку — ~687 МБ мусора; убирает его `sweep` установки,
    и гейт `--plan` считает его освобождаемым, а не держит кнопку закрытой."""
    free, _ = _free(1100)
    monkeypatch.setattr(ie, "free_bytes", free)
    home = nem.engine_dir(tmp_path)
    _sparse(home.with_name(".nemotron.new-123") / "python" / "lib.so", 300)
    disk = ie.disk_need(tmp_path, _READY_SIZES)
    assert disk["reclaimable_mb"] == 300
    assert disk == {"free_mb": 1100, "reclaimable_mb": 300, "need_mb": 1374, "ok": True, "reason": ""}


def test_an_old_env_counts_only_when_sweep_would_remove_it(tmp_path, monkeypatch):
    """`.old-*` при пустом месте `home` `sweep` не удаляет, а возвращает на место —
    тогда оно не освобождаемое."""
    home = nem.engine_dir(tmp_path)
    _sparse(home.with_name(".nemotron.old-5") / "f", 100)
    assert ie.reclaimable_mb(home) == 0
    home.mkdir()
    assert ie.reclaimable_mb(home) == 100


def test_an_unmeasured_volume_keeps_the_gate_open(tmp_path, monkeypatch):
    monkeypatch.setattr(ie, "free_bytes", _raise(OSError("statfs: нет")))
    disk = ie.disk_need(tmp_path, _READY_SIZES)
    assert disk["free_mb"] is None and disk["ok"] is True
    assert disk["reason"].startswith("свободное место не измерено")


def test_the_gate_measures_from_the_nearest_existing_ancestor(tmp_path, monkeypatch):
    """Корень без `engines/`: мера зовётся от существующего предка, `FileNotFoundError`
    настоящей `free_bytes` не всплывает."""
    import charoite_paths
    asked = []

    def real(path):
        asked.append(pathlib.Path(path))
        return charoite_paths.free_bytes(path)
    monkeypatch.setattr(ie, "free_bytes", real)
    root = tmp_path / "ещё" / "нет"
    disk = ie.disk_need(root, _READY_SIZES)
    assert isinstance(disk["free_mb"], int) and not disk["reason"].startswith("свободное место не измерено")
    assert asked == [tmp_path]


def test_install_refuses_a_tight_disk_before_writing_anything(tmp_path, monkeypatch, capsys):
    """Отказ по диску — код 1 до записи окружения, весов и набора голосов: на свежем
    корне есть только каталог `engines/` с замком."""
    events = []
    _mocked_steps(tmp_path, monkeypatch, events)
    monkeypatch.setattr(ie, "ensure_voice_set", lambda root: events.append("voice"))
    _main_root(tmp_path, monkeypatch)
    free, _ = _free(1000)
    monkeypatch.setattr(ie, "free_bytes", free)
    assert ie.main(["nemotron"]) == 1
    err = capsys.readouterr().err
    assert err.startswith("не поставлено:") and "свободно 1000 МБ" in err and "1612 МБ" in err
    assert sorted(p.name for p in nem.engine_dir(tmp_path).parent.iterdir()) == [".nemotron.install.lock"]
    assert not nem.model_dir(tmp_path).exists()
    assert events == []


def test_the_install_gate_runs_after_the_sweep(tmp_path, monkeypatch):
    """Гейт — после `sweep`: остатки уже убраны, считается настоящее свободное место."""
    events = []
    _mocked_steps(tmp_path, monkeypatch, [])
    free, _ = _free(1612)
    monkeypatch.setattr(ie, "free_bytes", free)
    leftover = _sparse(nem.engine_dir(tmp_path).with_name(".nemotron.new-123") / "f", 300).parent
    real_sweep, real_need = ie.sweep, ie.disk_need
    monkeypatch.setattr(ie, "sweep", lambda home: (events.append("sweep"), real_sweep(home))[1])
    monkeypatch.setattr(ie, "disk_need", lambda *a, **k: (events.append("disk"), real_need(*a, **k))[1])
    assert ie.install("nemotron", tmp_path) == 0
    assert events == ["sweep", "disk"]
    assert not leftover.exists()


def test_an_unremovable_leftover_does_not_open_the_install_gate(tmp_path, monkeypatch, capsys):
    """Остаток, который `sweep` не убрал (`rmtree(ignore_errors=True)` молча оставил его),
    место не освободил: гейт `install` его не прибавляет. Свободно 1100 МБ, остаток 600,
    нужно 1612 — с прибавкой гейт открылся бы (1700), без неё — отказ до записи."""
    events = []
    _mocked_steps(tmp_path, monkeypatch, events)
    monkeypatch.setattr(ie, "ensure_voice_set", lambda root: events.append("voice"))
    _main_root(tmp_path, monkeypatch)
    free, _ = _free(1100)
    monkeypatch.setattr(ie, "free_bytes", free)
    leftover = _sparse(nem.engine_dir(tmp_path).with_name(".nemotron.new-1") / "python" / "big", 600)
    monkeypatch.setattr(ie.shutil, "rmtree", lambda *_a, **_k: None)
    assert ie.main(["nemotron"]) == 1
    err = capsys.readouterr().err
    assert "свободно 1100 МБ" in err and "1612 МБ" in err
    assert leftover.exists()
    assert events == []


def test_an_unmeasured_disk_does_not_stop_the_install(tmp_path, monkeypatch, capsys):
    _mocked_steps(tmp_path, monkeypatch, [])
    monkeypatch.setattr(ie, "free_bytes", _raise(OSError("statfs: нет")))
    assert ie.install("nemotron", tmp_path) == 0
    assert "свободное место не измерено" in capsys.readouterr().out


# ---- Память и одно решение `offer` (№622 ч. 2, правки 2–3) ---------------------

_GIB = 1024 * _MIB


def _sysconf(pages, page_size):
    def sysconf(name):
        return {"SC_PHYS_PAGES": pages, "SC_PAGE_SIZE": page_size}[name]
    return sysconf


def test_memory_of_exactly_16_gib_warns(monkeypatch):
    monkeypatch.setattr(ie.os, "sysconf", _sysconf(16 * _GIB // 16384, 16384))
    memory = ie.machine_memory()
    assert memory == {"total_mb": 16384, "warn": True, "reason": ie.MEMORY_REASON}


def test_memory_one_page_above_16_gib_does_not_warn(monkeypatch):
    """Сравнение в байтах: в целых МБ «16 ГиБ + страница» неотличимо от 16 ГиБ."""
    monkeypatch.setattr(ie.os, "sysconf", _sysconf(16 * _GIB // 16384 + 1, 16384))
    memory = ie.machine_memory()
    assert memory == {"total_mb": 16384, "warn": False, "reason": ""}


def test_unknown_memory_warns_and_says_so(monkeypatch):
    monkeypatch.setattr(ie.os, "sysconf", _raise(ValueError("нет SC_PHYS_PAGES")))
    memory = ie.machine_memory()
    assert memory["total_mb"] is None and memory["warn"] is True
    assert memory["reason"].startswith("объём памяти не определён") and ie.MEMORY_REASON in memory["reason"]


_M = {True: {"ok": True, "reason": ""}, False: {"ok": False, "reason": "машина: не Apple Silicon"}}
_D = {True: {"free_mb": 9000, "reclaimable_mb": 0, "need_mb": 1374, "ok": True, "reason": ""},
      False: {"free_mb": 900, "reclaimable_mb": 0, "need_mb": 1374, "ok": False,
              "reason": "на томе с папкой данных свободно 900 МБ, установке нужно 1374 МБ — освободите место"}}
_MEM_OK = {"total_mb": 65536, "warn": False, "reason": ""}
_MEM_LOW = {"total_mb": 16384, "warn": True, "reason": "мало памяти"}
_CONFIG_ERROR = {"error": "конфиг не прочитан: битый YAML"}


def _engine(backend, missing, custom=False, live="off"):
    """`engine` плана, как его отдаёт `engine_state`: только поля, которые читает `offer`."""
    return {"backend": backend, "nemotron_python_set": custom, "ready": missing is None,
            "ready_reason": None if missing is None else f"нет: {missing}", "missing": missing,
            "live_mode": live}


def _why(code, engine):
    """Причина по коду строки таблицы задания — по константам модуля."""
    return {
        "": "",
        "machine": _M[False]["reason"],
        "disk": _D[False]["reason"],
        "ключ": ie.REASON_INSTALL_CUSTOM,
        "неизв.": ie.REASON_INSTALL_UNKNOWN.format(backend=engine.get("backend")),
        "поставлен": ie.REASON_INSTALL_DONE,
        "не sherpa": ie.REASON_ENABLE_NOT_SHERPA,
        "не готов": ie.REASON_ENABLE_NOT_READY,
        "уже sherpa": ie.REASON_DISABLE_SHERPA,
        "error": _CONFIG_ERROR["error"],
    }[code]


_R = "ready"
# n, backend (None — битый конфиг), missing (_R — готов), K, M, D, state, причины install/enable/disable
_TABLE = [
    (1, "sherpa", "environment", False, True, True, "not_installed", "", "не готов", "уже sherpa"),
    (2, "sherpa", "environment", False, False, True, "not_installed", "machine", "не готов", "уже sherpa"),
    (3, "sherpa", "environment", False, True, False, "not_installed", "disk", "не готов", "уже sherpa"),
    (4, "sherpa", "environment", False, False, False, "not_installed", "machine", "не готов", "уже sherpa"),
    (5, "sherpa", "weights", False, True, True, "broken", "", "не готов", "уже sherpa"),
    (6, "sherpa", "interpreter", False, True, True, "broken", "", "не готов", "уже sherpa"),
    (7, "sherpa", _R, False, True, True, "ready_off", "", "", "уже sherpa"),
    (8, "sherpa", _R, False, False, True, "ready_off", "machine", "", "уже sherpa"),
    (9, "nemotron", _R, False, True, True, "enabled", "поставлен", "не sherpa", ""),
    (10, "nemotron", "environment", False, True, True, "enabled_broken", "", "не sherpa", ""),
    (11, "nemotron", "weights", False, True, False, "enabled_broken", "disk", "не sherpa", ""),
    (12, "sherpa", _R, True, True, True, "custom_interpreter", "ключ", "", "уже sherpa"),
    (13, "sherpa", "interpreter", True, True, True, "custom_interpreter", "ключ", "не готов", "уже sherpa"),
    (14, "nemotron", _R, True, True, True, "custom_interpreter", "ключ", "не sherpa", ""),
    (15, "pyannote", "environment", False, True, True, "backend_unknown", "неизв.", "не sherpa", ""),
    (16, "pyannote", _R, False, True, True, "backend_unknown", "неизв.", "не sherpa", ""),
    (17, None, None, False, True, True, "config_error", "error", "error", "error"),
    (18, "sherpa", "weights", True, True, True, "custom_interpreter", "ключ", "не готов", "уже sherpa"),
    (19, "nemotron", "weights", True, True, True, "custom_interpreter", "ключ", "не sherpa", ""),
    (20, "nemotron", "interpreter", False, True, True, "enabled_broken", "", "не sherpa", ""),
    (21, "nemotron", _R, False, False, True, "enabled", "machine", "не sherpa", ""),
    (22, "nemotron", _R, False, True, False, "enabled", "disk", "не sherpa", ""),
    (23, "sherpa", _R, False, True, False, "ready_off", "disk", "", "уже sherpa"),
    (24, "pyannote", _R, True, True, True, "backend_unknown", "ключ", "не sherpa", ""),
    (25, "pyannote", "environment", False, False, True, "backend_unknown", "machine", "не sherpa", ""),
    (26, "pyannote", _R, False, True, False, "backend_unknown", "disk", "не sherpa", ""),
    (27, None, None, False, False, False, "config_error", "error", "error", "error"),
    (28, "sherpa", _R, True, False, True, "custom_interpreter", "machine", "", "уже sherpa"),
    (29, "sherpa", _R, True, True, False, "custom_interpreter", "disk", "", "уже sherpa"),
    (30, "pyannote", "weights", False, True, True, "backend_unknown", "неизв.", "не sherpa", ""),
    (31, "nemotron", "interpreter", True, True, True, "custom_interpreter", "ключ", "не sherpa", ""),
    (32, "", "environment", False, True, True, "backend_unknown", "неизв.", "не sherpa", ""),
]


def _state_reason(state, engine):
    """Причина строки состояния по таблице меток задания."""
    if state == "config_error":
        return engine["error"]
    if state == "backend_unknown":
        return ie.REASON_STATE_UNKNOWN.format(backend=engine["backend"])
    if state == "custom_interpreter":
        return engine["ready_reason"] or ie.REASON_STATE_CUSTOM
    if state in ("enabled", "ready_off"):
        return ie.REASON_READY_BY_LAYOUT
    if state == "not_installed":
        return ""
    return engine["ready_reason"]


@pytest.mark.parametrize("row", _TABLE, ids=lambda r: f"row{r[0]}")
def test_offer_follows_the_decision_table(row):
    n, backend, missing, k, m, d, state, why_install, why_enable, why_disable = row
    engine = dict(_CONFIG_ERROR) if backend is None else _engine(backend, None if missing == _R else missing, k)
    got = ie.offer(_M[m], engine, _D[d], _MEM_OK, _READY_SIZES)
    assert got["state"] == state, n
    assert got["reason"] == _state_reason(state, engine), n
    for action, code in (("install", why_install), ("enable", why_enable), ("disable", why_disable)):
        assert got[action] == {"allowed": code == "", "reason": _why(code, engine)}, (n, action)
    if backend is None:
        assert got["warnings"] == []


@pytest.mark.parametrize("backend", ["nemotron", "sherpa"])
def test_an_outdated_installer_env_offers_reinstall_and_warns(backend):
    """Окружение установщика отстало от версии продукта: у включённого движка установка
    разрешена (не «движок поставлен и включён»), предупреждение `engine_outdated`;
    «Включить» не запрещается — версию судит проба (№758). При заданном ключе поле
    не значит ничего: ключ ведёт свою версию сам."""
    engine = {**_engine(backend, None), "outdated": "mlx-audio 0.5.6: стык проверен на 0.5.9"}
    got = ie.offer(_M[True], engine, _D[True], _MEM_OK, _READY_SIZES)
    assert got["install"] == {"allowed": True, "reason": ""}
    assert "engine_outdated" in got["warnings"]
    assert got["enable"]["allowed"] is (backend == "sherpa")
    fresh = ie.offer(_M[True], {**engine, "outdated": None}, _D[True], _MEM_OK, _READY_SIZES)
    assert "engine_outdated" not in fresh["warnings"]
    assert fresh["install"]["allowed"] is (backend == "sherpa")
    custom = ie.offer(_M[True], {**_engine(backend, None, custom=True), "outdated": "x"}, _D[True], _MEM_OK,
                      _READY_SIZES)
    assert "engine_outdated" not in custom["warnings"]
    assert custom["install"]["reason"] == ie.REASON_INSTALL_CUSTOM


def test_unknown_values_are_named_normalized_and_quoted():
    """Значение ключа в причинах — после приведения и через `!r`: пустое видно как `''`."""
    got = ie.offer(_M[True], _engine("", "environment"), _D[True], _MEM_OK, _READY_SIZES)
    assert "''" in got["reason"] and "''" in got["install"]["reason"]
    got = ie.offer(_M[True], _engine("pyannote", None), _D[True], _MEM_OK, _READY_SIZES)
    assert "'pyannote'" in got["reason"] and "'pyannote'" in got["install"]["reason"]


def _oracle(machine_ok, disk_ok, engine):
    """Независимая реализация правила задания: предикаты, порядок причин, таблица меток.
    Написана заново по тексту задания — не импорт и не копия функций модуля."""
    backend, ready, k, missing = engine["backend"], engine["ready"], engine["nemotron_python_set"], engine["missing"]
    known = backend == "sherpa" or backend == "nemotron"
    install_why = ""
    for failed, why in ((not machine_ok, _M[False]["reason"]), (not disk_ok, _D[False]["reason"]),
                        (k, ie.REASON_INSTALL_CUSTOM),
                        (not known, ie.REASON_INSTALL_UNKNOWN.format(backend=backend)),
                        (ready and backend == "nemotron", ie.REASON_INSTALL_DONE)):
        if failed:
            install_why = why
            break
    if backend != "sherpa":
        enable_why = ie.REASON_ENABLE_NOT_SHERPA
    elif not ready:
        enable_why = ie.REASON_ENABLE_NOT_READY
    else:
        enable_why = ""
    disable_why = ie.REASON_DISABLE_SHERPA if backend == "sherpa" else ""
    if not known:
        state = "backend_unknown"
    elif k:
        state = "custom_interpreter"
    elif backend == "nemotron":
        state = "enabled" if ready else "enabled_broken"
    elif ready:
        state = "ready_off"
    elif missing == "environment":
        state = "not_installed"
    else:
        state = "broken"
    return state, install_why, enable_why, disable_why


def _product():
    for backend in ("sherpa", "nemotron", "pyannote"):
        for missing in (None, "environment", "interpreter", "weights"):
            for k in (False, True):
                # при заданном ключе интерпретатора `engine_interpreter` не отказывает
                # выбором — «окружение не установлено» с ним не бывает
                if k and missing == "environment":
                    continue
                for m in (False, True):
                    for d in (False, True):
                        for warn in (False, True):
                            yield backend, missing, k, m, d, warn


def test_offer_invariants_over_the_whole_product():
    seen = 0
    for backend, missing, k, m, d, warn in _product():
        engine = _engine(backend, missing, k)
        got = ie.offer(_M[m], engine, _D[d], _MEM_LOW if warn else _MEM_OK, _READY_SIZES)
        case = (backend, missing, k, m, d, warn)
        if got["enable"]["allowed"]:
            assert engine["ready"] and backend == "sherpa", case
        if got["install"]["allowed"]:
            assert m and d and not k, case
        for action in ("install", "enable", "disable"):
            assert got[action]["allowed"] == (got[action]["reason"] == ""), (case, action)
        state, install_why, enable_why, disable_why = _oracle(m, d, engine)
        assert (got["state"], got["install"]["reason"], got["enable"]["reason"], got["disable"]["reason"]) \
            == (state, install_why, enable_why, disable_why), case
        assert (got["install"]["allowed"], got["enable"]["allowed"], got["disable"]["allowed"]) \
            == (install_why == "", enable_why == "", disable_why == ""), case
        if warn and backend == "nemotron":
            assert "memory" in got["warnings"], case
        seen += 1
    assert seen == 3 * (4 + 3) * 2 * 2 * 2


@pytest.mark.parametrize("row", [9, 21, 22])
def test_memory_warning_stays_visible_when_the_engine_is_on(row):
    """Строки 9, 21, 22: оба действия ложны, но движок включён — предупреждение видно."""
    _n, backend, _missing, k, m, d, *_ = _TABLE[row - 1]
    got = ie.offer(_M[m], _engine(backend, None, k), _D[d], _MEM_LOW, _READY_SIZES)
    assert not got["install"]["allowed"] and not got["enable"]["allowed"]
    assert got["warnings"] == ["memory"]


def test_memory_warning_follows_the_actions():
    low = ie.offer(_M[True], _engine("sherpa", "environment"), _D[True], _MEM_LOW, _READY_SIZES)
    assert low["warnings"] == ["memory"]
    enable_only = ie.offer(_M[False], _engine("sherpa", None), _D[True], _MEM_LOW, _READY_SIZES)
    assert enable_only["warnings"] == ["memory"]
    assert ie.offer(_M[True], _engine("sherpa", "environment"), _D[True], _MEM_OK, _READY_SIZES)["warnings"] == []
    # ни одно действие недоступно, движок не включён — предупреждать не о чем
    idle = ie.offer(_M[False], _engine("sherpa", "environment"), _D[True], _MEM_LOW, _READY_SIZES)
    assert idle["warnings"] == []


def test_memory_never_changes_a_decision():
    for backend, missing, k, m, d, _warn in _product():
        engine = _engine(backend, missing, k)
        ok = ie.offer(_M[m], engine, _D[d], _MEM_OK, _READY_SIZES)
        low = ie.offer(_M[m], engine, _D[d], _MEM_LOW, _READY_SIZES)
        assert {a: ok[a] for a in ("state", "reason", "install", "enable", "disable")} == \
            {a: low[a] for a in ("state", "reason", "install", "enable", "disable")}


def test_a_missing_voice_set_is_a_warning_only_under_nemotron():
    sizes = {"environment": 687, "weights": 0, "voice_set": 7}
    on = ie.offer(_M[True], _engine("nemotron", None), _D[True], _MEM_LOW, sizes)
    assert on["warnings"] == ["memory", "voice_set_missing"]
    off = ie.offer(_M[True], _engine("sherpa", None), _D[True], _MEM_OK, sizes)
    assert off["warnings"] == []


@pytest.mark.parametrize("live", ["on", "shadow", "сломано"])
@pytest.mark.parametrize("backend", ["sherpa", "nemotron"])
def test_the_live_stream_is_a_warning_and_nothing_else(backend, live):
    """Живой поток включается своим ключом: кнопка им не управляет, решение не меняется."""
    quiet = ie.offer(_M[True], _engine(backend, None, live="off"), _D[True], _MEM_OK, _READY_SIZES)
    loud = ie.offer(_M[True], _engine(backend, None, live=live), _D[True], _MEM_OK, _READY_SIZES)
    assert quiet["warnings"] == [] and loud["warnings"] == ["live_nemotron"]
    assert {a: quiet[a] for a in ("state", "reason", "install", "enable", "disable")} == \
        {a: loud[a] for a in ("state", "reason", "install", "enable", "disable")}


def test_a_broken_config_reads_nothing_but_the_error():
    """Ветка битого конфига: `engine` — только `error`; `KeyError` значил бы лишнее чтение."""
    got = ie.offer(_M[False], dict(_CONFIG_ERROR), _D[False], _MEM_LOW, _EMPTY_SIZES)
    assert got["state"] == "config_error" and got["warnings"] == []


def ready_engine(root: pathlib.Path) -> None:
    """Готовый по раскладке движок без сети и без записи сотен МБ: исполняемый
    интерпретатор, `config.json` с `model_type`, разреженные веса."""
    python = nem.engine_python(root)
    if not python.exists():
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("#", encoding="utf-8")
    python.chmod(0o755)
    weights = nem.model_dir(root)
    weights.mkdir(parents=True, exist_ok=True)
    (weights / "config.json").write_text(json.dumps({"model_type": nem.MODEL_TYPE}), encoding="utf-8")
    with open(weights / "model.safetensors", "wb") as f:
        f.truncate(nem.MIN_WEIGHTS_BYTES)


@pytest.mark.parametrize("value, state, shown", [
    ("Sherpa", "ready_off", None),
    ("off", "ready_off", None),
    ('" NEMOTRON "', "enabled", None),
    ('" PyAnnote "', "backend_unknown", "'pyannote'"),
    ('" "', "backend_unknown", "''"),
    (None, "ready_off", None),
])
def test_plan_offer_sees_the_normalized_key(tmp_path, monkeypatch, capsys, value, state, shown):
    _main_root(tmp_path, monkeypatch)
    monkeypatch.setattr(ie, "check_machine", lambda lock: None)   # причина установки — ключ, не машина
    ready_engine(tmp_path)
    _user_config(tmp_path, "sufler: {}\n" if value is None else f"sufler:\n  diarize_backend: {value}\n")
    assert ie.main(["nemotron", "--plan"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    offer = json.loads(lines[0])["offer"]
    assert offer["state"] == state
    if shown:
        assert shown in offer["reason"] and shown in offer["install"]["reason"]
