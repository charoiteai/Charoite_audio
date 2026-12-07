//! NDJSON stdin/stdout bridge to `src/daemon.py`.
//!
//! Spawns the Python daemon with `CHAROITE_ROOT`, streams NDJSON events from
//! stdout into a bounded ring buffer + callback, captures stderr tail for
//! diagnostics, and enforces clean shutdown (`stop` -> wait -> kill).

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::VecDeque;
use std::io::{self, BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

const MAX_EVENTS: usize = 500;
const MAX_STDERR_LINES: usize = 120;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DaemonConfig {
    pub python_exe: PathBuf,
    pub code_root: PathBuf,
    pub data_root: PathBuf,
    #[serde(default)]
    pub extra_args: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DaemonEvent {
    pub kind: String,
    pub payload: Value,
    pub ts_ms: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BridgeSnapshot {
    pub running: bool,
    pub pid: Option<u32>,
    pub events: Vec<DaemonEvent>,
    pub stderr_tail: Vec<String>,
}

pub fn parse_ndjson_line(line: &str) -> DaemonEvent {
    let ts_ms = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64;
    let trimmed = line.trim();
    match serde_json::from_str::<Value>(trimmed) {
        Ok(Value::Object(map)) => {
            let kind = map
                .get("type")
                .or_else(|| map.get("event"))
                .and_then(Value::as_str)
                .unwrap_or("event")
                .to_string();
            DaemonEvent {
                kind,
                payload: Value::Object(map),
                ts_ms,
            }
        }
        Ok(other) => DaemonEvent {
            kind: "value".to_string(),
            payload: other,
            ts_ms,
        },
        Err(_) => DaemonEvent {
            kind: "log".to_string(),
            payload: Value::String(trimmed.to_string()),
            ts_ms,
        },
    }
}

pub struct DaemonBridge {
    child: Option<Child>,
    stdin: Option<ChildStdin>,
    events: Arc<Mutex<VecDeque<DaemonEvent>>>,
    stderr_tail: Arc<Mutex<VecDeque<String>>>,
    stdout_thread: Option<JoinHandle<()>>,
    stderr_thread: Option<JoinHandle<()>>,
}

impl DaemonBridge {
    pub fn spawn<F>(cfg: &DaemonConfig, on_event: F) -> io::Result<Self>
    where
        F: Fn(&DaemonEvent) + Send + Sync + 'static,
    {
        Self::spawn_with_exit(cfg, on_event, || {})
    }

    pub fn spawn_with_exit<F, E>(cfg: &DaemonConfig, on_event: F, on_exit: E) -> io::Result<Self>
    where
        F: Fn(&DaemonEvent) + Send + Sync + 'static,
        E: FnOnce() + Send + 'static,
    {
        let script = cfg.code_root.join("src").join("daemon.py");
        let mut cmd = Command::new(&cfg.python_exe);
        if cfg.extra_args.is_empty() {
            cmd.arg(&script);
        } else {
            cmd.args(&cfg.extra_args);
        }
        cmd.env("CHAROITE_ROOT", &cfg.data_root)
            .env("PYTHONUTF8", "1")
            .env("PYTHONUNBUFFERED", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        #[cfg(windows)]
        {
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        Self::spawn_command_with_exit(cmd, on_event, on_exit)
    }

    pub fn spawn_command<F>(cmd: Command, on_event: F) -> io::Result<Self>
    where
        F: Fn(&DaemonEvent) + Send + Sync + 'static,
    {
        Self::spawn_command_with_exit(cmd, on_event, || {})
    }

    pub fn spawn_command_with_exit<F, E>(
        mut cmd: Command,
        on_event: F,
        on_exit: E,
    ) -> io::Result<Self>
    where
        F: Fn(&DaemonEvent) + Send + Sync + 'static,
        E: FnOnce() + Send + 'static,
    {
        let mut child = cmd.spawn()?;
        let stdin = child.stdin.take();
        let stdout = child.stdout.take();
        let stderr = child.stderr.take();

        let events = Arc::new(Mutex::new(VecDeque::with_capacity(MAX_EVENTS)));
        let stderr_tail = Arc::new(Mutex::new(VecDeque::with_capacity(MAX_STDERR_LINES)));

        let events_out = Arc::clone(&events);
        let cb = Arc::new(on_event);
        let stdout_thread = stdout.map(|out| {
            thread::spawn(move || {
                let reader = BufReader::new(out);
                for line in reader.lines().map_while(Result::ok) {
                    if line.trim().is_empty() {
                        continue;
                    }
                    let ev = parse_ndjson_line(&line);
                    {
                        let mut guard = events_out.lock().unwrap_or_else(|e| e.into_inner());
                        if guard.len() >= MAX_EVENTS {
                            guard.pop_front();
                        }
                        guard.push_back(ev.clone());
                    }
                    cb(&ev);
                }
                on_exit();
            })
        });

        let stderr_out = Arc::clone(&stderr_tail);
        let stderr_thread = stderr.map(|err| {
            thread::spawn(move || {
                let reader = BufReader::new(err);
                for line in reader.lines().map_while(Result::ok) {
                    let mut guard = stderr_out.lock().unwrap_or_else(|e| e.into_inner());
                    if guard.len() >= MAX_STDERR_LINES {
                        guard.pop_front();
                    }
                    guard.push_back(line);
                }
            })
        });

        Ok(Self {
            child: Some(child),
            stdin,
            events,
            stderr_tail,
            stdout_thread,
            stderr_thread,
        })
    }

    pub fn is_running(&mut self) -> bool {
        match self.child.as_mut() {
            Some(c) => matches!(c.try_wait(), Ok(None)),
            None => false,
        }
    }

    pub fn pid(&self) -> Option<u32> {
        self.child.as_ref().map(Child::id)
    }

    pub fn send_command(&mut self, command: &str) -> io::Result<()> {
        let trimmed = command.trim();
        if trimmed.is_empty() || trimmed.contains('\n') || trimmed.contains('\r') {
            return Err(io::Error::new(
                io::ErrorKind::InvalidInput,
                "command must be a non-empty single line",
            ));
        }
        let stdin = self.stdin.as_mut().ok_or_else(|| {
            io::Error::new(io::ErrorKind::BrokenPipe, "daemon stdin is closed")
        })?;
        stdin.write_all(trimmed.as_bytes())?;
        stdin.write_all(b"\n")?;
        stdin.flush()
    }

    pub fn snapshot(&mut self) -> BridgeSnapshot {
        let running = self.is_running();
        let pid = if running { self.pid() } else { None };
        let events = self
            .events
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .cloned()
            .collect();
        let stderr_tail = self
            .stderr_tail
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .iter()
            .cloned()
            .collect();
        BridgeSnapshot {
            running,
            pid,
            events,
            stderr_tail,
        }
    }

    pub fn stop_graceful(&mut self, timeout: Duration) -> io::Result<()> {
        let _ = self.send_command("stop");
        self.stdin.take(); // close stdin -> triggers daemon EOF stop fallback
        if let Some(mut child) = self.child.take() {
            let deadline = Instant::now() + timeout;
            loop {
                match child.try_wait()? {
                    Some(_) => break,
                    None if Instant::now() >= deadline => {
                        let _ = child.kill();
                        let _ = child.wait();
                        break;
                    }
                    None => thread::sleep(Duration::from_millis(30)),
                }
            }
        }
        if let Some(t) = self.stdout_thread.take() {
            let _ = t.join();
        }
        if let Some(t) = self.stderr_thread.take() {
            let _ = t.join();
        }
        Ok(())
    }
}

impl Drop for DaemonBridge {
    fn drop(&mut self) {
        // Allow daemon.py to finish STT_PRODUCER_CUTOFF_S (5s) + post-meeting
        // transcript handoff before force-killing.
        let _ = self.stop_graceful(Duration::from_secs(10));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[test]
    fn parses_ndjson_and_fallback_log_lines() {
        let ev = parse_ndjson_line(r#"{"type":"transcript","text":"Привет"}"#);
        assert_eq!(ev.kind, "transcript");
        assert_eq!(ev.payload["text"], "Привет");

        let log_ev = parse_ndjson_line("plain warning line");
        assert_eq!(log_ev.kind, "log");
        assert_eq!(log_ev.payload, Value::String("plain warning line".into()));
    }

    #[test]
    fn bridge_exchanges_ndjson_commands_and_stops_cleanly() {
        let python = if cfg!(windows) { "python" } else { "python3" };
        let script = r#"
import json, sys
print(json.dumps({"type": "status", "text": "ready"}), flush=True)
print("stderr diagnostic", file=sys.stderr, flush=True)
for raw in sys.stdin:
    cmd = raw.strip()
    if cmd == "stop":
        print(json.dumps({"type": "status", "text": "stopped"}), flush=True)
        break
    print(json.dumps({"type": "ack", "cmd": cmd}), flush=True)
"#;
        let mut cmd = Command::new(python);
        cmd.args(["-u", "-c", script])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let count = Arc::new(AtomicUsize::new(0));
        let count_cb = Arc::clone(&count);
        let mut bridge = DaemonBridge::spawn_command(cmd, move |_| {
            count_cb.fetch_add(1, Ordering::SeqCst);
        })
        .unwrap();

        bridge.send_command("hint").unwrap();
        assert!(bridge.send_command("bad\ncmd").is_err());

        let deadline = Instant::now() + Duration::from_secs(5);
        while count.load(Ordering::SeqCst) < 2 && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(20));
        }
        bridge.stop_graceful(Duration::from_secs(5)).unwrap();
        let snap = bridge.snapshot();
        assert!(!snap.running);
        let kinds: Vec<&str> = snap.events.iter().map(|e| e.kind.as_str()).collect();
        assert!(kinds.contains(&"status"), "events: {kinds:?}");
        assert!(kinds.contains(&"ack"), "events: {kinds:?}");
        assert!(snap
            .stderr_tail
            .iter()
            .any(|l| l.contains("stderr diagnostic")));
    }

    #[test]
    fn bridge_invokes_on_exit_when_process_crashes_or_exits() {
        use std::sync::atomic::AtomicBool;
        let python = if cfg!(windows) { "python" } else { "python3" };
        let mut cmd = Command::new(python);
        cmd.args(["-c", "import sys; sys.exit(1)"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let exited = Arc::new(AtomicBool::new(false));
        let exited_cb = Arc::clone(&exited);
        let mut bridge = DaemonBridge::spawn_command_with_exit(
            cmd,
            |_| {},
            move || {
                exited_cb.store(true, Ordering::SeqCst);
            },
        )
        .unwrap();

        let deadline = Instant::now() + Duration::from_secs(5);
        while !exited.load(Ordering::SeqCst) && Instant::now() < deadline {
            thread::sleep(Duration::from_millis(20));
        }
        assert!(exited.load(Ordering::SeqCst), "on_exit callback must fire on process exit");
        bridge.stop_graceful(Duration::from_secs(2)).unwrap();
    }
}
