"""Регрессионные тесты для Волны 1 комплексного аудита Charoite (№1575)."""
from __future__ import annotations

import json
import os
import pathlib
import queue
import signal
import subprocess
import sys
import time
import types

import numpy as np
import pytest

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "scripts"))

import audio as audio_mod  # noqa: E402
import llm as llm_mod  # noqa: E402
import llm_health  # noqa: E402
import privacy  # noqa: E402


# ---------------------------------------------------------------------------
# 1. AudioHub: неблокирующий дренаж _tick(), Windows prune_stream_files,
#    честный written при сбое до sink.write, откат start(), TapStreamCapture FD
# ---------------------------------------------------------------------------

class _FakeCapture:
    def __init__(self, label: str, *, fail_start: bool = False):
        self.label = label
        self.q: queue.Queue = queue.Queue()
        self.opened_as = ""
        self._fail_start = fail_start

    def start(self):
        if self._fail_start:
            raise RuntimeError(f"cannot open {self.label}")

    def stop(self):
        pass


def _make_hub(tmp_path: pathlib.Path, captures: list[_FakeCapture], *, record: bool = False) -> audio_mod.AudioHub:
    cfg = {
        "audio": {"device": "both", "samplerate": 16000, "chunk_seconds": 3, "overlap_seconds": 0.5,
                  "vad_energy_db": -45, "record": record, "vad_chunking": False},
        "sufler": {"user_name": "Тест"},
    }
    hub = audio_mod.AudioHub(cfg, captures=captures, sources=[c.label for c in captures])
    hub.record_dir = tmp_path / "rec"
    return hub


def test_audio_tick_drains_live_channel_without_blocking_on_dead_neighbor(tmp_path):
    """Мёртвый blackhole не тормозит выборку живого mic на 150 мс за блок (I-2)."""
    bh = _FakeCapture("blackhole")
    mic = _FakeCapture("mic")
    hub = _make_hub(tmp_path, [bh, mic], record=False)
    for _ in range(20):
        mic.q.put(np.zeros(1600, dtype=np.float32))
    t0 = time.monotonic()
    hub._tick()
    elapsed = time.monotonic() - t0
    assert mic.q.empty(), "живой канал должен быть полностью вычитан за один тик"
    assert elapsed < 0.1, f"мёртвый сосед заблокировал _tick на {elapsed:.3f} с"


def test_audio_tick_reports_written_false_when_consume_fails_before_sink_write(tmp_path, monkeypatch):
    """Падение до sink.write не смеет передавать written=True в _note_drop."""
    mic = _FakeCapture("mic")
    hub = _make_hub(tmp_path, [mic], record=True)
    hub._open_sinks()
    try:
        recorded: list[tuple[str, float, bool]] = []
        monkeypatch.setattr(hub, "_note_drop", lambda lbl, sec, written: recorded.append((lbl, sec, written)))
        monkeypatch.setattr(audio_mod, "pcm16", lambda _part: (_ for _ in ()).throw(ValueError("bad pcm")))
        mic.q.put(np.zeros(1600, dtype=np.float32))
        hub._tick()
        assert recorded == [("mic", pytest.approx(0.1), False)]
    finally:
        for fh in list(hub._sinks.values()):
            fh.close()
        hub._sinks.clear()


def test_audio_start_closes_then_unlinks_sinks_when_all_channels_fail(tmp_path, monkeypatch):
    """При отказе всех каналов в AudioHub.start() .pcm сначала закрываются, затем удаляются (важно для Windows)."""
    bh = _FakeCapture("blackhole", fail_start=True)
    mic = _FakeCapture("mic", fail_start=True)
    hub = _make_hub(tmp_path, [bh, mic], record=True)
    events: list[tuple[str, str]] = []
    orig_open_sinks = hub._open_sinks

    def tracked_open_sinks():
        orig_open_sinks()
        for lbl, fh in list(hub._sinks.items()):
            orig_close = fh.close

            def _wrap_close(f=fh, c=orig_close, label=lbl):
                events.append(("close", label))
                return c()

            fh.close = _wrap_close

    orig_unlink = pathlib.Path.unlink

    def tracked_unlink(self, *args, **kwargs):
        if self.suffix == ".pcm":
            events.append(("unlink", self.name))
        return orig_unlink(self, *args, **kwargs)

    monkeypatch.setattr(hub, "_open_sinks", tracked_open_sinks)
    monkeypatch.setattr(pathlib.Path, "unlink", tracked_unlink)
    with pytest.raises(RuntimeError, match="ни один аудиоканал не открылся"):
        hub.start()
    assert hub._running is False
    assert hub._sinks == {}
    rec_dir = tmp_path / "rec"
    assert list(rec_dir.glob("*.pcm")) == []
    close_indices = [i for i, (ev, _) in enumerate(events) if ev == "close"]
    unlink_indices = [i for i, (ev, _) in enumerate(events) if ev == "unlink"]
    assert len(close_indices) == 2 and len(unlink_indices) == 2
    assert all(c < u for c, u in zip(close_indices, unlink_indices))


def test_prune_stream_files_cleans_windows_audio_sessions_and_preserves_alive(tmp_path, monkeypatch):
    """prune_stream_files чистит и data/sck/*/*.raw, и Windows data/audio_sessions/*/*.pcm."""
    monkeypatch.setattr(audio_mod, "_root", lambda: tmp_path)
    data_dir = tmp_path / "data"
    old_win = data_dir / "audio_sessions" / "sess-old"
    old_win.mkdir(parents=True)
    old_sys = old_win / "system.pcm"
    old_mic = old_win / "mic.pcm"
    old_sys.write_bytes(b"\x00" * 32)
    old_mic.write_bytes(b"\x00" * 32)

    live_win = data_dir / "audio_sessions" / "sess-live"
    live_win.mkdir(parents=True)
    live_sys = live_win / "system.pcm"
    live_sys.write_bytes(b"\x00" * 32)

    old_ts = time.time() - 5 * 86400
    for p in (old_sys, old_mic, old_win, live_sys, live_win):
        os.utime(p, (old_ts, old_ts))

    (data_dir / "sck_stream.json").write_text(
        json.dumps({"system": str(live_sys), "pid": os.getpid(), "samplerate": 16000}), encoding="utf-8"
    )
    monkeypatch.setattr(audio_mod, "fresh_sck_manifest", lambda: {"system": str(live_sys)})

    removed = audio_mod.AudioHub.prune_stream_files(data_dir, keep_days=2)
    assert removed == 2
    assert not old_sys.exists() and not old_mic.exists() and not old_win.exists()
    assert live_sys.exists()


def test_tap_stream_capture_closes_fd_when_start_fails(tmp_path, monkeypatch):
    """Если TapStreamCapture.start() падает на _Downsampler, файловый дескриптор закрывается."""
    raw = tmp_path / "stream.raw"
    raw.write_bytes(b"\x00" * 64)
    closed = []
    real_open = pathlib.Path.open

    def tracking_open(self, *args, **kwargs):
        fh = real_open(self, *args, **kwargs)
        orig_close = fh.close

        def _close():
            closed.append(True)
            return orig_close()

        fh.close = _close
        return fh

    monkeypatch.setattr(pathlib.Path, "open", tracking_open)
    cap = audio_mod.TapStreamCapture(
        {"system": str(raw), "samplerate": 8000, "system_bytes": 0, "system_start": 0},
        samplerate=16000, label="blackhole", key="system",
    )
    with pytest.raises(ValueError):
        cap.start()
    assert closed == [True]


# ---------------------------------------------------------------------------
# 2. Privacy: allow_redirects=False везде, cloud_llm_url валидация, APFS case
# ---------------------------------------------------------------------------

def test_privacy_cloud_llm_url_rejects_empty_host_and_non_http_loopback():
    cfg_base = {"sufler": {"cloud_engine": True}, "llm": {"engine": "cloud"}}
    with pytest.raises(privacy.PrivacyRefused):
        privacy.cloud_llm_url({**cfg_base, "llm": {"engine": "cloud", "cloud_base_url": "https:///v1"}})
    with pytest.raises(privacy.PrivacyRefused):
        privacy.cloud_llm_url({**cfg_base, "llm": {"engine": "cloud", "cloud_base_url": "ftp://127.0.0.1:8080"}})
    with pytest.raises(privacy.PrivacyRefused):
        privacy.cloud_llm_url({**cfg_base, "llm": {"engine": "cloud", "cloud_base_url": "file://localhost/etc/passwd"}})
    assert privacy.cloud_llm_url(
        {**cfg_base, "llm": {"engine": "cloud", "cloud_base_url": "https://api.example.com/v1/"}}
    ) == "https://api.example.com/v1"


def test_privacy_scrub_local_paths_case_insensitive_on_darwin(monkeypatch):
    monkeypatch.setattr(privacy.sys, "platform", "darwin")
    scrubbed, count = privacy.scrub_local_paths(
        "файл в /USERS/AliceDemo/notes.md и /users/alicedemo/doc.txt",
        extra={"/Users/AliceDemo": "~"},
    )
    assert count == 2
    assert "alicedemo" not in scrubbed.lower()
    assert "~/notes.md" in scrubbed and "~/doc.txt" in scrubbed


# ---------------------------------------------------------------------------
# 3. LLM & llm_health: :cloud/-cloud запрет везде, summary(ru) busy_wait,
#    non-dict JSON, _restart_mlx command check, sensor_broke reset
# ---------------------------------------------------------------------------

_LOCAL_CFG = {
    "llm": {"engine": "ollama", "base_url": "http://127.0.0.1:11434",
            "model": "qwen3:32b", "small_model": "gemma4:e4b"},
    "sufler": {"language": "ru", "role": "помощник"},
}


@pytest.mark.parametrize("bad_tag", ["qwen3:cloud", "deepseek-v3.1:671b-cloud", "qwen3:local:cloud"])
def test_llm_rejects_cloud_model_tags_on_all_local_paths(bad_tag):
    # Сеть закрыта фикстурой conftest: любой реальный HTTP-вызов упал бы не PrivacyRefused.
    client = llm_mod.LLM(_LOCAL_CFG)
    with pytest.raises(privacy.PrivacyRefused):
        list(client.stream("привет", model=bad_tag))
    with pytest.raises(privacy.PrivacyRefused):
        client.complete("привет", model=bad_tag)
    bad_cfg = {**_LOCAL_CFG, "llm": {**_LOCAL_CFG["llm"], "model": bad_tag}}
    with pytest.raises(privacy.PrivacyRefused):
        list(llm_mod.LLM(bad_cfg).stream_messages([{"role": "user", "content": "hi"}]))
    with pytest.raises(privacy.PrivacyRefused):
        llm_health.probe(bad_cfg)
    with pytest.raises(privacy.PrivacyRefused):
        llm_health.strict_json("http://127.0.0.1:11434", bad_tag)


def test_llm_summary_ru_forwards_busy_wait(monkeypatch):
    seen = {}

    def fake_doc_stream(self, *args, **kwargs):
        seen["busy_wait"] = kwargs.get("busy_wait")
        return iter(["ок"])

    monkeypatch.setattr(llm_mod.LLM, "_doc_stream", fake_doc_stream)
    out = "".join(llm_mod.LLM(_LOCAL_CFG).summary("текст", busy_wait=5.0))
    assert out == "ок"
    assert seen["busy_wait"] == 5.0


def test_llm_checked_body_rejects_non_dict_json():
    client = llm_mod.LLM(_LOCAL_CFG)
    fake_resp = types.SimpleNamespace(status_code=200, text="[]", json=lambda: [])
    with pytest.raises(llm_mod.LLMHTTPError):
        client._checked_body(fake_resp)


def test_llm_health_restart_mlx_refuses_to_kill_foreign_process(monkeypatch):
    killed = []
    logs = []
    cfg = {"llm": {"engine": "mlx-server", "mlx_base_url": "http://127.0.0.1:8080"}}
    monkeypatch.setattr(llm_health, "_spare", lambda *a, **k: False)
    monkeypatch.setattr(llm_health, "_mlx_listener_pid", lambda _url: 42424)
    monkeypatch.setattr(
        llm_health.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout="/usr/bin/node dev-server.js\n", stderr=""),
    )
    monkeypatch.setattr(llm_health.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    ok = llm_health._restart_mlx(cfg, logs.append)
    assert ok is False
    assert killed == []
    assert any("чужим процессом" in m for m in logs)


def test_llm_health_is_mlx_server_pid_requires_server_command(monkeypatch):
    valid_cmds = [
        "/usr/bin/python3 -m mlx_lm.server --port 8080",
        "/opt/homebrew/bin/python3.12 -u -m mlx_lm server --model qwen --port 8080",
        "/Library/Frameworks/Python.framework/Versions/3.12/Resources/Python.app/Contents/MacOS/Python -B -m mlx_lm server --port 8080",
        "python3 -um mlx_lm.server --port 8080",
        "python3 -W ignore -X utf8 -m mlx_lm server --port 8080",
        "/opt/venv/bin/python3 /opt/venv/bin/mlx_lm.server --port 8080",
        "/opt/venv/bin/python3 /opt/venv/bin/mlx_lm server --port 8080",
        "/opt/venv/bin/mlx_lm.server --port 8080",
        "/opt/venv/bin/mlx_lm server --port 8080",
    ]
    for cmd in valid_cmds:
        monkeypatch.setattr(
            llm_health.subprocess, "run",
            lambda *a, _c=cmd, **k: subprocess.CompletedProcess(a[0], 0, stdout=_c + "\n", stderr=""),
        )
        assert llm_health._is_mlx_server_pid(1234) is True, cmd

    foreign_cmds = [
        "python -m http.server --directory mlx_lm.server",
        "python3 -m http.server --directory mlx_lm server",
        "/usr/bin/python3 -c \"print('mlx_lm server')\"",
        "/usr/bin/python3 -uc \"import mlx_lm.server\"",
        "/usr/bin/python3 - mlx_lm.server",
        "/usr/bin/python3 -- -m mlx_lm.server",
        "/usr/bin/python3 /tmp/mlx_lm_helper.py",
        "/usr/bin/python3 /tmp/app.py --target mlx_lm.server",
        "/usr/bin/python3 /tmp/mlx_lm.server.py",
        "/usr/bin/python3 -m mlx_lm generate --model foo",
        "/opt/venv/bin/mlx_lm generate --model foo",
        "/usr/bin/node dev-server.js --name mlx_lm.server",
        "grep mlx_lm.server /var/log/app.log",
        "",
    ]
    for cmd in foreign_cmds:
        monkeypatch.setattr(
            llm_health.subprocess, "run",
            lambda *a, _c=cmd, **k: subprocess.CompletedProcess(a[0], 0, stdout=_c + "\n", stderr=""),
        )
        assert llm_health._is_mlx_server_pid(1234) is False, cmd


def test_llm_health_restart_mlx_rechecks_pid_before_sigkill(monkeypatch, tmp_path):
    """После SIGTERM и паузы принадлежность PID сверяется повторно: при подмене процесса SIGKILL не уходит."""
    cfg = {"llm": {"engine": "mlx-server", "mlx_base_url": "http://127.0.0.1:8080"}}
    monkeypatch.setattr(llm_health, "_root", lambda: tmp_path)
    monkeypatch.setattr(llm_health, "_spare", lambda *a, **k: False)
    monkeypatch.setattr(llm_health, "_mlx_listener_pid", lambda _url: 42424)
    monkeypatch.setattr(llm_health.time, "sleep", lambda _s: None)

    # Сценарий 1: после ожидания на том же PID уже чужой процесс — SIGKILL отменён, Popen не вызван.
    ps_outputs = iter([
        "/usr/bin/python3 -m mlx_lm server --port 8080\n",
        "python -m http.server --directory mlx_lm.server\n",
    ])
    killed: list[tuple[int, int]] = []
    spawned: list[list[str]] = []
    logs: list[str] = []
    monkeypatch.setattr(
        llm_health.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=next(ps_outputs), stderr=""),
    )
    monkeypatch.setattr(llm_health.os, "kill", lambda pid, sig: killed.append((pid, sig)))
    monkeypatch.setattr(llm_health.subprocess, "Popen", lambda cmd, **k: spawned.append(cmd))

    ok = llm_health._restart_mlx(cfg, logs.append)
    assert ok is False
    assert killed == [(42424, signal.SIGTERM), (42424, 0)]
    assert spawned == []
    assert any("SIGKILL отменён" in m for m in logs)

    # Сценарий 2: после ожидания PID по-прежнему mlx_lm server — SIGKILL уходит и поднимается новый сервер.
    ps_outputs_same = iter([
        "/usr/bin/python3 -m mlx_lm server --port 8080\n",
        "/usr/bin/python3 -m mlx_lm server --port 8080\n",
    ])
    killed.clear()
    spawned.clear()
    logs.clear()
    monkeypatch.setattr(
        llm_health.subprocess, "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout=next(ps_outputs_same), stderr=""),
    )
    ok2 = llm_health._restart_mlx(cfg, logs.append)
    assert ok2 is True
    assert killed == [
        (42424, signal.SIGTERM),
        (42424, 0),
        (42424, getattr(signal, "SIGKILL", signal.SIGTERM)),
    ]
    assert len(spawned) == 1
    assert spawned[0][1:4] == ["-m", "mlx_lm", "server"]


def test_llm_health_sensor_broke_tracks_failure_without_log_and_recovers(monkeypatch, tmp_path):
    cfg = _LOCAL_CFG
    monkeypatch.setattr(llm_health, "_root", lambda: tmp_path)
    monkeypatch.setattr(llm_health, "_sensor_reported", False)
    monkeypatch.setattr(llm_health, "_sensor_broken", False)
    monkeypatch.setattr(llm_health, "_sensor_worked", False)
    monkeypatch.setattr(llm_health.model_lease, "live", lambda *a, **k: [])
    assert llm_health.busy_with_ours(cfg) == []
    assert llm_health.sensor_broke() is False

    monkeypatch.setattr(llm_health.model_lease, "live",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("denied")))
    assert llm_health.busy_with_ours(cfg, log=None) is None
    assert llm_health.sensor_broke() is True

    # Первый сбой без log не должен подавлять одноразовое сообщение при последующем вызове с log
    logs: list[str] = []
    assert llm_health.busy_with_ours(cfg, log=logs.append) is None
    assert len(logs) == 1
    assert llm_health.busy_with_ours(cfg, log=logs.append) is None
    assert len(logs) == 1

    monkeypatch.setattr(llm_health.model_lease, "live", lambda *a, **k: [])
    assert llm_health.busy_with_ours(cfg, log=None) == []
    assert llm_health.sensor_broke() is False


# ---------------------------------------------------------------------------
# 4. Windows PS1 allowlist
# ---------------------------------------------------------------------------

def test_windows_pilot_bundle_uses_config_example_whitelist():
    ps1 = (REPO / "app-windows" / "tools" / "build_pilot_bundle.ps1").read_text(encoding="utf-8")
    assert 'Copy-Item -Recurse -Force (Join-Path $RepoRoot "config")' not in ps1
    assert 'config.example*.yaml' in ps1
