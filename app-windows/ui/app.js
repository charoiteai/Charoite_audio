const tauri = window.__TAURI__;
const invoke = tauri ? tauri.core.invoke : null;
const listen = tauri ? tauri.event.listen : null;

const elDot = document.getElementById("dot");
const elState = document.getElementById("state-label");
const elFeed = document.getElementById("feed");
const elDevices = document.getElementById("devices-out");
const elStderr = document.getElementById("stderr-out");
const elEnvReport = document.getElementById("env-report");

const btnStart = document.getElementById("btn-start");
const btnStop = document.getElementById("btn-stop");
const btnHint = document.getElementById("btn-hint");
const btnSummary = document.getElementById("btn-summary");
const btnClearFeed = document.getElementById("btn-clear-feed");

const btnRefreshMeetings = document.getElementById("btn-refresh-meetings");
const elMeetingsList = document.getElementById("meetings-list");
const elViewerTitle = document.getElementById("viewer-title");
const elDocViewer = document.getElementById("doc-viewer");
const btnDocMinutes = document.getElementById("btn-doc-minutes");
const btnDocSummary = document.getElementById("btn-doc-summary");
const btnDocTranscript = document.getElementById("btn-doc-transcript");
const btnGenProtocol = document.getElementById("btn-gen-protocol");
const btnCopyDoc = document.getElementById("btn-copy-doc");

const inpSearch = document.getElementById("inp-search");
const btnSearch = document.getElementById("btn-search");
const elSearchStatus = document.getElementById("search-status");
const elSearchResults = document.getElementById("search-results");

const elCfgPath = document.getElementById("cfg-path-label");
const selLlmMode = document.getElementById("sel-llm-mode");
const selLanguage = document.getElementById("sel-language");
const inpUserName = document.getElementById("inp-user-name");
const inpGraphDir = document.getElementById("inp-graph-dir");
const boxOllama = document.getElementById("box-ollama");
const boxCloud = document.getElementById("box-cloud");
const inpOllamaUrl = document.getElementById("inp-ollama-url");
const inpOllamaModel = document.getElementById("inp-ollama-model");
const inpCloudUrl = document.getElementById("inp-cloud-url");
const inpCloudModel = document.getElementById("inp-cloud-model");
const inpCloudKeyFile = document.getElementById("inp-cloud-key-file");
const inpCloudKey = document.getElementById("inp-cloud-key");
const elCloudKeyBadge = document.getElementById("cloud-key-badge");
const chkCloudFallback = document.getElementById("chk-cloud-fallback");
const btnSaveSettings = document.getElementById("btn-save-settings");
const elSettingsMsg = document.getElementById("settings-msg");

const inpPython = document.getElementById("inp-python");
const inpCode = document.getElementById("inp-code");
const inpData = document.getElementById("inp-data");
const btnSavePaths = document.getElementById("btn-save-paths");
const btnCheckEnv = document.getElementById("btn-check-env");
const btnDevices = document.getElementById("btn-devices");

let selectedMeeting = null;
let docReqSeq = 0;
let searchReqSeq = 0;
let settingsReqSeq = 0;

function resetMeetingSelection() {
  selectedMeeting = null;
  elMeetingsList.querySelectorAll(".list-item").forEach((el) => el.classList.remove("selected"));
  btnDocMinutes.disabled = true;
  btnDocSummary.disabled = true;
  btnDocTranscript.disabled = true;
  btnGenProtocol.disabled = true;
}

function switchTab(name, opts) {
  document.querySelectorAll(".tab").forEach((b) => {
    const active = b.dataset.tab === name;
    b.classList.toggle("active", active);
    b.setAttribute("aria-selected", active ? "true" : "false");
    b.setAttribute("tabindex", active ? "0" : "-1");
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${name}`);
  });
  if (name === "meetings" && !(opts && opts.skipReload)) loadMeetings();
  if (name === "settings") loadSettings();
}

const tabButtons = Array.from(document.querySelectorAll(".tab"));
tabButtons.forEach((btn, idx) => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
  btn.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
    e.preventDefault();
    const nextIdx = (idx + (e.key === "ArrowRight" ? 1 : -1) + tabButtons.length) % tabButtons.length;
    tabButtons[nextIdx].focus();
    switchTab(tabButtons[nextIdx].dataset.tab);
  });
});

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
  elState.textContent = rec ? `Запись (${st.capture_mode || "daemon"})` : "Ожидание";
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
  try {
    const st = await invoke("get_status");
    renderStatus(st);
  } catch (err) {
    appendEvent({ kind: "error", payload: String(err) });
  }
}

btnStart.addEventListener("click", async () => {
  btnStart.disabled = true;
  try {
    const st = await invoke("start_recording", { synthetic: null });
    renderStatus(st);
  } catch (err) {
    appendEvent({ kind: "error", payload: String(err) });
    refresh();
  }
});

btnStop.addEventListener("click", async () => {
  btnStop.disabled = true;
  try {
    const st = await invoke("stop_recording");
    renderStatus(st);
  } catch (err) {
    appendEvent({ kind: "error", payload: String(err) });
    refresh();
  }
});

btnHint.addEventListener("click", () =>
  invoke("send_daemon_command", { command: "hint" }).catch((e) => appendEvent({ kind: "error", payload: String(e) }))
);
btnSummary.addEventListener("click", () =>
  invoke("send_daemon_command", { command: "summary" }).catch((e) => appendEvent({ kind: "error", payload: String(e) }))
);
btnClearFeed.addEventListener("click", () => {
  elFeed.textContent = "";
});

// --- Вкладка 2: Встречи и протокол ---
function selectMeeting(m, buttonEl) {
  selectedMeeting = m;
  elMeetingsList.querySelectorAll(".list-item").forEach((el) => el.classList.remove("selected"));
  if (buttonEl) buttonEl.classList.add("selected");
  elViewerTitle.textContent = m.date ? `${m.date} — ${m.title}` : m.title;
  btnDocMinutes.disabled = !m.minutes_path;
  btnDocSummary.disabled = !m.summary_path;
  btnDocTranscript.disabled = !m.transcript_path;
  btnGenProtocol.disabled = !m.archive_dir;
  const preferred = m.minutes_path || m.summary_path || m.transcript_path;
  if (preferred) openDocument(preferred);
}

async function openDocument(path, titleOverride) {
  if (!invoke) return;
  const seq = ++docReqSeq;
  btnCopyDoc.disabled = true;
  try {
    const text = await invoke("read_document", { path });
    if (seq !== docReqSeq) return;
    if (titleOverride) elViewerTitle.textContent = titleOverride;
    elDocViewer.textContent = text;
    btnCopyDoc.disabled = !text;
  } catch (err) {
    if (seq !== docReqSeq) return;
    elDocViewer.textContent = String(err);
    btnCopyDoc.disabled = true;
  }
}

async function loadMeetings() {
  if (!invoke) return;
  elMeetingsList.textContent = "Загрузка...";
  try {
    const items = await invoke("list_meetings");
    elMeetingsList.textContent = "";
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "muted";
      empty.textContent = "Встреч пока нет. Проверьте DATA_ROOT и папку графа в Настройках.";
      elMeetingsList.appendChild(empty);
      return;
    }
    items.forEach((m) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "list-item";
      const title = document.createElement("div");
      title.className = "title";
      title.textContent = m.title;
      const meta = document.createElement("div");
      meta.className = "meta";
      const parts = [m.date || "без даты"];
      if (m.minutes_path) parts.push("минутки");
      if (m.summary_path) parts.push("саммари");
      if (m.transcript_path) parts.push("стенограмма");
      meta.textContent = parts.join(" · ");
      btn.append(title, meta);
      btn.addEventListener("click", () => selectMeeting(m, btn));
      elMeetingsList.appendChild(btn);
    });
  } catch (err) {
    elMeetingsList.textContent = String(err);
  }
}

btnRefreshMeetings.addEventListener("click", loadMeetings);
btnDocMinutes.addEventListener("click", () => selectedMeeting && selectedMeeting.minutes_path && openDocument(selectedMeeting.minutes_path));
btnDocSummary.addEventListener("click", () => selectedMeeting && selectedMeeting.summary_path && openDocument(selectedMeeting.summary_path));
btnDocTranscript.addEventListener("click", () => selectedMeeting && selectedMeeting.transcript_path && openDocument(selectedMeeting.transcript_path));

btnGenProtocol.addEventListener("click", async () => {
  if (!selectedMeeting) return;
  const seq = ++docReqSeq;
  btnCopyDoc.disabled = true;
  elDocViewer.textContent = "Собираю протокол...";
  try {
    const text = await invoke("build_protocol", { target: selectedMeeting.id, style: "plain" });
    if (seq !== docReqSeq) return;
    elDocViewer.textContent = text;
    btnCopyDoc.disabled = !text;
  } catch (err) {
    if (seq !== docReqSeq) return;
    elDocViewer.textContent = String(err);
    btnCopyDoc.disabled = true;
  }
});

btnCopyDoc.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(elDocViewer.textContent || "");
    btnCopyDoc.textContent = "Скопировано";
    setTimeout(() => { btnCopyDoc.textContent = "Копировать"; }, 1200);
  } catch (_) {}
});

// --- Вкладка 3: Поиск по памяти ---
async function runSearch() {
  if (!invoke) return;
  const q = inpSearch.value.trim();
  if (!q) return;
  const seq = ++searchReqSeq;
  elSearchStatus.textContent = "Поиск...";
  elSearchResults.textContent = "";
  try {
    const hits = await invoke("search_memory", { query: q, limit: 40 });
    if (seq !== searchReqSeq) return;
    elSearchStatus.textContent = `Найдено: ${hits.length}`;
    hits.forEach((h) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "list-item";
      const t = document.createElement("div");
      t.className = "title";
      t.textContent = `${h.title} (строка ${h.line_no})`;
      const s = document.createElement("div");
      s.className = "snippet";
      s.textContent = h.snippet;
      btn.append(t, s);
      btn.addEventListener("click", () => {
        resetMeetingSelection();
        switchTab("meetings", { skipReload: true });
        openDocument(h.path, h.title);
      });
      elSearchResults.appendChild(btn);
    });
  } catch (err) {
    if (seq !== searchReqSeq) return;
    elSearchStatus.textContent = String(err);
  }
}

btnSearch.addEventListener("click", runSearch);
inpSearch.addEventListener("keydown", (e) => {
  if (e.key === "Enter") runSearch();
});

// --- Вкладка 4: Настройки и диагностика ---
function syncLlmVisibility() {
  const cloud = selLlmMode.value === "cloud";
  boxCloud.classList.toggle("hidden", !cloud);
  boxOllama.classList.toggle("hidden", cloud && !chkCloudFallback.checked);
}

selLlmMode.addEventListener("change", syncLlmVisibility);
chkCloudFallback.addEventListener("change", syncLlmVisibility);

function applySettingsToForm(cfg) {
  elCfgPath.textContent = `Файл: ${cfg.config_path}`;
  selLlmMode.value = cfg.llm_mode === "cloud" ? "cloud" : "ollama";
  selLanguage.value = cfg.language === "en" ? "en" : "ru";
  inpUserName.value = cfg.user_name || "";
  inpGraphDir.value = cfg.graph_dir || "";
  inpOllamaUrl.value = cfg.ollama_url || "";
  inpOllamaModel.value = cfg.ollama_model || "";
  inpCloudUrl.value = cfg.cloud_base_url || "";
  inpCloudModel.value = cfg.cloud_model || "";
  inpCloudKeyFile.value = cfg.cloud_key_file || "";
  inpCloudKey.value = "";
  elCloudKeyBadge.textContent = cfg.cloud_key_present ? "ключ сохранён" : "не задан";
  chkCloudFallback.checked = Boolean(cfg.cloud_fallback_local);
  syncLlmVisibility();
}

async function loadSettings() {
  if (!invoke) return false;
  const seq = ++settingsReqSeq;
  try {
    const cfg = await invoke("load_settings");
    if (seq !== settingsReqSeq) return false;
    applySettingsToForm(cfg);
    elSettingsMsg.textContent = "";
    return true;
  } catch (err) {
    if (seq !== settingsReqSeq) return false;
    elSettingsMsg.textContent = String(err);
    return false;
  }
}

btnSaveSettings.addEventListener("click", async () => {
  btnSaveSettings.disabled = true;
  const seq = ++settingsReqSeq;
  elSettingsMsg.textContent = "Сохраняю...";
  try {
    const keyVal = inpCloudKey.value.trim();
    const saved = await invoke("save_settings", {
      update: {
        llm_mode: selLlmMode.value,
        ollama_url: inpOllamaUrl.value.trim(),
        ollama_model: inpOllamaModel.value.trim(),
        cloud_base_url: inpCloudUrl.value.trim(),
        cloud_model: inpCloudModel.value.trim(),
        cloud_key_file: inpCloudKeyFile.value.trim(),
        cloud_api_key: keyVal ? keyVal : null,
        cloud_fallback_local: chkCloudFallback.checked,
        user_name: inpUserName.value.trim(),
        graph_dir: inpGraphDir.value.trim(),
        language: selLanguage.value,
      },
    });
    if (seq !== settingsReqSeq) return;
    applySettingsToForm(saved);
    elSettingsMsg.textContent = "Настройки сохранены в config.yaml";
  } catch (err) {
    if (seq !== settingsReqSeq) return;
    elSettingsMsg.textContent = String(err);
  } finally {
    btnSaveSettings.disabled = false;
  }
});

btnSavePaths.addEventListener("click", async () => {
  btnSavePaths.disabled = true;
  ++settingsReqSeq;
  try {
    await invoke("save_paths", {
      paths: {
        python_exe: inpPython.value.trim(),
        code_root: inpCode.value.trim(),
        data_root: inpData.value.trim(),
      },
    });
    if (await loadSettings()) {
      elSettingsMsg.textContent = "Пути сохранены в shell.json";
    }
  } catch (err) {
    elSettingsMsg.textContent = String(err);
  } finally {
    btnSavePaths.disabled = false;
  }
});

btnCheckEnv.addEventListener("click", async () => {
  elEnvReport.textContent = "Проверяю окружение...";
  try {
    const rep = await invoke("check_environment");
    elEnvReport.textContent = "";
    rep.items.forEach((it) => {
      const row = document.createElement("div");
      row.className = "env-row";
      const left = document.createElement("span");
      left.textContent = `${it.name}: ${it.detail}`;
      const badge = document.createElement("span");
      badge.className = it.ok ? "env-ok" : "env-fail";
      badge.textContent = it.ok ? "OK" : "НЕТ";
      row.append(left, badge);
      elEnvReport.appendChild(row);
    });
  } catch (err) {
    elEnvReport.textContent = String(err);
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
