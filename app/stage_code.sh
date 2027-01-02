#!/bin/bash
# Код, который едет в бандл: один список для сборки (make_app.sh) и теста
# (tests/test_install_engine.py). Входы читают из корня кода не только src/ и
# scripts/: установщик движка берёт лок requirements-nemotron.lock, и бандл без
# него отказывал рецептом, невыполнимым для пользователя приложения (№489).
#
# Использование:
#   app/stage_code.sh <каталог назначения>
#   app/stage_code.sh --check-parent <каталог>
set -euo pipefail

if [ "${1:-}" = "--check-parent" ]; then
    run_mode="check-parent"
    dest="${2:?каталог для проверки: app/stage_code.sh --check-parent <каталог>}"
else
    run_mode="stage"
    dest="${1:?куда класть код: app/stage_code.sh <каталог>}"
fi
repo="$(cd "$(dirname "$0")/.." && pwd -P)"

# Атомарная публикация без замены обязательна: на macOS renameatx_np(RENAME_EXCL),
# на Linux renameat2(RENAME_NOREPLACE). Без поддержки — отказ до любых изменений.
py_bin=""
for cand in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -c '
import ctypes, sys
libc = ctypes.CDLL(None, use_errno=True)
ok = (sys.platform == "darwin" and hasattr(libc, "renameatx_np")) or (
    sys.platform.startswith("linux") and hasattr(libc, "renameat2")
)
sys.exit(0 if ok else 1)
' >/dev/null 2>&1; then
        py_bin="$cand"
        break
    fi
done
if [ -z "$py_bin" ]; then
    echo "app/stage_code.sh: нет поддержки атомарного переименования без замены (renameatx_np/renameat2)" >&2
    exit 1
fi

exec "$py_bin" -c '
import ctypes, errno, os, re, secrets, signal, stat, sys

repo, raw_dest, run_mode = sys.argv[1], sys.argv[2], sys.argv[3]

def fail(msg: str) -> None:
    sys.stderr.write(f"app/stage_code.sh: {msg}\n")
    sys.exit(1)

pub_sigset = {signal.SIGTERM, signal.SIGINT}
if hasattr(signal, "SIGHUP"):
    pub_sigset.add(signal.SIGHUP)
terminating = False

def _on_signal(signum: int, _frame) -> None:
    global terminating
    if terminating:
        return
    terminating = True
    raise SystemExit(128 + signum)

for _sig in pub_sigset:
    signal.signal(_sig, _on_signal)

if run_mode != "check-parent":
    dest = raw_dest
    while dest != "/" and dest.endswith("/"):
        dest = dest[:-1]
    dest_name = os.path.basename(dest)
    if dest in ("", "/", ".", "..") or dest_name in ("", ".", ".."):
        fail(f"недопустимый каталог назначения: {dest}")

    if os.path.lexists(dest):
        fail(f"путь назначения уже существует: {dest}")

libc = ctypes.CDLL(None, use_errno=True)
if sys.platform == "darwin" and hasattr(libc, "renameatx_np"):
    _ren = libc.renameatx_np
    _ren_flag = 4  # RENAME_EXCL
elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
    _ren = libc.renameat2
    _ren_flag = 1  # RENAME_NOREPLACE
else:
    fail("нет поддержки атомарного переименования без замены (renameatx_np/renameat2)")

_ren.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
_ren.restype = ctypes.c_int

def rename_excl_raw(sfd: int, sname: bytes, dfd: int, dname: bytes) -> tuple[int, int]:
    rc = _ren(sfd, sname, dfd, dname, _ren_flag)
    return (0, 0) if rc == 0 else (rc, ctypes.get_errno())

# Проверка отсутствия ACL строго по открытому дескриптору (fail-closed):
# на macOS — extended ACL (acl_get_fd_np), на Linux — POSIX access/default ACL.
if sys.platform == "darwin":
    _acl_get_fd_np = getattr(libc, "acl_get_fd_np", None)
    _acl_get_entry = getattr(libc, "acl_get_entry", None)
    _acl_free = getattr(libc, "acl_free", None)
    if _acl_get_fd_np and _acl_get_entry and _acl_free:
        _acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
        _acl_get_fd_np.restype = ctypes.c_void_p
        _acl_get_entry.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
        _acl_get_entry.restype = ctypes.c_int
        _acl_free.argtypes = [ctypes.c_void_p]
        _acl_free.restype = ctypes.c_int

    def fd_has_no_acl(fd: int) -> bool:
        if not (_acl_get_fd_np and _acl_get_entry and _acl_free):
            return False
        ctypes.set_errno(0)
        acl = _acl_get_fd_np(fd, 0x00000100)  # ACL_TYPE_EXTENDED
        if not acl:
            err = ctypes.get_errno()
            return err in (0, errno.ENOENT, errno.ENOTSUP, errno.EOPNOTSUPP)
        try:
            entry = ctypes.c_void_p()
            ctypes.set_errno(0)
            rc = _acl_get_entry(acl, 0, ctypes.byref(entry))  # ACL_FIRST_ENTRY = 0
            if rc == 0:
                return False
            if rc == -1 and ctypes.get_errno() == errno.EINVAL:
                return True
            return False
        finally:
            _acl_free(acl)
elif sys.platform.startswith("linux"):
    def fd_has_no_acl(fd: int) -> bool:
        if not hasattr(os, "getxattr"):
            return False
        for attr in ("system.posix_acl_access", "system.posix_acl_default"):
            try:
                os.getxattr(fd, attr)
                return False
            except OSError as exc:
                if exc.errno not in (errno.ENODATA, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS):
                    return False
            except TypeError:
                return False
        return True
else:
    def fd_has_no_acl(_fd: int) -> bool:
        return False

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
REG_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
W_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
if sys.platform == "darwin":
    TRAVERSE_DIR_FLAGS = 0x40000000 | os.O_DIRECTORY  # O_SEARCH | O_DIRECTORY
elif sys.platform.startswith("linux") and hasattr(os, "O_PATH"):
    TRAVERSE_DIR_FLAGS = os.O_PATH | os.O_DIRECTORY
else:
    TRAVERSE_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY

umask = os.umask(0o077)
os.umask(umask)
default_dir_mode = 0o777 & ~umask
euid = os.geteuid()

def is_owner_private_dir_fd(fd: int) -> bool:
    try:
        st = os.fstat(fd)
    except OSError:
        return False
    mode = stat.S_IMODE(st.st_mode)
    return (
        stat.S_ISDIR(st.st_mode)
        and st.st_uid == euid
        and (mode & 0o022) == 0
        and (mode & 0o700) == 0o700
        and fd_has_no_acl(fd)
    )

if run_mode == "check-parent":
    target = raw_dest
    while target != "/" and target.endswith("/"):
        target = target[:-1]
    if not target:
        fail(f"недопустимый каталог родителя: {raw_dest}")
    if not os.path.lexists(target):
        try:
            os.mkdir(target, 0o755)
        except FileExistsError:
            pass
        except OSError as exc:
            fail(f"не удалось создать каталог {target}: {exc.strerror}")
    try:
        pfd = os.open(target, DIR_FLAGS)
    except OSError as exc:
        fail(f"каталог {target} недоступен, не является каталогом или является ссылкой: {exc.strerror}")
    try:
        if not is_owner_private_dir_fd(pfd):
            fail(
                "родительский каталог не является приватным каталогом владельца без чужой записи и ACL: "
                f"{target}"
            )
    finally:
        os.close(pfd)
    sys.exit(0)

def masked_mode(src_mode: int) -> int:
    # Уважаем umask процесса, не расширяем права источника и сохраняем
    # исполняемость владельца (0o100 при обычных umask 022/027/077).
    return (stat.S_IMODE(src_mode) & 0o777) & ~umask

open_fds: list[int] = []

def track_open(path, flags, *, dir_fd=None):
    fd = os.open(path, flags) if dir_fd is None else os.open(path, flags, dir_fd=dir_fd)
    open_fds.append(fd)
    return fd

def open_req_dir(parent_fd: int, name: str, label: str) -> int:
    try:
        return track_open(name, DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        fail(f"обязательный каталог отсутствует, не читается или является ссылкой: {label}: {exc.strerror}")

def open_req_regular(parent_fd: int, name: str, label: str) -> int:
    try:
        fd = track_open(name, REG_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        fail(f"обязательный файл отсутствует, не читается или является ссылкой: {label}: {exc.strerror}")
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        fail(f"обязательный файл не является обычным файлом: {label}")
    return fd

def fd_inside_roots(start_fd: int, roots: set[tuple[int, int]]) -> bool:
    # Обходим предков по ".." через O_SEARCH/O_PATH: ошибка открытия родителя
    # трактуется fail-closed (True). Корень ФС — самопетля (key == prev_key);
    # нештатный цикл длины >= 2 (key in seen и key != prev_key) -> отказ (True).
    cur_fd = os.dup(start_fd)
    try:
        seen = set()
        prev_key = None
        while True:
            try:
                st = os.fstat(cur_fd)
            except OSError:
                return True
            key = (st.st_dev, st.st_ino)
            if key in roots:
                return True
            if key == prev_key:
                return False
            if key in seen:
                return True
            seen.add(key)
            prev_key = key
            try:
                parent_fd = os.open("..", TRAVERSE_DIR_FLAGS, dir_fd=cur_fd)
            except OSError:
                return True
            os.close(cur_fd)
            cur_fd = parent_fd
    finally:
        os.close(cur_fd)

def path_ancestor_inside_roots(path: str, roots: set[tuple[int, int]]) -> bool:
    for start in (os.path.abspath(path), os.path.realpath(path)):
        cur = start
        while True:
            if os.path.isdir(cur):
                try:
                    anc_fd = os.open(cur, TRAVERSE_DIR_FLAGS)
                except OSError:
                    return True
                try:
                    if fd_inside_roots(anc_fd, roots):
                        return True
                finally:
                    os.close(anc_fd)
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    return False

def copy_fd_to_dir(rfd: int, dst_dir_fd: int, dst_name: str, label: str) -> None:
    st = os.fstat(rfd)
    if not stat.S_ISREG(st.st_mode):
        fail(f"неподдерживаемый тип файла (не обычный файл): {label}")
    wfd = os.open(dst_name, W_FLAGS, 0o600, dir_fd=dst_dir_fd)
    try:
        while True:
            chunk = os.read(rfd, 65536)
            if not chunk:
                break
            view = memoryview(chunk)
            sent = 0
            while sent < len(view):
                n = os.write(wfd, view[sent:])
                if n <= 0:
                    fail(f"короткая запись при копировании: {label}")
                sent += n
        os.fchmod(wfd, masked_mode(st.st_mode))
    finally:
        os.close(wfd)

def copy_tree_fd(src_fd: int, dst_parent_fd: int, dst_name: str, dir_mode: int, prefix: str) -> None:
    os.mkdir(dst_name, 0o700, dir_fd=dst_parent_fd)
    dst_fd = os.open(dst_name, DIR_FLAGS, dir_fd=dst_parent_fd)
    try:
        # Каталоги __pycache__ пропускаем до обхода: параллельный pytest пишет
        # временный .pyc.<N> и атомарно переименовывает его (№1720).
        for name in os.listdir(src_fd):
            rel = f"{prefix}/{name}"
            # compileall -b also writes bytecode next to the source.
            bytecode = re.search(r"\.pyc(?:\.[0-9]+)*\Z", name)
            try:
                st = os.lstat(name, dir_fd=src_fd)
            except FileNotFoundError:
                if name == "__pycache__" or bytecode:
                    continue
                fail(f"файл исчез во время упаковки: {rel}")
            mode = st.st_mode
            if stat.S_ISLNK(mode):
                target = os.readlink(name, dir_fd=src_fd)
                os.symlink(target, name, dir_fd=dst_fd)
            elif stat.S_ISDIR(mode):
                if name == "__pycache__":
                    continue
                try:
                    sub_src = os.open(name, DIR_FLAGS, dir_fd=src_fd)
                except OSError as exc:
                    fail(f"нет доступа к каталогу {rel}: {exc.strerror}")
                try:
                    copy_tree_fd(sub_src, dst_fd, name, mode, rel)
                finally:
                    os.close(sub_src)
            elif stat.S_ISREG(mode):
                if bytecode:
                    continue
                try:
                    rfd = os.open(name, REG_FLAGS, dir_fd=src_fd)
                except OSError as exc:
                    fail(f"не удалось прочитать файл {rel}: {exc.strerror}")
                try:
                    copy_fd_to_dir(rfd, dst_fd, name, rel)
                finally:
                    os.close(rfd)
            else:
                fail(f"неподдерживаемый тип файла (не обычный файл, каталог или ссылка): {rel}")
        os.fchmod(dst_fd, masked_mode(dir_mode))
    finally:
        os.close(dst_fd)

def is_fresh_private_dir_meta(st, parent_dev: int) -> bool:
    return (
        stat.S_ISDIR(st.st_mode)
        and st.st_dev == parent_dev
        and st.st_uid == euid
        and (stat.S_IMODE(st.st_mode) & 0o777) == 0o700
        and st.st_nlink == 2
    )

def check_fresh_private_dir(fd: int, label: str, parent_fd: int, parent_dev: int, expected_key):
    # Проверка свежего каталога сборки: отсекает непустой каталог, чужие права,
    # унаследованный ACL или подмену между mkdir и open. Граница доверия в POSIX —
    # родитель с записью только для euid и без ACL.
    if expected_key is None:
        return f"не удалось подтвердить идентичность временного каталога {label}"
    try:
        st = os.fstat(fd)
    except OSError as exc:
        return f"не удалось проверить временный каталог {label}: {exc.strerror}"
    if (
        (st.st_dev, st.st_ino) != expected_key
        or not is_fresh_private_dir_meta(st, parent_dev)
        or not fd_has_no_acl(fd)
    ):
        return f"временный каталог {label} был подменён между созданием и открытием"
    try:
        entries = os.listdir(fd)
    except OSError as exc:
        # Идентичность с mkdir (dev, ino), права 0700 владельца и отсутствие ACL
        # подтверждены по закреплённому fd; удаляем пустой каталог только при
        # совпадении inode на момент rmdir.
        rmdir_if_same_inode(parent_fd, label, fd)
        return f"не удалось прочитать временный каталог {label}: {exc.strerror}"
    if entries != []:
        return f"временный каталог {label} был подменён между созданием и открытием"
    return None

def clear_dir_fd(fd: int) -> None:
    try:
        os.fchmod(fd, 0o700)
    except OSError:
        pass
    try:
        names = os.listdir(fd)
    except OSError:
        return
    for name in names:
        try:
            st = os.lstat(name, dir_fd=fd)
        except OSError:
            continue
        if stat.S_ISDIR(st.st_mode):
            try:
                sub_fd = os.open(name, DIR_FLAGS, dir_fd=fd)
            except OSError:
                continue
            try:
                clear_dir_fd(sub_fd)
            finally:
                try:
                    os.close(sub_fd)
                except OSError:
                    pass
            try:
                os.rmdir(name, dir_fd=fd)
            except OSError:
                pass
        else:
            try:
                os.unlink(name, dir_fd=fd)
            except OSError:
                pass

def rmdir_if_same_inode(parent_fd: int, name: str, expected_fd: int) -> None:
    try:
        st_fd = os.fstat(expected_fd)
        st_name = os.lstat(name, dir_fd=parent_fd)
    except OSError:
        return
    if st_name.st_dev == st_fd.st_dev and st_name.st_ino == st_fd.st_ino:
        try:
            os.rmdir(name, dir_fd=parent_fd)
        except OSError:
            pass

stage_parent_fd = -1
dest_parent_fd = -1
out_fd = -1
out_name = ""
out_owned = False
published = False

try:
    repo_fd = track_open(repo, os.O_RDONLY | os.O_DIRECTORY)
    src_fd = open_req_dir(repo_fd, "src", f"{repo}/src")
    scripts_fd = open_req_dir(repo_fd, "scripts", f"{repo}/scripts")
    cfg_src_fd = open_req_dir(repo_fd, "config", f"{repo}/config")

    demo_fd = None
    try:
        os.lstat("demo", dir_fd=repo_fd)
    except FileNotFoundError:
        demo_fd = None
    else:
        demo_fd = open_req_dir(repo_fd, "demo", f"{repo}/demo")

    copied_roots = {
        (st.st_dev, st.st_ino)
        for st in (
            os.fstat(fd)
            for fd in (src_fd, scripts_fd, cfg_src_fd, demo_fd)
            if fd is not None
        )
    }

    req_cfg_fd = open_req_regular(cfg_src_fd, "config.example.yaml", f"{repo}/config/config.example.yaml")
    req_pyproj_fd = open_req_regular(repo_fd, "pyproject.toml", f"{repo}/pyproject.toml")
    req_lock_fd = open_req_regular(repo_fd, "requirements-nemotron.lock", f"{repo}/requirements-nemotron.lock")

    dest_parent = os.path.dirname(dest) or "."
    # Исключаем назначение внутри копируемого дерева (включая вложенные ещё не
    # созданные папки, алиасы и симлинки) ДО os.makedirs.
    if path_ancestor_inside_roots(dest_parent, copied_roots):
        fail(f"каталог назначения находится внутри копируемого дерева: {dest}")

    if not os.path.exists(dest_parent):
        try:
            os.makedirs(dest_parent, mode=0o755, exist_ok=True)
        except OSError as exc:
            fail(f"не удалось создать родителя назначения {dest_parent}: {exc.strerror}")
    try:
        dest_parent_fd = track_open(dest_parent, os.O_RDONLY | os.O_DIRECTORY)
    except OSError as exc:
        fail(f"не удалось открыть родителя назначения {dest_parent}: {exc.strerror}")

    if fd_inside_roots(dest_parent_fd, copied_roots):
        fail(f"каталог назначения находится внутри копируемого дерева: {dest}")

    try:
        os.lstat(dest_name, dir_fd=dest_parent_fd)
    except FileNotFoundError:
        pass
    else:
        fail(f"путь назначения уже существует: {dest}")

    st_dp = os.fstat(dest_parent_fd)
    dest_dev = st_dp.st_dev

    # Родитель для каталога сборки (на той же ФС, без промежуточного priv_name
    # и без fallback в общий изменяемый каталог; оба кандидата проверяются по
    # открытым дескрипторам с учётом mode bits, ACL и отсутствия в copied_roots):
    # 1) существующий приватный (0700, без ACL) TMPDIR владельца на той же ФС;
    # 2) сам dest_parent, если запись в него разрешена только euid (нет g+w/o+w) и нет ACL.
    tmpdir = os.environ.get("TMPDIR", "")
    if tmpdir:
        try:
            cand_fd = os.open(tmpdir, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            cand_fd = -1
        if cand_fd >= 0:
            if fd_inside_roots(cand_fd, copied_roots):
                os.close(cand_fd)
                fail(f"TMPDIR находится внутри копируемого дерева: {tmpdir}")
            st_c = os.fstat(cand_fd)
            mode_c = stat.S_IMODE(st_c.st_mode)
            can_write = (
                os.access(".", os.W_OK | os.X_OK, dir_fd=cand_fd)
                if os.access in os.supports_dir_fd
                else os.access(tmpdir, os.W_OK | os.X_OK)
            )
            if (
                st_c.st_dev == dest_dev
                and st_c.st_uid == euid
                and (mode_c & 0o077) == 0
                and (mode_c & 0o700) == 0o700
                and fd_has_no_acl(cand_fd)
                and can_write
            ):
                open_fds.append(cand_fd)
                stage_parent_fd = cand_fd
            else:
                os.close(cand_fd)

    if stage_parent_fd < 0:
        if is_owner_private_dir_fd(dest_parent_fd):
            stage_parent_fd = dest_parent_fd
        else:
            fail(
                "нет приватного временного каталога без ACL на той же ФС: задайте приватный (0700) TMPDIR "
                f"или используйте каталог назначения с записью только для владельца без ACL: {dest_parent}"
            )

    # Блокируем SIGTERM/SIGINT/SIGHUP на время создания и закрепления out_fd:
    # сразу после mkdir фиксируем (dev, ino) созданного каталога до попытки open;
    # сигнал после mkdir не оставит пустую .stage_code.*, при EMFILE/EIO убираем
    # только каталог с доказанной идентичностью, а при подмене или недоказанной
    # идентичности out_owned не выставится и чужое не удалится.
    stage_parent_dev = os.fstat(stage_parent_fd).st_dev
    out_name = f".stage_code.{secrets.token_hex(16)}"
    create_err = None
    verify_err = None
    signal.pthread_sigmask(signal.SIG_BLOCK, pub_sigset)
    try:
        created_key = None
        try:
            os.mkdir(out_name, 0o700, dir_fd=stage_parent_fd)
            try:
                st_created = os.lstat(out_name, dir_fd=stage_parent_fd)
            except OSError:
                st_created = None
            if st_created is not None and is_fresh_private_dir_meta(st_created, stage_parent_dev):
                created_key = (st_created.st_dev, st_created.st_ino)
            out_fd = track_open(out_name, DIR_FLAGS, dir_fd=stage_parent_fd)
        except OSError as exc:
            create_err = exc
            if created_key is not None:
                try:
                    st_l = os.lstat(out_name, dir_fd=stage_parent_fd)
                except OSError:
                    st_l = None
                if (
                    st_l is not None
                    and is_fresh_private_dir_meta(st_l, stage_parent_dev)
                    and (st_l.st_dev, st_l.st_ino) == created_key
                ):
                    try:
                        os.rmdir(out_name, dir_fd=stage_parent_fd)
                    except OSError:
                        pass
        else:
            verify_err = check_fresh_private_dir(
                out_fd, out_name, stage_parent_fd, stage_parent_dev, created_key
            )
            if verify_err is None:
                out_owned = True
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, pub_sigset)
    if create_err is not None:
        fail(f"не удалось создать каталог сборки: {create_err.strerror}")
    if verify_err is not None:
        fail(verify_err)

    os.mkdir("config", default_dir_mode, dir_fd=out_fd)
    out_cfg_fd = track_open("config", DIR_FLAGS, dir_fd=out_fd)
    os.fchmod(out_cfg_fd, default_dir_mode)

    copy_tree_fd(src_fd, out_fd, "src", os.fstat(src_fd).st_mode, "src")
    copy_tree_fd(scripts_fd, out_fd, "scripts", os.fstat(scripts_fd).st_mode, "scripts")
    if demo_fd is not None:
        copy_tree_fd(demo_fd, out_fd, "demo", os.fstat(demo_fd).st_mode, "demo")

    copy_fd_to_dir(req_cfg_fd, out_cfg_fd, "config.example.yaml", "config/config.example.yaml")
    copy_fd_to_dir(req_pyproj_fd, out_fd, "pyproject.toml", "pyproject.toml")
    copy_fd_to_dir(req_lock_fd, out_fd, "requirements-nemotron.lock", "requirements-nemotron.lock")

    # Проверяем обязательные обычные файлы в готовом приватном дереве до публикации.
    for chk_fd, chk_name, chk_label in (
        (out_cfg_fd, "config.example.yaml", "config/config.example.yaml"),
        (out_fd, "pyproject.toml", "pyproject.toml"),
        (out_fd, "requirements-nemotron.lock", "requirements-nemotron.lock"),
    ):
        st_r = os.lstat(chk_name, dir_fd=chk_fd)
        if not stat.S_ISREG(st_r.st_mode):
            fail(f"в подготовленном дереве обязательный файл не является обычным файлом: {chk_label}")

    if os.fstat(stage_parent_fd).st_dev != os.fstat(dest_parent_fd).st_dev:
        fail(f"EXDEV: временная сборка и {dest} находятся на разных файловых системах")

    # Каталог сборки out_fd остаётся 0700 до самого rename (нет окна раскрытия
    # в родителе 0755 до публикации). Внутри SIG_BLOCK атомарно относительно
    # SIGTERM/SIGINT/SIGHUP сверяем (dev, ino) out_name с out_fd ДО rename и
    # на результате dest ПОСЛЕ rename, затем выставляем default_dir_mode по out_fd;
    # при подмене отказываем и сохраняем чужое, при отказе fchmod откатываем
    # только свой inode в dest_parent_fd.
    st_out = os.fstat(out_fd)
    out_key = (st_out.st_dev, st_out.st_ino)
    publish_err = 0
    chmod_err = None
    sub_err = None
    signal.pthread_sigmask(signal.SIG_BLOCK, pub_sigset)
    try:
        try:
            st_src = os.lstat(out_name, dir_fd=stage_parent_fd)
        except OSError:
            st_src = None
        if st_src is None or (st_src.st_dev, st_src.st_ino) != out_key:
            sub_err = f"временный каталог {out_name} был подменён перед публикацией"
        else:
            rc, publish_err = rename_excl_raw(
                stage_parent_fd, os.fsencode(out_name), dest_parent_fd, os.fsencode(dest_name)
            )
            if rc == 0:
                dst_err = None
                try:
                    st_dst = os.lstat(dest_name, dir_fd=dest_parent_fd)
                except OSError as exc:
                    st_dst = None
                    dst_err = exc.strerror
                if st_dst is None:
                    sub_err = f"не удалось подтвердить опубликованный каталог {dest}: {dst_err}"
                    clear_dir_fd(out_fd)
                    # При разовом сбое lstat повторно сверяем идентичность по out_fd
                    # и удаляем пустой каталог только по доказанно совпавшему имени.
                    rmdir_if_same_inode(dest_parent_fd, dest_name, out_fd)
                    rmdir_if_same_inode(stage_parent_fd, out_name, out_fd)
                    out_owned = False
                elif (st_dst.st_dev, st_dst.st_ino) != out_key:
                    sub_err = f"обнаружена подмена временного каталога при публикации {dest}"
                    clear_dir_fd(out_fd)
                    rmdir_if_same_inode(stage_parent_fd, out_name, out_fd)
                    out_owned = False
                else:
                    try:
                        os.fchmod(out_fd, default_dir_mode)
                    except OSError as exc:
                        chmod_err = exc
                        clear_dir_fd(out_fd)
                        rmdir_if_same_inode(dest_parent_fd, dest_name, out_fd)
                        out_owned = False
                    else:
                        published = True
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, pub_sigset)
    if sub_err is not None:
        fail(sub_err)
    if chmod_err is not None:
        fail(f"не удалось выставить финальные права для {dest}: {chmod_err.strerror}")
    if not published:
        fail(f"не удалось опубликовать {dest}: {os.strerror(publish_err)}")
finally:
    signal.pthread_sigmask(signal.SIG_BLOCK, pub_sigset)
    try:
        if out_owned and not published:
            clear_dir_fd(out_fd)
            rmdir_if_same_inode(stage_parent_fd, out_name, out_fd)
        for fd in reversed(open_fds):
            try:
                os.close(fd)
            except OSError:
                pass
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, pub_sigset)
' "$repo" "$dest" "$run_mode"
