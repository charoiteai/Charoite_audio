pub mod daemon_bridge;
pub mod pcm_stream;
pub mod settings;
pub mod wasapi_capture;
pub mod workspace;

use daemon_bridge::{BridgeSnapshot, DaemonBridge, DaemonConfig, DaemonEvent};
use serde::Serialize;
use settings::{
    load_config_settings, save_config_settings, AppSettings, AppSettingsUpdate, RuntimePaths,
};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WindowEvent};
use wasapi_capture::{AudioInventory, CaptureHandle};
use workspace::{
    build_protocol as build_protocol_impl, check_environment as check_env_impl,
    list_meetings as list_meetings_impl, read_document as read_doc_impl, resolve_graph_dir,
    search_memory as search_memory_impl, EnvCheckReport, MeetingItem, SearchHit,
};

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
    saving_settings: bool,
    session_gen: u64,
    exited_gen: Option<u64>,
    daemon: Option<DaemonBridge>,
    capture: Option<CaptureHandle>,
}

pub struct AppState(Arc<Mutex<InnerState>>);

impl Default for AppState {
    fn default() -> Self {
        Self(Arc::new(Mutex::new(InnerState {
            paths: RuntimePaths::load_or_default(),
            starting: false,
            saving_settings: false,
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
        inner.capture.take()
    };
    if let Some(mut c) = capture {
        c.stop();
    }
    let _ = app.emit("recording-state", false);
}

fn snapshot_paths(shared: &Arc<Mutex<InnerState>>) -> RuntimePaths {
    shared.lock().unwrap_or_else(|e| e.into_inner()).paths.clone()
}

fn current_graph_dir(paths: &RuntimePaths) -> Option<PathBuf> {
    let data = PathBuf::from(&paths.data_root);
    // Match src/graphs.py precedence: CHAROITE_GRAPH_DIR -> SUFLER_GRAPH_DIR -> config.yaml.
    for var in ["CHAROITE_GRAPH_DIR", "SUFLER_GRAPH_DIR"] {
        if let Ok(val) = std::env::var(var) {
            if let Some(resolved) = resolve_graph_dir(&data, &val) {
                return Some(resolved);
            }
        }
    }
    let code = PathBuf::from(&paths.code_root);
    let cfg = load_config_settings(&data, &code).ok()?;
    resolve_graph_dir(&data, &cfg.graph_dir)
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
        paths
            .save_to_disk()
            .map_err(|e| format!("Failed to persist shell.json: {e}"))?;
        let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
        inner.paths = paths.clone();
        Ok(paths)
    })
    .await
    .map_err(|e| format!("save_paths join error: {e}"))?
}

#[tauri::command]
async fn load_settings(state: State<'_, AppState>) -> Result<AppSettings, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let paths = snapshot_paths(&shared);
        load_config_settings(
            PathBuf::from(&paths.data_root).as_path(),
            PathBuf::from(&paths.code_root).as_path(),
        )
        .map_err(|e| format!("Failed to load config.yaml: {e}"))
    })
    .await
    .map_err(|e| format!("load_settings join error: {e}"))?
}

#[tauri::command]
async fn save_settings(
    update: AppSettingsUpdate,
    state: State<'_, AppState>,
) -> Result<AppSettings, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        // Atomically reserve saving_settings so start_recording cannot race
        // with config.yaml updates and launch a session with stale privacy mode.
        let (paths, active_recording) = {
            let mut inner = shared.lock().unwrap_or_else(|e| e.into_inner());
            if inner.saving_settings {
                return Err("Settings save is already in progress".to_string());
            }
            let active = inner.starting
                || inner.capture.is_some()
                || inner.daemon.as_mut().map(|d| d.is_running()).unwrap_or(false);
            inner.saving_settings = true;
            (inner.paths.clone(), active)
        };

        struct SavingGuard(Arc<Mutex<InnerState>>);
        impl Drop for SavingGuard {
            fn drop(&mut self) {
                self.0
                    .lock()
                    .unwrap_or_else(|e| e.into_inner())
                    .saving_settings = false;
            }
        }
        let _guard = SavingGuard(Arc::clone(&shared));

        let data_p = PathBuf::from(&paths.data_root);
        let code_p = PathBuf::from(&paths.code_root);
        if active_recording {
            if let Ok(cur) = load_config_settings(data_p.as_path(), code_p.as_path()) {
                if cur.llm_mode != update.llm_mode.trim() {
                    return Err(
                        "Остановите текущую запись перед сменой режима LLM (локально/облако)"
                            .to_string(),
                    );
                }
            }
        }
        save_config_settings(data_p.as_path(), code_p.as_path(), &update)
            .map_err(|e| format!("Failed to save config.yaml: {e}"))
    })
    .await
    .map_err(|e| format!("save_settings join error: {e}"))?
}

#[tauri::command]
async fn list_meetings(state: State<'_, AppState>) -> Result<Vec<MeetingItem>, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let paths = snapshot_paths(&shared);
        let data = PathBuf::from(&paths.data_root);
        let graph = current_graph_dir(&paths);
        list_meetings_impl(&data, graph.as_deref())
    })
    .await
    .map_err(|e| format!("list_meetings join error: {e}"))
}

#[tauri::command]
async fn read_document(path: String, state: State<'_, AppState>) -> Result<String, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let paths = snapshot_paths(&shared);
        let data = PathBuf::from(&paths.data_root);
        let graph = current_graph_dir(&paths);
        read_doc_impl(&data, graph.as_deref(), PathBuf::from(&path).as_path())
            .map_err(|e| format!("Cannot read document: {e}"))
    })
    .await
    .map_err(|e| format!("read_document join error: {e}"))?
}

#[tauri::command]
async fn build_protocol(
    target: Option<String>,
    style: Option<String>,
    state: State<'_, AppState>,
) -> Result<String, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let paths = snapshot_paths(&shared);
        let graph = current_graph_dir(&paths);
        let st = style.as_deref().unwrap_or("md");
        build_protocol_impl(&paths, graph.as_deref(), target.as_deref(), st)
            .map_err(|e| format!("Protocol failed: {e}"))
    })
    .await
    .map_err(|e| format!("build_protocol join error: {e}"))?
}

#[tauri::command]
async fn search_memory(
    query: String,
    limit: Option<usize>,
    state: State<'_, AppState>,
) -> Result<Vec<SearchHit>, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let paths = snapshot_paths(&shared);
        let data = PathBuf::from(&paths.data_root);
        let graph = current_graph_dir(&paths);
        search_memory_impl(&data, graph.as_deref(), &query, limit.unwrap_or(30))
    })
    .await
    .map_err(|e| format!("search_memory join error: {e}"))
}

#[tauri::command]
async fn check_environment(state: State<'_, AppState>) -> Result<EnvCheckReport, String> {
    let shared = Arc::clone(&state.0);
    tauri::async_runtime::spawn_blocking(move || {
        let paths = snapshot_paths(&shared);
        check_env_impl(&paths)
    })
    .await
    .map_err(|e| format!("check_environment join error: {e}"))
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
            if inner.saving_settings {
                return Err("Settings save is in progress, try again".to_string());
            }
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
            load_settings,
            save_settings,
            list_meetings,
            read_document,
            build_protocol,
            search_memory,
            check_environment,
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
