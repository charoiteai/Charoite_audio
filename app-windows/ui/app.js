const tauri = window.__TAURI__;
const invoke = tauri ? tauri.core.invoke : null;
const listen = tauri ? tauri.event.listen : null;

const elDot = document.getElementById("dot");
const elState = document.getElementById("state-label");
const elFeed = document.getElementById("feed");
const elDevices = document.getElementById("devices-out");
const elStderr = document.getElementById("stderr-out");
const btnStart = document.getElementById("btn-start");
const btnStop = document.getElementById("btn-stop");
const btnHint = document.getElementById("btn-hint");
const btnSummary = document.getElementById("btn-summary");
const btnSave = document.getElementById("btn-save-paths");
const btnDevices = document.getElementById("btn-devices");
const inpPython = document.getElementById("inp-python");
const inpCode = document.getElementById("inp-code");
const inpData = document.getElementById("inp-data");

function appendEvent(ev) {
  const row = document.createElement("div");
  row.className = "feed-item";
  const kind = document.createElement("span");
  kind.className = "kind";
  kind.textContent = `[${ev.kind || "event"}]`;
  const text = document.createElement("span");
  const payload = ev.payload;
  text.textContent = typeof payload === "string"
    ? payload
    : (payload && (payload.text || payload.message || payload.status)) || JSON.stringify(payload);
  row.append(kind, text);
  elFeed.appendChild(row);
  elFeed.scrollTop = elFeed.scrollHeight;
}

function renderStatus(st) {
  const rec = Boolean(st.recording);
  elDot.className = rec ? "dot recording" : "dot idle";
  elState.textContent = rec
    ? `Запись (${st.capture_mode || "daemon"})`
    : "Ожидание";
  btnStart.disabled = rec;
  btnStop.disabled = !rec;
  btnHint.disabled = !rec;
  btnSummary.disabled = !rec;
  if (st.paths) {
    if (!inpPython.value) inpPython.value = st.paths.python_exe || "";
    if (!inpCode.value) inpCode.value = st.paths.code_root || "";
    if (!inpData.value) inpData.value = st.paths.data_root || "";
  }
  if (st.daemon && Array.isArray(st.daemon.stderr_tail)) {
    elStderr.textContent = st.daemon.stderr_tail.join("\n");
  }
}

async function refresh() {
  if (!invoke) return;
  const st = await invoke("get_status");
  renderStatus(st);
}

btnStart.addEventListener("click", async () => {
  try {
    const st = await invoke("start_recording", { synthetic: null });
    renderStatus(st);
  } catch (err) {
    appendEvent({ kind: "error", payload: String(err) });
  }
});

btnStop.addEventListener("click", async () => {
  try {
    const st = await invoke("stop_recording");
    renderStatus(st);
  } catch (err) {
    appendEvent({ kind: "error", payload: String(err) });
  }
});

btnHint.addEventListener("click", () => invoke("send_daemon_command", { command: "hint" }).catch((e) => appendEvent({ kind: "error", payload: String(e) })));
btnSummary.addEventListener("click", () => invoke("send_daemon_command", { command: "summary" }).catch((e) => appendEvent({ kind: "error", payload: String(e) })));

btnSave.addEventListener("click", async () => {
  try {
    await invoke("save_paths", {
      paths: {
        python_exe: inpPython.value.trim(),
        code_root: inpCode.value.trim(),
        data_root: inpData.value.trim(),
      },
    });
    appendEvent({ kind: "status", payload: "Пути сохранены" });
  } catch (err) {
    appendEvent({ kind: "error", payload: String(err) });
  }
});

btnDevices.addEventListener("click", async () => {
  try {
    const inv = await invoke("list_audio_devices");
    elDevices.textContent = JSON.stringify(inv, null, 2);
  } catch (err) {
    elDevices.textContent = String(err);
  }
});

if (listen) {
  listen("daemon-event", (e) => {
    appendEvent(e.payload);
    if (e.payload && e.payload.kind === "autostop") {
      refresh();
    }
  });
  listen("recording-state", () => refresh());
}
refresh();
