//! Persistent shell paths (`shell.json`), portable bundle auto-detection,
//! and atomic `config/config.yaml` settings editor (Ollama vs cloud behind PII mask).

use serde::{Deserialize, Serialize};
use serde_yaml_ng::{Mapping, Value};
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
#[cfg(windows)]
use std::time::Duration;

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
    /// `"ollama"` or `"cloud"` (behind PII mask).
    pub llm_mode: String,
    pub ollama_url: String,
    pub ollama_model: String,
    pub cloud_base_url: String,
    pub cloud_model: String,
    pub cloud_key_file: String,
    pub cloud_key_present: bool,
    pub cloud_fallback_local: bool,
    pub cloud_mask: bool,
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
    /// Optional new API key: written ONLY to `cloud_key_file`, never into `config.yaml`.
    #[serde(default)]
    pub cloud_api_key: Option<String>,
    pub cloud_fallback_local: bool,
    pub cloud_mask: bool,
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

fn read_yaml_root(data_root: &Path, code_root: &Path) -> Value {
    let primary = config_yaml_path(data_root);
    let fallback = code_root.join("config").join("config.example.yaml");
    for candidate in [&primary, &fallback] {
        if let Ok(raw) = fs::read_to_string(candidate) {
            if let Ok(val) = serde_yaml_ng::from_str::<Value>(&raw) {
                if val.is_mapping() {
                    return val;
                }
            }
        }
    }
    Value::Mapping(Mapping::new())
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

pub fn load_config_settings(data_root: &Path, code_root: &Path) -> AppSettings {
    let root = read_yaml_root(data_root, code_root);
    let llm = get_submap(&root, "llm");
    let sufler = get_submap(&root, "sufler");

    let engine = llm
        .and_then(|m| yaml_str(m, "engine"))
        .unwrap_or("ollama")
        .trim();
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
        .unwrap_or_else(|| default_cloud_key_path(data_root).to_string_lossy().into_owned());
    let cloud_key_present = key_file_non_empty(&expand_tilde(&cloud_key_file));
    let cloud_fallback_local = llm
        .and_then(|m| yaml_bool(m, "cloud_fallback_local"))
        .unwrap_or(true);

    let cloud_mask = sufler
        .and_then(|m| yaml_bool(m, "cloud_mask"))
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

    AppSettings {
        llm_mode,
        ollama_url,
        ollama_model,
        cloud_base_url,
        cloud_model,
        cloud_key_file,
        cloud_key_present,
        cloud_fallback_local,
        cloud_mask,
        user_name,
        graph_dir,
        language,
        config_path: config_yaml_path(data_root).to_string_lossy().into_owned(),
    }
}

pub fn save_config_settings(
    data_root: &Path,
    code_root: &Path,
    upd: &AppSettingsUpdate,
) -> io::Result<AppSettings> {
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

    let key_file_str = if upd.cloud_key_file.trim().is_empty() {
        default_cloud_key_path(data_root)
            .to_string_lossy()
            .into_owned()
    } else {
        upd.cloud_key_file.trim().to_string()
    };

    if let Some(ref secret) = upd.cloud_api_key {
        let trimmed = secret.trim();
        if !trimmed.is_empty() {
            let key_path = expand_tilde(&key_file_str);
            write_secret_file(&key_path, trimmed)?;
        }
    }

    let mut root_val = read_yaml_root(data_root, code_root);
    let root_map = match root_val.as_mapping_mut() {
        Some(m) => m,
        None => {
            root_val = Value::Mapping(Mapping::new());
            root_val.as_mapping_mut().expect("mapping")
        }
    };

    {
        let llm = ensure_submap(root_map, "llm");
        set_str(llm, "engine", mode);
        if !upd.ollama_url.trim().is_empty() {
            set_str(llm, "base_url", upd.ollama_url.trim());
        }
        if !upd.ollama_model.trim().is_empty() {
            let model = upd.ollama_model.trim();
            set_str(llm, "model", model);
            if !llm.contains_key(Value::String("small_model".to_string())) {
                set_str(llm, "small_model", model);
            }
            if !llm.contains_key(Value::String("fallback_model".to_string())) {
                set_str(llm, "fallback_model", model);
            }
        }
        set_str(llm, "cloud_base_url", upd.cloud_base_url.trim());
        set_str(llm, "cloud_model", upd.cloud_model.trim());
        set_str(llm, "cloud_key_file", &key_file_str);
        set_bool(llm, "cloud_fallback_local", upd.cloud_fallback_local);
    }

    {
        let sufler = ensure_submap(root_map, "sufler");
        // Two-key cloud gate: both llm.engine == "cloud" and sufler.cloud_engine == true.
        set_bool(sufler, "cloud_engine", mode == "cloud");
        set_bool(sufler, "cloud_mask", upd.cloud_mask);
        if !sufler.contains_key(Value::String("cloud_mask_level".to_string())) {
            set_str(sufler, "cloud_mask_level", "basic");
        }
        set_str(sufler, "user_name", upd.user_name.trim());
        set_str(sufler, "graph_dir", upd.graph_dir.trim());
        set_str(sufler, "language", lang);
    }

    let rendered = serde_yaml_ng::to_string(&root_val)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    let target = config_yaml_path(data_root);
    write_atomic(&target, rendered.as_bytes())?;
    Ok(load_config_settings(data_root, code_root))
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
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
    {
        let mut f = File::create(&tmp)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            f.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        f.write_all(secret.as_bytes())?;
        f.write_all(b"\n")?;
        f.flush()?;
    }
    rename_atomic(&tmp, path)
}

pub fn write_atomic(path: &Path, payload: &[u8]) -> io::Result<()> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)?;
    }
    let tmp = path.with_extension(format!("tmp.{}", std::process::id()));
    {
        let mut f = File::create(&tmp)?;
        f.write_all(payload)?;
        f.flush()?;
    }
    rename_atomic(&tmp, path)
}

fn rename_atomic(tmp: &Path, target: &Path) -> io::Result<()> {
    #[cfg(windows)]
    {
        for attempt in 0..8 {
            match fs::rename(tmp, target) {
                Ok(()) => return Ok(()),
                Err(_) if attempt < 7 => std::thread::sleep(Duration::from_millis(20)),
                Err(e) => {
                    let _ = fs::remove_file(tmp);
                    return Err(e);
                }
            }
        }
        Ok(())
    }
    #[cfg(not(windows))]
    {
        if let Err(e) = fs::rename(tmp, target) {
            let _ = fs::remove_file(tmp);
            return Err(e);
        }
        Ok(())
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
    fn saves_cloud_two_key_gate_and_keeps_api_key_out_of_config_yaml() {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("data");
        let code = tmp.path().join("code");
        fs::create_dir_all(data.join("config")).unwrap();
        fs::write(
            data.join("config").join("config.yaml"),
            "audio:\n  samplerate: 16000\nstt:\n  backend: gigaam\n",
        )
        .unwrap();

        let key_path = data.join("llm_key");
        let saved = save_config_settings(
            &data,
            &code,
            &AppSettingsUpdate {
                llm_mode: "cloud".to_string(),
                ollama_url: "http://localhost:11434".to_string(),
                ollama_model: "qwen3.5:4b".to_string(),
                cloud_base_url: "https://api.example.com/v1".to_string(),
                cloud_model: "deepseek-chat".to_string(),
                cloud_key_file: key_path.to_string_lossy().into_owned(),
                cloud_api_key: Some("sk-secret-test-value".to_string()),
                cloud_fallback_local: true,
                cloud_mask: true,
                user_name: "Tester".to_string(),
                graph_dir: data.join("graph").to_string_lossy().into_owned(),
                language: "ru".to_string(),
            },
        )
        .unwrap();

        assert_eq!(saved.llm_mode, "cloud");
        assert!(saved.cloud_key_present);
        assert!(saved.cloud_mask);
        assert_eq!(saved.user_name, "Tester");

        let yaml_text = fs::read_to_string(config_yaml_path(&data)).unwrap();
        assert!(
            !yaml_text.contains("sk-secret-test-value"),
            "API key must NEVER be written into config.yaml"
        );
        assert!(yaml_text.contains("samplerate: 16000"));
        assert!(yaml_text.contains("backend: gigaam"));
        assert!(yaml_text.contains("cloud_engine: true"));
        assert!(yaml_text.contains("engine: cloud"));
        assert_eq!(
            fs::read_to_string(&key_path).unwrap().trim(),
            "sk-secret-test-value"
        );

        // Switching back to ollama clears sufler.cloud_engine.
        let back = save_config_settings(
            &data,
            &code,
            &AppSettingsUpdate {
                llm_mode: "ollama".to_string(),
                ollama_url: "http://localhost:11434".to_string(),
                ollama_model: "qwen3.5:4b".to_string(),
                cloud_base_url: "https://api.example.com/v1".to_string(),
                cloud_model: "deepseek-chat".to_string(),
                cloud_key_file: key_path.to_string_lossy().into_owned(),
                cloud_api_key: None,
                cloud_fallback_local: true,
                cloud_mask: true,
                user_name: "Tester".to_string(),
                graph_dir: data.join("graph").to_string_lossy().into_owned(),
                language: "ru".to_string(),
            },
        )
        .unwrap();
        assert_eq!(back.llm_mode, "ollama");
        let yaml2 = fs::read_to_string(config_yaml_path(&data)).unwrap();
        assert!(yaml2.contains("cloud_engine: false"));
    }
}
