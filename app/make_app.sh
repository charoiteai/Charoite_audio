#!/bin/bash
# Сборка Charoite.app из SPM-бинаря: swift build -c release → минимальный
# бандл с Info.plist и иконкой → подпись (Developer ID + hardened runtime,
# если сертификат есть, иначе ad-hoc). Итог: ./build/Charoite.app
set -euo pipefail
cd "$(dirname "$0")"

# Проверяем фактический каталог app (владелец euid, без чужой записи и ACL)
# ДО сборки: при открытом для чужой записи app имя build можно подменить до
# очистки и переноса. Граница доверия — рабочая копия (app и build).
./stage_code.sh --check-parent .

# Флаги — один массив для сборки и для вопроса «где продукт»: разойдись они,
# путь указал бы в чужую конфигурацию.
SWIFT_FLAGS=(-c release --arch arm64)
swift build "${SWIFT_FLAGS[@]}"
# Каталог продукта называет сам SwiftPM: раскладка .build у бэкендов разная
# (native — .build/arm64-apple-macosx/release, swiftbuild со Swift 6.4 —
# .build/out/Products/Release), и жёсткий путь ломал сборку на 6.4 (№745).
BIN="$(swift build "${SWIFT_FLAGS[@]}" --show-bin-path)/CharoiteApp"

# Mach-O ли файл: по магии заголовка. Подписывать надо ВСЕ бинарники
# (нотаризация отвергает бандл с одним неподписанным .so), но только их —
# скрипты, .py, .h и заголовки .a codesign не примет, а раньше сбой на них
# глушился `|| true`, вместе со всеми настоящими сбоями подписи.
is_macho() {
    case "$(head -c 4 "$1" 2>/dev/null | od -An -tx1 | tr -d ' \n')" in
        feedface|feedfacf|cefaedfe|cffaedfe|cafebabe|bebafeca|cafebabf|bfbafeca) return 0 ;;
        *) return 1 ;;
    esac
}
# Нет продукта — отказ ДО того, как снесён прежний бандл: иначе на руках не
# остаётся ни старого Charoite.app, ни нового.
if [ ! -x "$BIN" ] || ! is_macho "$BIN"; then
    echo "нет собранного бинаря: $BIN (swift build ${SWIFT_FLAGS[*]})" >&2
    exit 1
fi

# версия бандла = последний git-тег (release-please), не зашитая константа:
# приложение перестаёт представляться древней версией
git fetch --tags --quiet 2>/dev/null || true   # свежие release-please теги
VERSION=$(git describe --tags --abbrev=0 2>/dev/null | sed 's/^v//')
VERSION=${VERSION:-0.0.0}

APP=build/Charoite.app
# Очистку и обработчики сигналов ставим ДО выделения временной папки, чтобы
# отказ mkdir .sign_tmp (например ENOSPC) или сигнал не оставил .stage_code_tmp.*.
# Принадлежность STAGE_TMP проверяем по закреплённому (dev, ino) в STAGE_KEY:
# при подмене или неопределённом состоянии каталог не удаляется; при
# PRESERVE_STAGE_TMP=1 (fail-closed на время publish_bundle) удаляется только
# служебный .sign_tmp, а спорный STAGE_TMP/Charoite.app сохраняется.
PY_BIN=""
STAGE_TMP=""
STAGE_KEY=""
PRESERVE_STAGE_TMP=0
cleanup_tmp() {
    if [ -z "${STAGE_TMP:-}" ] || [ -z "${STAGE_KEY:-}" ] || [ -z "${PY_BIN:-}" ]; then
        return 0
    fi
    "$PY_BIN" -c '
import os, stat, sys

stage_dir, stage_key, preserve = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
try:
    exp_dev_s, exp_ino_s = stage_key.split(":", 1)
    exp_key = (int(exp_dev_s), int(exp_ino_s))
except Exception:
    sys.exit(0)

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
euid = os.geteuid()

def clear_dir_fd(fd):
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

def rmdir_if_same_inode(parent_fd, name, expected_fd):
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

build_fd = -1
stage_fd = -1
try:
    build_fd = os.open("build", DIR_FLAGS)
    stage_name = os.path.basename(stage_dir)
    stage_fd = os.open(stage_name, DIR_FLAGS, dir_fd=build_fd)
    st_s = os.fstat(stage_fd)
    if (
        not stat.S_ISDIR(st_s.st_mode)
        or (st_s.st_dev, st_s.st_ino) != exp_key
        or st_s.st_uid != euid
        or (stat.S_IMODE(st_s.st_mode) & 0o077) != 0
    ):
        sys.exit(0)
    if preserve:
        sign_fd = -1
        try:
            sign_fd = os.open(".sign_tmp", DIR_FLAGS, dir_fd=stage_fd)
            st_sign = os.fstat(sign_fd)
            if st_sign.st_dev == st_s.st_dev and st_sign.st_uid == euid:
                clear_dir_fd(sign_fd)
                rmdir_if_same_inode(stage_fd, ".sign_tmp", sign_fd)
        except OSError:
            pass
        finally:
            if sign_fd >= 0:
                os.close(sign_fd)
    else:
        clear_dir_fd(stage_fd)
        rmdir_if_same_inode(build_fd, stage_name, stage_fd)
except OSError:
    pass
finally:
    if stage_fd >= 0:
        try:
            os.close(stage_fd)
        except OSError:
            pass
    if build_fd >= 0:
        try:
            os.close(build_fd)
        except OSError:
            pass
' "$STAGE_TMP" "$STAGE_KEY" "$PRESERVE_STAGE_TMP" 2>/dev/null || true
}
trap cleanup_tmp EXIT
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM

# Проверяем реальный каталог build (не симлинк, владелец euid, без чужой записи
# и без ACL) и собираем целый проверенный кандидат приватно рядом на той же ФС
# ДО замены прежнего бандла (№1798): при отказе staging, cp или codesign --verify
# прежний Charoite.app остаётся побайтно целым без утечек.
./stage_code.sh --check-parent build
for cand in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import ctypes, sys; sys.exit(0 if sys.platform == "darwin" and hasattr(ctypes.CDLL(None), "renameatx_np") else 1)' >/dev/null 2>&1; then
        PY_BIN="$cand"
        break
    fi
done
if [ -z "$PY_BIN" ]; then
    echo "app/make_app.sh: нет поддержки renameatx_np для безопасной замены $APP" >&2
    exit 1
fi
STAGE_TMP="$(mktemp -d build/.stage_code_tmp.XXXXXX)"
STAGE_KEY="$("$PY_BIN" -c 'import os, sys; st = os.lstat(sys.argv[1]); print(f"{st.st_dev}:{st.st_ino}")' "$STAGE_TMP" 2>/dev/null || true)"
if [ -z "$STAGE_KEY" ]; then
    echo "app/make_app.sh: не удалось зафиксировать идентификатор $STAGE_TMP" >&2
    exit 1
fi
CAND_APP="$STAGE_TMP/Charoite.app"
SIGN_TMP="$STAGE_TMP/.sign_tmp"
mkdir -p "$SIGN_TMP"
./stage_code.sh "$STAGE_TMP/charoite"      # что едет в бандл — один список, его же читает тест (№489)

mkdir -p "$CAND_APP/Contents/MacOS" "$CAND_APP/Contents/Resources"
cp "$BIN" "$CAND_APP/Contents/MacOS/CharoiteApp"
cp Resources/AppIcon.icns "$CAND_APP/Contents/Resources/AppIcon.icns"
# Assets.car — иконка нового формата (Icon Composer) для macOS 26+: без неё
# Tahoe показывает старый .icns в серой плитке. Собирается
# scripts/build_app_icon.sh (нужен Xcode 26), лежит в репозитории.
if [ -f Resources/Assets.car ]; then cp Resources/Assets.car "$CAND_APP/Contents/Resources/Assets.car"; fi
mkdir -p "$CAND_APP/Contents/Resources/ru.lproj"
printf '/* русская локаль — AppKit берёт русские системные меню */\n' \
    > "$CAND_APP/Contents/Resources/ru.lproj/InfoPlist.strings"

# Python-контур внутрь бандла: с ним установка перестаёт начинаться с
# терминала (git clone → venv → pip). Кладём, если он собран
# scripts/build_embedded_python.sh; без него приложение работает по-старому
# от .venv рядом с репозиторием — сборка не должна падать из-за того, что
# кто-то не собрал контур.
EMBEDDED="build/embedded-python"
if [ -x "$EMBEDDED/bin/python3" ]; then
    echo "вкладываю python-контур ($(du -sh "$EMBEDDED" | cut -f1))…"
    # -c: APFS-клон вместо копии — мгновенно и без второго гигабайта на диске.
    cp -Rc "$EMBEDDED" "$CAND_APP/Contents/Resources/python"
    # Байт-кеш чужих машин в поставке не нужен: это мегабайты мусора и
    # лишние отличия между сборками.
    find "$CAND_APP/Contents/Resources/python" -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
else
    echo "python-контур не собран (scripts/build_embedded_python.sh) — бандл без него"
fi

# Код демона — тоже в бандл. Без него вложенный python бесполезен: демон
# запускается как src/daemon.py, и папку репозитория всё равно пришлось бы
# клонировать. Это 2 МБ на фоне 300 МБ контура.
#
# Данные при этом остаются у человека: приложение передаёт демону
# CHAROITE_ROOT — бандл подписан и доступен только на чтение.
CODE="$CAND_APP/Contents/Resources/charoite"
mv "$STAGE_TMP/charoite" "$CODE"
echo "код демона вложен ($(du -sh "$CODE" | cut -f1))"

cat > "$CAND_APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDisplayName</key>
	<string>Charoite</string>
	<key>CFBundleExecutable</key>
	<string>CharoiteApp</string>
	<key>CFBundleIconFile</key>
	<string>AppIcon</string>
	<key>CFBundleIconName</key>
	<string>AppIcon</string>
	<key>CFBundleIdentifier</key>
	<string>ai.charoite.app</string>
	<key>CFBundleName</key>
	<string>Charoite</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>__VERSION__</string>
	<key>CFBundleVersion</key>
	<string>__BUILD__</string>
	<key>LSMinimumSystemVersion</key>
	<string>14.0</string>
	<!-- ВЕРХНИЙ уровень плиста: вложенные куда-либо ключи локализации
	     молча игнорируются, и системные меню остаются английскими -->
	<key>CFBundleDevelopmentRegion</key>
	<string>ru</string>
	<key>CFBundleLocalizations</key>
	<array><string>ru</string><string>en</string><string>zh</string></array>
	<key>NSHighResolutionCapable</key>
	<true/>
	<key>NSCalendarsUsageDescription</key>
	<string>Название ближайшей встречи — для кнопки «Бриф» (локально, только чтение).</string>
	<key>NSCalendarsFullAccessUsageDescription</key>
	<string>Название ближайшей встречи — для кнопки «Бриф» (локально, только чтение).</string>
	<key>NSMicrophoneUsageDescription</key>
	<string>Суфлёр слушает встречу локально: распознавание речи не покидает этот Mac.</string>
	<key>NSAudioCaptureUsageDescription</key>
	<string>Звук звонка записывается локально вместо установки стороннего драйвера: расшифровка не покидает этот Mac.</string>
	<!-- charoite:// — управление из Shortcuts/терминала: record/start|stop|toggle,
	     meeting/<id>, tasks, today. App Intents здесь не работают: их метаданные
	     извлекает Xcode-фаза, которой у swift build нет — Shortcuts видел бы
	     пустоту. URL scheme работает в любой сборке. -->
	<key>CFBundleURLTypes</key>
	<array>
		<dict>
			<key>CFBundleURLName</key>
			<string>ai.charoite.app.url</string>
			<key>CFBundleURLSchemes</key>
			<array><string>charoite</string></array>
		</dict>
	</array>
</dict>
</plist>
PLIST

/usr/bin/sed -i '' "s/__VERSION__/$VERSION/" "$CAND_APP/Contents/Info.plist"
# CFBundleVersion был вечной единицей. Именно по нему система и любой механизм
# автообновления решают, какая сборка новее, — с константой все версии
# выглядели одинаково. Счётчик коммитов монотонно растёт и не требует ведения.
BUILD="$(git rev-list --count HEAD 2>/dev/null || true)"
BUILD="${BUILD:-1}"
/usr/bin/sed -i '' "s/__BUILD__/$BUILD/" "$CAND_APP/Contents/Info.plist"

# Подпись: Developer ID, если он есть в связке (или задан явно), иначе ad-hoc.
#
# Два разных зачем.
#   1) Разрешения. У ad-hoc подписи designated requirement — это
#      `cdhash H"…"`, привязка к точному хешу бинаря: любая пересборка
#      меняет хеш, и macOS считает приложение ДРУГИМ — доступы (микрофон,
#      системный звук, календарь) приходится выдавать заново. С Developer ID
#      requirement становится «identifier + команда» и переживает пересборки.
#   2) Дистрибуция. Релиз из CI с Developer ID + hardened runtime + метка
#      времени → нотаризация Apple → у пользователя приложение открывается
#      двойным кликом, без «Открыть всё равно» и xattr.
#
# Hardened runtime включаем ТОЛЬКО с настоящей подписью: нотаризация без него
# невозможна. Под ним дочерний процесс ничего не наследует от приложения,
# а микрофон у нас читает python-демон отдельным процессом — поэтому у
# вложенного интерпретатора СВОЙ набор entitlements (audio-input и т.д.),
# см. Resources/entitlements/embedded-python.entitlements. Без них демон
# получает тишину без единой ошибки. Проверка микрофона на первом
# подписанном релизе — руками, автоматом это не ловится.
#
# CHAROITE_SIGN_IDENTITY — явный выбор идентичности (CI кладёт сертификат во
# временную связку и передаёт имя). Пусто → ищем Developer ID в связках,
# нет → ad-hoc.
ENT_DIR="$(pwd)/Resources/entitlements"
SIGN_ID="${CHAROITE_SIGN_IDENTITY:-}"
# «-» / adhoc — явный запрос ad-hoc даже при сертификате в связке (проверка
# запасного пути на машине разработчика).
case "$SIGN_ID" in -|adhoc|ad-hoc) SIGN_ID=""; FORCE_ADHOC=1 ;; *) FORCE_ADHOC=0 ;; esac
if [ -z "$SIGN_ID" ] && [ "$FORCE_ADHOC" = 0 ]; then
    SIGN_ID="$(security find-identity -v -p codesigning 2>/dev/null \
        | awk -F'"' '/Developer ID Application/ {print $2; exit}')"
fi

# Все Mach-O дерева, NUL-разделённые, — по магии, а не по имени или битам
# исполнения: `libfoo.so.1` с режимом 644 — тоже Mach-O, и нотаризация
# отвергнет бандл из-за него (второе мнение DeepSeek). Заведомо не бинарные
# расширения отсекаются до чтения заголовка — иначе это 5000 файлов вместо
# 900. `|| true`: последний файл может оказаться не Mach-O, а статус фильтра
# не должен ронять скрипт под set -e; ошибка обхода find — тоже.
only_macho() { while IFS= read -r -d '' f; do if is_macho "$f"; then printf '%s\0' "$f"; fi; done; }
list_macho_all() {
    { find "$1" -type f ! \( -name '*.py' -o -name '*.pyc' -o -name '*.pyi' -o -name '*.txt' \
        -o -name '*.json' -o -name '*.md' -o -name '*.h' -o -name '*.rst' -o -name '*.pem' \
        -o -name '*.typed' \) -print0 2>/dev/null || true; } | only_macho
}

# Вложенные бинарники подписываются ПЕРВЫМИ и по одному.
#
# codesign --deep для такого дерева официально не поддерживается и молча
# оставляет часть .so неподписанными: приложение запускается, а первый же
# импорт numpy падает с «code signature invalid» — уже у пользователя.
#
# Любой сбой подписи валит сборку: неподписанный бинарь в поставке —
# это отказ Gatekeeper у пользователя, а не «предупреждение».
sign_embedded() {
    local id="$1" root="$CAND_APP/Contents/Resources/python"
    local runtime_opts=() ent_opts=()
    [ -d "$root" ] || return 0
    if [ "$id" != "-" ]; then
        runtime_opts=(--options runtime --timestamp)
        ent_opts=(--entitlements "$ENT_DIR/embedded-python.entitlements")
    fi
    echo "подписываю вложенный контур…"
    local all libs bins
    all="$SIGN_TMP/all"; libs="$SIGN_TMP/libs"; bins="$SIGN_TMP/bins"
    : > "$libs"; : > "$bins"
    list_macho_all "$root" > "$all"
    # bin/ — интерпретатор и соседи: им entitlements. Всё остальное —
    # библиотеки и утилиты из колёс — без entitlements, hardened runtime тот
    # же. Симлинки не трогаем: подписывается файл, на который они указывают.
    while IFS= read -r -d '' f; do
        case "$f" in
            "$root"/bin/*) printf '%s\0' "$f" >> "$bins" ;;
            *) printf '%s\0' "$f" >> "$libs" ;;
        esac
    done < "$all"
    # ${arr[@]+"${arr[@]}"} — раскрытие пустого массива, которое не роняет
    # bash 3.2 (/bin/bash macOS) под set -u: у ad-hoc опций рантайма нет.
    if [ -s "$libs" ]; then
        xargs -0 -P 8 -n 20 codesign --force ${runtime_opts[@]+"${runtime_opts[@]}"} --sign "$id" < "$libs"
    fi
    if [ -s "$bins" ]; then
        xargs -0 -n 10 codesign --force ${runtime_opts[@]+"${runtime_opts[@]}"} ${ent_opts[@]+"${ent_opts[@]}"} --sign "$id" < "$bins"
    fi
    echo "  библиотек и утилит: $(tr -cd '\0' < "$libs" | wc -c | tr -d ' '), исполняемых в bin/: $(tr -cd '\0' < "$bins" | wc -c | tr -d ' ')"
}

if [ -n "$SIGN_ID" ]; then
    sign_embedded "$SIGN_ID"
    codesign --force --options runtime --timestamp \
        --entitlements "$ENT_DIR/Charoite.entitlements" \
        --sign "$SIGN_ID" "$CAND_APP"
    # Имя владельца сертификата в лог не печатаем: логи CI публичны, а в
    # самой подписи оно и так есть для тех, кому нужно (codesign -dv).
    echo "подписано: Developer ID Application, hardened runtime, метка времени"
else
    sign_embedded -
    codesign --force --sign - "$CAND_APP"
    echo "ВНИМАНИЕ: Developer ID не найден, подпись ad-hoc —"
    echo "  доступ к микрофону и системному звуку будет слетать при каждой сборке,"
    echo "  а первый запуск потребует «Открыть всё равно» в настройках macOS."
fi
# --strict --deep: цельность подписи всего дерева проверяем на приватном
# кандидате ДО замены прежнего бандла.
codesign --verify --deep --strict --verbose=1 "$CAND_APP"

# Безопасная публикация проверенного кандидата в build/Charoite.app:
# сериализуем короткий участок публикации и отката через flock(LOCK_EX) на
# стабильном дескрипторе каталога build ДО первой проверки прежнего бандла;
# при отсутствии старого — атомарный renameatx_np(RENAME_EXCL) с отказом при
# коллизии; при наличии — заменяем через RENAME_SWAP ТОЛЬКО подтверждённый
# прежний управляемый бандл Charoite владельца euid с настоящим Info.plist
# (CFBundleIdentifier == ai.charoite.app) без перехода по ссылкам и со сверкой
# st_old == prev_key.
# Коды выхода: 0 — публикация подтверждена (убирать STAGE_TMP),
# 2 — безопасный отказ до обмена или с подтверждённым возвратом кандидата
#     (убирать STAGE_TMP),
# 3 (и любой иной) — спорное состояние после обмена (сохранить STAGE_TMP).
publish_bundle() {
    "$PY_BIN" -c '
import ctypes, fcntl, os, plistlib, stat, sys

stage_dir, app_name, stage_key_raw = sys.argv[1], sys.argv[2], sys.argv[3]
EXPECTED_BUNDLE_ID = "ai.charoite.app"
MAX_PLIST_BYTES = 1024 * 1024
libc = ctypes.CDLL(None, use_errno=True)
ren = libc.renameatx_np
ren.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
ren.restype = ctypes.c_int
RENAME_SWAP = 2
RENAME_EXCL = 4
euid = os.geteuid()
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
REG_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)

def fail_safe(msg):
    sys.stderr.write(f"app/make_app.sh: {msg}\n")
    sys.exit(2)

def fail_preserve(msg):
    sys.stderr.write(f"app/make_app.sh: {msg}\n")
    sys.exit(3)

try:
    s_dev_s, s_ino_s = stage_key_raw.split(":", 1)
    expected_stage_key = (int(s_dev_s), int(s_ino_s))
except Exception:
    fail_safe("некорректный идентификатор временного каталога кандидата")

def verify_managed_prev_bundle(build_fd, name, expected_dev):
    try:
        app_fd = os.open(name, DIR_FLAGS, dir_fd=build_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        fail_safe(f"build/{name} не является доступным каталогом бандла (отказ без замены): {exc.strerror}")
    contents_fd = -1
    plist_fd = -1
    try:
        st_app = os.fstat(app_fd)
        if not stat.S_ISDIR(st_app.st_mode) or st_app.st_dev != expected_dev or st_app.st_uid != euid:
            fail_safe(f"build/{name} не принадлежит текущему владельцу или не на той же ФС (отказ без замены)")
        try:
            contents_fd = os.open("Contents", DIR_FLAGS, dir_fd=app_fd)
        except OSError:
            fail_safe(f"build/{name} не содержит каталог Contents управляемого бандла (отказ без замены)")
        st_c = os.fstat(contents_fd)
        if not stat.S_ISDIR(st_c.st_mode) or st_c.st_dev != expected_dev or st_c.st_uid != euid:
            fail_safe(f"build/{name}/Contents не прошёл проверку владельца и ФС (отказ без замены)")
        try:
            plist_fd = os.open("Info.plist", REG_FLAGS, dir_fd=contents_fd)
        except OSError:
            fail_safe(f"build/{name}/Contents/Info.plist отсутствует или является ссылкой (отказ без замены)")
        st_p = os.fstat(plist_fd)
        if (
            not stat.S_ISREG(st_p.st_mode)
            or st_p.st_dev != expected_dev
            or st_p.st_uid != euid
            or st_p.st_size > MAX_PLIST_BYTES
        ):
            fail_safe(f"build/{name}/Contents/Info.plist не является допустимым обычным файлом владельца (отказ без замены)")
        chunks = []
        total = 0
        while True:
            chunk = os.read(plist_fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_PLIST_BYTES:
                fail_safe(f"build/{name}/Contents/Info.plist превышает допустимый размер (отказ без замены)")
            chunks.append(chunk)
        try:
            doc = plistlib.loads(b"".join(chunks))
        except Exception:
            fail_safe(f"build/{name}/Contents/Info.plist не является корректным plist (отказ без замены)")
        if not isinstance(doc, dict) or doc.get("CFBundleIdentifier") != EXPECTED_BUNDLE_ID:
            fail_safe(f"build/{name} имеет неожиданный CFBundleIdentifier (отказ без замены)")
        return (st_app.st_dev, st_app.st_ino)
    finally:
        if plist_fd >= 0:
            os.close(plist_fd)
        if contents_fd >= 0:
            os.close(contents_fd)
        os.close(app_fd)

try:
    build_fd = os.open("build", DIR_FLAGS)
except OSError as exc:
    fail_safe(f"не удалось открыть build для публикации: {exc.strerror}")
stage_fd = -1
locked = False
try:
    try:
        fcntl.flock(build_fd, fcntl.LOCK_EX)
        locked = True
    except OSError as exc:
        fail_safe(f"не удалось заблокировать каталог build на время публикации: {exc.strerror}")

    stage_name = os.path.basename(stage_dir)
    try:
        stage_fd = os.open(stage_name, DIR_FLAGS, dir_fd=build_fd)
    except OSError as exc:
        fail_safe(f"не удалось открыть временный каталог {stage_dir}: {exc.strerror}")
    st_b = os.fstat(build_fd)
    st_s = os.fstat(stage_fd)
    if (st_s.st_dev, st_s.st_ino) != expected_stage_key:
        fail_safe("временный каталог кандидата был подменён перед публикацией")
    if st_b.st_dev != st_s.st_dev:
        fail_safe("EXDEV: временный кандидат и build на разных файловых системах")
    if st_b.st_uid != euid or (stat.S_IMODE(st_b.st_mode) & 0o022) != 0:
        fail_safe("каталог build перестал быть защищённым перед заменой бандла")
    if st_s.st_uid != euid or (stat.S_IMODE(st_s.st_mode) & 0o077) != 0:
        fail_safe("временный каталог кандидата перестал быть приватным")

    try:
        st_cand = os.lstat(app_name, dir_fd=stage_fd)
    except OSError as exc:
        fail_safe(f"не удалось проверить кандидата {stage_dir}/{app_name}: {exc.strerror}")
    if not stat.S_ISDIR(st_cand.st_mode) or st_cand.st_dev != st_b.st_dev:
        fail_safe(f"кандидат {stage_dir}/{app_name} не является допустимым каталогом")
    cand_key = (st_cand.st_dev, st_cand.st_ino)

    app_b = os.fsencode(app_name)
    try:
        st_old = os.lstat(app_name, dir_fd=build_fd)
    except FileNotFoundError:
        st_old = None
    except OSError as exc:
        fail_safe(f"не удалось проверить build/{app_name}: {exc.strerror}")

    if st_old is None:
        rc = ren(stage_fd, app_b, build_fd, app_b, RENAME_EXCL)
        if rc != 0:
            err = ctypes.get_errno()
            fail_safe(f"не удалось опубликовать build/{app_name} (возможна коллизия): {os.strerror(err)}")
        sys.exit(0)

    if not stat.S_ISDIR(st_old.st_mode):
        fail_safe(f"build/{app_name} не является обычным каталогом (отказ без замены)")
    old_key = (st_old.st_dev, st_old.st_ino)
    prev_key = verify_managed_prev_bundle(build_fd, app_name, st_b.st_dev)
    if prev_key is None:
        fail_safe(f"build/{app_name} исчез во время проверки (отказ при коллизии)")
    if prev_key != old_key:
        fail_safe(f"build/{app_name} сменил inode до открытия (отказ без замены)")
    try:
        st_now = os.lstat(app_name, dir_fd=build_fd)
    except FileNotFoundError:
        fail_safe(f"build/{app_name} исчез перед заменой (отказ при коллизии)")
    except OSError as exc:
        fail_safe(f"не удалось перепроверить build/{app_name}: {exc.strerror}")
    if not stat.S_ISDIR(st_now.st_mode) or (st_now.st_dev, st_now.st_ino) != prev_key:
        fail_safe(f"build/{app_name} был подменён во время проверки (отказ без замены)")

    rc = ren(stage_fd, app_b, build_fd, app_b, RENAME_SWAP)
    if rc != 0:
        err = ctypes.get_errno()
        fail_safe(f"не удалось безопасно заменить build/{app_name}: {os.strerror(err)}")

    try:
        st_swapped = os.lstat(app_name, dir_fd=stage_fd)
    except OSError as exc:
        st_swapped = None
        swapped_err = exc.strerror
    else:
        swapped_err = None

    if st_swapped is not None and (st_swapped.st_dev, st_swapped.st_ino) == prev_key:
        sys.exit(0)

    reason = (
        f"не удалось проверить обмененный каталог после замены ({swapped_err})"
        if st_swapped is None
        else f"обнаружена подмена build/{app_name} при обмене"
    )

    # Не трогаем третью папку, если цель build/Charoite.app уже сменилась
    # или её состояние не доказано; спорное содержимое сохраняем в stage_dir.
    try:
        st_dest_now = os.lstat(app_name, dir_fd=build_fd)
    except OSError as exc:
        fail_preserve(
            f"{reason}; не удалось проверить текущую цель build/{app_name} ({exc.strerror}), "
            f"обратный обмен не выполнялся; спорное содержимое сохранено: {stage_dir}/{app_name}"
        )
    if (st_dest_now.st_dev, st_dest_now.st_ino) != cand_key:
        fail_preserve(
            f"{reason}; цель build/{app_name} уже сменилась на другой объект, "
            f"обратный обмен не выполнялся; спорное содержимое сохранено: {stage_dir}/{app_name}"
        )

    rc_rb = ren(stage_fd, app_b, build_fd, app_b, RENAME_SWAP)
    if rc_rb != 0:
        rb_err = os.strerror(ctypes.get_errno())
        fail_preserve(
            f"{reason}; обратный обмен не удался ({rb_err}); "
            f"спорное содержимое сохранено: {stage_dir}/{app_name}"
        )

    try:
        st_after_rb = os.lstat(app_name, dir_fd=stage_fd)
    except OSError as exc:
        fail_preserve(
            f"{reason}; обратный обмен выполнен, но не удалось подтвердить возврат кандидата "
            f"({exc.strerror}); содержимое сохранено: {stage_dir}/{app_name}"
        )
    if (st_after_rb.st_dev, st_after_rb.st_ino) != cand_key:
        fail_preserve(
            f"{reason}; после обратного обмена в {stage_dir}/{app_name} оказался "
            f"неожиданный объект; содержимое сохранено: {stage_dir}/{app_name}"
        )

    fail_safe(f"{reason}; обратный обмен подтверждён, прежний объект возвращён в build/{app_name}")
finally:
    if stage_fd >= 0:
        os.close(stage_fd)
    if locked:
        try:
            fcntl.flock(build_fd, fcntl.LOCK_UN)
        except OSError:
            pass
    os.close(build_fd)
' "$STAGE_TMP" "Charoite.app" "$STAGE_KEY"
}

PRESERVE_STAGE_TMP=1
pub_rc=0
publish_bundle || pub_rc=$?
if [ "$pub_rc" -eq 0 ]; then
    PRESERVE_STAGE_TMP=0
elif [ "$pub_rc" -eq 2 ]; then
    PRESERVE_STAGE_TMP=0
    exit 1
else
    exit 1
fi
echo "готово: $APP"
