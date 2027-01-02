"""Сборщик бандла берёт бинарь там, где его назвал SwiftPM (№745).

`app/make_app.sh` копировал продукт по жёсткому пути `.build/arm64-apple-macosx/release`.
Swift 6.4 по умолчанию собирает бэкендом swiftbuild и кладёт продукт в
`.build/out/Products/Release` — сборка проходила, бандла не было. Проба гонит
настоящий скрипт целиком в каркасе репозитория во временном каталоге: `swift`
подменён и кладёт продукт в каталог, которого нет ни в одной реальной раскладке,
подпись — ad-hoc, бинарь — копия `/bin/echo` (Mach-O, `codesign` его примет).

Граница: проба доказывает, что скрипт берёт бинарь там, где назвал SwiftPM, и
отказывает без продукта. Что настоящий SwiftPM называет верный каталог, она не
проверяет — это видит шаг сборки в workflow тестов Swift и сам `make_app.sh` на релизе.
"""
from __future__ import annotations

import os
import pathlib
import shutil
import stat
import subprocess
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(
    sys.platform != "darwin" or not (shutil.which("otool") and shutil.which("codesign")),
    reason="codesign, otool и Mach-O — только macOS с инструментами командной строки")

FAKE_SWIFT = """#!/bin/bash
printf '%s\\n' "$*" >> "$FAKE_SWIFT_LOG"
for a in "$@"; do
    if [ "$a" = --show-bin-path ]; then echo "$FAKE_BIN_DIR"; exit 0; fi
done
mkdir -p "$FAKE_BIN_DIR"
case "${FAKE_SWIFT_PRODUCT:-macho}" in
    none) ;;
    script) printf '#!/bin/sh\n' > "$FAKE_BIN_DIR/CharoiteApp"; chmod +x "$FAKE_BIN_DIR/CharoiteApp" ;;
    *) cp /bin/echo "$FAKE_BIN_DIR/CharoiteApp" ;;
esac
"""


def _skeleton(tmp_path: pathlib.Path) -> pathlib.Path:
    """Каркас репозитория: настоящие make_app.sh и stage_code.sh, пустые входы кода."""
    repo = tmp_path / "репо"
    app = repo / "app"
    (app / "Resources").mkdir(parents=True)
    for name in ("make_app.sh", "stage_code.sh"):
        shutil.copy2(ROOT / "app" / name, app / name)
    shutil.copy2(ROOT / "app" / "Resources" / "AppIcon.icns", app / "Resources" / "AppIcon.icns")
    for d in ("src", "scripts", "config"):
        (repo / d).mkdir()
    for f in ("config/config.example.yaml", "pyproject.toml", "requirements-nemotron.lock"):
        (repo / f).write_text("", encoding="utf-8")
    # версию бандла скрипт берёт из git-тега — каркасу нужен свой репозиторий с тегом
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    for cmd in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "каркас"], ["tag", "v9.8.7"]):
        subprocess.run(git + cmd, check=True, capture_output=True)
    return app


def _run(tmp_path: pathlib.Path, old_bundle: bool = False,
         **extra: str) -> tuple[subprocess.CompletedProcess, pathlib.Path, pathlib.Path]:
    app = _skeleton(tmp_path)
    if old_bundle:
        prev = app / "build" / "Charoite.app" / "Contents"
        prev.mkdir(parents=True)
        (prev / "Info.plist").write_text("прежний", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "куда SwiftPM сказал" / "Products" / "Any"
    log = tmp_path / "swift.log"
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin", "HOME": str(tmp_path / "дом"),
           "GIT_CEILING_DIRECTORIES": str(tmp_path), "CHAROITE_SIGN_IDENTITY": "-",
           "FAKE_BIN_DIR": str(product), "FAKE_SWIFT_LOG": str(log), **extra}
    out = subprocess.run(["/bin/bash", str(app / "make_app.sh")], capture_output=True, text=True,
                         timeout=300, env=env)
    return out, app, product


def _uuids(path: pathlib.Path) -> list[str]:
    """LC_UUID по всем срезам: подпись меняет байты файла, но не UUID сборки."""
    text = subprocess.run(["otool", "-l", str(path)], capture_output=True, text=True, check=True).stdout
    lines = text.splitlines()
    return [lines[i + 2].split()[-1] for i, line in enumerate(lines) if line.strip() == "cmd LC_UUID"]


def test_bundle_takes_the_binary_where_swiftpm_put_it(tmp_path):
    out, app, product = _run(tmp_path)
    assert out.returncode == 0, out.stderr[-800:]
    bundled = app / "build" / "Charoite.app" / "Contents" / "MacOS" / "CharoiteApp"
    assert bundled.is_file(), out.stdout[-400:]
    # UUID продукта — не тот, что у любого бинаря, который скрипт мог бы взять сам
    assert _uuids(bundled) and _uuids(bundled) == _uuids(product / "CharoiteApp")
    assert _uuids(bundled) != _uuids(pathlib.Path("/usr/bin/true"))
    # путь спрашивается теми же флагами, что и сборка: иначе он указал бы в чужую конфигурацию
    calls = (tmp_path / "swift.log").read_text(encoding="utf-8").splitlines()
    builds = [c for c in calls if "--show-bin-path" not in c]
    asks = [c.replace(" --show-bin-path", "") for c in calls if "--show-bin-path" in c]
    assert len(builds) == 1 and builds[0].startswith("build "), calls
    assert asks == builds, calls


@pytest.mark.parametrize("kind", ["none", "script"])
def test_missing_product_refuses_and_keeps_the_previous_bundle(tmp_path, kind):
    """Сборка «прошла», продукта нет (или на его месте исполняемый не-Mach-O) —
    отказ с путём до того, как снесён прежний бандл."""
    out, app, product = _run(tmp_path, old_bundle=True, FAKE_SWIFT_PRODUCT=kind)
    assert out.returncode != 0
    assert "нет собранного бинаря" in out.stderr and str(product / "CharoiteApp") in out.stderr, out.stderr[-400:]
    plist = app / "build" / "Charoite.app" / "Contents" / "Info.plist"
    assert plist.read_text(encoding="utf-8") == "прежний"


def test_failed_stage_code_keeps_the_previous_bundle(tmp_path):
    """Отказ `app/stage_code.sh` (например, `scripts` заменён симлинком вместо
    каталога) происходит ДО сноса прежнего `Charoite.app` (№1798): прежний
    бандл и его `Info.plist` остаются целы, неполной замены и временных папок нет."""
    app = _skeleton(tmp_path)
    repo = app.parent
    prev_contents = app / "build" / "Charoite.app" / "Contents"
    (prev_contents / "Resources").mkdir(parents=True)
    plist = prev_contents / "Info.plist"
    plist.write_text("прежний-plist", encoding="utf-8")
    marker = prev_contents / "Resources" / "prev.txt"
    marker.write_text("прежний-ресурс", encoding="utf-8")

    ext_scripts = tmp_path / "external_scripts"
    shutil.move(str(repo / "scripts"), str(ext_scripts))
    (repo / "scripts").symlink_to(ext_scripts)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert out.returncode != 0
    assert plist.read_text(encoding="utf-8") == "прежний-plist"
    assert marker.read_text(encoding="utf-8") == "прежний-ресурс"
    assert not (prev_contents / "MacOS" / "CharoiteApp").exists()
    assert not list((app / "build").glob(".stage_code*"))


@pytest.mark.parametrize("bad_kind", ["mode_0770", "symlink", "macos_acl", "acl_probe_error"])
def test_unsafe_build_parent_refuses_and_keeps_previous_bundle(tmp_path, bad_kind):
    """Небезопасный `app/build` (`0770`, симлинк, разрешающая macOS ACL или
    ошибка проверки ACL) отвергается ДО создания временных папок и ДО сноса
    прежнего `Charoite.app`: прежние `Info.plist`, ресурс и права `build` целы."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверки прав")
    app = _skeleton(tmp_path)
    build_dir = app / "build"
    real_build = tmp_path / "real_build_target"

    if bad_kind == "symlink":
        prev_contents = real_build / "Charoite.app" / "Contents"
        (prev_contents / "Resources").mkdir(parents=True)
        build_dir.symlink_to(real_build)
    else:
        prev_contents = build_dir / "Charoite.app" / "Contents"
        (prev_contents / "Resources").mkdir(parents=True)

    plist = prev_contents / "Info.plist"
    plist.write_text("прежний-plist", encoding="utf-8")
    marker = prev_contents / "Resources" / "prev.txt"
    marker.write_text("прежний-ресурс", encoding="utf-8")

    extra_env: dict[str, str] = {}
    if bad_kind == "mode_0770":
        build_dir.chmod(0o770)
    elif bad_kind == "macos_acl":
        build_dir.chmod(0o755)
        r_acl = subprocess.run(
            ["/bin/chmod", "+a", "everyone allow list,add_file,add_subdirectory,delete_child", str(build_dir)],
            capture_output=True,
            text=True,
        )
        if r_acl.returncode != 0:
            pytest.skip(f"ФС в tmp_path не поддерживает macOS ACL: {r_acl.stderr.strip()}")
    elif bad_kind == "acl_probe_error":
        build_dir.chmod(0o755)
        site_dir = tmp_path / "site_make_app_acl_err"
        site_dir.mkdir()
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
        extra_env["PYTHONPATH"] = str(site_dir)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
        **extra_env,
    }
    try:
        out = subprocess.run(
            ["/bin/bash", str(app / "make_app.sh")],
            capture_output=True,
            text=True,
            timeout=300,
            env=env,
        )
        assert out.returncode != 0
        assert plist.read_text(encoding="utf-8") == "прежний-plist"
        assert marker.read_text(encoding="utf-8") == "прежний-ресурс"
        assert not (prev_contents / "MacOS" / "CharoiteApp").exists()
        if bad_kind == "mode_0770":
            assert stat.S_IMODE(build_dir.lstat().st_mode) == 0o770
            assert not list(build_dir.glob(".stage_code*"))
        elif bad_kind == "symlink":
            assert build_dir.is_symlink()
            assert not list(real_build.glob(".stage_code*"))
        else:
            assert not list(build_dir.glob(".stage_code*"))
    finally:
        if bad_kind == "mode_0770":
            build_dir.chmod(0o755)


VALID_PREV_PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key>
    <string>ai.charoite.app</string>
    <key>CFBundleShortVersionString</key>
    <string>0.0.1-prev</string>
</dict>
</plist>
"""


def _snapshot_tree(root: pathlib.Path) -> dict[str, bytes]:
    """Побайтный снимок всех файлов внутри каталога (относительный путь -> байты)."""
    snap: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_symlink():
            snap[f"L:{rel}"] = os.fsencode(os.readlink(p))
        elif p.is_file():
            snap[f"F:{rel}"] = p.read_bytes()
        elif p.is_dir():
            snap[f"D:{rel}"] = b""
    return snap


def test_protected_build_parent_0755_replaces_previous_bundle(tmp_path):
    """Защищённый штатный `app/build` (`0755`, владелец `euid`, без ACL) с
    настоящим прежним управляемым бандлом Charoite (`Info.plist` с
    `CFBundleIdentifier=ai.charoite.app`) безопасно заменяет его новым
    проверенным подписанным бандлом без временных остатков."""
    app = _skeleton(tmp_path)
    prev_contents = app / "build" / "Charoite.app" / "Contents"
    (prev_contents / "Resources").mkdir(parents=True)
    (prev_contents / "Info.plist").write_text(VALID_PREV_PLIST, encoding="utf-8")
    (prev_contents / "Resources" / "prev.txt").write_text("прежний-ресурс", encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert out.returncode == 0, out.stderr[-800:]
    bundle = app / "build" / "Charoite.app"
    plist_text = (bundle / "Contents" / "Info.plist").read_text(encoding="utf-8")
    assert "ai.charoite.app" in plist_text
    assert "9.8.7" in plist_text and "0.0.1-prev" not in plist_text
    assert not (bundle / "Contents" / "Resources" / "prev.txt").exists()
    assert (bundle / "Contents" / "Resources" / "charoite" / "pyproject.toml").is_file()
    assert sorted(p.name for p in (app / "build").iterdir()) == ["Charoite.app"]
    verify = subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(bundle)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert verify.returncode == 0, verify.stderr


def test_foreign_dir_at_app_bundle_refused_without_deleting_files(tmp_path):
    """Обычный каталог `build/Charoite.app` с посторонним файлом (не прежний
    управляемый бандл Charoite) не обменивается и не стирается: отказ без
    потери контрольного файла и без временных утечек."""
    app = _skeleton(tmp_path)
    foreign_dir = app / "build" / "Charoite.app"
    foreign_dir.mkdir(parents=True)
    (foreign_dir / "control.txt").write_bytes(b"foreign-control-file")
    before = _snapshot_tree(foreign_dir)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert out.returncode != 0
    assert _snapshot_tree(foreign_dir) == before
    assert sorted(p.name for p in (app / "build").iterdir()) == ["Charoite.app"]


@pytest.mark.parametrize(
    "bad_identity",
    ["wrong_bundle_id", "invalid_plist", "symlink_contents", "symlink_plist"],
)
def test_unmanaged_or_wrong_identity_app_bundle_refused_without_replacement(tmp_path, bad_identity):
    """`build/Charoite.app` с неверным `CFBundleIdentifier`, битым `Info.plist`
    либо с симлинком на `Contents` или `Info.plist` отвергается без перехода по
    ссылкам и без замены: прежнее дерево и внешняя цель целы, утечек нет."""
    app = _skeleton(tmp_path)
    prev_bundle = app / "build" / "Charoite.app"
    ext_dir = tmp_path / f"external_{bad_identity}"
    ext_dir.mkdir()
    ext_plist = ext_dir / "Info.plist"
    ext_plist.write_text(VALID_PREV_PLIST, encoding="utf-8")
    (ext_dir / "ext_keep.txt").write_text("ext-keep", encoding="utf-8")

    if bad_identity == "wrong_bundle_id":
        contents = prev_bundle / "Contents"
        contents.mkdir(parents=True)
        (contents / "Info.plist").write_text(
            VALID_PREV_PLIST.replace("ai.charoite.app", "com.example.other"),
            encoding="utf-8",
        )
        (contents / "keep.txt").write_bytes(b"other-app-keep")
    elif bad_identity == "invalid_plist":
        contents = prev_bundle / "Contents"
        contents.mkdir(parents=True)
        (contents / "Info.plist").write_text("прежний-не-plist", encoding="utf-8")
        (contents / "keep.txt").write_bytes(b"invalid-plist-keep")
    elif bad_identity == "symlink_contents":
        prev_bundle.mkdir(parents=True)
        (prev_bundle / "Contents").symlink_to(ext_dir)
    else:
        contents = prev_bundle / "Contents"
        contents.mkdir(parents=True)
        (contents / "Info.plist").symlink_to(ext_plist)
        (contents / "keep.txt").write_bytes(b"symlink-plist-keep")

    before = _snapshot_tree(prev_bundle)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert out.returncode != 0
    assert _snapshot_tree(prev_bundle) == before
    assert (ext_dir / "ext_keep.txt").read_text(encoding="utf-8") == "ext-keep"
    assert sorted(p.name for p in (app / "build").iterdir()) == ["Charoite.app"]


def test_failed_mkdir_sign_tmp_cleans_stage_tmp_and_keeps_previous_bundle(tmp_path):
    """Отказ `mkdir -p "$SIGN_TMP"` (например `ENOSPC`, `rc=74`) срабатывает
    уже при установленном `EXIT` trap: временный `.stage_code_tmp.*` удаляется,
    а прежний `build/Charoite.app` остаётся побайтно целым."""
    app = _skeleton(tmp_path)
    prev_bundle = app / "build" / "Charoite.app"
    prev_contents = prev_bundle / "Contents"
    prev_contents.mkdir(parents=True)
    (prev_contents / "Info.plist").write_text(VALID_PREV_PLIST, encoding="utf-8")
    (prev_contents / "keep.txt").write_bytes(b"keep-on-enospc")
    before = _snapshot_tree(prev_bundle)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    mkdir_hit = tmp_path / "mkdir_sign_tmp_hit"
    (bin_dir / "mkdir").write_text(
        "#!/bin/bash\n"
        'for a in "$@"; do\n'
        '    case "$a" in\n'
        '        *.sign_tmp) printf "1" > "$FAKE_MKDIR_HIT"; echo "mkdir: No space left on device" >&2; exit 74 ;;\n'
        "    esac\n"
        "done\n"
        'exec /bin/mkdir "$@"\n',
        encoding="utf-8",
    )
    (bin_dir / "mkdir").chmod(0o755)

    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
        "FAKE_MKDIR_HIT": str(mkdir_hit),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert mkdir_hit.exists(), "перехватчик отказа mkdir .sign_tmp не сработал"
    assert out.returncode == 74
    assert _snapshot_tree(prev_bundle) == before
    assert sorted(p.name for p in (app / "build").iterdir()) == ["Charoite.app"]


@pytest.mark.parametrize(
    "case",
    [
        "swap_sub_rollback_ok",
        "swap_sub_rollback_eio",
        "post_swap_lstat_eio_preserves",
        "swap_sub_third_dir_untouched",
    ],
)
def test_publish_bundle_swap_race_and_rollback_safety(tmp_path, case):
    """Гонка подмены `build/Charoite.app` между последним `lstat` и первым
    `RENAME_SWAP` в `publish_bundle`:
    - `swap_sub_rollback_ok`: успешный обратный обмен возвращает чужую папку
      целой и убирает `STAGE_TMP`;
    - `swap_sub_rollback_eio`: `EIO` на обратном обмене не врёт про откат,
      сохраняет чужую папку в `STAGE_TMP/Charoite.app` для восстановления;
    - `post_swap_lstat_eio_preserves`: сбой `lstat` после обмена не позволяет
      установить, что обменено, и сохраняет спорную папку без удаления;
    - `swap_sub_third_dir_untouched`: если цель за это время сменилась на
      третью папку, обратный обмен не выполняется, третья папка цела, а
      спорная папка сохранена в `STAGE_TMP/Charoite.app`."""
    app = _skeleton(tmp_path)
    build_dir = app / "build"
    prev_bundle = build_dir / "Charoite.app"
    prev_contents = prev_bundle / "Contents"
    prev_contents.mkdir(parents=True)
    (prev_contents / "Info.plist").write_text(VALID_PREV_PLIST, encoding="utf-8")

    moved_prev = tmp_path / f"moved_prev_{case}"
    moved_cand = tmp_path / f"moved_cand_{case}"
    calls_log = tmp_path / f"ren_calls_{case}.log"
    site_dir = tmp_path / f"site_swap_{case}"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import ctypes, errno, os, pathlib\n"
        f"_CASE = {case!r}\n"
        f"_BUILD = pathlib.Path({str(build_dir)!r})\n"
        f"_MOVED_PREV = pathlib.Path({str(moved_prev)!r})\n"
        f"_MOVED_CAND = pathlib.Path({str(moved_cand)!r})\n"
        f"_LOG = pathlib.Path({str(calls_log)!r})\n"
        "_SWAPPED = False\n"
        "_CALLS = 0\n"
        "_orig_lstat = os.lstat\n"
        "def _wrapped_lstat(path, *a, **kw):\n"
        "    if _CASE == 'post_swap_lstat_eio_preserves' and _SWAPPED and path == 'Charoite.app':\n"
        "        raise OSError(errno.EIO, 'Input/output error')\n"
        "    return _orig_lstat(path, *a, **kw)\n"
        "os.lstat = _wrapped_lstat\n"
        "_orig_cdll = ctypes.CDLL\n"
        "class _WrappedLibc:\n"
        "    def __init__(self, inner):\n"
        "        self._inner = inner\n"
        "    def __getattr__(self, name):\n"
        "        attr = getattr(self._inner, name)\n"
        "        if name == 'renameatx_np':\n"
        "            class _Fn:\n"
        "                def __call__(_self, sfd, sname, dfd, dname, flags):\n"
        "                    global _SWAPPED, _CALLS\n"
        "                    if flags == 2:\n"
        "                        _CALLS += 1\n"
        "                        with _LOG.open('a', encoding='utf-8') as f:\n"
        "                            f.write(f'{_CALLS}\\n')\n"
        "                        target = _BUILD / 'Charoite.app'\n"
        "                        if _CALLS == 1:\n"
        "                            os.rename(target, _MOVED_PREV)\n"
        "                            os.mkdir(target, 0o755)\n"
        "                            (target / 'control.txt').write_bytes(f'ctrl-{_CASE}'.encode())\n"
        "                            rc = attr(sfd, sname, dfd, dname, flags)\n"
        "                            _SWAPPED = (rc == 0)\n"
        "                            if _CASE == 'swap_sub_third_dir_untouched' and rc == 0:\n"
        "                                os.rename(target, _MOVED_CAND)\n"
        "                                os.mkdir(target, 0o755)\n"
        "                                (target / 'third.txt').write_bytes(b'third-dir-keep')\n"
        "                            return rc\n"
        "                        if _CALLS == 2 and _CASE == 'swap_sub_rollback_eio':\n"
        "                            ctypes.set_errno(errno.EIO)\n"
        "                            return -1\n"
        "                    return attr(sfd, sname, dfd, dname, flags)\n"
        "                def __setattr__(_self, k, v):\n"
        "                    setattr(attr, k, v)\n"
        "            return _Fn()\n"
        "        return attr\n"
        "ctypes.CDLL = lambda *a, **k: _WrappedLibc(_orig_cdll(*a, **k))\n",
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
        "PYTHONPATH": str(site_dir),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert out.returncode != 0
    assert calls_log.exists(), "перехватчик RENAME_SWAP не сработал"
    calls = calls_log.read_text(encoding="utf-8").splitlines()
    expected_ctrl = f"ctrl-{case}".encode()

    if case == "swap_sub_rollback_ok":
        assert len(calls) == 2
        assert "обратный обмен подтверждён" in out.stderr
        assert (prev_bundle / "control.txt").read_bytes() == expected_ctrl
        assert sorted(p.name for p in build_dir.iterdir()) == ["Charoite.app"]
    else:
        preserved = sorted(build_dir.glob(".stage_code_tmp.*"))
        assert len(preserved) == 1, (preserved, out.stderr)
        saved_app = preserved[0] / "Charoite.app"
        assert (saved_app / "control.txt").read_bytes() == expected_ctrl
        assert not (preserved[0] / ".sign_tmp").exists()
        assert f"{preserved[0].name}/Charoite.app" in out.stderr
        if case == "swap_sub_rollback_eio":
            assert len(calls) == 2
            assert "обратный обмен не удался" in out.stderr
            assert "обмен откатан" not in out.stderr
        elif case == "post_swap_lstat_eio_preserves":
            assert len(calls) == 1
            assert "не удалось проверить обмененный каталог" in out.stderr
        else:
            assert len(calls) == 1
            assert "уже сменилась на другой объект" in out.stderr
            assert (prev_bundle / "third.txt").read_bytes() == b"third-dir-keep"


def test_two_cooperating_make_app_processes_serialize_publish_on_build_flock(tmp_path):
    """Два сотрудничающих процесса `make_app.sh` сериализуют короткий участок
    публикации и отката на стабильном дескрипторе `build` (`flock`): второй
    не вклинивается между проверкой и обменом первого, оба завершаются с 0 и
    оставляют валидный `build/Charoite.app` без утечек."""
    app = _skeleton(tmp_path)
    build_dir = app / "build"
    prev_contents = build_dir / "Charoite.app" / "Contents"
    prev_contents.mkdir(parents=True)
    (prev_contents / "Info.plist").write_text(VALID_PREV_PLIST, encoding="utf-8")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    events_log = tmp_path / "publish_events.log"
    p1_in_lock = tmp_path / "p1_in_lock"
    p2_waiting = tmp_path / "p2_waiting"

    site_dir = tmp_path / "site_flock"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import ctypes, os, pathlib, time\n"
        f"_LOG = pathlib.Path({str(events_log)!r})\n"
        f"_READY = pathlib.Path({str(p1_in_lock)!r})\n"
        f"_WAITING = pathlib.Path({str(p2_waiting)!r})\n"
        "import fcntl\n"
        "_flock = fcntl.flock\n"
        "def probe(fd, op):\n"
        "    if _TAG == 'P2' and op == fcntl.LOCK_EX:\n"
        "        try:\n"
        "            _flock(fd, op | fcntl.LOCK_NB)\n"
        "        except BlockingIOError:\n"
        "            _WAITING.touch()\n"
        "        else:\n"
        "            raise AssertionError('expected lock contention')\n"
        "    return _flock(fd, op)\n"
        "fcntl.flock = probe\n"
        "_TAG = os.environ.get('TEST_WORKER_TAG', '')\n"
        "_orig_cdll = ctypes.CDLL\n"
        "class _W:\n"
        "    def __init__(self, i): self._i = i\n"
        "    def __getattr__(self, n):\n"
        "        a = getattr(self._i, n)\n"
        "        if n == 'renameatx_np':\n"
        "            class _F:\n"
        "                def __call__(_s, sfd, sn, dfd, dn, fl):\n"
        "                    if fl == 2 and _TAG:\n"
        "                        with _LOG.open('a', encoding='utf-8') as f: f.write(f'{_TAG}:ENTER\\n')\n"
        "                        if _TAG == 'P1':\n"
        "                            _READY.write_text('1', encoding='utf-8')\n"
        "                            deadline = time.monotonic() + 30\n"
        "                            while not _WAITING.exists():\n"
        "                                if time.monotonic() >= deadline:\n"
        "                                    raise AssertionError('no second lock attempt')\n"
        "                                time.sleep(0.02)\n"
        "                        rc = a(sfd, sn, dfd, dn, fl)\n"
        "                        with _LOG.open('a', encoding='utf-8') as f: f.write(f'{_TAG}:EXIT\\n')\n"
        "                        return rc\n"
        "                    return a(sfd, sn, dfd, dn, fl)\n"
        "                def __setattr__(_s, k, v): setattr(a, k, v)\n"
        "            return _F()\n"
        "        return a\n"
        "ctypes.CDLL = lambda *a, **k: _W(_orig_cdll(*a, **k))\n",
        encoding="utf-8",
    )

    base_env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
        "PYTHONPATH": str(site_dir),
    }
    p1 = subprocess.Popen(
        ["/bin/bash", str(app / "make_app.sh")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**base_env, "TEST_WORKER_TAG": "P1"},
    )
    deadline = time.monotonic() + 30.0
    while not p1_in_lock.exists() and p1.poll() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    p2 = subprocess.Popen(
        ["/bin/bash", str(app / "make_app.sh")],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**base_env, "TEST_WORKER_TAG": "P2"},
    )
    _o1, e1 = p1.communicate(timeout=300)
    _o2, e2 = p2.communicate(timeout=300)
    assert p1.returncode == 0, e1[-800:]
    assert p2.returncode == 0, e2[-800:]
    events = events_log.read_text(encoding="utf-8").splitlines()
    assert p2_waiting.is_file()
    assert events == ["P1:ENTER", "P1:EXIT", "P2:ENTER", "P2:EXIT"], events
    assert sorted(p.name for p in build_dir.iterdir()) == ["Charoite.app"]
    assert "9.8.7" in (build_dir / "Charoite.app" / "Contents" / "Info.plist").read_text(encoding="utf-8")


def test_publish_bundle_refuses_inode_change_between_initial_lstat_and_open(tmp_path):
    """Смена inode `build/Charoite.app` между начальным `st_old = lstat` и
    `open` в `verify_managed_prev_bundle` отвергается без замены, новая папка
    цела и `STAGE_TMP` убран."""
    app = _skeleton(tmp_path)
    build_dir = app / "build"
    prev_contents = build_dir / "Charoite.app" / "Contents"
    prev_contents.mkdir(parents=True)
    (prev_contents / "Info.plist").write_text(VALID_PREV_PLIST, encoding="utf-8")

    moved_old = tmp_path / "moved_before_open"
    hit = tmp_path / "swap_before_open_hit"
    site_dir = tmp_path / "site_swap_before_open"
    site_dir.mkdir()
    (site_dir / "sitecustomize.py").write_text(
        "import os, pathlib\n"
        f"_BUILD = pathlib.Path({str(build_dir)!r})\n"
        f"_MOVED = pathlib.Path({str(moved_old)!r})\n"
        f"_HIT = pathlib.Path({str(hit)!r})\n"
        f"_PLIST = {VALID_PREV_PLIST!r}\n"
        "_orig_open = os.open\n"
        "def _wrapped_open(path, flags, *a, **kw):\n"
        "    if path == 'Charoite.app' and kw.get('dir_fd') is not None and not _HIT.exists():\n"
        "        target = _BUILD / 'Charoite.app'\n"
        "        os.rename(target, _MOVED)\n"
        "        (target / 'Contents').mkdir(parents=True)\n"
        "        (target / 'Contents' / 'Info.plist').write_text(_PLIST, encoding='utf-8')\n"
        "        (target / 'new_prev.txt').write_bytes(b'new-prev-keep')\n"
        "        _HIT.write_text('1', encoding='utf-8')\n"
        "    return _orig_open(path, flags, *a, **kw)\n"
        "os.open = _wrapped_open\n",
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(tmp_path / "Products" / "Release"),
        "FAKE_SWIFT_LOG": str(tmp_path / "swift.log"),
        "PYTHONPATH": str(site_dir),
    }
    out = subprocess.run(["/bin/bash", str(app / "make_app.sh")], capture_output=True, text=True, timeout=300, env=env)
    assert hit.exists(), "перехватчик подмены до open не сработал"
    assert out.returncode != 0
    assert "сменил inode до открытия" in out.stderr
    assert (build_dir / "Charoite.app" / "new_prev.txt").read_bytes() == b"new-prev-keep"
    assert sorted(p.name for p in build_dir.iterdir()) == ["Charoite.app"]


def test_cleanup_tmp_does_not_delete_substituted_stage_tmp_on_sign_failure(tmp_path):
    """Если процесс владельца подменил сам приватный каталог `.stage_code_tmp.*`
    одноимённой папкой с посторонним маркером, а подпись упала, `cleanup_tmp`
    проверяет принадлежность по `(dev, ino)` и НЕ удаляет чужой маркер."""
    app = _skeleton(tmp_path)
    build_dir = app / "build"
    prev_contents = build_dir / "Charoite.app" / "Contents"
    prev_contents.mkdir(parents=True)
    (prev_contents / "Info.plist").write_text(VALID_PREV_PLIST, encoding="utf-8")
    before = _snapshot_tree(build_dir / "Charoite.app")

    moved_stage = tmp_path / "moved_real_stage"
    sub_name_file = tmp_path / "sub_stage_name"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    (bin_dir / "codesign").write_text(
        "#!/bin/bash\n"
        'stage="$(ls -d build/.stage_code_tmp.* 2>/dev/null | head -1)"\n'
        'if [ -n "$stage" ] && [ ! -e "$FAKE_SUB_NAME" ]; then\n'
        '    mv "$stage" "$FAKE_MOVED_STAGE"\n'
        '    /bin/mkdir -m 700 "$stage"\n'
        '    printf "keep-foreign-marker" > "$stage/foreign_marker.txt"\n'
        '    printf "%s" "$stage" > "$FAKE_SUB_NAME"\n'
        "fi\n"
        'echo "codesign failed" >&2\n'
        "exit 1\n",
        encoding="utf-8",
    )
    (bin_dir / "codesign").chmod(0o755)

    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(tmp_path / "Products" / "Release"),
        "FAKE_SWIFT_LOG": str(tmp_path / "swift.log"),
        "FAKE_MOVED_STAGE": str(moved_stage),
        "FAKE_SUB_NAME": str(sub_name_file),
    }
    out = subprocess.run(["/bin/bash", str(app / "make_app.sh")], capture_output=True, text=True, timeout=300, env=env)
    assert out.returncode != 0
    assert sub_name_file.exists(), "перехватчик подмены STAGE_TMP не сработал"
    sub_dir = app / sub_name_file.read_text(encoding="utf-8").strip()
    assert (sub_dir / "foreign_marker.txt").read_text(encoding="utf-8") == "keep-foreign-marker"
    assert _snapshot_tree(build_dir / "Charoite.app") == before


def test_failed_cp_after_staging_keeps_previous_bundle_byte_for_byte(tmp_path):
    """Отказ `cp` ресурсов ПОСЛЕ успешного `stage_code.sh` оставляет прежний
    `build/Charoite.app` побайтно целым, без частичной публикации и утечек."""
    app = _skeleton(tmp_path)
    prev_bundle = app / "build" / "Charoite.app"
    prev_contents = prev_bundle / "Contents"
    (prev_contents / "MacOS").mkdir(parents=True)
    (prev_contents / "Resources").mkdir(parents=True)
    (prev_contents / "Info.plist").write_bytes(b"old-plist-\x00\x01\xff")
    (prev_contents / "MacOS" / "CharoiteApp").write_bytes(b"old-binary-bytes")
    (prev_contents / "Resources" / "prev.txt").write_bytes(b"old-resource-bytes")
    before = _snapshot_tree(prev_bundle)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    cp_hit = tmp_path / "cp_hit"
    (bin_dir / "cp").write_text(
        "#!/bin/bash\n"
        'for a in "$@"; do\n'
        '    case "$a" in\n'
        '        *AppIcon.icns) printf "1" > "$FAKE_CP_HIT"; echo "cp failed" >&2; exit 1 ;;\n'
        "    esac\n"
        "done\n"
        'exec /bin/cp "$@"\n',
        encoding="utf-8",
    )
    (bin_dir / "cp").chmod(0o755)

    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
        "FAKE_CP_HIT": str(cp_hit),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert cp_hit.exists(), "перехватчик отказа cp после staging не сработал"
    assert out.returncode != 0
    assert _snapshot_tree(prev_bundle) == before
    assert sorted(p.name for p in (app / "build").iterdir()) == ["Charoite.app"]


def test_failed_codesign_verify_after_staging_keeps_previous_bundle_byte_for_byte(tmp_path):
    """Отказ `codesign --verify` ПОСЛЕ успешных staging и копирования ресурсов
    оставляет прежний `build/Charoite.app` побайтно целым, без утечек."""
    app = _skeleton(tmp_path)
    prev_bundle = app / "build" / "Charoite.app"
    prev_contents = prev_bundle / "Contents"
    (prev_contents / "MacOS").mkdir(parents=True)
    (prev_contents / "Resources").mkdir(parents=True)
    (prev_contents / "Info.plist").write_bytes(b"old-plist-verify-\x00\xfe")
    (prev_contents / "MacOS" / "CharoiteApp").write_bytes(b"old-binary-verify")
    (prev_contents / "Resources" / "prev.txt").write_bytes(b"old-resource-verify")
    before = _snapshot_tree(prev_bundle)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    verify_hit = tmp_path / "codesign_verify_hit"
    (bin_dir / "codesign").write_text(
        "#!/bin/bash\n"
        'for a in "$@"; do\n'
        '    if [ "$a" = --verify ]; then\n'
        '        printf "1" > "$FAKE_VERIFY_HIT"\n'
        '        echo "codesign verify failed" >&2\n'
        "        exit 1\n"
        "    fi\n"
        "done\n"
        'exec /usr/bin/codesign "$@"\n',
        encoding="utf-8",
    )
    (bin_dir / "codesign").chmod(0o755)

    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
        "FAKE_VERIFY_HIT": str(verify_hit),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert verify_hit.exists(), "перехватчик отказа codesign --verify не сработал"
    assert out.returncode != 0
    assert _snapshot_tree(prev_bundle) == before
    assert sorted(p.name for p in (app / "build").iterdir()) == ["Charoite.app"]


def test_symlink_at_app_bundle_refused_without_touching_target(tmp_path):
    """Если `build/Charoite.app` — симлинк, публикация отказывает без замены
    ссылки и без изменения её цели, а временный кандидат полностью убирается."""
    app = _skeleton(tmp_path)
    build_dir = app / "build"
    build_dir.mkdir(mode=0o755)
    build_dir.chmod(0o755)
    ext_target = tmp_path / "external_app_target"
    ext_target.mkdir()
    (ext_target / "keep.txt").write_text("stay-untouched", encoding="utf-8")
    app_link = build_dir / "Charoite.app"
    app_link.symlink_to(ext_target)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
    }
    out = subprocess.run(
        ["/bin/bash", str(app / "make_app.sh")],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
    )
    assert out.returncode != 0
    assert app_link.is_symlink()
    assert os.readlink(app_link) == str(ext_target)
    assert (ext_target / "keep.txt").read_text(encoding="utf-8") == "stay-untouched"
    assert sorted(p.name for p in build_dir.iterdir()) == ["Charoite.app"]


@pytest.mark.parametrize("bad_kind", ["mode_0770", "macos_acl"])
def test_unsafe_app_dir_refuses_before_build_and_keeps_previous_bundle(tmp_path, bad_kind):
    """При открытом для чужой записи каталоге `app` (`0770` или разрешающая
    macOS ACL) даже при безопасном `build` (`0755`) `make_app.sh` отказывает
    сразу после `cd` до сборки: `swift` не запускается, права `app` не меняются,
    прежний бандл и ресурсы целы, мусора нет."""
    if os.geteuid() == 0:
        pytest.skip("root обходит проверки прав")
    app = _skeleton(tmp_path)
    build_dir = app / "build"
    prev_contents = build_dir / "Charoite.app" / "Contents"
    (prev_contents / "Resources").mkdir(parents=True)
    plist = prev_contents / "Info.plist"
    plist.write_text("прежний-plist", encoding="utf-8")
    marker = prev_contents / "Resources" / "prev.txt"
    marker.write_text("прежний-ресурс", encoding="utf-8")
    build_dir.chmod(0o755)

    if bad_kind == "mode_0770":
        app.chmod(0o770)
    else:
        app.chmod(0o755)
        r_acl = subprocess.run(
            ["/bin/chmod", "+a", "everyone allow list,add_file,add_subdirectory,delete_child", str(app)],
            capture_output=True,
            text=True,
        )
        if r_acl.returncode != 0:
            pytest.skip(f"ФС в tmp_path не поддерживает macOS ACL: {r_acl.stderr.strip()}")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "swift").write_text(FAKE_SWIFT, encoding="utf-8")
    (bin_dir / "swift").chmod(0o755)
    product = tmp_path / "Products" / "Release"
    log = tmp_path / "swift.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin:/usr/sbin:/sbin",
        "HOME": str(tmp_path / "дом"),
        "GIT_CEILING_DIRECTORIES": str(tmp_path),
        "CHAROITE_SIGN_IDENTITY": "-",
        "FAKE_BIN_DIR": str(product),
        "FAKE_SWIFT_LOG": str(log),
    }
    try:
        out = subprocess.run(
            ["/bin/bash", str(app / "make_app.sh")],
            capture_output=True,
            text=True,
            timeout=300,
            env=env,
        )
        assert out.returncode != 0
        assert not log.exists(), "при небезопасном app сборка swift не должна стартовать"
        assert plist.read_text(encoding="utf-8") == "прежний-plist"
        assert marker.read_text(encoding="utf-8") == "прежний-ресурс"
        assert not (prev_contents / "MacOS" / "CharoiteApp").exists()
        assert not list(build_dir.glob(".stage_code*"))
        assert not list(app.glob(".stage_code*"))
        if bad_kind == "mode_0770":
            assert stat.S_IMODE(app.lstat().st_mode) == 0o770
    finally:
        if bad_kind == "mode_0770":
            app.chmod(0o755)


def test_stage_code_copies_demo_and_plist_declares_zh(tmp_path):
    """Демо-граф едет в бандл, а Info.plist объявляет все три локали (ru, en, zh)."""
    dest = tmp_path / "staged"
    subprocess.run(["/bin/bash", str(ROOT / "app" / "stage_code.sh"), str(dest)], check=True, timeout=60)
    assert (dest / "demo" / "graph").is_dir()
    assert (dest / "demo" / "graph_en").is_dir()
    assert (dest / "demo" / "graph_zh").is_dir()
    make_app = (ROOT / "app" / "make_app.sh").read_text(encoding="utf-8")
    assert "<string>ru</string><string>en</string><string>zh</string>" in make_app
