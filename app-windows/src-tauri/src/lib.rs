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
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WindowEvent};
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

/// Field declaration order enforces safe drop order: `daemon` MUST stop before
/// `capture` removes `data/sck_stream.json`.
struct InnerState {
    paths: RuntimePaths,
    starting: bool,
    session_gen: u64,
    exited_gen: Option<u64>,
    daemon: Option<DaemonBridge>,
    capture: Option<CaptureHandle>,
}

pub struct AppState(Arc<Mutex<InnerState>>);

impl Default for AppState {
    fn default() -> Self {
        Self(Arc::new(Mutex::new(InnerState {
            paths: RuntimePaths::default(),
            starting: false,
            session_gen: 0,
            exited_gen: None,
            daemon: None,
            capture: None,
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
        recording: inner.starting || inner.capture.is_some() || daemon.running,
        capture_mode: inner.capture.as_ref().map(|c| c.mode.clone()),
        paths: inner.paths.clone(),
        daemon,
    }
}

/// Unified shutdown path: takes `(daemon, capture)` under a short lock and
/// stops them strictly in `daemon -> capture` order outside the lock.
fn shutdown_shared(shared: &Arc<Mutex<InnerState>>, app: Option<&AppHandle>) {
    let (daemon, capture) = {
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        inner.starting = false;
        inner.session_gen = inner.session_gen.wrapping_add(1);
        (inner.daemon.take(), inner.capture.take())
    };
    if let Some(mut d) = daemon {
        let _ = d.stop_graceful(Duration::from_secs(10));
    }
    if let Some(mut c) = capture {
        c.stop();
    }
    if let Some(handle) = app {
        let _ = handle.emit("recording-state", false);
    }
}

/// Reclaim an orphaned `CaptureHandle` if `daemon.py` exits unexpectedly for
/// the active generation `gen_id`.
fn cleanup_for_generation(shared: &Arc<Mutex<InnerState>>, gen_id: u64, app: &AppHandle) {
    let capture = {
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        if inner.session_gen != gen_id {
            return;
        }
        inner.exited_gen = Some(gen_id);
        // Keep `daemon` snapshot (stderr_tail/events) visible for diagnostics,
        // but stop the audio producer so it does not write orphaned PCM files.
        inner.capture.take()
    };
    if let Some(mut c) = capture {
        c.stop();
    }
    let _ = app.emit("recording-state", false);
}

#[tauri::command]
async fn get_status(state: State<'_, AppState>) -> Result<AppStatus, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        snapshot_state(&mut inner)
    })
    .await
    .map_err(|e| format!("get_status join error: {e}"))
}

#[tauri::command]
async fn save_paths(
    paths: RuntimePaths,
    state: State<'_, AppState>,
) -> Result<RuntimePaths, String> {
    if paths.data_root.trim().is_empty() {
        return Err("data_root must not be empty".to_string());
    }
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        inner.paths = paths.clone();
        paths
    })
    .await
    .map_err(|e| format!("save_paths join error: {e}"))
}

#[tauri::command]
async fn list_audio_devices() -> Result<AudioInventory, String> {
    // Runs on a worker thread so COM MTA init never collides with WebView2 STA UI thread.
    tauri::async_runtime::spawn_blocking(wasapi_capture::list_audio_devices)
        .await
        .map_err(|e| format!("list_audio_devices join error: {e}"))
}

#[tauri::command]
async fn start_recording(
    synthetic: Option<bool>,
    app: AppHandle,
    state: State<'_, AppState>,
) -> Result<AppStatus, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let (paths, gen_id) = {
            let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
            if inner.starting
                || inner.capture.is_some()
                || inner.daemon.as_mut().map(|d| d.is_running()).unwrap_or(false)
            {
                return Err("Recording is already active".to_string());
            }
            inner.starting = true;
            inner.session_gen = inner.session_gen.wrapping_add(1);
            (inner.paths.clone(), inner.session_gen)
        };

        let data_root = PathBuf::from(&paths.data_root);
        let use_synthetic = synthetic.unwrap_or(!cfg!(windows));
        let capture_res = if use_synthetic {
            CaptureHandle::start_synthetic(data_root.clone(), 16000)
        } else {
            CaptureHandle::start_wasapi(data_root.clone(), 16000)
        };
        let mut capture = match capture_res {
            Ok(c) => c,
            Err(e) => {
                let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
                inner.starting = false;
                return Err(format!("Audio capture failed: {e}"));
            }
        };

        let cfg = DaemonConfig {
            python_exe: PathBuf::from(&paths.python_exe),
            code_root: PathBuf::from(&paths.code_root),
            data_root,
            extra_args: Vec::new(),
        };
        let app_for_ev = app.clone();
        let shared_for_auto = Arc::clone(&shared);
        let app_for_exit = app.clone();
        let shared_for_exit = Arc::clone(&shared);

        let daemon_res = DaemonBridge::spawn_with_exit(
            &cfg,
            move |ev: &DaemonEvent| {
                let _ = app_for_ev.emit("daemon-event", ev);
                if ev.kind == "autostop" {
                    let s = Arc::clone(&shared_for_auto);
                    let h = app_for_ev.clone();
                    std::thread::spawn(move || shutdown_shared(&s, Some(&h)));
                }
            },
            move || {
                let s = Arc::clone(&shared_for_exit);
                let h = app_for_exit.clone();
                std::thread::spawn(move || cleanup_for_generation(&s, gen_id, &h));
            },
        );
        let mut daemon = match daemon_res {
            Ok(d) => d,
            Err(e) => {
                capture.stop();
                let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
                inner.starting = false;
                return Err(format!("Failed to start daemon: {e}"));
            }
        };

        let outcome: Result<(), (&'static str, Option<DaemonBridge>, Option<CaptureHandle>)> = {
            let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
            if !inner.starting || inner.session_gen != gen_id {
                Err(("Recording start cancelled", Some(daemon), Some(capture)))
            } else if inner.exited_gen == Some(gen_id) || !daemon.is_running() {
                inner.starting = false;
                inner.daemon = Some(daemon);
                Err((
                    "Daemon exited immediately (check stderr/paths)",
                    None,
                    Some(capture),
                ))
            } else {
                inner.daemon = Some(daemon);
                inner.capture = Some(capture);
                inner.starting = false;
                Ok(())
            }
        };

        if let Err((msg, orphan_daemon, orphan_capture)) = outcome {
            if let Some(mut d) = orphan_daemon {
                let _ = d.stop_graceful(Duration::from_secs(10));
            }
            if let Some(mut c) = orphan_capture {
                c.stop();
            }
            let _ = app.emit("recording-state", false);
            return Err(msg.to_string());
        }

        let _ = app.emit("recording-state", true);
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        Ok(snapshot_state(&mut inner))
    })
    .await
    .map_err(|e| format!("start_recording join error: {e}"))?
}

#[tauri::command]
async fn stop_recording(app: AppHandle, state: State<'_, AppState>) -> Result<AppStatus, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        shutdown_shared(&shared, Some(&app));
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        Ok(snapshot_state(&mut inner))
    })
    .await
    .map_err(|e| format!("stop_recording join error: {e}"))?
}

#[tauri::command]
async fn send_daemon_command(command: String, state: State<'_, AppState>) -> Result<(), String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        let daemon = inner
            .daemon
            .as_mut()
            .ok_or_else(|| "Daemon is not running".to_string())?;
        daemon.send_command(&command).map_err(|e| e.to_string())
    })
    .await
    .map_err(|e| format!("send_daemon_command join error: {e}"))?
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let app = tauri::Builder::default()
        .manage(AppState::default())
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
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
                        let app_handle = app.clone();
                        let shared = app.try_state::<AppState>().map(|st| Arc::clone(&st.0));
                        std::thread::spawn(move || {
                            if let Some(s) = shared {
                                shutdown_shared(&s, None);
                            }
                            app_handle.exit(0);
                        });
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
        .build(tauri::generate_context!())
        .expect("error while building Charoite Windows shell");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            if let Some(st) = app_handle.try_state::<AppState>() {
                let shared = Arc::clone(&st.0);
                shutdown_shared(&shared, None);
            }
        }
    });
}
