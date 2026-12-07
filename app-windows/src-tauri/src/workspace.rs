//! Meeting library, protocol generation via `scripts/protocol.py`, local
//! memory/graph search, safe document viewer, and environment diagnostics.

use crate::settings::{config_yaml_path, expand_tilde, RuntimePaths};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

const MAX_DOC_BYTES: u64 = 2 * 1024 * 1024;
const MAX_MEETINGS: usize = 200;
const SKIP_DIRS: &[&str] = &[".git", ".obsidian", ".trash", ".tier3_backup", "node_modules"];
const ALLOWED_DOC_EXTS: &[&str] = &["md", "txt", "log"];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MeetingItem {
    pub id: String,
    pub title: String,
    pub date: String,
    pub source: String,
    pub transcript_path: Option<String>,
    pub minutes_path: Option<String>,
    pub summary_path: Option<String>,
    pub archive_dir: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SearchHit {
    pub path: String,
    pub title: String,
    pub line_no: usize,
    pub snippet: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EnvCheckItem {
    pub name: String,
    pub ok: bool,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EnvCheckReport {
    pub ready: bool,
    pub items: Vec<EnvCheckItem>,
}

/// Resolve configured `graph_dir` (relative paths resolve against `data_root`,
/// matching `config.example.yaml` contract).
pub fn resolve_graph_dir(data_root: &Path, graph_dir: &str) -> Option<PathBuf> {
    let trimmed = graph_dir.trim();
    if trimmed.is_empty() {
        return None;
    }
    let expanded = expand_tilde(trimmed);
    if expanded.is_absolute() {
        Some(expanded)
    } else {
        Some(data_root.join(expanded))
    }
}

/// List meetings from `<graph_dir>/Встречи-архив/` and `<data_root>/transcripts/`,
/// newest first (up to 200).
pub fn list_meetings(data_root: &Path, graph_dir: Option<&Path>) -> Vec<MeetingItem> {
    let mut by_key: BTreeMap<String, MeetingItem> = BTreeMap::new();

    if let Some(gdir) = graph_dir {
        let archive = gdir.join("Встречи-архив");
        if let Ok(entries) = fs::read_dir(&archive) {
            for entry in entries.flatten() {
                let path = entry.path();
                if !path.is_dir() {
                    continue;
                }
                let name = entry.file_name().to_string_lossy().into_owned();
                if name.starts_with('.') || name.starts_with('_') {
                    continue;
                }
                let (date, title) = split_archive_name(&name);
                let transcript_path = first_existing(&[
                    path.join("Стенограмма.md"),
                    path.join("Стенограмма.txt"),
                ]);
                let minutes_path = first_existing(&[path.join("Минутки.md")]);
                let summary_path = first_existing(&[path.join("Саммари.md")]);
                if transcript_path.is_none() && minutes_path.is_none() && summary_path.is_none() {
                    continue;
                }
                by_key.insert(
                    name.clone(),
                    MeetingItem {
                        id: name.clone(),
                        title,
                        date,
                        source: "archive".to_string(),
                        transcript_path,
                        minutes_path,
                        summary_path,
                        archive_dir: Some(path.to_string_lossy().into_owned()),
                    },
                );
            }
        }
    }

    let transcripts_dir = data_root.join("transcripts");
    if let Ok(entries) = fs::read_dir(&transcripts_dir) {
        let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
        paths.sort();
        let mut grouped: BTreeMap<String, MeetingItem> = BTreeMap::new();
        for path in paths {
            if !path.is_file() {
                continue;
            }
            let ext = path
                .extension()
                .and_then(|e| e.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            if ext != "md" && ext != "txt" {
                continue;
            }
            let stem = path
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("")
                .to_string();
            if stem.is_empty() {
                continue;
            }
            let (base, kind) = classify_transcript_stem(&stem);
            if kind == "aux" {
                continue;
            }
            let item = grouped.entry(base.clone()).or_insert_with(|| MeetingItem {
                id: base.clone(),
                title: base.clone(),
                date: extract_date_prefix(&base),
                source: "transcripts".to_string(),
                transcript_path: None,
                minutes_path: None,
                summary_path: None,
                archive_dir: None,
            });
            let path_s = path.to_string_lossy().into_owned();
            // Deterministic preference: `.md` wins over `.txt` regardless of FS order.
            match kind {
                "minutes" => {
                    if ext == "md" || item.minutes_path.is_none() {
                        item.minutes_path = Some(path_s);
                    }
                }
                "summary" => {
                    if ext == "md" || item.summary_path.is_none() {
                        item.summary_path = Some(path_s);
                    }
                }
                _ => {
                    if ext == "md" || item.transcript_path.is_none() {
                        item.transcript_path = Some(path_s);
                    }
                }
            }
        }
        for (k, v) in grouped {
            by_key.entry(format!("tr_{k}")).or_insert(v);
        }
    }

    let mut out: Vec<MeetingItem> = by_key.into_values().collect();
    out.sort_by(|a, b| b.date.cmp(&a.date).then_with(|| b.id.cmp(&a.id)));
    out.truncate(MAX_MEETINGS);
    out
}

fn first_existing(paths: &[PathBuf]) -> Option<String> {
    paths
        .iter()
        .find(|p| p.is_file())
        .map(|p| p.to_string_lossy().into_owned())
}

fn split_archive_name(name: &str) -> (String, String) {
    let date = extract_date_prefix(name);
    if let Some((_, rest)) = name.split_once(" — ") {
        (date, rest.trim().to_string())
    } else {
        (date, name.to_string())
    }
}

fn extract_date_prefix(s: &str) -> String {
    let b = s.as_bytes();
    if b.len() >= 10
        && s.is_char_boundary(10)
        && b[4] == b'-'
        && b[7] == b'-'
        && b[0..4].iter().all(u8::is_ascii_digit)
        && b[5..7].iter().all(u8::is_ascii_digit)
        && b[8..10].iter().all(u8::is_ascii_digit)
    {
        return s[..10].to_string();
    }
    String::new()
}

/// Classify transcript directory stems matching `src/meeting_stamp.py::AUX_SUFFIXES`.
fn classify_transcript_stem(stem: &str) -> (String, &'static str) {
    for suffix in ["_minutes", "_минутки"] {
        if let Some(base) = stem.strip_suffix(suffix) {
            return (base.to_string(), "minutes");
        }
    }
    for suffix in ["_summary", "_саммари", "_разбор"] {
        if let Some(base) = stem.strip_suffix(suffix) {
            return (base.to_string(), "summary");
        }
    }
    for suffix in [
        "_hints",
        "_live",
        "_debrief",
        "_ревизия_claude",
        "_спикеры",
        "_после_звонка",
    ] {
        if let Some(base) = stem.strip_suffix(suffix) {
            return (base.to_string(), "aux");
        }
    }
    (stem.to_string(), "transcript")
}

/// Safely read a text document strictly inside `data_root` or `graph_dir`.
/// Rejects path traversal, symlinks escaping allowed roots, secret/binary extensions,
/// and files over 2 MB.
pub fn read_document(
    data_root: &Path,
    graph_dir: Option<&Path>,
    requested: &Path,
) -> io::Result<String> {
    let canon = fs::canonicalize(requested)?;
    let ext = canon
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if !ALLOWED_DOC_EXTS.contains(&ext.as_str()) {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "Only .md, .txt, and .log documents can be read",
        ));
    }

    let mut allowed_roots = Vec::new();
    if let Ok(r) = fs::canonicalize(data_root) {
        allowed_roots.push(r);
    }
    if let Some(g) = graph_dir {
        if let Ok(r) = fs::canonicalize(g) {
            allowed_roots.push(r);
        }
    }
    if !allowed_roots.iter().any(|root| canon.starts_with(root)) {
        return Err(io::Error::new(
            io::ErrorKind::PermissionDenied,
            "Document path is outside allowed Charoite directories",
        ));
    }

    let meta = fs::metadata(&canon)?;
    if meta.len() > MAX_DOC_BYTES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "Document exceeds 2 MB viewer limit",
        ));
    }
    let bytes = fs::read(&canon)?;
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

/// Fast case-insensitive token search across markdown/text files in `graph_dir`
/// and `data_root/transcripts/`.
pub fn search_memory(
    data_root: &Path,
    graph_dir: Option<&Path>,
    query: &str,
    limit: usize,
) -> Vec<SearchHit> {
    let tokens: Vec<String> = query
        .split_whitespace()
        .map(str::to_lowercase)
        .filter(|t| !t.is_empty())
        .collect();
    if tokens.is_empty() {
        return Vec::new();
    }
    let cap = limit.clamp(1, 100);
    let mut roots: Vec<PathBuf> = Vec::new();
    if let Some(g) = graph_dir {
        if g.is_dir() {
            roots.push(g.to_path_buf());
        }
    }
    let tr = data_root.join("transcripts");
    if tr.is_dir() {
        roots.push(tr);
    }

    let mut hits = Vec::new();
    for root in roots {
        let Ok(root_canon) = fs::canonicalize(&root) else {
            continue;
        };
        collect_search_hits(&root_canon, &root_canon, &tokens, cap, &mut hits);
        if hits.len() >= cap {
            break;
        }
    }
    hits
}

fn collect_search_hits(
    root_canon: &Path,
    dir: &Path,
    tokens: &[String],
    cap: usize,
    hits: &mut Vec<SearchHit>,
) {
    let Ok(entries) = fs::read_dir(dir) else {
        return;
    };
    let mut paths: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
    paths.sort();

    for path in paths {
        if hits.len() >= cap {
            return;
        }
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() {
            continue;
        }
        if meta.is_dir() {
            let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
            if SKIP_DIRS.contains(&name) || name.starts_with('.') {
                continue;
            }
            collect_search_hits(root_canon, &path, tokens, cap, hits);
        } else if meta.is_file() && meta.len() <= MAX_DOC_BYTES {
            let ext = path
                .extension()
                .and_then(|e| e.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            if ext != "md" && ext != "txt" {
                continue;
            }
            let Ok(canon) = fs::canonicalize(&path) else {
                continue;
            };
            if !canon.starts_with(root_canon) {
                continue;
            }
            let Ok(text) = fs::read_to_string(&canon) else {
                continue;
            };
            let title = path
                .file_stem()
                .and_then(|s| s.to_str())
                .unwrap_or("document")
                .to_string();
            for (idx, line) in text.lines().enumerate() {
                let lower = line.to_lowercase();
                if tokens.iter().all(|t| lower.contains(t)) {
                    hits.push(SearchHit {
                        path: canon.to_string_lossy().into_owned(),
                        title: title.clone(),
                        line_no: idx + 1,
                        snippet: truncate_chars(line.trim(), 220),
                    });
                    if hits.len() >= cap {
                        return;
                    }
                    break; // one representative hit per file keeps results diverse
                }
            }
        }
    }
}

fn truncate_chars(s: &str, max_chars: usize) -> String {
    let mut out = String::new();
    for (i, ch) in s.chars().enumerate() {
        if i >= max_chars {
            out.push('…');
            break;
        }
        out.push(ch);
    }
    out
}

/// Generate a shareable meeting protocol using canonical `scripts/protocol.py`.
pub fn build_protocol(
    paths: &RuntimePaths,
    graph_dir: Option<&Path>,
    target: Option<&str>,
    style: &str,
) -> io::Result<String> {
    if style != "md" && style != "plain" {
        return Err(io::Error::new(
            io::ErrorKind::InvalidInput,
            "style must be 'md' or 'plain'",
        ));
    }
    let script = Path::new(&paths.code_root)
        .join("scripts")
        .join("protocol.py");
    if !script.is_file() {
        return Err(io::Error::new(
            io::ErrorKind::NotFound,
            format!("scripts/protocol.py not found in {}", paths.code_root),
        ));
    }

    let mut cmd = Command::new(&paths.python_exe);
    cmd.arg(&script)
        .arg("--style")
        .arg(style)
        .env("CHAROITE_ROOT", &paths.data_root)
        .env("PYTHONUTF8", "1")
        .env("PYTHONUNBUFFERED", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    if let Some(g) = graph_dir {
        cmd.arg("--graph").arg(g);
    }
    if let Some(t) = target.map(str::trim).filter(|s| !s.is_empty()) {
        if t.starts_with('-') || t.contains('\n') || t.contains('\r') || t.contains('\0') {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "invalid protocol target",
            ));
        }
        cmd.arg("--").arg(t);
    }
    #[cfg(windows)]
    {
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    run_command_with_timeout(cmd, Duration::from_secs(30))
}

/// Run lightweight environment diagnostics for the pilot tester.
pub fn check_environment(paths: &RuntimePaths) -> EnvCheckReport {
    let mut items = Vec::new();
    let code_root = Path::new(&paths.code_root);
    let data_root = Path::new(&paths.data_root);

    let daemon_ok = code_root.join("src").join("daemon.py").is_file();
    items.push(EnvCheckItem {
        name: "Код Charoite (src/daemon.py)".to_string(),
        ok: daemon_ok,
        detail: if daemon_ok {
            paths.code_root.clone()
        } else {
            format!("Не найден src/daemon.py в {}", paths.code_root)
        },
    });

    let cfg_path = config_yaml_path(data_root);
    let cfg_ok = cfg_path.is_file();
    items.push(EnvCheckItem {
        name: "Конфиг (config/config.yaml)".to_string(),
        ok: cfg_ok,
        detail: if cfg_ok {
            cfg_path.to_string_lossy().into_owned()
        } else {
            "Будет создан при сохранении настроек".to_string()
        },
    });

    let models_dir = data_root.join("models");
    let models_ok = models_dir.is_dir()
        && fs::read_dir(&models_dir)
            .map(|mut it| it.next().is_some())
            .unwrap_or(false);
    items.push(EnvCheckItem {
        name: "Локальные аудио-модели (models/)".to_string(),
        ok: models_ok,
        detail: if models_ok {
            models_dir.to_string_lossy().into_owned()
        } else {
            "Модели ещё не скачаны — выполните scripts/get_models.py".to_string()
        },
    });

    let mut py_cmd = Command::new(&paths.python_exe);
    py_cmd
        .args([
            "-c",
            "import sys; mods=['numpy','yaml','requests','onnxruntime','onnx_asr','sherpa_onnx','natasha']; \
             miss=[m for m in mods if __import__('importlib.util').util.find_spec(m) is None]; \
             print(f'Python {sys.version.split()[0]}; missing={miss}'); sys.exit(1 if miss else 0)",
        ])
        .env("PYTHONUTF8", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        py_cmd.creation_flags(CREATE_NO_WINDOW);
    }

    match run_command_with_timeout(py_cmd, Duration::from_secs(15)) {
        Ok(out) => items.push(EnvCheckItem {
            name: "Python + ONNX/ПДн-зависимости".to_string(),
            ok: true,
            detail: out.trim().to_string(),
        }),
        Err(e) => items.push(EnvCheckItem {
            name: "Python + ONNX/ПДн-зависимости".to_string(),
            ok: false,
            detail: e.to_string(),
        }),
    }

    let ready = items.iter().all(|i| i.ok);
    EnvCheckReport { ready, items }
}

fn run_command_with_timeout(mut cmd: Command, timeout: Duration) -> io::Result<String> {
    let mut child = cmd.spawn()?;
    let mut stdout_pipe = child.stdout.take();
    let mut stderr_pipe = child.stderr.take();

    let out_handle = std::thread::spawn(move || -> Vec<u8> {
        let mut buf = Vec::new();
        if let Some(ref mut p) = stdout_pipe {
            let _ = io::Read::read_to_end(p, &mut buf);
        }
        buf
    });
    let err_handle = std::thread::spawn(move || -> Vec<u8> {
        let mut buf = Vec::new();
        if let Some(ref mut p) = stderr_pipe {
            let _ = io::Read::read_to_end(p, &mut buf);
        }
        buf
    });

    let deadline = Instant::now() + timeout;
    let status = loop {
        match child.try_wait()? {
            Some(st) => break st,
            None if Instant::now() >= deadline => {
                let _ = child.kill();
                let _ = child.wait();
                let _ = out_handle.join();
                let _ = err_handle.join();
                return Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "subprocess timed out",
                ));
            }
            None => std::thread::sleep(Duration::from_millis(25)),
        }
    };

    let stdout_bytes = out_handle.join().unwrap_or_default();
    let stderr_bytes = err_handle.join().unwrap_or_default();
    let stdout = String::from_utf8_lossy(&stdout_bytes).into_owned();
    let stderr = String::from_utf8_lossy(&stderr_bytes).into_owned();

    if status.success() {
        Ok(stdout)
    } else {
        let msg = if !stderr.trim().is_empty() {
            stderr.trim().to_string()
        } else if !stdout.trim().is_empty() {
            stdout.trim().to_string()
        } else {
            format!("exit status {status}")
        };
        Err(io::Error::other(msg))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn list_meetings_finds_archive_and_transcripts() {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("data");
        let graph = tmp.path().join("graph");
        let arch = graph
            .join("Встречи-архив")
            .join("2026-12-06 10-00 — Платформа");
        fs::create_dir_all(&arch).unwrap();
        fs::write(arch.join("Минутки.md"), "## Решения\n- Ок\n").unwrap();
        fs::write(arch.join("Стенограмма.md"), "Привет\n").unwrap();

        let tr = data.join("transcripts");
        fs::create_dir_all(&tr).unwrap();
        fs::write(tr.join("2026-12-07_09-00.md"), "Текст встречи\n").unwrap();
        fs::write(tr.join("2026-12-07_09-00.txt"), "Старый txt\n").unwrap();
        fs::write(tr.join("2026-12-07_09-00_minutes.md"), "## Решили\n- Да\n").unwrap();
        fs::write(tr.join("2026-12-07_09-00_hints.md"), "Служебная подсказка\n").unwrap();
        // Multi-byte UTF-8 at byte index 9..11 must never panic extract_date_prefix.
        fs::write(tr.join("2026-01-1я.md"), "Кириллица в имени\n").unwrap();

        let list = list_meetings(&data, Some(&graph));
        assert_eq!(list.len(), 3);
        assert_eq!(list[0].date, "2026-12-07");
        assert!(list[0].transcript_path.as_deref().unwrap().ends_with(".md"));
        assert!(list[0].minutes_path.is_some());
        assert_eq!(list[1].title, "Платформа");
        assert!(list[1].archive_dir.is_some());
        assert_eq!(list[2].date, "");
    }

    #[test]
    fn read_document_blocks_traversal_and_secret_files() {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("data");
        let outside = tmp.path().join("outside.md");
        fs::create_dir_all(data.join("transcripts")).unwrap();
        fs::write(&outside, "secret").unwrap();
        let ok_file = data.join("transcripts").join("ok.md");
        fs::write(&ok_file, "hello").unwrap();
        let key_file = data.join("llm_key");
        fs::write(&key_file, "sk-123").unwrap();

        assert_eq!(read_document(&data, None, &ok_file).unwrap(), "hello");
        assert!(read_document(&data, None, &outside).is_err());
        assert!(read_document(&data, None, &key_file).is_err());
    }

    #[test]
    fn search_memory_matches_cyrillic_case_insensitively_and_skips_hidden_dirs() {
        let tmp = tempfile::tempdir().unwrap();
        let data = tmp.path().join("data");
        let graph = tmp.path().join("graph");
        fs::create_dir_all(graph.join("Ядра")).unwrap();
        fs::create_dir_all(graph.join(".obsidian")).unwrap();
        fs::write(
            graph.join("Ядра").join("Платёж.md"),
            "Решили перенести Шлюз на Windows в декабре.\n",
        )
        .unwrap();
        fs::write(
            graph.join(".obsidian").join("cache.md"),
            "шлюз windows скрытый файл\n",
        )
        .unwrap();

        let hits = search_memory(&data, Some(&graph), "шлюз windows", 10);
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].title, "Платёж");
        assert_eq!(hits[0].line_no, 1);
    }

    #[test]
    fn build_protocol_rejects_flag_injection() {
        let tmp = tempfile::tempdir().unwrap();
        let scripts = tmp.path().join("scripts");
        fs::create_dir_all(&scripts).unwrap();
        fs::write(scripts.join("protocol.py"), "print('ok')\n").unwrap();
        let paths = RuntimePaths {
            python_exe: if cfg!(windows) { "python" } else { "python3" }.to_string(),
            code_root: tmp.path().to_string_lossy().into_owned(),
            data_root: tmp.path().to_string_lossy().into_owned(),
        };
        let err = build_protocol(&paths, None, Some("--copy"), "md").unwrap_err();
        assert_eq!(err.kind(), io::ErrorKind::InvalidInput);
    }
}
