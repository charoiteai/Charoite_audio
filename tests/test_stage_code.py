"""Регрессионные тесты `app/stage_code.sh` (№1720): пропуск `__pycache__` до обхода,
приватный родитель, закреплённые дескрипторы и атомарная публикация без замены.

Параллельный pytest на Linux (и macOS) пишет временный `.pyc.<N>` внутрь
`__pycache__` и атомарно переименовывает его; рекурсивный `cp -R` видел
временный файл при чтении `__pycache__` и падал на ENOENT до очистки.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
STAGE_SCRIPT = ROOT / "app" / "stage_code.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="app/stage_code.sh — shell-скрипт для macOS и Linux",
)


def _make_repo(tmp_path: pathlib.Path, *, with_demo: bool = True) -> pathlib.Path:
    """Минимальный каркас репозитория с копией настоящего `app/stage_code.sh`."""
    repo = tmp_path / "repo"
    (repo / "app").mkdir(parents=True)
    shutil.copy2(STAGE_SCRIPT, repo / "app" / "stage_code.sh")
    for rel in ("src", "scripts", "config"):
        (repo / rel).mkdir()
    (repo / "src" / "app_mod.py").write_bytes(b"\x00\x01\xffmod\n")
    (repo / "src" / "app_mod.py").chmod(0o600)
    (repo / "scripts" / "install_engine.py").write_text("#!/usr/bin/env python3\nprint('ok')\n", encoding="utf-8")
    (repo / "scripts" / "install_engine.py").chmod(0o755)
    if with_demo:
        (repo / "demo" / "graph").mkdir(parents=True)
        (repo / "demo" / "graph" / "note.md").write_text("# Demo\n", encoding="utf-8")
    (repo / "config" / "config.example.yaml").write_text("sufler:\n  language: ru\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text("[project]\nname = 'charoite'\n", encoding="utf-8")
    (repo / "requirements-nemotron.lock").write_text("# lock\n", encoding="utf-8")
    return repo


def _run_stage(
    repo: pathlib.Path,
    dest: pathlib.Path,
    *,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(repo / "app" / "stage_code.sh"), str(dest)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


def _tree_snapshot(root: pathlib.Path) -> dict[str, tuple[str, bytes | str]]:
    """Снимок дерева (тип + байты или цель симлинка) без разыменования ссылок."""
    snap: dict[str, tuple[str, bytes | str]] = {}
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_symlink():
            snap[rel] = ("L", os.readlink(p))
        elif p.is_dir():
            snap[rel] = ("D", b"")
        else:
            snap[rel] = ("F", p.read_bytes())
    return snap


def test_stage_code_skips_pycache_before_traversal_in_src_scripts_and_demo(tmp_path):
    """Нечитаемые каталоги `__pycache__` (`000`) на разных уровнях в `src`,
    `scripts` и `demo` не мешают упаковке: скрипт не заходит в них вообще."""
    if os.geteuid() == 0:
        pytest.skip("root обходит chmod 000")
    repo = _make_repo(tmp_path)
    (repo / "src" / "pkg").mkdir()
    (repo / "src" / "pkg" / "leaf.py").write_text("x = 1\n", encoding="utf-8")
    locked = [
        repo / "src" / "__pycache__",
        repo / "src" / "pkg" / "__pycache__",
        repo / "scripts" / "__pycache__",
        repo / "demo" / "__pycache__",
        repo / "demo" / "graph" / "__pycache__",
    ]
    for d in locked:
        d.mkdir(parents=True, exist_ok=True)
        (d / "install_engine.cpython-312.pyc.999").write_bytes(b"tmp")
        d.chmod(0)
    dest = tmp_path / "staged"
    try:
        out = _run_stage(repo, dest)
        assert out.returncode == 0, out.stderr
    finally:
        for d in locked:
            d.chmod(0o755)

    assert (dest / "src" / "pkg" / "leaf.py").read_text(encoding="utf-8") == "x = 1\n"
    assert (dest / "scripts" / "install_engine.py").is_file()
    assert (dest / "demo" / "graph" / "note.md").is_file()
    assert not any(p.name == "__pycache__" for p in dest.rglob("*"))
    assert not any(p.suffix == ".pyc" or ".pyc." in p.name for p in dest.rglob("*"))
    assert not list(tmp_path.glob(".stage_code.*"))


def test_stage_code_excludes_legacy_bytecode_without_losing_similar_names(tmp_path):
    repo = _make_repo(tmp_path)
    src = repo / "src"
    for name in ("app_mod.pyc", "app_mod.pyc.123", "app_mod.pyc.txt"):
        (src / name).write_bytes(b"data")
    (src / "module.pyc").mkdir()
    (src / "module.pyc" / "keep.py").write_bytes(b"pass")
    dest = tmp_path / "staged"
    out = _run_stage(repo, dest)
    assert out.returncode == 0, out.stderr
    assert not (dest / "src" / "app_mod.pyc").exists()
    assert not (dest / "src" / "app_mod.pyc.123").exists()
    assert (dest / "src" / "app_mod.pyc.txt").read_bytes() == b"data"
    assert (dest / "src" / "module.pyc" / "keep.py").read_bytes() == b"pass"


def test_stage_code_survives_concurrent_pyc_rename_race(tmp_path):
    """Доказательный тест конкурентного rename `.pyc.<N>` в `scripts/__pycache__`,
    `src/__pycache__` и `demo/__pycache__`: ошибки потоков не глушатся, а факт
    переименований до и во время запусков `stage_code.sh` подтверждён счётчиками."""
    repo = _make_repo(tmp_path)
    pyc_dirs = [
        repo / "scripts" / "__pycache__",
        repo / "src" / "__pycache__",
        repo / "demo" / "__pycache__",
    ]
    for d in pyc_dirs:
        d.mkdir(parents=True, exist_ok=True)

    pyc_dirs.append(repo / "scripts")  # legacy bytecode beside the source
    stop = threading.Event()
    ready = threading.Event()
    errors: list[BaseException] = []
    counts = [0, 0, 0, 0]

    def churn(tid: int) -> None:
        i = 0
        try:
            while not stop.is_set():
                for d in pyc_dirs:
                    tmp_pyc = d / f"install_engine.cpython-312.pyc.{tid}.{i}"
                    final_pyc = d / "install_engine.cpython-312.pyc"
                    tmp_pyc.write_bytes(b"bytecode" * 64)
                    os.replace(tmp_pyc, final_pyc)
                    counts[tid] += 1
                i += 1
                if counts[tid] >= 6:
                    ready.set()
        except BaseException as exc:  # noqa: BLE001 — фиксируем любую ошибку без замалчивания
            errors.append(exc)
            ready.set()
            stop.set()

    workers = [threading.Thread(target=churn, args=(tid,), daemon=True) for tid in range(len(counts))]
    for w in workers:
        w.start()
    assert ready.wait(timeout=5), "фоновые потоки не выполнили стартовые rename"
    before_renames = sum(counts)
    try:
        for idx in range(15):
            dest = tmp_path / f"staged_{idx}"
            out = _run_stage(repo, dest)
            assert out.returncode == 0, (idx, out.stderr)
            assert (dest / "scripts" / "install_engine.py").is_file()
            assert not any(p.name == "__pycache__" or ".pyc" in p.name for p in dest.rglob("*"))
        during_renames = sum(counts) - before_renames
    finally:
        stop.set()
        for w in workers:
            w.join(timeout=5)
            assert not w.is_alive(), "фоновый поток rename не завершился"

    assert not errors, f"ошибки в фоновых потоках rename: {errors!r}"
    assert before_renames > 0
    assert during_renames >= 30, f"слишком мало rename во время упаковки: {during_renames}"
    for d in pyc_dirs:
        assert (d / "install_engine.cpython-312.pyc").is_file()


def test_stage_code_preserves_bytes_modes_symlinks_and_special_names(tmp_path):
    """Сохраняются байты, права файлов/каталогов, скрытые файлы, имена с
    дефисом/пробелами/кириллицей и все виды симлинков внутри `src`/`scripts`
    (файл, каталог, нечитаемые цели, битые абсолютные/относительные, цикличные
    и симлинк с именем `__pycache__`) без разыменования."""
    if os.geteuid() == 0:
        pytest.skip("root обходит chmod 000")
    repo = _make_repo(tmp_path)
    sub = repo / "src" / "sub_dir"
    sub.mkdir()
    (sub / ".hidden").write_bytes(b"hidden\x00data")
    (sub / ".hidden").chmod(0o640)
    (sub / "-dash file кириллица.txt").write_bytes(b"dash\xff")
    (sub / "-dash file кириллица.txt").chmod(0o700)
    ro_dir = repo / "src" / "ro_dir"
    ro_dir.mkdir()
    (ro_dir / "ro.txt").write_text("ro", encoding="utf-8")
    (ro_dir / "ro.txt").chmod(0o444)
    ro_dir.chmod(0o555)
    sub.chmod(0o750)
    (repo / "src" / "empty_dir").mkdir()
    (repo / "src" / "empty_dir").chmod(0o700)

    locked_target_file = tmp_path / "outside_locked_file"
    locked_target_file.write_text("secret", encoding="utf-8")
    locked_target_file.chmod(0)
    locked_target_dir = tmp_path / "outside_locked_dir"
    locked_target_dir.mkdir()
    locked_target_dir.chmod(0)

    (repo / "src" / "link_file").symlink_to("app_mod.py")
    (repo / "src" / "link_dir").symlink_to("sub_dir")
    (repo / "src" / "link_locked_file").symlink_to(locked_target_file)
    (repo / "src" / "link_locked_dir").symlink_to(locked_target_dir)
    (repo / "src" / "link_broken_abs").symlink_to("/nonexistent/charoite/target")
    (repo / "src" / "link_broken_rel").symlink_to("missing_relative_target")
    (repo / "src" / "link_loop_a").symlink_to("link_loop_b")
    (repo / "src" / "link_loop_b").symlink_to("link_loop_a")
    (repo / "scripts" / "__pycache__").symlink_to("install_engine.py")

    cur_umask = os.umask(0o022)
    os.umask(cur_umask)
    dest = tmp_path / "out dir" / "staged"
    try:
        out = _run_stage(repo, dest)
        assert out.returncode == 0, out.stderr
        assert (dest / "src" / "app_mod.py").read_bytes() == b"\x00\x01\xffmod\n"
        assert stat.S_IMODE((dest / "src" / "app_mod.py").lstat().st_mode) == (0o600 & ~cur_umask)
        assert stat.S_IMODE((dest / "scripts" / "install_engine.py").lstat().st_mode) == (0o755 & ~cur_umask)
        assert stat.S_IMODE((dest / "src" / "sub_dir").lstat().st_mode) == (0o750 & ~cur_umask)
        assert stat.S_IMODE((dest / "src" / "sub_dir" / ".hidden").lstat().st_mode) == (0o640 & ~cur_umask)
        assert (dest / "src" / "sub_dir" / "-dash file кириллица.txt").read_bytes() == b"dash\xff"
        assert stat.S_IMODE((dest / "src" / "sub_dir" / "-dash file кириллица.txt").lstat().st_mode) == (
            0o700 & ~cur_umask
        )
        assert stat.S_IMODE((dest / "src" / "ro_dir").lstat().st_mode) == (0o555 & ~cur_umask)
        assert stat.S_IMODE((dest / "src" / "ro_dir" / "ro.txt").lstat().st_mode) == (0o444 & ~cur_umask)
        assert (dest / "src" / "empty_dir").is_dir()
        assert stat.S_IMODE((dest / "src" / "empty_dir").lstat().st_mode) == (0o700 & ~cur_umask)

        for rel, target in (
            ("src/link_file", "app_mod.py"),
            ("src/link_dir", "sub_dir"),
            ("src/link_locked_file", str(locked_target_file)),
            ("src/link_locked_dir", str(locked_target_dir)),
            ("src/link_broken_abs", "/nonexistent/charoite/target"),
            ("src/link_broken_rel", "missing_relative_target"),
            ("src/link_loop_a", "link_loop_b"),
            ("src/link_loop_b", "link_loop_a"),
            ("scripts/__pycache__", "install_engine.py"),
        ):
            p = dest / rel
            assert p.is_symlink(), rel
            assert os.readlink(p) == target
    finally:
        ro_dir.chmod(0o755)
        locked_target_file.chmod(0o644)
        locked_target_dir.chmod(0o755)
        if (dest / "src" / "ro_dir").exists():
            (dest / "src" / "ro_dir").chmod(0o755)


@pytest.mark.parametrize(
    "missing",
    [
        "src",
        "scripts",
        "config/config.example.yaml",
        "pyproject.toml",
        "requirements-nemotron.lock",
    ],
)
def test_stage_code_fails_on_missing_required_source_without_partial_copy(tmp_path, missing):
    """Отсутствие любого обязательного каталога или файла даёт отказ до записи
    и не создаёт `dest`."""
    repo = _make_repo(tmp_path)
    target = repo / missing
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()

    dest = tmp_path / "staged"
    out = _run_stage(repo, dest)
    assert out.returncode != 0
    assert out.stderr.strip() != ""
    assert not dest.exists()


@pytest.mark.parametrize(
    "req_file",
    [
        "config/config.example.yaml",
        "pyproject.toml",
        "requirements-nemotron.lock",
    ],
)
@pytest.mark.parametrize("link_kind", ["broken", "live"])
def test_stage_code_refuses_symlink_and_broken_required_files(tmp_path, req_file, link_kind):
    """Обязательные файлы не могут быть битой или живой ссылкой до начала упаковки."""
    repo = _make_repo(tmp_path)
    real_copy = tmp_path / "real_target.txt"
    real_copy.write_text("real\n", encoding="utf-8")
    p = repo / req_file
    p.unlink()
    if link_kind == "broken":
        p.symlink_to("/nonexistent/charoite/missing.lock")
    else:
        p.symlink_to(real_copy)

    dest = tmp_path / "staged"
    out = _run_stage(repo, dest)
    assert out.returncode != 0
    assert out.stderr.strip() != ""
    assert not dest.exists()


@pytest.mark.parametrize("link_kind", ["broken", "live"])
def test_stage_code_race_required_lock_replaced_with_symlink_before_open_refused(tmp_path, link_kind):
    """Подмена `requirements-nemotron.lock` на битую или живую ссылку прямо перед
    `os.open` отвергается флагом `O_NOFOLLOW`, `dest` не создаётся."""
    repo = _make_repo(tmp_path, with_demo=False)
    real_target = tmp_path / "other.lock"
    real_target.write_text("# real\n", encoding="utf-8")
    lock_path = repo / "requirements-nemotron.lock"
    sym_target = "/nonexistent/charoite/broken.lock" if link_kind == "broken" else str(real_target)
    injected = tmp_path / "injected_lock_sym"

    site_dir = tmp_path / "fake_site_lock"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_LOCK = pathlib.Path({str(lock_path)!r})\n"
        f"_TARGET = {sym_target!r}\n"
        f"_FLAG = pathlib.Path({str(injected)!r})\n"
        "_orig_open = os.open\n"
        "def _wrapped_open(path, *a, **kw):\n"
        "    if path == 'requirements-nemotron.lock' and not _FLAG.exists():\n"
        "        _LOCK.unlink()\n"
        "        _LOCK.symlink_to(_TARGET)\n"
        "        _FLAG.write_text('1', encoding='utf-8')\n"
        "    return _orig_open(path, *a, **kw)\n"
        "os.open = _wrapped_open\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(site_dir),
    }

    dest = tmp_path / "staged"
    out = _run_stage(repo, dest, env=env)
    assert injected.exists(), "перехватчик подмены lock не сработал"
    assert out.returncode != 0
    assert not dest.exists()
    assert not list(tmp_path.glob(".stage_code.*"))


@pytest.mark.parametrize("root_name", ["src", "scripts", "demo", "config"])
def test_stage_code_refuses_symlink_source_roots_without_dereferencing(tmp_path, root_name):
    """Симлинк на месте любого корня (`src`, `scripts`, `demo`, `config`)
    отвергается до записи без разыменования."""
    repo = _make_repo(tmp_path)
    external = tmp_path / f"real_{root_name}"
    shutil.move(str(repo / root_name), str(external))
    (repo / root_name).symlink_to(external)

    dest = tmp_path / "staged"
    out = _run_stage(repo, dest)
    assert out.returncode != 0
    assert out.stderr.strip() != ""
    assert not dest.exists()


@pytest.mark.parametrize("dest_kind", ["empty_dir", "foreign_files", "partial_scripts", "file", "symlink_dir"])
def test_stage_code_refuses_existing_dest_without_touching_data_and_allows_retry(tmp_path, dest_kind):
    """Любой существующий `dest` (пустой, с чужими файлами, с `scripts`, файл
    или симлинк) отвергается до записи без создания `dest/src` и без удаления
    чужих данных; после освобождения пути повторная упаковка проходит с кодом 0."""
    repo = _make_repo(tmp_path, with_demo=False)
    dest = tmp_path / "staged"
    real_target = tmp_path / "real_dir"

    if dest_kind == "empty_dir":
        dest.mkdir()
        before = _tree_snapshot(dest)
    elif dest_kind == "foreign_files":
        (dest / "config").mkdir(parents=True)
        (dest / "keep.txt").write_bytes(b"foreign-payload\x00")
        (dest / "config" / "custom.yaml").write_text("owner: true\n", encoding="utf-8")
        before = _tree_snapshot(dest)
    elif dest_kind == "partial_scripts":
        (dest / "scripts").mkdir(parents=True)
        (dest / "keep.txt").write_text("keep-me", encoding="utf-8")
        (dest / "scripts" / "foreign.txt").write_text("foreign-script", encoding="utf-8")
        before = _tree_snapshot(dest)
    elif dest_kind == "file":
        dest.write_text("stay", encoding="utf-8")
        before = None
    else:
        real_target.mkdir()
        (real_target / "keep.txt").write_text("stay", encoding="utf-8")
        dest.symlink_to(real_target)
        before = _tree_snapshot(real_target)

    out = _run_stage(repo, dest)
    assert out.returncode != 0
    assert out.stderr.strip() != ""
    assert not list(tmp_path.glob(".stage_code.*"))

    if dest_kind == "file":
        assert dest.read_text(encoding="utf-8") == "stay"
        dest.unlink()
    elif dest_kind == "symlink_dir":
        assert dest.is_symlink()
        assert _tree_snapshot(real_target) == before
        dest.unlink()
    else:
        assert not (dest / "src").exists(), "при отказе не должен оставаться dest/src"
        assert _tree_snapshot(dest) == before
        shutil.rmtree(dest)

    # Повтор после освобождения пути проходит чисто.
    retry = _run_stage(repo, dest)
    assert retry.returncode == 0, retry.stderr
    assert (dest / "src" / "app_mod.py").is_file()
    assert (dest / "scripts" / "install_engine.py").is_file()
    assert (dest / "requirements-nemotron.lock").is_file()
    assert not list(tmp_path.glob(".stage_code.*"))


def test_stage_code_cleans_private_stage_on_read_error_without_creating_dest(tmp_path):
    """Ошибка чтения файла или каталога внутри `scripts` убирает приватную
    сборку и не создаёт `dest`."""
    if os.geteuid() == 0:
        pytest.skip("root обходит chmod 000")
    repo = _make_repo(tmp_path)
    ro_dir = repo / "src" / "ro_ok"
    ro_dir.mkdir()
    (ro_dir / "a.txt").write_text("a", encoding="utf-8")
    ro_dir.chmod(0o555)
    bad_script = repo / "scripts" / "unreadable.py"
    bad_script.write_text("secret", encoding="utf-8")
    bad_script.chmod(0)

    fresh_dest = tmp_path / "fresh_staged"
    try:
        out_fresh = _run_stage(repo, fresh_dest)
        assert out_fresh.returncode != 0
        assert not fresh_dest.exists()
        assert not list(tmp_path.glob(".stage_code.*"))

        bad_script.chmod(0o644)
        bad_dir = repo / "scripts" / "unreadable_dir"
        bad_dir.mkdir()
        (bad_dir / "x.py").write_text("x", encoding="utf-8")
        bad_dir.chmod(0)
        try:
            out_dir = _run_stage(repo, fresh_dest)
            assert out_dir.returncode != 0
            assert not fresh_dest.exists()
            assert not list(tmp_path.glob(".stage_code.*"))
        finally:
            bad_dir.chmod(0o755)
    finally:
        bad_script.chmod(0o644)
        ro_dir.chmod(0o755)


def test_stage_code_cleans_private_stage_on_sigterm_without_creating_dest(tmp_path):
    """Обрыв по `SIGTERM` во время приватной подготовки убирает `.stage_code.*`
    и не создаёт `dest`."""
    repo = _make_repo(tmp_path)
    marker = tmp_path / "in_scripts_copy"
    site_dir = tmp_path / "fake_site_sigterm"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib, time\n"
        f"_MARKER = pathlib.Path({str(marker)!r})\n"
        "_orig_open = os.open\n"
        "def _wrapped_open(path, *a, **kw):\n"
        "    if path == 'install_engine.py' and not _MARKER.exists():\n"
        "        _MARKER.write_text('ready', encoding='utf-8')\n"
        "        time.sleep(30)\n"
        "    return _orig_open(path, *a, **kw)\n"
        "os.open = _wrapped_open\n",
        encoding="utf-8",
    )
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
        "PYTHONPATH": str(site_dir),
    }

    fresh = tmp_path / "fresh_dest"
    proc = subprocess.Popen(
        ["bash", str(repo / "app" / "stage_code.sh"), str(fresh)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )
    deadline = time.monotonic() + 10.0
    while not marker.exists() and time.monotonic() < deadline:
        assert proc.poll() is None, f"скрипт завершился раньше маркера: {proc.stderr.read() if proc.stderr else ''}"
        time.sleep(0.01)
    assert marker.exists(), "перехватчик не дошёл до копирования scripts/"
    assert list(priv_tmp.glob(".stage_code.*")), "приватный каталог сборки должен существовать во время подготовки"
    os.killpg(proc.pid, signal.SIGTERM)
    proc.communicate(timeout=10)
    assert proc.returncode != 0
    assert not fresh.exists()
    assert not list(priv_tmp.glob(".stage_code.*"))
    assert not list(tmp_path.glob(".stage_code.*"))


def test_stage_code_refuses_when_atomic_rename_support_is_unavailable(tmp_path):
    """При отсутствии `renameatx_np`/`renameat2` в libc скрипт отказывает до
    любых изменений без неатомарного fallback."""
    repo = _make_repo(tmp_path, with_demo=False)
    site_dir = tmp_path / "fake_site"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import ctypes\n"
        "class _NoAtomicRename:\n"
        "    pass\n"
        "ctypes.CDLL = lambda *a, **k: _NoAtomicRename()\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(site_dir),
    }
    dest = tmp_path / "staged"
    out = _run_stage(repo, dest, env=env)
    assert out.returncode != 0
    assert "renameatx_np/renameat2" in out.stderr, out.stderr
    assert not dest.exists()
    assert not list(tmp_path.glob(".stage_code.*"))


def test_stage_code_refuses_on_exdev_before_publication(tmp_path):
    """Расхождение `st_dev` (EXDEV) между приватным родителем и родителем `dest`
    выявляется до публикации, `dest` не создаётся."""
    repo = _make_repo(tmp_path, with_demo=False)
    dest_parent = tmp_path / "target_parent"
    dest_parent.mkdir(mode=0o700)
    dest_parent.chmod(0o700)
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    dest_parent_ino = dest_parent.lstat().st_ino

    site_dir = tmp_path / "fake_site_exdev"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_TARGET_INO = {dest_parent_ino!r}\n"
        f"_PRIV = pathlib.Path({str(priv_tmp)!r})\n"
        "_orig_fstat = os.fstat\n"
        "class _FakeStat:\n"
        "    def __init__(self, st):\n"
        "        self._st = st\n"
        "        self.st_dev = st.st_dev + 99999\n"
        "    def __getattr__(self, name):\n"
        "        return getattr(self._st, name)\n"
        "def _wrapped_fstat(fd):\n"
        "    st = _orig_fstat(fd)\n"
        "    # После создания .stage_code.* в priv_tmp имитируем EXDEV перед rename.\n"
        "    if st.st_ino == _TARGET_INO and any(_PRIV.glob('.stage_code.*')):\n"
        "        return _FakeStat(st)\n"
        "    return st\n"
        "os.fstat = _wrapped_fstat\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
        "PYTHONPATH": str(site_dir),
    }
    dest = dest_parent / "staged"
    out = _run_stage(repo, dest, env=env)
    assert out.returncode != 0
    assert "EXDEV" in out.stderr, out.stderr
    assert not dest.exists()
    assert not list(priv_tmp.glob(".stage_code.*"))
    assert not list(dest_parent.glob(".stage_code.*"))


@pytest.mark.parametrize("race_mode", ["empty_dest", "dest_with_scripts", "file_dest", "symlink_dest"])
def test_stage_code_race_late_dest_creation_before_publish_leaves_no_partial_src_and_allows_retry(tmp_path, race_mode):
    """Регрессия на поздний конфликт перед публикацией (включая появление `dest`
    с чужим `scripts/`): атомарный `renameatx_np`/`renameat2` отказывает без
    вложения, не создаёт `dest/src` и не удаляет чужое содержимое; после
    освобождения `dest` повторная упаковка проходит с кодом 0."""
    repo = _make_repo(tmp_path, with_demo=False)
    dest = tmp_path / "staged"
    outside = tmp_path / "outside"
    outside.mkdir()
    injected = tmp_path / "injected_late_dest"

    site_dir = tmp_path / "fake_site_late_dest"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import ctypes, pathlib\n"
        f"_MODE = {race_mode!r}\n"
        f"_DEST = pathlib.Path({str(dest)!r})\n"
        f"_OUTSIDE = pathlib.Path({str(outside)!r})\n"
        f"_FLAG = pathlib.Path({str(injected)!r})\n"
        "_orig_cdll = ctypes.CDLL\n"
        "class _WrappedLibc:\n"
        "    def __init__(self, inner):\n"
        "        self._inner = inner\n"
        "    def __getattr__(self, name):\n"
        "        attr = getattr(self._inner, name)\n"
        "        if name in ('renameatx_np', 'renameat2'):\n"
        "            class _Fn:\n"
        "                def __call__(_self, sfd, sname, dfd, dname, flags):\n"
        "                    if not _FLAG.exists():\n"
        "                        if _MODE == 'empty_dest':\n"
        "                            _DEST.mkdir()\n"
        "                        elif _MODE == 'dest_with_scripts':\n"
        "                            (_DEST / 'scripts').mkdir(parents=True)\n"
        "                            (_DEST / 'scripts' / 'foreign.txt').write_text('foreign-script', encoding='utf-8')\n"
        "                        elif _MODE == 'file_dest':\n"
        "                            _DEST.write_text('foreign-file', encoding='utf-8')\n"
        "                        else:\n"
        "                            _DEST.symlink_to(_OUTSIDE)\n"
        "                        _FLAG.write_text('1', encoding='utf-8')\n"
        "                    return attr(sfd, sname, dfd, dname, flags)\n"
        "                def __setattr__(_self, k, v):\n"
        "                    setattr(attr, k, v)\n"
        "            return _Fn()\n"
        "        return attr\n"
        "ctypes.CDLL = lambda *a, **k: _WrappedLibc(_orig_cdll(*a, **k))\n",
        encoding="utf-8",
    )
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
        "PYTHONPATH": str(site_dir),
    }

    out = _run_stage(repo, dest, env=env)
    assert injected.exists(), "перехватчик позднего появления dest не сработал"
    assert out.returncode != 0
    assert not list(priv_tmp.glob(".stage_code.*"))
    assert not list(tmp_path.glob(".stage_code.*"))

    if race_mode == "empty_dest":
        assert dest.is_dir() and list(dest.iterdir()) == []
        dest.rmdir()
    elif race_mode == "dest_with_scripts":
        assert not (dest / "src").exists(), "при позднем конфликте scripts не должен оставаться dest/src"
        assert (dest / "scripts" / "foreign.txt").read_text(encoding="utf-8") == "foreign-script"
        shutil.rmtree(dest)
    elif race_mode == "file_dest":
        assert dest.read_text(encoding="utf-8") == "foreign-file"
        dest.unlink()
    else:
        assert dest.is_symlink() and list(outside.iterdir()) == []
        dest.unlink()

    retry = _run_stage(repo, dest)
    assert retry.returncode == 0, retry.stderr
    assert (dest / "src" / "app_mod.py").is_file()
    assert (dest / "scripts" / "install_engine.py").is_file()


@pytest.mark.parametrize("section", ["src", "scripts", "demo"])
def test_stage_code_refuses_fifo_without_hanging(tmp_path, section):
    """Именованный канал FIFO внутри `src`, `scripts` или `demo` отвергается до
    открытия и не вешает упаковку; отсутствие остатков `.stage_code.*` проверяется
    до ручной уборки."""
    if not hasattr(os, "mkfifo"):
        pytest.skip("os.mkfifo недоступен на этой платформе")
    repo = _make_repo(tmp_path, with_demo=True)
    fifo_path = repo / section / "hang.fifo"
    os.mkfifo(fifo_path)
    dest = tmp_path / "staged"
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
    }

    proc = subprocess.Popen(
        ["bash", str(repo / "app" / "stage_code.sh"), str(dest)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )
    try:
        try:
            _out, err = proc.communicate(timeout=4.0)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=5.0)
            pytest.fail(f"app/stage_code.sh завис на именованном канале FIFO в {section}/ (таймаут 4 с)")

        assert proc.returncode != 0
        assert err.strip() != ""
        assert not dest.exists()
        assert not list(priv_tmp.glob(".stage_code.*"))
        assert not list(tmp_path.glob(".stage_code.*"))
    finally:
        for base in (priv_tmp, tmp_path):
            for leftover in base.glob(".stage_code.*"):
                if leftover.is_dir() and not leftover.is_symlink():
                    for sub in leftover.rglob("*"):
                        if sub.is_dir() and not sub.is_symlink():
                            sub.chmod(0o755)
                    shutil.rmtree(leftover, ignore_errors=True)


def test_stage_code_no_lstat_rmdir_on_success_with_private_parent(tmp_path):
    """Регрессия на окно `lstat -> rmdir` с пустой папкой: при приватном родителе
    (например, `TMPDIR` 0700 на той же ФС или приватном `dest_parent`) готовый
    каталог публикуется одним `renameatx_np`/`renameat2` без вызова `os.rmdir`
    по имени временной папки и без повторного `lstat`."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    dest = tmp_path / "staged"
    rmdir_log = tmp_path / "rmdir_calls.log"

    site_dir = tmp_path / "fake_site_no_rmdir"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_LOG = pathlib.Path({str(rmdir_log)!r})\n"
        "_orig_rmdir = os.rmdir\n"
        "def _wrapped_rmdir(path, *a, **kw):\n"
        "    with _LOG.open('a', encoding='utf-8') as f:\n"
        "        f.write(f'{path!r}\\n')\n"
        "    return _orig_rmdir(path, *a, **kw)\n"
        "os.rmdir = _wrapped_rmdir\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
        "PYTHONPATH": str(site_dir),
    }

    out = _run_stage(repo, dest, env=env)
    assert out.returncode == 0, out.stderr
    assert (dest / "src" / "app_mod.py").is_file()
    assert not list(priv_tmp.glob(".stage_code.*"))
    assert not list(tmp_path.glob(".stage_code.*"))
    logged = rmdir_log.read_text(encoding="utf-8").strip() if rmdir_log.exists() else ""
    assert logged == "", f"на штатном пути с приватным родителем не должно быть os.rmdir: {logged}"


@pytest.mark.parametrize("sub_kind", ["nonempty_dir", "mode_0755_dir", "symlink"])
def test_stage_code_refuses_substituted_stage_dir_between_mkdir_and_open_without_deleting_it(tmp_path, sub_kind):
    """Регрессия на подмену между созданием каталога сборки и открытием `dir_fd`:
    если после `os.mkdir` временный каталог перенесён и подменён чужим непустым
    каталогом, каталогом `0755` или симлинком, скрипт отказывает и НЕ удаляет
    подменённый объект."""
    if os.geteuid() == 0:
        pytest.skip("root меняет поведение прав")
    repo = _make_repo(tmp_path, with_demo=False)
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    dest = tmp_path / "staged"

    moved_old = tmp_path / "moved_old_stage"
    decoy = tmp_path / "decoy_target"
    decoy.mkdir()
    (decoy / "decoy.txt").write_text("decoy-safe", encoding="utf-8")
    swapped_flag = tmp_path / "swapped_flag"
    swapped_path_file = tmp_path / "swapped_path"

    site_dir = tmp_path / "fake_site_mkdir_swap"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_KIND = {sub_kind!r}\n"
        f"_PRIV = pathlib.Path({str(priv_tmp)!r})\n"
        f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
        f"_DECOY = pathlib.Path({str(decoy)!r})\n"
        f"_FLAG = pathlib.Path({str(swapped_flag)!r})\n"
        f"_PATH_FILE = pathlib.Path({str(swapped_path_file)!r})\n"
        "_orig_mkdir = os.mkdir\n"
        "def _wrapped_mkdir(path, mode=0o777, *a, **kw):\n"
        "    res = _orig_mkdir(path, mode, *a, **kw)\n"
        "    if isinstance(path, str) and path.startswith('.stage_code.') and not _FLAG.exists():\n"
        "        target = _PRIV / path\n"
        "        os.rename(target, _MOVED)\n"
        "        if _KIND == 'nonempty_dir':\n"
        "            _orig_mkdir(target, 0o700)\n"
        "            (target / 'foreign.txt').write_text('do-not-delete', encoding='utf-8')\n"
        "        elif _KIND == 'mode_0755_dir':\n"
        "            _orig_mkdir(target, 0o755)\n"
        "            os.chmod(target, 0o755)\n"
        "        else:\n"
        "            target.symlink_to(_DECOY)\n"
        "        _PATH_FILE.write_text(str(target), encoding='utf-8')\n"
        "        _FLAG.write_text('1', encoding='utf-8')\n"
        "    return res\n"
        "os.mkdir = _wrapped_mkdir\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
        "PYTHONPATH": str(site_dir),
    }

    out = _run_stage(repo, dest, env=env)
    assert swapped_flag.exists(), "перехватчик подмены после os.mkdir не сработал"
    assert out.returncode != 0
    assert not dest.exists()

    substituted = pathlib.Path(swapped_path_file.read_text(encoding="utf-8"))
    if sub_kind == "nonempty_dir":
        assert substituted.is_dir() and not substituted.is_symlink()
        assert (substituted / "foreign.txt").read_text(encoding="utf-8") == "do-not-delete"
    elif sub_kind == "mode_0755_dir":
        assert substituted.is_dir() and not substituted.is_symlink()
        assert stat.S_IMODE(substituted.lstat().st_mode) == 0o755
    else:
        assert substituted.is_symlink()
        assert os.readlink(substituted) == str(decoy)
        assert (decoy / "decoy.txt").read_text(encoding="utf-8") == "decoy-safe"


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_stage_code_preserves_published_tree_on_signal_immediately_after_rename(tmp_path, sig):
    """Регрессия: `SIGTERM`, `SIGINT` или `SIGHUP` сразу после успешного
    `renameatx_np`/`renameat2` (до `published = True` и `fchmod`) не должен
    опустошать опубликованный `dest` и должен оставить корректные финальные права."""
    repo = _make_repo(tmp_path, with_demo=True)
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    dest = tmp_path / "staged"
    fired = tmp_path / "signal_fired"

    site_dir = tmp_path / "fake_site_sig_after_rename"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import ctypes, os, pathlib\n"
        f"_SIG = {int(sig)!r}\n"
        f"_FIRED = pathlib.Path({str(fired)!r})\n"
        "_orig_cdll = ctypes.CDLL\n"
        "class _WrappedLibc:\n"
        "    def __init__(self, inner):\n"
        "        self._inner = inner\n"
        "    def __getattr__(self, name):\n"
        "        attr = getattr(self._inner, name)\n"
        "        if name in ('renameatx_np', 'renameat2'):\n"
        "            class _Fn:\n"
        "                def __call__(_self, sfd, sname, dfd, dname, flags):\n"
        "                    rc = attr(sfd, sname, dfd, dname, flags)\n"
        "                    if rc == 0 and not _FIRED.exists():\n"
        "                        _FIRED.write_text('1', encoding='utf-8')\n"
        "                        os.kill(os.getpid(), _SIG)\n"
        "                    return rc\n"
        "                def __setattr__(_self, k, v):\n"
        "                    setattr(attr, k, v)\n"
        "            return _Fn()\n"
        "        return attr\n"
        "ctypes.CDLL = lambda *a, **k: _WrappedLibc(_orig_cdll(*a, **k))\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
        "PYTHONPATH": str(site_dir),
    }

    out = subprocess.run(
        ["bash", "-c", 'umask 022 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert fired.exists(), "перехватчик сигнала сразу после rename не сработал"
    assert out.returncode == 128 + int(sig), (out.returncode, out.stderr)
    # Опубликованное дерево цело и имеет финальные права default_dir_mode (0755 при umask 022).
    assert stat.S_IMODE(dest.lstat().st_mode) == 0o755
    assert (dest / "src" / "app_mod.py").read_bytes() == b"\x00\x01\xffmod\n"
    assert stat.S_IMODE((dest / "src" / "app_mod.py").lstat().st_mode) == 0o600
    assert (dest / "scripts" / "install_engine.py").is_file()
    assert (dest / "demo" / "graph" / "note.md").is_file()
    assert (dest / "config" / "config.example.yaml").is_file()
    assert (dest / "pyproject.toml").is_file()
    assert (dest / "requirements-nemotron.lock").is_file()
    assert not list(priv_tmp.glob(".stage_code.*"))
    assert not list(tmp_path.glob(".stage_code.*"))


@pytest.mark.parametrize("parent_mode", [0o777, 0o775, 0o1777])
def test_stage_code_refuses_shared_writable_parent_without_private_tmpdir(tmp_path, parent_mode):
    """Общий изменяемый родитель (`g+w`/`o+w`) без приватного `0700` `TMPDIR`
    на той же ФС отвергается до любых записей: нет небезопасного fallback,
    нет создания `.stage_code.*` и нет вызовов `os.rmdir`."""
    if os.geteuid() == 0:
        pytest.skip("root меняет проверки прав")
    repo = _make_repo(tmp_path, with_demo=False)
    shared = tmp_path / f"shared_{parent_mode:o}"
    shared.mkdir(mode=parent_mode)
    shared.chmod(parent_mode)
    foreign = shared / "keep_foreign"
    foreign.mkdir()
    dest = shared / "staged"
    ops_log = tmp_path / "ops.log"

    site_dir = tmp_path / f"fake_site_shared_{parent_mode:o}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_LOG = pathlib.Path({str(ops_log)!r})\n"
        "_orig_mkdir = os.mkdir\n"
        "_orig_rmdir = os.rmdir\n"
        "def _wrapped_mkdir(path, *a, **kw):\n"
        "    if isinstance(path, str) and path.startswith('.stage_code.'):\n"
        "        with _LOG.open('a', encoding='utf-8') as f:\n"
        "            f.write(f'mkdir:{path}\\n')\n"
        "    return _orig_mkdir(path, *a, **kw)\n"
        "def _wrapped_rmdir(path, *a, **kw):\n"
        "    with _LOG.open('a', encoding='utf-8') as f:\n"
        "        f.write(f'rmdir:{path}\\n')\n"
        "    return _orig_rmdir(path, *a, **kw)\n"
        "os.mkdir = _wrapped_mkdir\n"
        "os.rmdir = _wrapped_rmdir\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(shared),
        "PYTHONPATH": str(site_dir),
    }

    try:
        out = _run_stage(repo, dest, env=env)
        assert out.returncode != 0
        assert "TMPDIR" in out.stderr, out.stderr
        assert not dest.exists()
        assert foreign.is_dir()
        assert not list(shared.glob(".stage_code.*"))
        logged = ops_log.read_text(encoding="utf-8").strip() if ops_log.exists() else ""
        assert logged == "", f"не должно быть mkdir/rmdir в общем изменяемом родителе: {logged}"
    finally:
        shared.chmod(0o755)


def test_stage_code_shared_writable_parent_succeeds_with_private_tmpdir_without_parent_rmdir(tmp_path):
    """При общем изменяемом родителе (`0777`), но с приватным `0700` `TMPDIR`
    на той же ФС сборка идёт в `TMPDIR` и публикуется одним `rename` без
    временных каталогов и `os.rmdir` в общем родителе."""
    repo = _make_repo(tmp_path, with_demo=False)
    shared = tmp_path / "shared_0777"
    shared.mkdir(mode=0o777)
    shared.chmod(0o777)
    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    dest = shared / "staged"
    rmdir_log = tmp_path / "rmdir_shared_ok.log"

    site_dir = tmp_path / "fake_site_shared_with_priv_tmp"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_LOG = pathlib.Path({str(rmdir_log)!r})\n"
        "_orig_rmdir = os.rmdir\n"
        "def _wrapped_rmdir(path, *a, **kw):\n"
        "    with _LOG.open('a', encoding='utf-8') as f:\n"
        "        f.write(f'{path!r}\\n')\n"
        "    return _orig_rmdir(path, *a, **kw)\n"
        "os.rmdir = _wrapped_rmdir\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
        "PYTHONPATH": str(site_dir),
    }

    try:
        out = _run_stage(repo, dest, env=env)
        assert out.returncode == 0, out.stderr
        assert (dest / "src" / "app_mod.py").is_file()
        assert (dest / "requirements-nemotron.lock").is_file()
        assert not list(shared.glob(".stage_code.*"))
        assert not list(priv_tmp.glob(".stage_code.*"))
        logged = rmdir_log.read_text(encoding="utf-8").strip() if rmdir_log.exists() else ""
        assert logged == "", f"на успешном пути не должно быть os.rmdir: {logged}"
    finally:
        shared.chmod(0o755)


def test_stage_code_owner_0755_parent_without_tmpdir_publishes_with_zero_rmdir(tmp_path):
    """Родитель владельца с правами `0755` (как `Charoite.app/Contents/Resources`
    в `make_app.sh` без `TMPDIR`) не использует промежуточный `priv_name` и
    публикует `dest` с нулём вызовов `os.rmdir`."""
    repo = _make_repo(tmp_path, with_demo=False)
    owner_parent = tmp_path / "owner_0755"
    owner_parent.mkdir(mode=0o755)
    owner_parent.chmod(0o755)
    dest = owner_parent / "staged"
    rmdir_log = tmp_path / "rmdir_0755.log"

    site_dir = tmp_path / "fake_site_owner_0755"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_LOG = pathlib.Path({str(rmdir_log)!r})\n"
        "_orig_rmdir = os.rmdir\n"
        "def _wrapped_rmdir(path, *a, **kw):\n"
        "    with _LOG.open('a', encoding='utf-8') as f:\n"
        "        f.write(f'{path!r}\\n')\n"
        "    return _orig_rmdir(path, *a, **kw)\n"
        "os.rmdir = _wrapped_rmdir\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(site_dir),
    }

    out = _run_stage(repo, dest, env=env)
    assert out.returncode == 0, out.stderr
    assert (dest / "src" / "app_mod.py").is_file()
    assert (dest / "scripts" / "install_engine.py").is_file()
    assert not list(owner_parent.glob(".stage_code.*"))
    logged = rmdir_log.read_text(encoding="utf-8").strip() if rmdir_log.exists() else ""
    assert logged == "", f"на успешном пути с родителем 0755 не должно быть os.rmdir: {logged}"


def test_stage_code_rollback_does_not_rmdir_substituted_empty_0700_dir(tmp_path):
    """Если во время сборки каталог `out_name` был переименован и на его месте
    появился чужой пустой каталог `0700`, откат по ошибке очищает только наш
    закреплённый `out_fd` и НЕ удаляет подменённый пустой `0700` каталог."""
    if os.geteuid() == 0:
        pytest.skip("root обходит chmod 000")
    repo = _make_repo(tmp_path, with_demo=False)
    bad_script = repo / "scripts" / "unreadable.py"
    bad_script.write_text("boom", encoding="utf-8")
    bad_script.chmod(0)

    priv_tmp = tmp_path / "priv_tmp"
    priv_tmp.mkdir(mode=0o700)
    priv_tmp.chmod(0o700)
    dest = tmp_path / "staged"
    moved_old = tmp_path / "moved_old_out"
    swapped = tmp_path / "swapped_during_copy"
    sub_path_file = tmp_path / "sub_path"

    site_dir = tmp_path / "fake_site_rollback_empty_0700"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_PRIV = pathlib.Path({str(priv_tmp)!r})\n"
        f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
        f"_FLAG = pathlib.Path({str(swapped)!r})\n"
        f"_PFILE = pathlib.Path({str(sub_path_file)!r})\n"
        "_orig_open = os.open\n"
        "def _wrapped_open(path, *a, **kw):\n"
        "    if path == 'unreadable.py' and not _FLAG.exists():\n"
        "        stages = list(_PRIV.glob('.stage_code.*'))\n"
        "        if stages:\n"
        "            target = stages[0]\n"
        "            os.rename(target, _MOVED)\n"
        "            os.mkdir(target, 0o700)\n"
        "            os.chmod(target, 0o700)\n"
        "            _PFILE.write_text(str(target), encoding='utf-8')\n"
        "            _FLAG.write_text('1', encoding='utf-8')\n"
        "    return _orig_open(path, *a, **kw)\n"
        "os.open = _wrapped_open\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv_tmp),
        "PYTHONPATH": str(site_dir),
    }

    try:
        out = _run_stage(repo, dest, env=env)
        assert swapped.exists(), "перехватчик подмены при откате не сработал"
        assert out.returncode != 0
        assert not dest.exists()
        substituted = pathlib.Path(sub_path_file.read_text(encoding="utf-8"))
        assert substituted.is_dir() and not substituted.is_symlink(), "подменённый пустой 0700 каталог не должен удаляться"
        assert stat.S_IMODE(substituted.lstat().st_mode) == 0o700
        assert list(substituted.iterdir()) == []
        # Наш старый каталог очищен через закреплённый out_fd.
        assert moved_old.is_dir() and list(moved_old.iterdir()) == []
    finally:
        bad_script.chmod(0o644)


@pytest.mark.parametrize(
    "case",
    [
        "src_direct",
        "src_nested",
        "scripts_nested",
        "demo_nested",
        "config_nested",
        "symlink_to_src_nested",
        "alias_repo_src",
    ],
)
def test_stage_code_refuses_dest_inside_copied_tree_before_mkdir_even_with_48_fd_limit(tmp_path, case):
    """Назначение внутри копируемого дерева (`src/`, `scripts/`, `demo/`,
    `config/`), включая вложенные несуществующие каталоги, алиасы и симлинки,
    отклоняется до `os.makedirs` и не вызывает рекурсию/EMFILE при лимите 48 FD."""
    repo = _make_repo(tmp_path, with_demo=True)
    alias_src = tmp_path / "alias_src"
    alias_src.symlink_to(repo / "src")
    alias_repo = tmp_path / "alias_repo"
    alias_repo.symlink_to(repo)

    if case == "src_direct":
        dest = repo / "src" / "next"
        must_not_exist = dest
    elif case == "src_nested":
        dest = repo / "src" / "deep_a" / "deep_b" / "next"
        must_not_exist = repo / "src" / "deep_a"
    elif case == "scripts_nested":
        dest = repo / "scripts" / "deep_a" / "next"
        must_not_exist = repo / "scripts" / "deep_a"
    elif case == "demo_nested":
        dest = repo / "demo" / "deep_a" / "next"
        must_not_exist = repo / "demo" / "deep_a"
    elif case == "config_nested":
        dest = repo / "config" / "deep_a" / "next"
        must_not_exist = repo / "config" / "deep_a"
    elif case == "symlink_to_src_nested":
        dest = alias_src / "deep_sym" / "next"
        must_not_exist = repo / "src" / "deep_sym"
    else:
        dest = alias_repo / "src" / "deep_alias" / "next"
        must_not_exist = repo / "src" / "deep_alias"

    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}

    def _limit_48() -> None:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        new_soft = min(48, hard) if hard != resource.RLIM_INFINITY else 48
        resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))

    out = subprocess.run(
        ["bash", str(repo / "app" / "stage_code.sh"), str(dest)],
        capture_output=True,
        text=True,
        env=env,
        preexec_fn=_limit_48,
        timeout=30,
    )
    assert out.returncode != 0
    assert "внутри копируемого дерева" in out.stderr, out.stderr
    assert "Too many open files" not in out.stderr, out.stderr
    assert not must_not_exist.exists(), f"вложенная папка не должна создаваться: {must_not_exist}"
    assert not list((repo / "src").glob(".stage_code.*"))


@pytest.mark.parametrize("tmp_kind", ["direct", "subdir", "symlink"])
def test_stage_code_refuses_tmpdir_inside_copied_tree_without_emfile(tmp_path, tmp_kind):
    """`TMPDIR`, указывающий внутрь копируемого дерева (напрямую, на подкаталог
    или через симлинк), отвергается до создания временных каталогов и не ведёт
    к рекурсии/EMFILE при лимите 48 FD."""
    repo = _make_repo(tmp_path, with_demo=False)
    (repo / "src").chmod(0o700)
    sub = repo / "src" / "priv_sub"
    sub.mkdir(mode=0o700)
    sub.chmod(0o700)
    sym = tmp_path / "sym_to_src"
    sym.symlink_to(repo / "src")

    bad_tmpdir = repo / "src" if tmp_kind == "direct" else (sub if tmp_kind == "subdir" else sym)
    dest = tmp_path / "outside_staged"
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(bad_tmpdir),
    }

    def _limit_48() -> None:
        import resource

        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        new_soft = min(48, hard) if hard != resource.RLIM_INFINITY else 48
        resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))

    out = subprocess.run(
        ["bash", str(repo / "app" / "stage_code.sh"), str(dest)],
        capture_output=True,
        text=True,
        env=env,
        preexec_fn=_limit_48,
        timeout=30,
    )
    assert out.returncode != 0
    assert "TMPDIR" in out.stderr and "внутри копируемого дерева" in out.stderr, out.stderr
    assert "Too many open files" not in out.stderr, out.stderr
    assert not dest.exists()
    assert not list((repo / "src").glob(".stage_code.*"))
    assert not list(sub.glob(".stage_code.*"))


def test_stage_code_respects_umask_077_and_022_without_widening_and_keeps_owner_exec(tmp_path):
    """При `umask 077` `src/` и `pyproject.toml` получают `0700`/`0600` (без
    расширения прав сверх `umask`), при этом исполняемый скрипт сохраняет бит
    исполнения владельца (`0700`); при `umask 022` узкие права (`0600`, `0750`)
    не расширяются."""
    repo = _make_repo(tmp_path, with_demo=False)
    for d in ("src", "scripts", "config"):
        (repo / d).chmod(0o755)
    (repo / "src" / "sub").mkdir()
    (repo / "src" / "sub").chmod(0o750)
    (repo / "src" / "wide.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "src" / "wide.py").chmod(0o644)
    (repo / "src" / "ro.txt").write_text("ro\n", encoding="utf-8")
    (repo / "src" / "ro.txt").chmod(0o444)
    (repo / "pyproject.toml").chmod(0o644)
    (repo / "config" / "config.example.yaml").chmod(0o644)
    (repo / "requirements-nemotron.lock").chmod(0o644)
    (repo / "scripts" / "install_engine.py").chmod(0o755)

    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv),
    }

    dest_077 = tmp_path / "staged_077"
    p077 = subprocess.run(
        ["bash", "-c", 'umask 077 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest_077)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert p077.returncode == 0, p077.stderr
    assert stat.S_IMODE(dest_077.lstat().st_mode) == 0o700
    assert stat.S_IMODE((dest_077 / "src").lstat().st_mode) == 0o700
    assert stat.S_IMODE((dest_077 / "config").lstat().st_mode) == 0o700
    assert stat.S_IMODE((dest_077 / "pyproject.toml").lstat().st_mode) == 0o600
    assert stat.S_IMODE((dest_077 / "config" / "config.example.yaml").lstat().st_mode) == 0o600
    assert stat.S_IMODE((dest_077 / "requirements-nemotron.lock").lstat().st_mode) == 0o600
    assert stat.S_IMODE((dest_077 / "src" / "wide.py").lstat().st_mode) == 0o600
    assert stat.S_IMODE((dest_077 / "src" / "app_mod.py").lstat().st_mode) == 0o600
    assert stat.S_IMODE((dest_077 / "src" / "ro.txt").lstat().st_mode) == 0o400
    ins_mode_077 = stat.S_IMODE((dest_077 / "scripts" / "install_engine.py").lstat().st_mode)
    assert ins_mode_077 == 0o700 and (ins_mode_077 & 0o100) == 0o100

    dest_022 = tmp_path / "staged_022"
    p022 = subprocess.run(
        ["bash", "-c", 'umask 022 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest_022)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert p022.returncode == 0, p022.stderr
    assert stat.S_IMODE((dest_022 / "src").lstat().st_mode) == 0o755
    assert stat.S_IMODE((dest_022 / "src" / "sub").lstat().st_mode) == 0o750
    assert stat.S_IMODE((dest_022 / "src" / "app_mod.py").lstat().st_mode) == 0o600
    assert stat.S_IMODE((dest_022 / "pyproject.toml").lstat().st_mode) == 0o644
    assert stat.S_IMODE((dest_022 / "scripts" / "install_engine.py").lstat().st_mode) == 0o755


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACL через /bin/chmod +a")
def test_stage_code_refuses_parents_with_permissive_macos_acl(tmp_path):
    """Разрешающая macOS ACL на `TMPDIR` (`0700`) или `dest_parent` (`0755`/`0700`)
    выявляется по открытому дескриптору (`acl_get_fd_np`): небезопасный родитель
    не выбирается, а без чистого родителя скрипт отказывает до записи."""
    repo = _make_repo(tmp_path, with_demo=False)
    acl_rule = "everyone allow list,add_file,add_subdirectory,delete_child"

    def _add_acl(path: pathlib.Path) -> None:
        r = subprocess.run(["/bin/chmod", "+a", acl_rule, str(path)], capture_output=True, text=True)
        if r.returncode != 0:
            pytest.skip(f"ФС в tmp_path не поддерживает macOS ACL: {r.stderr.strip()}")

    # 1) TMPDIR 0700 с разрешающей ACL + общий dest_parent 0777 -> отказ до записи.
    acl_tmp = tmp_path / "acl_tmp_0700"
    acl_tmp.mkdir(mode=0o700)
    acl_tmp.chmod(0o700)
    _add_acl(acl_tmp)
    shared = tmp_path / "shared_0777"
    shared.mkdir(mode=0o777)
    shared.chmod(0o777)
    dest_a = shared / "staged_a"
    try:
        out_a = _run_stage(
            repo,
            dest_a,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "TMPDIR": str(acl_tmp)},
        )
        assert out_a.returncode != 0
        assert "ACL" in out_a.stderr, out_a.stderr
        assert not dest_a.exists()
        assert not list(acl_tmp.glob(".stage_code.*"))
        assert not list(shared.glob(".stage_code.*"))
    finally:
        shared.chmod(0o755)

    # 2) dest_parent 0755 и 0700 с разрешающей ACL без TMPDIR -> отказ до записи.
    for mode in (0o755, 0o700):
        acl_dp = tmp_path / f"acl_dp_{mode:o}"
        acl_dp.mkdir(mode=mode)
        acl_dp.chmod(mode)
        _add_acl(acl_dp)
        dest_b = acl_dp / "staged_b"
        out_b = _run_stage(
            repo,
            dest_b,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)},
        )
        assert out_b.returncode != 0
        assert "ACL" in out_b.stderr, out_b.stderr
        assert not dest_b.exists()
        assert not list(acl_dp.glob(".stage_code.*"))

    # 3) TMPDIR с ACL отклоняется, но чистый dest_parent 0755 без ACL используется безопасно.
    clean_dp = tmp_path / "clean_0755"
    clean_dp.mkdir(mode=0o755)
    clean_dp.chmod(0o755)
    dest_c = clean_dp / "staged_c"
    out_c = _run_stage(
        repo,
        dest_c,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "TMPDIR": str(acl_tmp)},
    )
    assert out_c.returncode == 0, out_c.stderr
    assert (dest_c / "src" / "app_mod.py").is_file()
    assert not list(acl_tmp.glob(".stage_code.*"))
    assert not list(clean_dp.glob(".stage_code.*"))


def test_stage_code_acl_check_fails_closed_when_acl_probe_errors(tmp_path):
    """При ошибке проверки ACL (или наличии POSIX ACL на Linux) выбор родителя
    срабатывает fail-closed и отказывает до создания временных каталогов."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / "staged"

    site_dir = tmp_path / "fake_site_acl_fail_closed"
    site_dir.mkdir()
    if sys.platform == "darwin":
        (site_dir / "sitecustomize.py").write_text(
            "import ctypes, errno\n"
            "_orig_cdll = ctypes.CDLL\n"
            "class _WrappedLibc:\n"
            "    def __init__(self, inner):\n"
            "        self._inner = inner\n"
            "    def __getattr__(self, name):\n"
            "        attr = getattr(self._inner, name)\n"
            "        if name == 'acl_get_fd_np':\n"
            "            class _Fn:\n"
            "                def __call__(_self, fd, acl_type):\n"
            "                    ctypes.set_errno(errno.EACCES)\n"
            "                    return 0\n"
            "                def __setattr__(_self, k, v):\n"
            "                    setattr(attr, k, v)\n"
            "            return _Fn()\n"
            "        return attr\n"
            "ctypes.CDLL = lambda *a, **k: _WrappedLibc(_orig_cdll(*a, **k))\n",
            encoding="utf-8",
        )
    else:
        (site_dir / "sitecustomize.py").write_text(
            "import os\n"
            "def _fake_getxattr(fd, attr, *a, **k):\n"
            "    return b'posix-acl-present'\n"
            "os.getxattr = _fake_getxattr\n",
            encoding="utf-8",
        )

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv),
        "PYTHONPATH": str(site_dir),
    }
    out = _run_stage(repo, dest, env=env)
    assert out.returncode != 0
    assert "ACL" in out.stderr, out.stderr
    assert not dest.exists()
    assert not list(priv.glob(".stage_code.*"))
    assert not list(tmp_path.glob(".stage_code.*"))


def test_stage_code_parent_traversal_error_fails_closed_and_detects_0111_ancestor(tmp_path):
    """Ошибка открытия родителя `".."` при проверке `copied_roots` трактуется
    fail-closed (не засчитывается как доказанная безопасность), а предки с
    правами `0111` (execute-only) внутри `src/` корректно распознаются."""
    if os.geteuid() == 0:
        pytest.skip("root обходит chmod 0111")
    repo = _make_repo(tmp_path, with_demo=False)
    locked = repo / "src" / "locked_0111"
    sub = locked / "sub"
    sub.mkdir(parents=True)
    locked.chmod(0o111)
    try:
        dest_in_0111 = sub / "next"
        out_0111 = _run_stage(
            repo,
            dest_in_0111,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)},
        )
        assert out_0111.returncode != 0
        assert "внутри копируемого дерева" in out_0111.stderr, out_0111.stderr
        assert not dest_in_0111.exists()
    finally:
        locked.chmod(0o755)

    # Инъекция EACCES при обходе ".." -> отказ до создания dest и .stage_code.*.
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest_ok = tmp_path / "outside_staged"
    blocked_flag = tmp_path / "dotdot_blocked"
    site_dir = tmp_path / "fake_site_dotdot_eacces"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import errno, os, pathlib\n"
        f"_FLAG = pathlib.Path({str(blocked_flag)!r})\n"
        "_orig_open = os.open\n"
        "def _wrapped_open(path, *a, **kw):\n"
        "    if path == '..' and 'dir_fd' in kw:\n"
        "        _FLAG.write_text('1', encoding='utf-8')\n"
        "        raise PermissionError(errno.EACCES, 'Permission denied', '..')\n"
        "    return _orig_open(path, *a, **kw)\n"
        "os.open = _wrapped_open\n",
        encoding="utf-8",
    )
    out_err = _run_stage(
        repo,
        dest_ok,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    assert blocked_flag.exists(), "перехватчик ошибки open('..') не сработал"
    assert out_err.returncode != 0
    assert not dest_ok.exists()
    assert not list(priv.glob(".stage_code.*"))
    assert not list(tmp_path.glob(".stage_code.*"))


@pytest.mark.parametrize("xattr_mode", ["enodata_ok", "acl_present", "eacces_error", "type_error_no_fd"])
def test_stage_code_linux_getxattr_acl_branch_end_to_end(tmp_path, xattr_mode):
    """Сквозная проверка Linux-ветки `os.getxattr(fd, attr)` без объявления
    `os.getxattr` в `os.supports_fd` (как в CPython 3.12/3.13): `ENODATA` на
    обоих POSIX ACL атрибутах разрешает штатную упаковку (`rc == 0`), а наличие
    ACL, `EACCES` или `TypeError` отклоняют родителя fail-closed."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / "staged"
    called_attrs = tmp_path / "called_attrs.log"

    site_dir = tmp_path / f"fake_site_linux_{xattr_mode}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import ctypes, errno, os, pathlib, sys\n"
        f"_MODE = {xattr_mode!r}\n"
        f"_LOG = pathlib.Path({str(called_attrs)!r})\n"
        "_real_platform = sys.platform\n"
        "sys.platform = 'linux'\n"
        "def _fake_getxattr(fd, attr, *a, **k):\n"
        "    assert isinstance(fd, int), f'getxattr должен вызываться по fd, получено {type(fd)}'\n"
        "    with _LOG.open('a', encoding='utf-8') as f:\n"
        "        f.write(f'{attr}\\n')\n"
        "    if _MODE == 'enodata_ok':\n"
        "        raise OSError(errno.ENODATA, 'No data available')\n"
        "    if _MODE == 'acl_present':\n"
        "        return b'\\x02\\x00\\x00\\x00'\n"
        "    if _MODE == 'type_error_no_fd':\n"
        "        raise TypeError('fd not supported')\n"
        "    raise PermissionError(errno.EACCES, 'Permission denied')\n"
        "os.getxattr = _fake_getxattr\n"
        "os.supports_fd.discard(_fake_getxattr)\n"
        "assert os.getxattr not in os.supports_fd\n"
        "if _real_platform == 'darwin':\n"
        "    _orig_cdll = ctypes.CDLL\n"
        "    class _DarwinAsLinuxLibc:\n"
        "        def __init__(self, inner):\n"
        "            self._inner = inner\n"
        "        def __getattr__(self, name):\n"
        "            if name == 'renameat2':\n"
        "                real_fn = self._inner.renameatx_np\n"
        "                class _Ren:\n"
        "                    def __call__(_self, sfd, sname, dfd, dname, flags):\n"
        "                        return real_fn(sfd, sname, dfd, dname, 4)\n"
        "                    def __setattr__(_self, k, v):\n"
        "                        setattr(real_fn, k, v)\n"
        "                return _Ren()\n"
        "            return getattr(self._inner, name)\n"
        "    ctypes.CDLL = lambda *a, **k: _DarwinAsLinuxLibc(_orig_cdll(*a, **k))\n"
        "    # В Seatbelt macOS без O_SEARCH/O_PATH: подставляем Darwin O_SEARCH как os.O_PATH.\n"
        "    os.O_PATH = 0x40000000\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "TMPDIR": str(priv),
        "PYTHONPATH": str(site_dir),
    }

    out = _run_stage(repo, dest, env=env)
    logged = called_attrs.read_text(encoding="utf-8").splitlines() if called_attrs.exists() else []
    assert "system.posix_acl_access" in logged, (xattr_mode, logged, out.stderr)
    if xattr_mode == "enodata_ok":
        assert out.returncode == 0, out.stderr
        assert "system.posix_acl_default" in logged
        assert (dest / "src" / "app_mod.py").is_file()
        assert (dest / "requirements-nemotron.lock").is_file()
    else:
        assert out.returncode != 0
        assert "ACL" in out.stderr, out.stderr
        assert not dest.exists()
        assert not list(priv.glob(".stage_code.*"))


def test_stage_code_keeps_stage_dir_0700_until_rename_and_cleans_on_sighup_before_rename(tmp_path):
    """При `umask 022` и родителе `0755` без `TMPDIR` каталог `.stage_code.*`
    сохраняет права `0700` вплоть до самого вызова `rename` (нет окна раскрытия
    `0755` до публикации), а `SIGHUP` до публикации полностью убирает остаток."""
    repo = _make_repo(tmp_path, with_demo=False)
    parent = tmp_path / "owner_0755"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)

    # 1) Проверяем права .stage_code.* прямо в момент вызова rename (до syscall).
    dest_ok = parent / "staged_ok"
    mode_log = tmp_path / "pre_rename_mode.log"
    site_mode = tmp_path / "site_pre_rename_mode"
    site_mode.mkdir()
    (site_mode / "sitecustomize.py").write_text(
        "import ctypes, os, pathlib, stat\n"
        f"_LOG = pathlib.Path({str(mode_log)!r})\n"
        "_orig_cdll = ctypes.CDLL\n"
        "class _WrappedLibc:\n"
        "    def __init__(self, inner):\n"
        "        self._inner = inner\n"
        "    def __getattr__(self, name):\n"
        "        attr = getattr(self._inner, name)\n"
        "        if name in ('renameatx_np', 'renameat2'):\n"
        "            class _Fn:\n"
        "                def __call__(_self, sfd, sname, dfd, dname, flags):\n"
        "                    st = os.lstat(os.fsdecode(sname), dir_fd=sfd)\n"
        "                    _LOG.write_text(oct(stat.S_IMODE(st.st_mode)), encoding='utf-8')\n"
        "                    return attr(sfd, sname, dfd, dname, flags)\n"
        "                def __setattr__(_self, k, v):\n"
        "                    setattr(attr, k, v)\n"
        "            return _Fn()\n"
        "        return attr\n"
        "ctypes.CDLL = lambda *a, **k: _WrappedLibc(_orig_cdll(*a, **k))\n",
        encoding="utf-8",
    )
    out_ok = subprocess.run(
        ["bash", "-c", 'umask 022 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest_ok)],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "PYTHONPATH": str(site_mode)},
    )
    assert out_ok.returncode == 0, out_ok.stderr
    assert mode_log.read_text(encoding="utf-8") == "0o700", "до rename каталог сборки должен оставаться 0700"
    assert stat.S_IMODE(dest_ok.lstat().st_mode) == 0o755
    assert not list(parent.glob(".stage_code.*"))

    # 2) SIGHUP перед публикацией (после проверки EXDEV/fstat, до rename) полностью убирает .stage_code.*.
    dest_hup = parent / "staged_hup"
    hup_fired = tmp_path / "hup_fired"
    hup_mode_log = tmp_path / "hup_stage_mode.log"
    site_hup = tmp_path / "site_sighup_before_rename"
    site_hup.mkdir()
    (site_hup / "sitecustomize.py").write_text(
        "import os, pathlib, signal, stat\n"
        f"_PARENT = pathlib.Path({str(parent)!r})\n"
        f"_FIRED = pathlib.Path({str(hup_fired)!r})\n"
        f"_MLOG = pathlib.Path({str(hup_mode_log)!r})\n"
        "_orig_lstat = os.lstat\n"
        "def _wrapped_lstat(path, *a, **kw):\n"
        "    res = _orig_lstat(path, *a, **kw)\n"
        "    if path == 'requirements-nemotron.lock' and kw.get('dir_fd') is not None and not _FIRED.exists():\n"
        "        stages = list(_PARENT.glob('.stage_code.*'))\n"
        "        if stages:\n"
        "            _MLOG.write_text(oct(stat.S_IMODE(stages[0].lstat().st_mode)), encoding='utf-8')\n"
        "        _FIRED.write_text('1', encoding='utf-8')\n"
        "        os.kill(os.getpid(), signal.SIGHUP)\n"
        "    return res\n"
        "os.lstat = _wrapped_lstat\n",
        encoding="utf-8",
    )
    out_hup = subprocess.run(
        ["bash", "-c", 'umask 022 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest_hup)],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path), "PYTHONPATH": str(site_hup)},
    )
    assert hup_fired.exists(), "перехватчик SIGHUP до rename не сработал"
    assert out_hup.returncode == 128 + int(signal.SIGHUP), (out_hup.returncode, out_hup.stderr)
    assert hup_mode_log.read_text(encoding="utf-8") == "0o700"
    assert not dest_hup.exists()
    assert not list(parent.glob(".stage_code.*"))


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS acl_get_entry семантика (-1/EINVAL vs 0)")
@pytest.mark.parametrize(
    "case,entry_rc,entry_errno,expect_ok",
    [
        ("empty_einval", -1, "EINVAL", True),
        ("present_entry", 0, "ZERO", False),
        ("unexpected_enomem", -1, "ENOMEM", False),
        ("unexpected_zero_errno", -1, "ZERO", False),
    ],
)
def test_stage_code_macos_acl_get_entry_empty_vs_present_vs_unexpected_error(
    tmp_path, case, entry_rc, entry_errno, expect_ok
):
    """Проверка macOS `acl_get_entry(acl, 0, &entry)`: пустой ACL (`-1/EINVAL`)
    допускается, наличие записи (`0`) и любая неожиданная ошибка (`-1/ENOMEM`,
    `-1/0`) дают отказ без инверсии."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / f"staged_{case}"

    site_dir = tmp_path / f"site_acl_entry_{case}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import ctypes, errno\n"
        f"_RC = {entry_rc!r}\n"
        f"_ERR_NAME = {entry_errno!r}\n"
        "_ERR = 0 if _ERR_NAME == 'ZERO' else getattr(errno, _ERR_NAME)\n"
        "_orig_cdll = ctypes.CDLL\n"
        "class _WrappedLibc:\n"
        "    def __init__(self, inner):\n"
        "        self._inner = inner\n"
        "    def __getattr__(self, name):\n"
        "        attr = getattr(self._inner, name)\n"
        "        if name == 'acl_get_fd_np':\n"
        "            class _F:\n"
        "                def __call__(_s, fd, acl_type):\n"
        "                    return 0x1234\n"
        "                def __setattr__(_s, k, v):\n"
        "                    setattr(attr, k, v)\n"
        "            return _F()\n"
        "        if name == 'acl_get_entry':\n"
        "            class _F:\n"
        "                def __call__(_s, acl, entry_id, out_ptr):\n"
        "                    ctypes.set_errno(_ERR)\n"
        "                    return _RC\n"
        "                def __setattr__(_s, k, v):\n"
        "                    setattr(attr, k, v)\n"
        "            return _F()\n"
        "        if name == 'acl_free':\n"
        "            class _F:\n"
        "                def __call__(_s, acl):\n"
        "                    return 0\n"
        "                def __setattr__(_s, k, v):\n"
        "                    setattr(attr, k, v)\n"
        "            return _F()\n"
        "        return attr\n"
        "ctypes.CDLL = lambda *a, **k: _WrappedLibc(_orig_cdll(*a, **k))\n",
        encoding="utf-8",
    )
    out = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    if expect_ok:
        assert out.returncode == 0, out.stderr
        assert (dest / "src" / "app_mod.py").is_file()
    else:
        assert out.returncode != 0
        assert not dest.exists()
        assert not list(priv.glob(".stage_code.*"))


@pytest.mark.parametrize("sig", [signal.SIGHUP, signal.SIGTERM, signal.SIGINT])
def test_stage_code_cleans_empty_stage_dir_on_signal_right_after_mkdir(tmp_path, sig):
    """Регрессия: `SIGHUP`/`SIGTERM`/`SIGINT` сразу после `os.mkdir(out_name)`
    до выставления `out_owned = True` не оставляет пустую `.stage_code.*`."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / "staged"
    fired = tmp_path / "mkdir_sig_fired"

    site_dir = tmp_path / f"site_sig_after_mkdir_{int(sig)}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_SIG = {int(sig)!r}\n"
        f"_FIRED = pathlib.Path({str(fired)!r})\n"
        "_orig_mkdir = os.mkdir\n"
        "def _wrapped_mkdir(path, mode=0o777, *a, **kw):\n"
        "    res = _orig_mkdir(path, mode, *a, **kw)\n"
        "    if isinstance(path, str) and path.startswith('.stage_code.') and not _FIRED.exists():\n"
        "        _FIRED.write_text('1', encoding='utf-8')\n"
        "        os.kill(os.getpid(), _SIG)\n"
        "    return res\n"
        "os.mkdir = _wrapped_mkdir\n",
        encoding="utf-8",
    )
    out = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    assert fired.exists(), "перехватчик сигнала после os.mkdir не сработал"
    assert out.returncode == 128 + int(sig), (out.returncode, out.stderr)
    assert not dest.exists()
    assert not list(priv.glob(".stage_code.*"))
    assert not list(tmp_path.glob(".stage_code.*"))


def test_stage_code_signal_after_mkdir_with_substitution_does_not_delete_foreign(tmp_path):
    """Если после `os.mkdir(out_name)` одновременно произошла подмена чужим
    непустым каталогом и пришёл `SIGHUP`, владение не закрепляется и чужой
    каталог сохраняется."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / "staged"
    moved_old = tmp_path / "moved_old_mkdir"
    sub_path_file = tmp_path / "sub_path"
    fired = tmp_path / "fired"

    site_dir = tmp_path / "site_mkdir_sub_and_hup"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib, signal\n"
        f"_PRIV = pathlib.Path({str(priv)!r})\n"
        f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
        f"_PFILE = pathlib.Path({str(sub_path_file)!r})\n"
        f"_FIRED = pathlib.Path({str(fired)!r})\n"
        "_orig_mkdir = os.mkdir\n"
        "def _wrapped_mkdir(path, mode=0o777, *a, **kw):\n"
        "    res = _orig_mkdir(path, mode, *a, **kw)\n"
        "    if isinstance(path, str) and path.startswith('.stage_code.') and not _FIRED.exists():\n"
        "        target = _PRIV / path\n"
        "        os.rename(target, _MOVED)\n"
        "        _orig_mkdir(target, 0o700)\n"
        "        (target / 'foreign.txt').write_text('keep-foreign', encoding='utf-8')\n"
        "        _PFILE.write_text(str(target), encoding='utf-8')\n"
        "        _FIRED.write_text('1', encoding='utf-8')\n"
        "        os.kill(os.getpid(), signal.SIGHUP)\n"
        "    return res\n"
        "os.mkdir = _wrapped_mkdir\n",
        encoding="utf-8",
    )
    out = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    assert fired.exists()
    assert out.returncode != 0
    assert not dest.exists()
    substituted = pathlib.Path(sub_path_file.read_text(encoding="utf-8"))
    assert (substituted / "foreign.txt").read_text(encoding="utf-8") == "keep-foreign"


def test_stage_code_completes_cleanup_on_second_sighup_during_first_unlink(tmp_path):
    """Регрессия: повторный `SIGHUP` на первом `os.unlink` во время очистки
    после `SIGTERM` перед публикацией не обрывает `finally` и не оставляет
    приватную папку с файлами."""
    repo = _make_repo(tmp_path, with_demo=True)
    for i in range(15):
        (repo / "src" / f"extra_{i}.py").write_text(f"v = {i}\n", encoding="utf-8")
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / "staged"
    term_flag = tmp_path / "term_sent"
    hup_flag = tmp_path / "hup_sent"

    site_dir = tmp_path / "site_second_hup_on_unlink"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib, signal\n"
        f"_TERM = pathlib.Path({str(term_flag)!r})\n"
        f"_HUP = pathlib.Path({str(hup_flag)!r})\n"
        "_orig_lstat = os.lstat\n"
        "_orig_unlink = os.unlink\n"
        "def _wrapped_lstat(path, *a, **kw):\n"
        "    res = _orig_lstat(path, *a, **kw)\n"
        "    if path == 'requirements-nemotron.lock' and kw.get('dir_fd') is not None and not _TERM.exists():\n"
        "        _TERM.write_text('1', encoding='utf-8')\n"
        "        os.kill(os.getpid(), signal.SIGTERM)\n"
        "    return res\n"
        "def _wrapped_unlink(path, *a, **kw):\n"
        "    if not _HUP.exists():\n"
        "        _HUP.write_text('1', encoding='utf-8')\n"
        "        os.kill(os.getpid(), signal.SIGHUP)\n"
        "    return _orig_unlink(path, *a, **kw)\n"
        "os.lstat = _wrapped_lstat\n"
        "os.unlink = _wrapped_unlink\n",
        encoding="utf-8",
    )
    out = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    assert term_flag.exists(), "первый SIGTERM перед публикацией не сработал"
    assert hup_flag.exists(), "повторный SIGHUP на первом unlink не сработал"
    assert out.returncode == 128 + int(signal.SIGTERM), (out.returncode, out.stderr)
    assert not dest.exists()
    assert not list(priv.glob(".stage_code.*"))
    assert not list(tmp_path.glob(".stage_code.*"))


def test_stage_code_refuses_non_root_parent_cycle_while_allowing_fs_root(tmp_path):
    """Нештатный цикл предков длины >= 2 (`A -> B -> A`) в `fd_inside_roots`
    отвергается fail-closed, тогда как корень ФС (самопетля `prev_key == key`)
    завершает обход штатно."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / "staged"
    cycle_hit = tmp_path / "cycle_hit"

    site_dir = tmp_path / "site_parent_cycle"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_HIT = pathlib.Path({str(cycle_hit)!r})\n"
        "_orig_open = os.open\n"
        "_orig_fstat = os.fstat\n"
        "_cycle_fds = {}\n"
        "_step = 0\n"
        "class _FakeSt:\n"
        "    def __init__(self, st, ino):\n"
        "        self._st = st\n"
        "        self.st_ino = ino\n"
        "        self.st_dev = 777777\n"
        "    def __getattr__(self, k):\n"
        "        return getattr(self._st, k)\n"
        "def _wrapped_open(path, *a, **kw):\n"
        "    global _step\n"
        "    fd = _orig_open(path, *a, **kw)\n"
        "    if path == '..' and 'dir_fd' in kw:\n"
        "        _step += 1\n"
        "        _cycle_fds[fd] = 900001 if (_step % 2 == 1) else 900002\n"
        "        if _step >= 3:\n"
        "            _HIT.write_text('1', encoding='utf-8')\n"
        "    return fd\n"
        "def _wrapped_fstat(fd):\n"
        "    st = _orig_fstat(fd)\n"
        "    if fd in _cycle_fds:\n"
        "        return _FakeSt(st, _cycle_fds[fd])\n"
        "    return st\n"
        "os.open = _wrapped_open\n"
        "os.fstat = _wrapped_fstat\n",
        encoding="utf-8",
    )
    out = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    assert cycle_hit.exists(), "инъекция цикла предков не дошла до повтора"
    assert out.returncode != 0
    assert not dest.exists()
    assert not list(priv.glob(".stage_code.*"))

    # Контроль: на настоящем корне ФС (самопетля key == prev_key) упаковка проходит.
    out_ok = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
        },
    )
    assert out_ok.returncode == 0, out_ok.stderr
    assert (dest / "src" / "app_mod.py").is_file()


def test_stage_code_check_parent_enforces_owner_dir_without_foreign_write_symlink_or_acl(tmp_path):
    """Режим `--check-parent` (переиспользуется `app/make_app.sh` для `build`):
    принимает защищённый `0755`/`0700` каталог владельца без ACL, отвергает
    `0770`/`0777`, симлинк, разрешающую macOS ACL и ошибку проверки ACL, не
    меняя права и не удаляя файлы."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверки прав")
    repo = _make_repo(tmp_path, with_demo=False)
    base_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)}

    def _chk(target: pathlib.Path, *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(repo / "app" / "stage_code.sh"), "--check-parent", str(target)],
            capture_output=True,
            text=True,
            timeout=30,
            env=env or base_env,
        )

    # 1) Защищённый штатный 0755 и 0700 (включая "." и создание отсутствующего каталога) -> OK.
    for mode in (0o755, 0o700):
        ok_dir = tmp_path / f"ok_{mode:o}"
        ok_dir.mkdir(mode=mode)
        ok_dir.chmod(mode)
        r = _chk(ok_dir)
        assert r.returncode == 0, r.stderr
        assert stat.S_IMODE(ok_dir.lstat().st_mode) == mode
        r_dot = subprocess.run(
            ["bash", str(repo / "app" / "stage_code.sh"), "--check-parent", "."],
            cwd=str(ok_dir),
            capture_output=True,
            text=True,
            timeout=30,
            env=base_env,
        )
        assert r_dot.returncode == 0, r_dot.stderr
    fresh_dir = tmp_path / "fresh_build"
    assert _chk(fresh_dir).returncode == 0
    assert fresh_dir.is_dir() and not fresh_dir.is_symlink()
    assert (stat.S_IMODE(fresh_dir.lstat().st_mode) & 0o022) == 0

    # 2) Чужая запись (0770, 0777) -> отказ без изменения прав и без удаления содержимого.
    for bad_mode in (0o770, 0o777):
        bad_dir = tmp_path / f"bad_{bad_mode:o}"
        bad_dir.mkdir(mode=bad_mode)
        bad_dir.chmod(bad_mode)
        marker = bad_dir / "keep.txt"
        marker.write_text("keep", encoding="utf-8")
        try:
            r = _chk(bad_dir)
            assert r.returncode != 0
            assert stat.S_IMODE(bad_dir.lstat().st_mode) == bad_mode
            assert marker.read_text(encoding="utf-8") == "keep"
        finally:
            bad_dir.chmod(0o755)

    # 3) Симлинк (живой и битый) -> отказ без изменения ссылки и цели.
    real_t = tmp_path / "real_target"
    real_t.mkdir(mode=0o700)
    real_t.chmod(0o700)
    (real_t / "keep.txt").write_text("stay", encoding="utf-8")
    live_sym = tmp_path / "live_sym"
    live_sym.symlink_to(real_t)
    broken_sym = tmp_path / "broken_sym"
    broken_sym.symlink_to("/nonexistent/charoite/build")
    assert _chk(live_sym).returncode != 0
    assert live_sym.is_symlink() and (real_t / "keep.txt").read_text(encoding="utf-8") == "stay"
    assert _chk(broken_sym).returncode != 0
    assert broken_sym.is_symlink()

    # 4) Разрешающая macOS ACL на 0755 -> отказ.
    if sys.platform == "darwin":
        acl_dir = tmp_path / "acl_0755"
        acl_dir.mkdir(mode=0o755)
        acl_dir.chmod(0o755)
        r_acl = subprocess.run(
            ["/bin/chmod", "+a", "everyone allow list,add_file,add_subdirectory,delete_child", str(acl_dir)],
            capture_output=True,
            text=True,
        )
        if r_acl.returncode == 0:
            assert _chk(acl_dir).returncode != 0

    # 5) Ошибка проверки ACL -> fail-closed отказ.
    ok_for_err = tmp_path / "ok_for_acl_err"
    ok_for_err.mkdir(mode=0o700)
    ok_for_err.chmod(0o700)
    site_dir = tmp_path / "site_check_parent_acl_err"
    site_dir.mkdir()
    if sys.platform == "darwin":
        (site_dir / "sitecustomize.py").write_text(
            "import ctypes, errno\n"
            "_orig = ctypes.CDLL\n"
            "class _W:\n"
            "    def __init__(self, inner): self._i = inner\n"
            "    def __getattr__(self, name):\n"
            "        attr = getattr(self._i, name)\n"
            "        if name == 'acl_get_fd_np':\n"
            "            class _F:\n"
            "                def __call__(_s, fd, t): ctypes.set_errno(errno.EACCES); return 0\n"
            "                def __setattr__(_s, k, v): setattr(attr, k, v)\n"
            "            return _F()\n"
            "        return attr\n"
            "ctypes.CDLL = lambda *a, **k: _W(_orig(*a, **k))\n",
            encoding="utf-8",
        )
    else:
        (site_dir / "sitecustomize.py").write_text(
            "import errno, os\n"
            "def _err(fd, attr, *a, **k): raise PermissionError(errno.EACCES, 'denied')\n"
            "os.getxattr = _err\n",
            encoding="utf-8",
        )
    assert _chk(ok_for_err, env={**base_env, "PYTHONPATH": str(site_dir)}).returncode != 0


@pytest.mark.parametrize(
    "case",
    [
        "clean_emfile",
        "clean_eio_open",
        "emfile_empty_0700_sub",
        "eio_open_empty_0700_sub",
        "open_ok_empty_0700_sub",
        "emfile_unproven_lstat_err",
        "emfile_nonempty_sub",
        "emfile_0755_sub",
        "emfile_symlink_sub",
    ],
)
def test_stage_code_cleans_own_empty_dir_on_emfile_after_mkdir_without_deleting_substitution(tmp_path, case):
    """Отказ `os.open(out_name)` (`EMFILE` или разовый `EIO`) сразу после
    `os.mkdir(out_name)` убирает свой пустой `0700` каталог только при совпадении
    `(dev, ino)` с зафиксированным сразу после `mkdir`, и НЕ удаляет подменённый
    пустой `0700` того же владельца, непустой каталог, каталог `0755`, симлинк
    или объект с недоказанной идентичностью."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверки прав")
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / f"staged_{case}"
    moved_old = tmp_path / f"moved_{case}"
    decoy = tmp_path / f"decoy_{case}"
    decoy.mkdir()
    (decoy / "keep.txt").write_text("decoy-keep", encoding="utf-8")
    hit = tmp_path / f"hit_{case}"
    lstat_err_hit = tmp_path / f"lstat_err_{case}"
    lstat_before_open = tmp_path / f"lstat_before_open_{case}"
    sub_path_file = tmp_path / f"sub_path_{case}"

    site_dir = tmp_path / f"site_{case}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import errno, os, pathlib\n"
        f"_CASE = {case!r}\n"
        f"_PRIV = pathlib.Path({str(priv)!r})\n"
        f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
        f"_DECOY = pathlib.Path({str(decoy)!r})\n"
        f"_HIT = pathlib.Path({str(hit)!r})\n"
        f"_LHIT = pathlib.Path({str(lstat_err_hit)!r})\n"
        f"_LBO = pathlib.Path({str(lstat_before_open)!r})\n"
        f"_PFILE = pathlib.Path({str(sub_path_file)!r})\n"
        "_orig_lstat = os.lstat\n"
        "def _wrapped_lstat(path, *a, **kw):\n"
        "    if (\n"
        "        _CASE == 'emfile_unproven_lstat_err'\n"
        "        and isinstance(path, str)\n"
        "        and path.startswith('.stage_code.')\n"
        "        and not _LHIT.exists()\n"
        "    ):\n"
        "        _LHIT.write_text('1', encoding='utf-8')\n"
        "        raise OSError(errno.EIO, 'Input/output error')\n"
        "    return _orig_lstat(path, *a, **kw)\n"
        "os.lstat = _wrapped_lstat\n"
        "_orig_open = os.open\n"
        "def _wrapped_open(path, *a, **kw):\n"
        "    if isinstance(path, str) and path.startswith('.stage_code.') and not _HIT.exists():\n"
        "        target = _PRIV / path\n"
        "        if _CASE == 'emfile_unproven_lstat_err':\n"
        "            if _LHIT.exists():\n"
        "                _LBO.write_text('1', encoding='utf-8')\n"
        "            _PFILE.write_text(str(target), encoding='utf-8')\n"
        "        elif _CASE not in ('clean_emfile', 'clean_eio_open'):\n"
        "            os.rename(target, _MOVED)\n"
        "            if _CASE in ('emfile_empty_0700_sub', 'eio_open_empty_0700_sub', 'open_ok_empty_0700_sub'):\n"
        "                os.mkdir(target, 0o700)\n"
        "                os.chmod(target, 0o700)\n"
        "            elif _CASE == 'emfile_nonempty_sub':\n"
        "                os.mkdir(target, 0o700)\n"
        "                os.chmod(target, 0o700)\n"
        "                (target / 'foreign.txt').write_text('keep-foreign', encoding='utf-8')\n"
        "            elif _CASE == 'emfile_0755_sub':\n"
        "                os.mkdir(target, 0o755)\n"
        "                os.chmod(target, 0o755)\n"
        "            else:\n"
        "                target.symlink_to(_DECOY)\n"
        "            _PFILE.write_text(str(target), encoding='utf-8')\n"
        "        _HIT.write_text('1', encoding='utf-8')\n"
        "        if _CASE == 'open_ok_empty_0700_sub':\n"
        "            return _orig_open(path, *a, **kw)\n"
        "        if _CASE in ('clean_eio_open', 'eio_open_empty_0700_sub'):\n"
        "            raise OSError(errno.EIO, 'Input/output error')\n"
        "        raise OSError(errno.EMFILE, 'Too many open files')\n"
        "    return _orig_open(path, *a, **kw)\n"
        "os.open = _wrapped_open\n",
        encoding="utf-8",
    )
    out = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    assert hit.exists(), "перехватчик os.open после os.mkdir не сработал"
    assert out.returncode != 0
    assert not dest.exists()
    if case in ("clean_emfile", "clean_eio_open"):
        assert not list(priv.glob(".stage_code.*"))
    elif case == "emfile_unproven_lstat_err":
        assert lstat_err_hit.exists(), "перехватчик ошибки lstat сразу после mkdir не сработал"
        assert lstat_before_open.exists(), "фиксация идентичности через lstat должна выполняться до os.open"
        kept = pathlib.Path(sub_path_file.read_text(encoding="utf-8"))
        assert kept.is_dir() and not kept.is_symlink()
        assert stat.S_IMODE(kept.lstat().st_mode) == 0o700
    else:
        assert moved_old.is_dir() and not moved_old.is_symlink()
        substituted = pathlib.Path(sub_path_file.read_text(encoding="utf-8"))
        if case in ("emfile_empty_0700_sub", "eio_open_empty_0700_sub", "open_ok_empty_0700_sub"):
            assert substituted.is_dir() and not substituted.is_symlink()
            assert stat.S_IMODE(substituted.lstat().st_mode) == 0o700
            assert list(substituted.iterdir()) == []
            assert substituted.lstat().st_ino != moved_old.lstat().st_ino
        elif case == "emfile_nonempty_sub":
            assert (substituted / "foreign.txt").read_text(encoding="utf-8") == "keep-foreign"
        elif case == "emfile_0755_sub":
            assert substituted.is_dir() and not substituted.is_symlink()
            assert stat.S_IMODE(substituted.lstat().st_mode) == 0o755
        else:
            assert substituted.is_symlink()
            assert os.readlink(substituted) == str(decoy)
            assert (decoy / "keep.txt").read_text(encoding="utf-8") == "decoy-keep"


@pytest.mark.parametrize("case", ["clean_eio", "eio_swapped_empty_0700", "eio_swapped_symlink"])
def test_stage_code_cleans_own_empty_dir_on_eio_listdir_without_deleting_swapped_name(tmp_path, case):
    """Отказ первого `os.listdir(out_fd)` с `EIO` убирает свой пустой `0700`
    каталог при подтверждённом совпадении inode, но НЕ удаляет подменённое
    имя (даже пустой `0700` каталог или симлинк)."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / f"staged_{case}"
    moved_old = tmp_path / f"moved_{case}"
    decoy = tmp_path / f"decoy_{case}"
    decoy.mkdir()
    (decoy / "keep.txt").write_text("decoy-keep", encoding="utf-8")
    hit = tmp_path / f"hit_{case}"
    sub_path_file = tmp_path / f"sub_path_{case}"

    site_dir = tmp_path / f"site_{case}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import errno, os, pathlib\n"
        f"_CASE = {case!r}\n"
        f"_PRIV = pathlib.Path({str(priv)!r})\n"
        f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
        f"_DECOY = pathlib.Path({str(decoy)!r})\n"
        f"_HIT = pathlib.Path({str(hit)!r})\n"
        f"_PFILE = pathlib.Path({str(sub_path_file)!r})\n"
        "_orig_listdir = os.listdir\n"
        "def _wrapped_listdir(path='.'):\n"
        "    if isinstance(path, int) and not _HIT.exists():\n"
        "        if _CASE != 'clean_eio':\n"
        "            stages = list(_PRIV.glob('.stage_code.*'))\n"
        "            if stages:\n"
        "                target = stages[0]\n"
        "                os.rename(target, _MOVED)\n"
        "                if _CASE == 'eio_swapped_empty_0700':\n"
        "                    os.mkdir(target, 0o700)\n"
        "                    os.chmod(target, 0o700)\n"
        "                else:\n"
        "                    target.symlink_to(_DECOY)\n"
        "                _PFILE.write_text(str(target), encoding='utf-8')\n"
        "        _HIT.write_text('1', encoding='utf-8')\n"
        "        raise OSError(errno.EIO, 'Input/output error')\n"
        "    return _orig_listdir(path)\n"
        "os.listdir = _wrapped_listdir\n",
        encoding="utf-8",
    )
    out = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    assert hit.exists(), "перехватчик EIO на первом os.listdir не сработал"
    assert out.returncode != 0
    assert not dest.exists()
    if case == "clean_eio":
        assert not list(priv.glob(".stage_code.*"))
    else:
        assert moved_old.is_dir() and not moved_old.is_symlink()
        substituted = pathlib.Path(sub_path_file.read_text(encoding="utf-8"))
        if case == "eio_swapped_empty_0700":
            assert substituted.is_dir() and not substituted.is_symlink()
            assert stat.S_IMODE(substituted.lstat().st_mode) == 0o700
            assert list(substituted.iterdir()) == []
            assert substituted.lstat().st_ino != moved_old.lstat().st_ino
        else:
            assert substituted.is_symlink()
            assert os.readlink(substituted) == str(decoy)
            assert (decoy / "keep.txt").read_text(encoding="utf-8") == "decoy-keep"


@pytest.mark.parametrize(
    "case",
    [
        "clean_eio_and_retry",
        "eio_swapped_empty_0700",
        "eio_swapped_nonempty",
        "eio_swapped_symlink",
        "eio_with_sighup",
    ],
)
def test_stage_code_rolls_back_dest_on_final_fchmod_eio_without_deleting_foreign_inode(tmp_path, case):
    """Отказ финального `os.fchmod(out_fd, default_dir_mode)` с `EIO` после
    `rename`: откатывает только свой inode в `dest`, сохраняет приватность
    `0700` до `fchmod`, не удаляет подменённый `dest` (пустой `0700`, непустой
    или симлинк), корректно завершает откат при `SIGHUP` и допускает успешный
    повторный запуск на тот же `dest`."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверки прав")
    repo = _make_repo(tmp_path, with_demo=True)
    parent = tmp_path / f"parent_{case}"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)
    dest = parent / "staged"
    moved_old = tmp_path / f"moved_{case}"
    decoy = tmp_path / f"decoy_{case}"
    decoy.mkdir()
    (decoy / "keep.txt").write_text("decoy-keep", encoding="utf-8")
    hit = tmp_path / f"hit_{case}"
    mode_log = tmp_path / f"mode_{case}"

    site_dir = tmp_path / f"site_fchmod_{case}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import errno, os, pathlib, signal, stat\n"
        f"_CASE = {case!r}\n"
        f"_DEST = pathlib.Path({str(dest)!r})\n"
        f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
        f"_DECOY = pathlib.Path({str(decoy)!r})\n"
        f"_HIT = pathlib.Path({str(hit)!r})\n"
        f"_MLOG = pathlib.Path({str(mode_log)!r})\n"
        "_orig_fchmod = os.fchmod\n"
        "def _wrapped_fchmod(fd, mode):\n"
        "    if not _HIT.exists() and _DEST.exists():\n"
        "        try:\n"
        "            st_fd = os.fstat(fd)\n"
        "            st_dest = _DEST.lstat()\n"
        "        except OSError:\n"
        "            st_fd = st_dest = None\n"
        "        if st_fd is not None and (st_fd.st_dev, st_fd.st_ino) == (st_dest.st_dev, st_dest.st_ino):\n"
        "            _MLOG.write_text(oct(stat.S_IMODE(st_fd.st_mode)), encoding='utf-8')\n"
        "            if _CASE == 'eio_swapped_empty_0700':\n"
        "                os.rename(_DEST, _MOVED)\n"
        "                os.mkdir(_DEST, 0o700)\n"
        "                os.chmod(_DEST, 0o700)\n"
        "            elif _CASE == 'eio_swapped_nonempty':\n"
        "                os.rename(_DEST, _MOVED)\n"
        "                os.mkdir(_DEST, 0o700)\n"
        "                os.chmod(_DEST, 0o700)\n"
        "                (_DEST / 'foreign.txt').write_text('keep-foreign', encoding='utf-8')\n"
        "            elif _CASE == 'eio_swapped_symlink':\n"
        "                os.rename(_DEST, _MOVED)\n"
        "                _DEST.symlink_to(_DECOY)\n"
        "            elif _CASE == 'eio_with_sighup' and hasattr(signal, 'SIGHUP'):\n"
        "                os.kill(os.getpid(), signal.SIGHUP)\n"
        "            _HIT.write_text('1', encoding='utf-8')\n"
        "            raise OSError(errno.EIO, 'Input/output error')\n"
        "    return _orig_fchmod(fd, mode)\n"
        "os.fchmod = _wrapped_fchmod\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(site_dir),
    }
    out = subprocess.run(
        ["bash", "-c", 'umask 022 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert hit.exists(), "перехватчик EIO на финальном os.fchmod после rename не сработал"
    assert mode_log.read_text(encoding="utf-8") == "0o700"
    assert out.returncode != 0
    assert not list(parent.glob(".stage_code.*"))

    if case in ("clean_eio_and_retry", "eio_with_sighup"):
        assert not dest.exists() and not dest.is_symlink()
        retry = subprocess.run(
            ["bash", "-c", 'umask 022 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest)],
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)},
        )
        assert retry.returncode == 0, retry.stderr
        assert stat.S_IMODE(dest.lstat().st_mode) == 0o755
        assert (dest / "src" / "app_mod.py").read_bytes() == b"\x00\x01\xffmod\n"
        assert (dest / "scripts" / "install_engine.py").is_file()
        assert (dest / "config" / "config.example.yaml").is_file()
        assert (dest / "pyproject.toml").is_file()
        assert (dest / "requirements-nemotron.lock").is_file()
        assert not list(parent.glob(".stage_code.*"))
    else:
        assert moved_old.is_dir() and not moved_old.is_symlink()
        if case == "eio_swapped_empty_0700":
            assert dest.is_dir() and not dest.is_symlink()
            assert stat.S_IMODE(dest.lstat().st_mode) == 0o700
            assert list(dest.iterdir()) == []
            assert dest.lstat().st_ino != moved_old.lstat().st_ino
        elif case == "eio_swapped_nonempty":
            assert dest.is_dir() and not dest.is_symlink()
            assert (dest / "foreign.txt").read_text(encoding="utf-8") == "keep-foreign"
        else:
            assert dest.is_symlink()
            assert os.readlink(dest) == str(decoy)
            assert (decoy / "keep.txt").read_text(encoding="utf-8") == "decoy-keep"


@pytest.mark.parametrize("when", ["before_lstat", "before_rename"])
def test_stage_code_refuses_out_name_substitution_right_before_rename_and_keeps_foreign(tmp_path, when):
    """Подмена `out_name` непосредственно перед `rename` (до проверки `lstat`
    или между `lstat` и `renameatx_np`/`renameat2`) не должна давать успех с
    пустым `dest`: скрипт отказывает и сохраняет подменённый чужой каталог."""
    repo = _make_repo(tmp_path, with_demo=False)
    priv = tmp_path / "priv_tmp"
    priv.mkdir(mode=0o700)
    priv.chmod(0o700)
    dest = tmp_path / f"staged_{when}"
    moved_old = tmp_path / f"moved_{when}"
    hit = tmp_path / f"hit_{when}"
    sub_name_file = tmp_path / f"sub_{when}"

    site_dir = tmp_path / f"site_sub_{when}"
    site_dir.mkdir()
    if when == "before_lstat":
        (site_dir / "sitecustomize.py").write_text(
            "import os, pathlib\n"
            f"_PRIV = pathlib.Path({str(priv)!r})\n"
            f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
            f"_HIT = pathlib.Path({str(hit)!r})\n"
            f"_SFILE = pathlib.Path({str(sub_name_file)!r})\n"
            "_orig_lstat = os.lstat\n"
            "def _wrapped_lstat(path, *a, **kw):\n"
            "    res = _orig_lstat(path, *a, **kw)\n"
            "    if path == 'requirements-nemotron.lock' and kw.get('dir_fd') is not None and not _HIT.exists():\n"
            "        stages = list(_PRIV.glob('.stage_code.*'))\n"
            "        if stages:\n"
            "            t = stages[0]\n"
            "            os.rename(t, _MOVED)\n"
            "            os.mkdir(t, 0o700)\n"
            "            (t / 'foreign.txt').write_text('keep-before-lstat', encoding='utf-8')\n"
            "            _SFILE.write_text(str(t), encoding='utf-8')\n"
            "            _HIT.write_text('1', encoding='utf-8')\n"
            "    return res\n"
            "os.lstat = _wrapped_lstat\n",
            encoding="utf-8",
        )
    else:
        (site_dir / "sitecustomize.py").write_text(
            "import ctypes, os, pathlib\n"
            f"_PRIV = pathlib.Path({str(priv)!r})\n"
            f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
            f"_HIT = pathlib.Path({str(hit)!r})\n"
            "_orig_cdll = ctypes.CDLL\n"
            "class _W:\n"
            "    def __init__(self, i): self._i = i\n"
            "    def __getattr__(self, n):\n"
            "        a = getattr(self._i, n)\n"
            "        if n in ('renameatx_np', 'renameat2'):\n"
            "            class _F:\n"
            "                def __call__(_s, sfd, sn, dfd, dn, fl):\n"
            "                    if not _HIT.exists():\n"
            "                        t = _PRIV / os.fsdecode(sn)\n"
            "                        os.rename(t, _MOVED)\n"
            "                        os.mkdir(t, 0o700)\n"
            "                        (t / 'foreign.txt').write_text('keep-before-rename', encoding='utf-8')\n"
            "                        _HIT.write_text('1', encoding='utf-8')\n"
            "                    return a(sfd, sn, dfd, dn, fl)\n"
            "                def __setattr__(_s, k, v): setattr(a, k, v)\n"
            "            return _F()\n"
            "        return a\n"
            "ctypes.CDLL = lambda *a, **k: _W(_orig_cdll(*a, **k))\n",
            encoding="utf-8",
        )

    out = _run_stage(
        repo,
        dest,
        env={
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(tmp_path),
            "TMPDIR": str(priv),
            "PYTHONPATH": str(site_dir),
        },
    )
    assert hit.exists(), f"перехватчик подмены {when} не сработал"
    assert out.returncode != 0
    if when == "before_lstat":
        assert not dest.exists()
        kept = pathlib.Path(sub_name_file.read_text(encoding="utf-8"))
        assert (kept / "foreign.txt").read_text(encoding="utf-8") == "keep-before-lstat"
    else:
        assert (dest / "foreign.txt").read_text(encoding="utf-8") == "keep-before-rename"
        assert not (dest / "pyproject.toml").exists()


@pytest.mark.parametrize(
    "case",
    [
        "transient_eio_and_retry",
        "transient_eio_foreign_dir_kept",
        "transient_eio_foreign_empty_0700_kept",
        "persistent_eio_foreign_kept",
    ],
)
def test_stage_code_cleans_own_dest_on_transient_post_rename_lstat_eio_and_keeps_foreign(tmp_path, case):
    """Разовый `EIO` на `os.lstat(dest_name, dir_fd=dest_parent_fd)` после
    успешного `rename` повторно сверяет `(dev, ino)` по `out_fd` и удаляет
    доказанно свой пустой `dest`, позволяя второму обычному запуску пройти с 0;
    при подмене `dest` чужим каталогом (включая пустой `0700`) или постоянном
    `EIO` чужой каталог сохраняется без удаления."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверки прав")
    repo = _make_repo(tmp_path, with_demo=False)
    parent = tmp_path / f"parent_{case}"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)
    dest = parent / "staged"
    moved_old = tmp_path / f"moved_{case}"
    hit = tmp_path / f"hit_{case}"

    site_dir = tmp_path / f"site_post_rename_lstat_{case}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import errno, os, pathlib\n"
        f"_CASE = {case!r}\n"
        f"_DEST = pathlib.Path({str(dest)!r})\n"
        f"_DEST_NAME = {dest.name!r}\n"
        f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
        f"_HIT = pathlib.Path({str(hit)!r})\n"
        "_orig_lstat = os.lstat\n"
        "def _wrapped_lstat(path, *a, **kw):\n"
        "    if path == _DEST_NAME and kw.get('dir_fd') is not None and _DEST.exists():\n"
        "        if not _HIT.exists():\n"
        "            if _CASE != 'transient_eio_and_retry':\n"
        "                os.rename(_DEST, _MOVED)\n"
        "                os.mkdir(_DEST, 0o700)\n"
        "                os.chmod(_DEST, 0o700)\n"
        "                if _CASE in ('transient_eio_foreign_dir_kept', 'persistent_eio_foreign_kept'):\n"
        "                    (_DEST / 'foreign.txt').write_text('keep-foreign', encoding='utf-8')\n"
        "            _HIT.write_text('1', encoding='utf-8')\n"
        "            raise OSError(errno.EIO, 'Input/output error')\n"
        "        if _CASE == 'persistent_eio_foreign_kept':\n"
        "            raise OSError(errno.EIO, 'Input/output error')\n"
        "    return _orig_lstat(path, *a, **kw)\n"
        "os.lstat = _wrapped_lstat\n",
        encoding="utf-8",
    )
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHONPATH": str(site_dir),
    }
    out = subprocess.run(
        ["bash", "-c", 'umask 022 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )
    assert hit.exists(), "перехватчик EIO на os.lstat(dest_name) после rename не сработал"
    assert out.returncode != 0
    assert not list(parent.glob(".stage_code.*"))

    if case == "transient_eio_and_retry":
        assert not dest.exists() and not dest.is_symlink()
        retry = subprocess.run(
            ["bash", "-c", 'umask 022 && exec bash "$1" "$2"', "_", str(repo / "app" / "stage_code.sh"), str(dest)],
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(tmp_path)},
        )
        assert retry.returncode == 0, retry.stderr
        assert stat.S_IMODE(dest.lstat().st_mode) == 0o755
        assert (dest / "pyproject.toml").is_file()
        assert (dest / "requirements-nemotron.lock").is_file()
        assert (dest / "config" / "config.example.yaml").is_file()
        assert not list(parent.glob(".stage_code.*"))
    else:
        assert moved_old.is_dir() and not moved_old.is_symlink()
        assert dest.is_dir() and not dest.is_symlink()
        assert dest.lstat().st_ino != moved_old.lstat().st_ino
        if case == "transient_eio_foreign_empty_0700_kept":
            assert stat.S_IMODE(dest.lstat().st_mode) == 0o700
            assert list(dest.iterdir()) == []
        else:
            assert (dest / "foreign.txt").read_text(encoding="utf-8") == "keep-foreign"
