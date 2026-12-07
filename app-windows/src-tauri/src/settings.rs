//! Persistent shell paths (`shell.json`), portable bundle auto-detection,
//! and atomic `config/config.yaml` settings editor (local Ollama vs OpenAI-compatible cloud).

use serde::{Deserialize, Serialize};
use serde_yaml_ng::{Mapping, Value};
use std::fs;
use std::io::{self, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::Mutex;
use tempfile::NamedTempFile;

#[cfg(windows)]
use std::os::windows::process::CommandExt;
#[cfg(windows)]
use std::time::Duration;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

/// Serializes read-modify-write updates to `shell.json`, `config/config.yaml`,
/// and `llm_key` across concurrent Tauri `spawn_blocking` tasks.
static CONFIG_IO_LOCK: Mutex<()> = Mutex::new(());

const FORBIDDEN_KEY_EXTS: &[&str] = &[
    "py", "ps1", "bat", "cmd", "sh", "exe", "dll", "yaml", "yml", "json", "rs", "js", "html",
    "toml", "lock", "md", "txt", "log",
];

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct RuntimePaths {
    pub python_exe: String,
    pub code_root: String,
    pub data_root: String,
}

impl Default for RuntimePaths {
    fn default() -> Self {
        let data_root = default_data_root();
        let exe_dir = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(Path::to_path_buf));
        Self::resolve_defaults(data_root, exe_dir.as_deref())
    }
}

impl RuntimePaths {
    /// Load persisted `shell.json` from the default data root, falling back to
    /// portable bundle auto-detection next to the executable or env vars.
    pub fn load_or_default() -> Self {
        let default_root = default_data_root();
        let shell_cfg = shell_config_path(&default_root);
        let exe_dir = std::env::current_exe()
            .ok()
            .and_then(|p| p.parent().map(Path::to_path_buf));
        let fallback = Self::resolve_defaults(default_root, exe_dir.as_deref());

        let Ok(raw) = fs::read_to_string(&shell_cfg) else {
            return fallback;
        };
        let Ok(mut saved) = serde_json::from_str::<RuntimePaths>(&raw) else {
            return fallback;
        };
        if saved.data_root.trim().is_empty() {
            saved.data_root = fallback.data_root.clone();
        }
        // If a portable bundle exists next to the binary and saved paths are broken,
        // prefer the working bundled paths so moving the portable folder still works.
        if !Path::new(&saved.code_root).join("src").join("daemon.py").is_file()
            && Path::new(&fallback.code_root)
                .join("src")
                .join("daemon.py")
                .is_file()
        {
            saved.code_root = fallback.code_root;
        }
        if !Path::new(&saved.python_exe).is_file() && Path::new(&fallback.python_exe).is_file() {
            saved.python_exe = fallback.python_exe;
        }
        saved
    }

    pub fn resolve_defaults(data_root: PathBuf, exe_dir: Option<&Path>) -> Self {
        let bundled = exe_dir.and_then(detect_portable_bundle);

        let code_root = std::env::var("CHAROITE_CODE_ROOT")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .or_else(|| {
                bundled
                    .as_ref()
                    .map(|(_, c)| c.to_string_lossy().into_owned())
            })
            .unwrap_or_else(|| {
                std::env::current_dir()
                    .map(|p| p.to_string_lossy().into_owned())
                    .unwrap_or_else(|_| ".".to_string())
            });

        let python_exe = std::env::var("CHAROITE_PYTHON")
            .ok()
            .filter(|v| !v.trim().is_empty())
            .or_else(|| {
                bundled
                    .as_ref()
                    .map(|(p, _)| p.to_string_lossy().into_owned())
            })
            .unwrap_or_else(|| {
                if cfg!(windows) {
                    "python.exe".to_string()
                } else {
                    "python3".to_string()
                }
            });

        Self {
            python_exe,
            code_root,
            data_root: data_root.to_string_lossy().into_owned(),
        }
    }

    pub fn save_to_disk(&self) -> io::Result<PathBuf> {
        let _guard = CONFIG_IO_LOCK.lock().unwrap_or_else(|e| e.into_inner());
        let cfg_path = shell_config_path(&default_data_root());
        let payload = serde_json::to_vec_pretty(self)
            .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
        write_atomic(&cfg_path, &payload)?;
        Ok(cfg_path)
    }
}

/// Detect a portable Windows/cross-platform pilot bundle layout adjacent to the binary:
/// `<exe_dir>/python/python.exe` (or `python/bin/python3`) and `<exe_dir>/code/src/daemon.py`.
pub fn detect_portable_bundle(exe_dir: &Path) -> Option<(PathBuf, PathBuf)> {
    for base in [Some(exe_dir), exe_dir.parent()].into_iter().flatten() {
        let code = base.join("code");
        if !code.join("src").join("daemon.py").is_file() {
            continue;
        }
        let py_win = base.join("python").join("python.exe");
        if py_win.is_file() {
            return Some((py_win, code));
        }
        let py_unix = base.join("python").join("bin").join("python3");
        if py_unix.is_file() {
            return Some((py_unix, code));
        }
    }
    None
}

pub fn default_data_root() -> PathBuf {
    if let Ok(root) = std::env::var("CHAROITE_ROOT") {
        if !root.trim().is_empty() {
            return PathBuf::from(root);
        }
    }
    if cfg!(windows) {
        if let Ok(local) = std::env::var("LOCALAPPDATA") {
            return PathBuf::from(local).join("Charoite");
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        return PathBuf::from(home).join(".charoite");
    }
    PathBuf::from("charoite-data")
}

pub fn shell_config_path(root: &Path) -> PathBuf {
    root.join("shell.json")
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppSettings {
    /// `"ollama"` or `"cloud"` (OpenAI-compatible gateway; live chat is sent unmasked).
    pub llm_mode: String,
    pub ollama_url: String,
    pub ollama_model: String,
    pub cloud_base_url: String,
    pub cloud_model: String,
    pub cloud_key_file: String,
    pub cloud_key_present: bool,
    pub cloud_fallback_local: bool,
    pub user_name: String,
    pub graph_dir: String,
    pub language: String,
    pub config_path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppSettingsUpdate {
    pub llm_mode: String,
    pub ollama_url: String,
    pub ollama_model: String,
    pub cloud_base_url: String,
    pub cloud_model: String,
    pub cloud_key_file: String,
    /// Optional new API key: written ONLY to a validated `cloud_key_file`, never into `config.yaml`.
    #[serde(default)]
    pub cloud_api_key: Option<String>,
    pub cloud_fallback_local: bool,
    pub user_name: String,
    pub graph_dir: String,
    pub language: String,
}

pub fn config_yaml_path(data_root: &Path) -> PathBuf {
    data_root.join("config").join("config.yaml")
}

pub fn default_cloud_key_path(data_root: &Path) -> PathBuf {
    data_root.join("llm_key")
}

/// Strictly follows `src/config_loader.py` contract:
/// - If `config/config.yaml` exists, it MUST parse cleanly as a YAML mapping;
///   corrupted/unreadable user config returns `Err` instead of silently falling
///   back to `config.example.yaml` (prevents overwriting user settings).
/// - Only when `config/config.yaml` does not exist (`NotFound`) do we seed from
///   `config/config.example.yaml` (or a minimal valid skeleton with `sufler.role`).
fn read_yaml_root(data_root: &Path, code_root: &Path) -> io::Result<Value> {
    let primary = config_yaml_path(data_root);
    match fs::read_to_string(&primary) {
        Ok(raw) => {
            let val = serde_yaml_ng::from_str::<Value>(&raw).map_err(|e| {
                io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!("Broken YAML in {}: {e}", primary.display()),
                )
            })?;
            if !val.is_mapping() {
                return Err(io::Error::new(
                    io::ErrorKind::InvalidData,
                    format!("{} must contain a YAML mapping", primary.display()),
                ));
            }
            return Ok(val);
        }
        Err(e) if e.kind() == io::ErrorKind::NotFound => {}
        Err(e) => return Err(e),
    }

    let fallback = code_root.join("config").join("config.example.yaml");
    if let Ok(raw) = fs::read_to_string(&fallback) {
        if let Ok(val) = serde_yaml_ng::from_str::<Value>(&raw) {
            if val.is_mapping() {
                return Ok(val);
            }
        }
    }

    // Minimal valid fallback matching src/daemon.py and src/llm.py required keys.
    let mut root = Mapping::new();
    let mut audio = Mapping::new();
    audio.insert(
        Value::String("samplerate".to_string()),
        Value::Number(16000.into()),
    );
    root.insert(Value::String("audio".to_string()), Value::Mapping(audio));

    let mut stt = Mapping::new();
    set_str(&mut stt, "backend", "gigaam");
    set_str(&mut stt, "language", "ru");
    root.insert(Value::String("stt".to_string()), Value::Mapping(stt));

    let mut llm = Mapping::new();
    set_str(&mut llm, "base_url", "http://localhost:11434");
    set_str(&mut llm, "model", "qwen3.5:4b");
    set_str(&mut llm, "small_model", "qwen3.5:4b");
    set_str(&mut llm, "fallback_model", "qwen3.5:4b");
    root.insert(Value::String("llm".to_string()), Value::Mapping(llm));

    let mut sufler = Mapping::new();
    set_str(
        &mut sufler,
        "role",
        "Ты — суфлёр на рабочей встрече. Помогаешь пользователю по живой стенограмме.",
    );
    set_str(&mut sufler, "language", "ru");
    root.insert(Value::String("sufler".to_string()), Value::Mapping(sufler));

    let mut log = Mapping::new();
    set_str(&mut log, "transcripts_dir", "transcripts");
    set_str(&mut log, "recordings_dir", "recordings");
    root.insert(Value::String("log".to_string()), Value::Mapping(log));
    Ok(Value::Mapping(root))
}

fn yaml_str<'a>(map: &'a Mapping, key: &str) -> Option<&'a str> {
    map.get(Value::String(key.to_string()))
        .and_then(Value::as_str)
}

fn yaml_bool(map: &Mapping, key: &str) -> Option<bool> {
    map.get(Value::String(key.to_string()))
        .and_then(Value::as_bool)
}

fn get_submap<'a>(root: &'a Value, key: &str) -> Option<&'a Mapping> {
    root.as_mapping()
        .and_then(|m| m.get(Value::String(key.to_string())))
        .and_then(Value::as_mapping)
}

fn ensure_submap<'a>(root: &'a mut Mapping, key: &str) -> &'a mut Mapping {
    let k = Value::String(key.to_string());
    if !root.get(&k).map(Value::is_mapping).unwrap_or(false) {
        root.insert(k.clone(), Value::Mapping(Mapping::new()));
    }
    root.get_mut(&k)
        .and_then(Value::as_mapping_mut)
        .expect("inserted mapping")
}

fn set_str(map: &mut Mapping, key: &str, val: &str) {
    map.insert(
        Value::String(key.to_string()),
        Value::String(val.to_string()),
    );
}

fn set_bool(map: &mut Mapping, key: &str, val: bool) {
    map.insert(Value::String(key.to_string()), Value::Bool(val));
}

pub fn load_config_settings(data_root: &Path, code_root: &Path) -> io::Result<AppSettings> {
    let root = read_yaml_root(data_root, code_root)?;
    let llm = get_submap(&root, "llm");
    let sufler = get_submap(&root, "sufler");

    let engine = llm
        .and_then(|m| yaml_str(m, "engine"))
        .unwrap_or("ollama")
        .trim()
        .to_ascii_lowercase();
    let sufler_cloud = sufler
        .and_then(|m| yaml_bool(m, "cloud_engine"))
        .unwrap_or(false);
    let llm_mode = if engine == "cloud" && sufler_cloud {
        "cloud".to_string()
    } else {
        "ollama".to_string()
    };

    let ollama_url = llm
        .and_then(|m| yaml_str(m, "base_url"))
        .unwrap_or("http://localhost:11434")
        .to_string();
    let ollama_model = llm
        .and_then(|m| yaml_str(m, "model"))
        .unwrap_or("qwen3.5:4b")
        .to_string();
    let cloud_base_url = llm
        .and_then(|m| yaml_str(m, "cloud_base_url"))
        .unwrap_or("")
        .to_string();
    let cloud_model = llm
        .and_then(|m| yaml_str(m, "cloud_model"))
        .unwrap_or("")
        .to_string();
    let cloud_key_file = llm
        .and_then(|m| yaml_str(m, "cloud_key_file"))
        .filter(|s| !s.trim().is_empty())
        .map(ToString::to_string)
        .unwrap_or_else(|| {
            default_cloud_key_path(data_root)
                .to_string_lossy()
                .into_owned()
        });
    let resolved_key = resolve_key_candidate(data_root, &cloud_key_file);
    let cloud_key_present = key_file_non_empty(&resolved_key);
    let cloud_fallback_local = llm
        .and_then(|m| yaml_bool(m, "cloud_fallback_local"))
        .unwrap_or(true);

    let user_name = sufler
        .and_then(|m| yaml_str(m, "user_name"))
        .unwrap_or("")
        .to_string();
    let graph_dir = sufler
        .and_then(|m| yaml_str(m, "graph_dir"))
        .unwrap_or("")
        .to_string();
    let language = sufler
        .and_then(|m| yaml_str(m, "language"))
        .unwrap_or("ru")
        .to_string();

    Ok(AppSettings {
        llm_mode,
        ollama_url,
        ollama_model,
        cloud_base_url,
        cloud_model,
        cloud_key_file,
        cloud_key_present,
        cloud_fallback_local,
        user_name,
        graph_dir,
        language,
        config_path: config_yaml_path(data_root).to_string_lossy().into_owned(),
    })
}

pub fn save_config_settings(
    data_root: &Path,
    code_root: &Path,
    upd: &AppSettingsUpdate,
) -> io::Result<AppSettings> {
    let _guard = CONFIG_IO_LOCK.lock().unwrap_or_else(|e| e.into_inner());

    let mode = upd.llm_mode.trim();
    if mode != "ollama" && mode != "cloud" {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "llm_mode must be 'ollama' or 'cloud'",
        ));
    }
    let lang = upd.language.trim();
    if lang != "ru" && lang != "en" {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "language must be 'ru' or 'en'",
        ));
    }

    let key_file_raw = if upd.cloud_key_file.trim().is_empty() {
        default_cloud_key_path(data_root)
            .to_string_lossy()
            .into_owned()
    } else {
        upd.cloud_key_file.trim().to_string()
    };

    // Always validate cloud_key_file target before writing secrets (prevents arbitrary file write).
    let validated_key_path = validate_secret_key_path(data_root, &key_file_raw)?;

    let mut root_val = read_yaml_root(data_root, code_root)?;
    let root_map = root_val
        .as_mapping_mut()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "config root must be mapping"))?;

    if let Some(ref secret) = upd.cloud_api_key {
        let trimmed = secret.trim();
        if !trimmed.is_empty() {
            write_secret_file(&validated_key_path, trimmed)?;
        }
    }

    let prev_model = get_submap(&Value::Mapping(root_map.clone()), "llm")
        .and_then(|m| yaml_str(m, "model"))
        .map(ToString::to_string);
    let new_model = upd.ollama_model.trim();

    {
        let llm = ensure_submap(root_map, "llm");
        set_str(llm, "engine", mode);
        if !upd.ollama_url.trim().is_empty() {
            set_str(llm, "base_url", upd.ollama_url.trim());
        }
        if !new_model.is_empty() {
            set_str(llm, "model", new_model);
            sync_companion_model(llm, "small_model", prev_model.as_deref(), new_model);
            sync_companion_model(llm, "fallback_model", prev_model.as_deref(), new_model);
        }
        set_str(llm, "cloud_base_url", upd.cloud_base_url.trim());
        set_str(llm, "cloud_model", upd.cloud_model.trim());
        set_str(
            llm,
            "cloud_key_file",
            &validated_key_path.to_string_lossy(),
        );
        set_bool(llm, "cloud_fallback_local", upd.cloud_fallback_local);
    }

    {
        let sufler = ensure_submap(root_map, "sufler");
        // Two-key cloud gate: both llm.engine == "cloud" and sufler.cloud_engine == true.
        let is_cloud = mode == "cloud";
        set_bool(sufler, "cloud_engine", is_cloud);
        if is_cloud {
            // LocalLoopbackAuthority in src/daemon.py refuses live_feed with cloud LLM.
            set_bool(sufler, "live_feed", false);
        } else {
            // Advertised offline Ollama mode must also disable independent cloud gates.
            set_bool(sufler, "cloud_live", false);
            set_bool(sufler, "cloud_hints", false);
            set_bool(sufler, "cloud_enrich", false);
        }
        if !new_model.is_empty() {
            sync_companion_model(sufler, "think_model", prev_model.as_deref(), new_model);
            sync_companion_model(sufler, "markup_model", prev_model.as_deref(), new_model);
        }
        set_str(sufler, "user_name", upd.user_name.trim());
        set_str(sufler, "graph_dir", upd.graph_dir.trim());
        set_str(sufler, "language", lang);
    }

    let rendered = serde_yaml_ng::to_string(&root_val)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    let target = config_yaml_path(data_root);
    write_atomic(&target, rendered.as_bytes())?;
    load_config_settings(data_root, code_root)
}

/// Update companion model slots (`small_model`, `fallback_model`, `think_model`,
/// `markup_model`) when they were missing or previously mirrored `llm.model`.
fn sync_companion_model(map: &mut Mapping, key: &str, prev_main: Option<&str>, new_main: &str) {
    let cur = yaml_str(map, key);
    if cur.is_none() || cur == prev_main {
        set_str(map, key, new_main);
    }
}

fn resolve_key_candidate(data_root: &Path, raw: &str) -> PathBuf {
    let expanded = expand_tilde(raw);
    if expanded.is_absolute() {
        expanded
    } else {
        data_root.join(expanded)
    }
}

/// Gate for `cloud_key_file`: prevents arbitrary file overwrite via Tauri IPC.
/// Only allows regular non-code files inside `data_root` or `~/.config/charoite`.
pub fn validate_secret_key_path(data_root: &Path, raw: &str) -> io::Result<PathBuf> {
    if raw.contains('\0') || raw.contains('\n') || raw.contains('\r') {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "Invalid characters in cloud_key_file",
        ));
    }
    let candidate = resolve_key_candidate(data_root, raw);
    if candidate
        .components()
        .any(|c| matches!(c, Component::ParentDir))
    {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "cloud_key_file must not contain '..' segments",
        ));
    }
    let file_name = candidate
        .file_name()
        .and_then(|n| n.to_str())
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::InvalidInput,
                "cloud_key_file must point to a file",
            )
        })?;
    let lower_name = file_name.to_ascii_lowercase();
    if lower_name == "config.yaml" || lower_name == "shell.json" {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "cloud_key_file cannot overwrite config.yaml or shell.json",
        ));
    }
    if let Some(ext) = candidate.extension().and_then(|e| e.to_str()) {
        if FORBIDDEN_KEY_EXTS.contains(&ext.to_ascii_lowercase().as_str()) {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                format!("cloud_key_file extension '.{ext}' is not allowed"),
            ));
        }
    }

    if let Ok(meta) = fs::symlink_metadata(&candidate) {
        if meta.file_type().is_symlink() || meta.is_dir() {
            return Err(io::Error::new(
                io::ErrorKind::PermissionDenied,
                "cloud_key_file cannot be a symlink or directory",
            ));
        }
    }

    // Ensure trusted roots exist for canonical comparison.
    fs::create_dir_all(data_root)?;
    let mut allowed_roots = vec![fs::canonicalize(data_root)?];
    if let Some(home) = user_home_dir() {
        let cfg_charoite = home.join(".config").join("charoite");
        if let Ok(c) = fs::canonicalize(&cfg_charoite) {
            allowed_roots.push(c);
        } else if candidate.starts_with(&cfg_charoite) {
            fs::create_dir_all(&cfg_charoite)?;
            if let Ok(c) = fs::canonicalize(&cfg_charoite) {
                allowed_roots.push(c);
            }
        }
    }

    let parent = candidate.parent().ok_or_else(|| {
        io::Error::new(
            io::ErrorKind::PermissionDenied,
            "cloud_key_file must have a parent directory",
        )
    })?;
    // Walk up to the nearest existing ancestor and verify it is inside an allowed root.
    let mut ancestor = parent;
    let mut suffix = Vec::new();
    while !ancestor.exists() {
        if let Some(name) = ancestor.file_name() {
            suffix.push(name.to_os_string());
        }
        ancestor = ancestor.parent().ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::PermissionDenied,
                "cloud_key_file parent is outside allowed directories",
            )
        })?;
    }
    let canon_ancestor = fs::canonicalize(ancestor)?;
    if !allowed_roots
        .iter()
        .any(|root| canon_ancestor.starts_with(root))
    {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "cloud_key_file must stay inside data_root or ~/.config/charoite",
        ));
    }

    let mut rebuilt = canon_ancestor;
    for seg in suffix.into_iter().rev() {
        rebuilt.push(seg);
    }
    rebuilt.push(file_name);
    Ok(rebuilt)
}

pub fn expand_tilde(raw: &str) -> PathBuf {
    let trimmed = raw.trim();
    if let Some(rest) = trimmed
        .strip_prefix("~/")
        .or_else(|| trimmed.strip_prefix("~\\"))
    {
        if let Some(home) = user_home_dir() {
            return home.join(rest);
        }
    }
    PathBuf::from(trimmed)
}

fn user_home_dir() -> Option<PathBuf> {
    if cfg!(windows) {
        std::env::var("USERPROFILE")
            .ok()
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
    } else {
        std::env::var("HOME")
            .ok()
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
    }
}

fn key_file_non_empty(path: &Path) -> bool {
    fs::read_to_string(path)
        .map(|s| !s.trim().is_empty())
        .unwrap_or(false)
}

fn write_secret_file(path: &Path, secret: &str) -> io::Result<()> {
    let parent = path.parent().ok_or_else(|| {
        io::Error::new(io::ErrorKind::InvalidInput, "secret path has no parent")
    })?;
    fs::create_dir_all(parent)?;
    let mut tmp = NamedTempFile::new_in(parent)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        tmp.as_file()
            .set_permissions(fs::Permissions::from_mode(0o600))?;
    }
    #[cfg(windows)]
    {
        restrict_windows_acl(tmp.path())?;
    }
    tmp.write_all(secret.as_bytes())?;
    tmp.write_all(b"\n")?;
    tmp.flush()?;
    persist_atomic(tmp, path)?;
    Ok(())
}

#[cfg(windows)]
fn restrict_windows_acl(path: &Path) -> io::Result<()> {
    let user = std::env::var("USERNAME")
        .ok()
        .filter(|v| !v.trim().is_empty())
        .ok_or_else(|| {
            io::Error::new(
                io::ErrorKind::PermissionDenied,
                "USERNAME is unset; cannot restrict key file ACL",
            )
        })?;
    let principal = match std::env::var("USERDOMAIN") {
        Ok(dom) if !dom.trim().is_empty() => format!("{dom}\\{user}"),
        _ => user,
    };
    let grant = format!("{principal}:(R,W)");
    let mut cmd = std::process::Command::new("icacls");
    cmd.arg(path)
        .args(["/inheritance:r", "/grant:r", &grant])
        .creation_flags(CREATE_NO_WINDOW);
    let out = cmd.output()?;
    if !out.status.success() {
        let stderr = String::from_utf8_lossy(&out.stderr);
        let stdout = String::from_utf8_lossy(&out.stdout);
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            format!("icacls failed: {} {}", stderr.trim(), stdout.trim()),
        ));
    }
    Ok(())
}

pub fn write_atomic(path: &Path, payload: &[u8]) -> io::Result<()> {
    let parent = path.parent().ok_or_else(|| {
        io::Error::new(io::ErrorKind::InvalidInput, "target path has no parent")
    })?;
    fs::create_dir_all(parent)?;
    let mut tmp = NamedTempFile::new_in(parent)?;
    tmp.write_all(payload)?;
    tmp.flush()?;
    persist_atomic(tmp, path)
}

fn persist_atomic(tmp: NamedTempFile, target: &Path) -> io::Result<()> {
    #[cfg(windows)]
    {
        let mut current = tmp;
        for attempt in 0..8 {
            match current.persist(target) {
                Ok(_) => return Ok(()),
                Err(pe) if attempt < 7 => {
                    current = pe.file;
                    std::thread::sleep(Duration::from_millis(20));
                }
                Err(pe) => return Err(pe.error),
            }
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        tmp.persist(target).map(|_| ()).map_err(|pe| pe.error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_portable_bundle_next_to_exe() {
        let tmp = tempfile::tempdir().unwrap();
        let py_dir = tmp.path().join("python");
        let code_src = tmp.path().join("code").join("src");
        fs::create_dir_all(&py_dir).unwrap();
        fs::create_dir_all(&code_src).unwrap();
        fs::write(py_dir.join("python.exe"), b"").unwrap();
        fs::write(code_src.join("daemon.py"), b"# daemon").unwrap();

        let detected = detect_portable_bundle(tmp.path()).expect("bundle must be detected");
        assert_eq!(detected.0, py_dir.join("python.exe"));
        assert_eq!(detected.1, tmp.path().join("code"));
    }

    #[test]
    fn saves_cloud_two_key_gate_and_syncs_ollama_companion_models() {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("data");
        let code = tmp.path().join("code");
        fs::create_dir_all(data.join("config")).unwrap();
        fs::write(
            data.join("config").join("config.yaml"),
            "audio:\n  samplerate: 16000\nstt:\n  backend: gigaam\nllm:\n  model: qwen3.5:4b\n  small_model: qwen3.5:4b\n  fallback_model: qwen3.5:4b\nsufler:\n  think_model: qwen3.5:4b\n  markup_model: qwen3.5:4b\n  role: helper\n",
        )
        .unwrap();

        let key_path = data.join("llm_key");
        let saved = save_config_settings(
            &data,
            &code,
            &AppSettingsUpdate {
                llm_mode: "cloud".to_string(),
                ollama_url: "http://localhost:11434".to_string(),
                ollama_model: "qwen2.5:7b".to_string(),
                cloud_base_url: "https://api.example.com/v1".to_string(),
                cloud_model: "deepseek-chat".to_string(),
                cloud_key_file: key_path.to_string_lossy().into_owned(),
                cloud_api_key: Some("sk-secret-test-value".to_string()),
                cloud_fallback_local: true,
                user_name: "Tester".to_string(),
                graph_dir: data.join("graph").to_string_lossy().into_owned(),
                language: "ru".to_string(),
            },
        )
        .unwrap();

        assert_eq!(saved.llm_mode, "cloud");
        assert!(saved.cloud_key_present);
        assert_eq!(saved.user_name, "Tester");

        let yaml_text = fs::read_to_string(config_yaml_path(&data)).unwrap();
        assert!(!yaml_text.contains("sk-secret-test-value"));
        assert!(yaml_text.contains("samplerate: 16000"));
        assert!(yaml_text.contains("backend: gigaam"));
        assert!(yaml_text.contains("cloud_engine: true"));
        assert!(yaml_text.contains("live_feed: false"));
        assert!(yaml_text.contains("engine: cloud"));
        assert!(yaml_text.contains("small_model: qwen2.5:7b"));
        assert!(yaml_text.contains("think_model: qwen2.5:7b"));
        assert!(yaml_text.contains("markup_model: qwen2.5:7b"));
        assert_eq!(
            fs::read_to_string(&key_path).unwrap().trim(),
            "sk-secret-test-value"
        );
    }

    #[test]
    fn refuses_arbitrary_cloud_key_file_paths() {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("data");
        let outside = tmp.path().join("outside_key");
        fs::create_dir_all(&data).unwrap();

        assert!(validate_secret_key_path(&data, &outside.to_string_lossy()).is_err());
        assert!(validate_secret_key_path(&data, "../escape").is_err());
        assert!(validate_secret_key_path(&data, "config/config.yaml").is_err());
        assert!(validate_secret_key_path(&data, "evil.py").is_err());
        assert!(validate_secret_key_path(&data, "transcripts/llm_key.txt").is_err());
        assert!(validate_secret_key_path(&data, "llm_key.md").is_err());
        assert!(validate_secret_key_path(&data, "llm_key").is_ok());
    }

    #[test]
    fn broken_config_yaml_is_never_silently_overwritten() {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("data");
        let code = tmp.path().join("code");
        fs::create_dir_all(data.join("config")).unwrap();
        let broken = "llm: [unterminated\n";
        fs::write(config_yaml_path(&data), broken).unwrap();

        assert!(load_config_settings(&data, &code).is_err());
        let res = save_config_settings(
            &data,
            &code,
            &AppSettingsUpdate {
                llm_mode: "ollama".to_string(),
                ollama_url: "http://localhost:11434".to_string(),
                ollama_model: "qwen3.5:4b".to_string(),
                cloud_base_url: String::new(),
                cloud_model: String::new(),
                cloud_key_file: String::new(),
                cloud_api_key: None,
                cloud_fallback_local: true,
                user_name: String::new(),
                graph_dir: String::new(),
                language: "ru".to_string(),
            },
        );
        assert!(res.is_err());
        assert_eq!(
            fs::read_to_string(config_yaml_path(&data)).unwrap(),
            broken,
            "broken user config must stay intact"
        );
    }
}
