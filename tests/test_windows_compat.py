"""Кроссплатформенная совместимость ядра для Windows (№1165).

Часть тестов проверяет Windows-ветки через monkeypatch sys.platform (работает
на всех ОС и закрывает мутанты в mutation_critical дверях на Linux-мутаторе).
Межпроцессные тесты проверяют реальные WinAPI LockFileEx, physical_graph,
flush_file, model_lease, rebuild_transcript и TapStreamCapture на windows-latest.
"""
from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import time

import numpy as np
import pytest

import audio
import charoite_paths
import cloud
import debrief_refinement
import file_locks
import llm
import model_lease
import rebuild_transcript
from charoite_graph import safe_write


# --- safe_write: retry при PermissionError на Windows -----------------------

def test_safe_write_replace_retries_permission_error_on_win32(tmp_path, monkeypatch):
    monkeypatch.setattr(safe_write.sys, "platform", "win32")
    sleeps: list[float] = []
    monkeypatch.setattr(safe_write.time, "sleep", sleeps.append)

    real_replace = pathlib.Path.replace
    calls = {"n": 0}

    def flaky_replace(self, target):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise PermissionError("WinError 32: file in use")
        return real_replace(self, target)

    monkeypatch.setattr(pathlib.Path, "replace", flaky_replace)
    target = tmp_path / "note.md"
    assert safe_write.write_text(target, "hello") is True
    assert target.read_text(encoding="utf-8") == "hello"
    assert sleeps == [0.025, 0.025]

    calls["n"] = 0
    sleeps.clear()
    safe_write.write_bytes(target, b"raw-bytes")
    assert target.read_bytes() == b"raw-bytes"
    assert sleeps == [0.025, 0.025]


def test_safe_write_replace_raises_after_win32_retries_exhausted(tmp_path, monkeypatch):
    monkeypatch.setattr(safe_write.sys, "platform", "win32")
    sleeps: list[float] = []
    monkeypatch.setattr(safe_write.time, "sleep", sleeps.append)

    def always_denied(self, target):
        raise PermissionError("locked forever")

    monkeypatch.setattr(pathlib.Path, "replace", always_denied)
    with pytest.raises(PermissionError, match="locked forever"):
        safe_write.write_text(tmp_path / "note.md", "hello")
    assert len(sleeps) == 7


def test_safe_write_replace_does_not_retry_on_posix(tmp_path, monkeypatch):
    monkeypatch.setattr(safe_write.sys, "platform", "linux")
    sleeps: list[float] = []
    monkeypatch.setattr(safe_write.time, "sleep", sleeps.append)

    def always_denied(self, target):
        raise PermissionError("eacces")

    monkeypatch.setattr(pathlib.Path, "replace", always_denied)
    with pytest.raises(PermissionError, match="eacces"):
        safe_write.write_text(tmp_path / "note.md", "hello")
    assert sleeps == []


# --- audio: WASAPI-подпись, find_system_audio на win32, _stream_end ---------

def test_find_system_audio_returns_none_on_win32(monkeypatch):
    monkeypatch.setattr(audio.sys, "platform", "win32")
    called = []
    monkeypatch.setattr(audio, "find_device", lambda s: called.append(s) or 7)
    assert audio.find_system_audio() is None
    assert called == []


def test_discover_captures_labels_wasapi_and_sck_streams(tmp_path, monkeypatch):
    sys_pcm = tmp_path / "sys.pcm"
    mic_pcm = tmp_path / "mic.pcm"
    sys_pcm.write_bytes(b"\x00\x00" * 160)
    mic_pcm.write_bytes(b"\x00\x00" * 160)

    for engine, expected in (("wasapi", "WASAPI"), ("sck", "ScreenCaptureKit")):
        manifest = {
            "engine": engine,
            "system": str(sys_pcm),
            "mic": str(mic_pcm),
            "samplerate": 16000,
        }
        monkeypatch.setattr(audio, "fresh_sck_manifest", lambda m=manifest: m)
        monkeypatch.setattr(audio, "find_system_audio", lambda: None)
        disc = audio.discover_captures("auto", 16000)
        assert disc.sources == [f"Системный звук ({expected})", f"Микрофон ({expected})"]


def test_tap_stream_capture_detects_growth_via_handle_end_when_stat_lags(tmp_path, monkeypatch):
    pcm = tmp_path / "stream.pcm"
    initial = (np.ones(160, dtype=np.int16) * 1000).tobytes()
    pcm.write_bytes(initial)
    manifest = {
        "engine": "wasapi",
        "system": str(pcm),
        "samplerate": 16000,
        "system_start": 0,
        "system_bytes": len(initial),
    }
    # Имитируем NTFS-лаг метаданных: stat().st_size замер на initial,
    # а реальный файл вырос после открытия хэндла.
    real_stat = pathlib.Path.stat
    stale_size = len(initial)

    class _StaleStat:
        def __init__(self, real):
            self._real = real
            self.st_size = stale_size

        def __getattr__(self, name):
            return getattr(self._real, name)

    monkeypatch.setattr(
        pathlib.Path,
        "stat",
        lambda self, *a, **kw: _StaleStat(real_stat(self, *a, **kw))
        if self == pcm else real_stat(self, *a, **kw),
    )

    cap = audio.TapStreamCapture(manifest, 16000, "blackhole", key="system")
    with pcm.open("rb") as probe:
        probe.seek(2)
        assert audio._stream_end(probe) == len(initial)
        assert probe.tell() == 2
    with pcm.open("ab") as writer:
        writer.write((np.ones(1600, dtype=np.int16) * 2000).tobytes())
        writer.flush()
        cap.start()
        try:
            block = cap.q.get(timeout=2.0)
            assert block.size > 0
            assert float(np.max(np.abs(block))) > 0.01
        finally:
            cap.stop()

    # I2: при ненулевом system_start > stale_size курсор остаётся на system_start, а не прыгает в EOF.
    pcm2 = tmp_path / "stream_offset.pcm"
    head = (np.ones(2, dtype=np.int16) * 500).tobytes()
    body = (np.ones(1600, dtype=np.int16) * 4000).tobytes()
    pcm2.write_bytes(head + body)
    monkeypatch.setattr(
        pathlib.Path,
        "stat",
        lambda self, *a, **kw: type(
            "_ZeroStat", (), {"st_size": 0, "__getattr__": lambda _s, n: getattr(real_stat(self, *a, **kw), n)}
        )() if self == pcm2 else real_stat(self, *a, **kw),
    )
    cap2 = audio.TapStreamCapture(
        {"engine": "wasapi", "system": str(pcm2), "samplerate": 16000,
         "system_start": len(head), "system_bytes": len(head)},
        16000, "blackhole", key="system",
    )
    cap2.start()
    try:
        blk2 = cap2.q.get(timeout=2.0)
        assert blk2.size > 0
        assert float(np.max(np.abs(blk2))) > 0.05
    finally:
        cap2.stop()


def test_model_lease_win32_progress_keeps_same_locked_handle(tmp_path, monkeypatch):
    """I1: на win32 progress() обновляет JSON на месте, не закрывая запертый хэндл."""
    monkeypatch.setattr(model_lease.sys, "platform", "win32")
    with model_lease.Lease(tmp_path, server="http://127.0.0.1:11434",
                           engine="ollama", kind="stream", read_timeout=30.0) as lease:
        first_handle = lease._f
        assert first_handle is not None
        first_deadline = lease.deadline
        later = lease.started + 12.0
        monkeypatch.setattr(model_lease.time, "time", lambda: later)
        lease._written = 0.0
        lease.progress()
        assert lease._f is first_handle
        assert not first_handle.closed
        assert lease.path is not None
        lease_path = lease.path
        data = json.loads(lease_path.read_text(encoding="utf-8"))
        assert data["deadline"] > first_deadline
    assert first_handle.closed
    assert not lease_path.exists()


def test_flush_file_win32_branches(tmp_path, monkeypatch):
    """Закрывает все win32-ветки flush_file на любом раннере (каталог, файл, нет файла)."""
    monkeypatch.setattr(charoite_paths.sys, "platform", "win32")
    assert charoite_paths.flush_file(tmp_path) is True
    assert charoite_paths.flush_file(tmp_path / "missing.txt") is False
    target = tmp_path / "doc.txt"
    target.write_text("data", encoding="utf-8")
    assert charoite_paths.flush_file(target) is True


def test_win_fcntl_lockfileex_contract(monkeypatch):
    """Проверяет WinAPI-шим file_locks._make_win_fcntl на любой ОС."""
    import ctypes

    calls: list[tuple[str, tuple]] = []
    state = {"lock_ok": True, "unlock_ok": True, "err": 0}

    class _Fn:
        def __init__(self, name):
            self.name = name

        def __call__(self, *args):
            calls.append((self.name, args))
            return 1 if state[f"{self.name}_ok"] else 0

    fake_k32 = type("_K32", (), {"LockFileEx": _Fn("lock"), "UnlockFileEx": _Fn("unlock")})()
    fake_msvcrt = type("_MS", (), {"get_osfhandle": staticmethod(lambda fd: fd + 100)})()
    dll_calls: list[tuple] = []
    monkeypatch.setattr(
        ctypes, "WinDLL", lambda name, **kw: (dll_calls.append((name, kw)) or fake_k32), raising=False
    )
    wf = file_locks._make_win_fcntl(None, fake_msvcrt, lambda: state["err"])
    assert dll_calls == [("kernel32", {"use_last_error": True})]
    assert (wf.LOCK_SH, wf.LOCK_EX, wf.LOCK_NB, wf.LOCK_UN) == (1, 2, 4, 8)

    wf.flock(5, wf.LOCK_EX | wf.LOCK_NB)
    assert calls[-1][0] == "lock" and calls[-1][1][0] == 105 and calls[-1][1][1] == 3
    assert calls[-1][1][2:5] == (0, 1, 0)
    wf.flock(5, wf.LOCK_SH)
    assert calls[-1][1][1] == 0 and calls[-1][1][2:5] == (0, 1, 0)

    for code in (33, 997):
        state["lock_ok"], state["err"] = False, code
        with pytest.raises(BlockingIOError):
            wf.flock(5, wf.LOCK_EX | wf.LOCK_NB)

    state["lock_ok"], state["err"] = False, 5
    with pytest.raises(OSError):
        wf.flock(5, wf.LOCK_EX)

    state["unlock_ok"], state["err"] = False, 158
    wf.flock(5, wf.LOCK_UN)  # ERROR_NOT_LOCKED не бросает
    assert calls[-1][0] == "unlock" and calls[-1][1][1:4] == (0, 1, 0)

    state["unlock_ok"], state["err"] = False, 6
    with pytest.raises(OSError):
        wf.flock(5, wf.LOCK_UN)


def test_model_lease_platform_specific_ops(tmp_path, monkeypatch):
    """Убивает мутанты platform-веток в _drop, _sweep_orphans и _read_held."""
    # 1. Порядок close/unlink в _drop на win32 vs POSIX
    for plat, expected in (("win32", ["close", "unlink"]), ("linux", ["unlink", "close"])):
        events: list[str] = []
        monkeypatch.setattr(model_lease.sys, "platform", plat)
        lease = model_lease.Lease(tmp_path, server="http://127.0.0.1:11434", engine="ollama", kind="t")
        lease._f = type("_F", (), {"close": lambda _s: events.append("close")})()
        lease.path = type("_P", (), {"unlink": lambda _s: events.append("unlink")})()
        lease._drop()
        assert events == expected

    # 2. Режим пробы в _read_held (LOCK_SH на win32, LOCK_EX на POSIX)
    p = tmp_path / "lease.json"
    p.write_text("{}", encoding="utf-8")
    for plat, want_op in (("win32", model_lease.fcntl.LOCK_SH), ("linux", model_lease.fcntl.LOCK_EX)):
        ops: list[int] = []
        monkeypatch.setattr(model_lease.sys, "platform", plat)
        monkeypatch.setattr(model_lease.fcntl, "flock", lambda _f, op: ops.append(op))
        assert model_lease._read_held(p) is None
        assert ops == [want_op | model_lease.fcntl.LOCK_NB, model_lease.fcntl.LOCK_UN]

    # 3. Режим пробы и LOCK_UN до unlink в _sweep_orphans
    old = time.time() - model_lease.ORPHAN_GRACE_S - 60
    plats = [("win32", [model_lease.fcntl.LOCK_SH | model_lease.fcntl.LOCK_NB, model_lease.fcntl.LOCK_UN])]
    if os.name != "nt":
        plats.append(("linux", [model_lease.fcntl.LOCK_EX | model_lease.fcntl.LOCK_NB]))
    for plat, expected_ops in plats:
        d = tmp_path / f"sweep_{plat}"
        d.mkdir()
        orphan = d / "orphan.json"
        orphan.write_text("{}", encoding="utf-8")
        os.utime(orphan, (old, old))
        ops = []
        monkeypatch.setattr(model_lease.sys, "platform", plat)
        monkeypatch.setattr(model_lease.fcntl, "flock", lambda _f, op: ops.append(op))
        model_lease._last_sweep = 0.0
        model_lease.Lease._sweep_orphans(d)
        assert not orphan.exists()
        assert ops == expected_ops


def test_physical_graph_win32_contract_and_guards(tmp_path, monkeypatch):
    """Покрывает все ветки _physical_graph_win32 на любой ОС."""
    graph = tmp_path / "g"
    graph.mkdir()
    plain = tmp_path / "f.txt"
    plain.write_text("x", encoding="utf-8")

    monkeypatch.setattr(charoite_paths.sys, "platform", "win32")
    strict_flags: list[bool] = []
    real_realpath = os.path.realpath

    def spy_realpath(path, *, strict=False):
        strict_flags.append(bool(strict))
        return real_realpath(path, strict=strict)

    monkeypatch.setattr(charoite_paths.os.path, "realpath", spy_realpath)
    rep, ident = charoite_paths.physical_graph(graph)
    st = graph.stat()
    assert strict_flags == [True]
    assert rep == pathlib.Path(real_realpath(graph, strict=True))
    assert ident == (st.st_dev, st.st_ino)

    with pytest.raises(NotADirectoryError):
        charoite_paths.physical_graph(plain)

    with pytest.raises(FileNotFoundError):
        charoite_paths.physical_graph(tmp_path / "missing")

    # Имитация подмены каталога между первым stat и проверкой кандидатов
    real_stat = pathlib.Path.stat
    calls = {"n": 0}

    def drifting_stat(self, *a, **kw):
        res = real_stat(self, *a, **kw)
        calls["n"] += 1
        if calls["n"] >= 2 and self == rep:
            return type("_S", (), {"st_mode": res.st_mode, "st_dev": res.st_dev, "st_ino": res.st_ino + 1})()
        return res

    monkeypatch.setattr(pathlib.Path, "stat", drifting_stat)
    with pytest.raises(OSError, match="identity changed"):
        charoite_paths.physical_graph(graph)


# --- cloud.read_secret и llm.cloud_key: без ложного chmod 600 на win32 ------

def test_secret_permission_warning_skipped_on_win32_and_emitted_on_posix(tmp_path, monkeypatch, capsys):
    key_file = tmp_path / "key.txt"
    key_file.write_text("secret-token-value\n", encoding="utf-8")
    os.chmod(key_file, 0o644)

    monkeypatch.setattr(cloud.sys, "platform", "win32")
    monkeypatch.setattr(llm.sys, "platform", "win32")
    assert cloud.read_secret(key_file) == "secret-token-value"
    assert llm.cloud_key({"llm": {"cloud_key_file": str(key_file)}}) == "secret-token-value"
    assert capsys.readouterr().err == ""

    if os.name != "nt":
        monkeypatch.setattr(cloud.sys, "platform", "linux")
        monkeypatch.setattr(llm.sys, "platform", "linux")
        printed_flush: list[bool] = []
        orig_print = print

        def spy_print(*args, **kwargs):
            printed_flush.append(bool(kwargs.get("flush")))
            return orig_print(*args, **kwargs)

        monkeypatch.setattr("builtins.print", spy_print)
        assert cloud.read_secret(key_file) == "secret-token-value"
        assert llm.cloud_key({"llm": {"cloud_key_file": str(key_file)}}) == "secret-token-value"
        err = capsys.readouterr().err
        assert "cloud:" in err and "chmod 600" in err
        assert "llm:" in err
        assert printed_flush == [True, True]


# --- charoite_paths: background_popen_args, replace_file, flush_file --------

def test_background_popen_args_omits_nice_on_win32(monkeypatch):
    monkeypatch.setattr(charoite_paths.sys, "platform", "win32")
    cmd, kw = charoite_paths.background_popen_args(["python.exe", "script.py"])
    assert cmd == ["python.exe", "script.py"]
    assert "creationflags" in kw and "start_new_session" not in kw

    monkeypatch.setattr(charoite_paths.sys, "platform", "linux")
    cmd_p, kw_p = charoite_paths.background_popen_args(["python3", "script.py"])
    assert cmd_p == ["nice", "-n", "10", "python3", "script.py"]
    assert kw_p == {"start_new_session": True}


def test_charoite_paths_replace_file_retries_on_win32(tmp_path, monkeypatch):
    monkeypatch.setattr(charoite_paths.sys, "platform", "win32")
    sleeps: list[float] = []
    monkeypatch.setattr(charoite_paths.time, "sleep", sleeps.append)

    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            raise PermissionError("busy")
        return real_replace(src, dst)

    monkeypatch.setattr(charoite_paths.os, "replace", flaky)
    src = tmp_path / "a.tmp"
    dst = tmp_path / "a.txt"
    src.write_text("ok", encoding="utf-8")
    charoite_paths.replace_file(src, dst)
    assert dst.read_text(encoding="utf-8") == "ok"
    assert len(sleeps) == 1


# --- debrief_refinement::local_request сохраняет запрет при cloud -----------

def test_debrief_refinement_still_refuses_cloud_engine():
    with pytest.raises(debrief_refinement.RefinementRefused, match="local_model_required"):
        debrief_refinement.local_request(
            {"llm": {"engine": "cloud", "cloud_fallback_local": False},
             "sufler": {"cloud_engine": True}},
            prompt="test",
            system="sys",
            predict=32,
        )


# --- Живые межпроцессные тесты ОС (включая windows-latest CI) ---------------

def test_physical_graph_and_flush_file_work_on_current_os(tmp_path):
    graph = tmp_path / "graph"
    graph.mkdir()
    rep, identity = charoite_paths.physical_graph(graph)
    assert rep.is_absolute()
    st = graph.stat()
    assert identity == (st.st_dev, st.st_ino)

    regular = tmp_path / "plain.txt"
    regular.write_text("abc", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        charoite_paths.physical_graph(regular)

    assert charoite_paths.flush_file(regular) is True
    assert charoite_paths.flush_file(graph) is True
    assert charoite_paths.flush_file(tmp_path / "missing.txt") is False

    tmp_src = tmp_path / "new.tmp"
    tmp_src.write_text("updated", encoding="utf-8")
    assert charoite_paths.durable_replace(tmp_src, regular) is True
    assert regular.read_text(encoding="utf-8") == "updated"


def test_cross_process_lock_allows_reading_pid_under_exclusive_lock(tmp_path):
    """Критично для Windows LockFileEx: сторожевой байт не мешает читать PID."""
    lock_file = tmp_path / "rebuild.pid"
    src_dir = str(pathlib.Path(__file__).resolve().parent.parent / "src")
    holder_code = (
        f"import os, pathlib, sys; sys.path.insert(0, {src_dir!r}); "
        "import file_locks; "
        f"f = open({str(lock_file)!r}, 'a+', encoding='utf-8'); "
        "file_locks.flock(f, file_locks.LOCK_EX | file_locks.LOCK_NB); "
        "f.truncate(0); f.seek(0); f.write(str(os.getpid())); f.flush(); "
        "print('READY', flush=True); "
        "sys.stdin.readline(); f.close()"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_code],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "READY"
        with lock_file.open("r", encoding="utf-8") as probe:
            assert file_locks.held_by_someone(probe) is True
            assert file_locks.acquire_shared(probe, attempts=1, pause=0.0) is False
            raw = probe.read().strip()
            assert raw == str(proc.pid)
    finally:
        if proc.stdin is not None:
            proc.stdin.write("\n")
            proc.stdin.flush()
        proc.wait(timeout=10)


def test_model_lease_full_lifecycle_on_current_os(tmp_path):
    """Создание, обновление (replace), чтение другим хэндлом, снятие и уборка сирот."""
    with model_lease.Lease(tmp_path, server="http://127.0.0.1:11434",
                           engine="ollama", kind="test", read_timeout=30.0) as lease:
        assert lease.path is not None and lease.path.exists()
        # Повторная публикация (на Windows требует закрытия прежнего хэндла до replace)
        lease._written = 0.0
        lease.progress()
        active = model_lease.live(tmp_path, server="http://127.0.0.1:11434")
        assert len(active) == 1
        assert active[0]["pid"] == os.getpid()
    assert not list((tmp_path / model_lease.LEASE_DIR).glob("*.json"))

    # Старый незапертый файл убирается _sweep_orphans
    orphan = tmp_path / model_lease.LEASE_DIR / "999999-orphan.json"
    orphan.write_text(json.dumps({"pid": 999999}), encoding="utf-8")
    old = time.time() - model_lease.ORPHAN_GRACE_S - 60
    os.utime(orphan, (old, old))
    model_lease._last_sweep = 0.0
    model_lease.Lease._sweep_orphans(orphan.parent)
    assert not orphan.exists()


def test_rebuild_running_elsewhere_reads_live_pid_cross_process(tmp_path, monkeypatch):
    """mark_running в дочернем процессе → running_elsewhere в родителе видит его PID."""
    live_md = tmp_path / "transcripts" / "2026-12-05_1400.md"
    live_md.parent.mkdir(parents=True, exist_ok=True)
    live_md.write_text("# test\n", encoding="utf-8")
    monkeypatch.setattr(rebuild_transcript, "_root", lambda: tmp_path)
    src_dir = str(pathlib.Path(__file__).resolve().parent.parent / "src")
    holder = "\n".join([
        "import os, pathlib, sys",
        f"sys.path.insert(0, {src_dir!r})",
        f"os.environ['CHAROITE_ROOT'] = {str(tmp_path)!r}",
        "import rebuild_transcript",
        f"rebuild_transcript.mark_running(pathlib.Path({str(live_md)!r}))",
        "print('LOCKED', flush=True)",
        "sys.stdin.readline()",
    ])
    proc = subprocess.Popen(
        [sys.executable, "-c", holder],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "LOCKED"
        assert rebuild_transcript.running_elsewhere(live_md) == proc.pid
    finally:
        if proc.stdin is not None:
            proc.stdin.write("\n")
            proc.stdin.flush()
        proc.wait(timeout=10)
    assert rebuild_transcript.running_elsewhere(live_md) is None


def test_tap_stream_capture_interprocess_ntfs_growth(tmp_path):
    """Межпроцессный писатель PCM + TapStreamCapture: контракт для Rust WASAPI продюсера."""
    pcm = tmp_path / "live_wasapi.pcm"
    pcm.write_bytes(b"")
    writer_code = "\n".join([
        "import pathlib, sys, time",
        f"p = pathlib.Path({str(pcm)!r})",
        "chunk = (b'\\x00\\x10' * 800)",
        "with open(p, 'ab') as f:",
        "    f.write(chunk); f.flush()",
        "    print('STARTED', flush=True)",
        "    for _ in range(15):",
        "        time.sleep(0.05)",
        "        f.write(chunk); f.flush()",
    ])
    proc = subprocess.Popen(
        [sys.executable, "-c", writer_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "STARTED"
        manifest = {
            "engine": "wasapi",
            "system": str(pcm),
            "samplerate": 16000,
            "system_start": 0,
            "system_bytes": 0,
        }
        cap = audio.TapStreamCapture(manifest, 16000, "blackhole", key="system")
        cap.start()
        try:
            got = 0
            deadline = time.time() + 3.0
            while got < 1600 and time.time() < deadline:
                blk = cap.q.get(timeout=1.5)
                got += blk.size
            assert got >= 1600
        finally:
            cap.stop()
    finally:
        proc.wait(timeout=10)
