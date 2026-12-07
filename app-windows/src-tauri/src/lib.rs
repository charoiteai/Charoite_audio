pub mod daemon_bridge;
pub mod pcm_stream;
pub mod wasapi_capture;

use daemon_bridge::{BridgeSnapshot, DaemonBridge, DaemonConfig, DaemonEvent};
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager, State};
use wasapi_capture::{AudioInventory, CaptureHandle};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RuntimePaths {
    pub python_exe: String,
    pub code_root: String,
    pub data_root: String,
}

impl Default for RuntimePaths {
    fn default() -> Self {
        let data_root = default_data_root();
        let code_root = std::env::var("CHAROITE_CODE_ROOT").unwrap_or_else(|_| {
            std::env::current_dir()
                .map(|p| p.to_string_lossy().into_owned())
                .unwrap_or_else(|_| ".".to_string())
        });
        let python_exe = std::env::var("CHAROITE_PYTHON").unwrap_or_else(|_| {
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
}

fn default_data_root() -> PathBuf {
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

#[derive(Debug, Clone, Serialize)]
pub struct AppStatus {
    pub recording: bool,
    pub capture_mode: Option<String>,
    pub paths: RuntimePaths,
    pub daemon: BridgeSnapshot,
}

struct InnerState {
    paths: RuntimePaths,
    capture: Option<CaptureHandle>,
    daemon: Option<DaemonBridge>,
}

pub struct AppState(Arc<Mutex<InnerState>>);

impl Default for AppState {
    fn default() -> Self {
        Self(Arc::new(Mutex::new(InnerState {
            paths: RuntimePaths::default(),
            capture: None,
            daemon: None,
        })))
    }
}

fn snapshot_state(inner: &mut InnerState) -> AppStatus {
    let daemon = match inner.daemon.as_mut() {
        Some(b) => b.snapshot(),
        None => BridgeSnapshot {
            running: false,
            pid: None,
            events: Vec::new(),
            stderr_tail: Vec::new(),
        },
    };
    AppStatus {
        recording: inner.capture.is_some() || daemon.running,
        capture_mode: inner.capture.as_ref().map(|c| c.mode.clone()),
        paths: inner.paths.clone(),
        daemon,
    }
}

#[tauri::command]
fn get_status(state: State<'_, AppState>) -> AppStatus {
    let mut inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
    snapshot_state(&mut inner)
}

#[tauri::command]
fn save_paths(paths: RuntimePaths, state: State<'_, AppState>) -> Result<RuntimePaths, String> {
    if paths.data_root.trim().is_empty() {
        return Err("data_root must not be empty".to_string());
    }
    let mut inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
    inner.paths = paths.clone();
    Ok(paths)
}

#[tauri::command]
fn list_audio_devices() -> AudioInventory {
    wasapi_capture::list_audio_devices()
}

#[tauri::command]
async fn start_recording(
    synthetic: Option<bool>,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<AppStatus, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        if inner.capture.is_some()
            || inner.daemon.as_mut().map(|d| d.is_running()).unwrap_or(false)
        {
            return Err("Recording is already active".to_string());
        }

        let data_root = PathBuf::from(&inner.paths.data_root);
        let use_synthetic = synthetic.unwrap_or(!cfg!(windows));
        let capture = if use_synthetic {
            CaptureHandle::start_synthetic(data_root.clone(), 16000)
        } else {
            CaptureHandle::start_wasapi(data_root.clone(), 16000)
        }
        .map_err(|e| format!("Audio capture failed: {e}"))?;

        let cfg = DaemonConfig {
            python_exe: PathBuf::from(&inner.paths.python_exe),
            code_root: PathBuf::from(&inner.paths.code_root),
            data_root,
            extra_args: Vec::new(),
        };
        let app_handle = app.clone();
        let daemon = DaemonBridge::spawn(&cfg, move |ev: &DaemonEvent| {
            let _ = app_handle.emit("daemon-event", ev);
        })
        .map_err(|e| format!("Failed to start daemon: {e}"))?;

        inner.capture = Some(capture);
        inner.daemon = Some(daemon);
        let _ = app.emit("recording-state", true);
        Ok(snapshot_state(&mut inner))
    })
    .await
    .map_err(|e| format!("start_recording join error: {e}"))?
}

#[tauri::command]
async fn stop_recording(app: AppHandle, state: State<'_, AppState>) -> Result<AppStatus, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let (daemon, capture) = {
            let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
            (inner.daemon.take(), inner.capture.take())
        };
        if let Some(mut d) = daemon {
            let _ = d.stop_graceful(Duration::from_secs(10));
        }
        if let Some(mut c) = capture {
            c.stop();
        }
        let _ = app.emit("recording-state", false);
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        Ok(snapshot_state(&mut inner))
    })
    .await
    .map_err(|e| format!("stop_recording join error: {e}"))?
}

#[tauri::command]
fn send_daemon_command(command: String, state: State<'_, AppState>) -> Result<(), String> {
    let mut inner = state.0.lock().unwrap_or_else(|e| e.into_inner());
    let daemon = inner
        .daemon
        .as_mut()
        .ok_or_else(|| "Daemon is not running".to_string())?;
    daemon.send_command(&command).map_err(|e| e.to_string())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .manage(AppState::default())
        .setup(|app| {
            let show = MenuItem::with_id(app, "show", "Открыть Charoite", true, None::<&str>)?;
            let quit = MenuItem::with_id(app, "quit", "Выход", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&show, &quit])?;
            let mut tray = TrayIconBuilder::new()
                .menu(&menu)
                .tooltip("Charoite")
                .on_menu_event(|app, event| match event.id.as_ref() {
                    "show" => {
                        if let Some(w) = app.get_webview_window("main") {
                            let _ = w.show();
                            let _ = w.set_focus();
                        }
                    }
                    "quit" => {
                        if let Some(st) = app.try_state::<AppState>() {
                            let mut inner = st.0.lock().unwrap_or_else(|e| e.into_inner());
                            if let Some(mut d) = inner.daemon.take() {
                                let _ = d.stop_graceful(Duration::from_secs(5));
                            }
                            if let Some(mut c) = inner.capture.take() {
                                c.stop();
                            }
                        }
                        app.exit(0);
                    }
                    _ => {}
                });
            if let Some(icon) = app.default_window_icon().cloned() {
                tray = tray.icon(icon);
            }
            let _ = tray.build(app)?;
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_status,
            save_paths,
            list_audio_devices,
            start_recording,
            stop_recording,
            send_daemon_command,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Charoite Windows shell");
}
