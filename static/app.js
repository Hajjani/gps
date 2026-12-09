const BASE = "";
let logSeq = 0;
let polling = true;
let currentFile = { type: null, path: "" };
let theme = localStorage.getItem("gps_theme") || window.__INIT_THEME__ || "dark";
let providers = [];
let pollInterval = null;
let pollFailures = 0;
const MAX_POLL_FAILURES = 5;

// ---------- DOM helpers ----------
const $ = (id) => document.getElementById(id);
const setBtn = (id, disabled) => { const b = $(id); if (b) b.disabled = disabled; };
const escapeHtml = (t) => String(t).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const showToast = (msg, type = "info") => {
  const t = document.createElement("div");
  t.className = `toast toast-${type}`;
  t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 3000);
};
const debounce = (fn, ms) => {
  let timer;
  return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
};

// ---------- theme ----------
function applyTheme(t) {
  theme = t;
  document.documentElement.setAttribute("data-theme", t);
  localStorage.setItem("gps_theme", t);
  const btn = $("btnTheme");
  if (btn) btn.textContent = t === "dark" ? "☀️ Light" : "🌙 Dark";
}
function toggleTheme() { applyTheme(theme === "dark" ? "light" : "dark"); }

// ---------- API helpers with retry ----------
async function apiFetch(path, opts = {}) {
  const options = { headers: { "Content-Type": "application/json" }, ...opts };
  const method = (options.method || "GET").toUpperCase();
  const canRetry = method === "GET";
  let lastErr;
  for (let i = 0; i < 3; i++) {
    try {
      const r = await fetch(BASE + path, options);
      if (!r.ok) {
        const errText = await r.text().catch(() => "");
        let msg = errText;
        try { msg = JSON.parse(errText).error || errText; } catch (_) { /* keep text */ }
        const err = new Error(msg || `HTTP ${r.status}`);
        err.status = r.status;
        // 4xx are caller mistakes: don't retry. 5xx/network may be transient.
        if (r.status < 500 || !canRetry || i === 2) throw err;
        lastErr = err;
      } else {
        const ct = r.headers.get("content-type") || "";
        if (ct.includes("application/json")) return await r.json();
        return await r.text();
      }
    } catch (e) {
      lastErr = e;
      if (e.status && e.status < 500) throw e;
      if (e.status >= 500 && (!canRetry || i === 2)) throw e;
    }
    await new Promise(res => setTimeout(res, 500 * (i + 1)));
  }
  throw lastErr;
}

// ---------- providers ----------
async function loadProviders() {
  try {
    providers = await apiFetch("/api/providers");
  } catch (e) {
    console.error("providers", e);
    showToast("Failed to load providers", "error");
  }
}
function renderProviderSelects() {
  const sel1 = $("fieldM1Api");
  const sel2 = $("fieldM2Api");
  if (!sel1 || !sel2) return;
  const opts = providers.map(p => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.name)}${p.custom ? " •" : ""}</option>`).join("");
  const keep1 = sel1.value, keep2 = sel2.value;
  sel1.innerHTML = opts;
  sel2.innerHTML = opts;
  if (providers.some(p => p.id === keep1)) sel1.value = keep1;
  if (providers.some(p => p.id === keep2)) sel2.value = keep2;
}


// ---------- folder picker ----------
// Browsers cannot reveal an absolute path on Wayland/KDE, so ask the local
// GPS server to open the native desktop dialog (kdialog/zenity) instead.
async function pickFolderNative() {
  const wd = $("fieldWorkDir");
  const btn = $("btnPickFolder");
  if (btn) btn.disabled = true;
  showToast("Opening the folder dialog…", "info");
  try {
    const j = await apiFetch("/api/pick-folder", {
      method: "POST",
      body: JSON.stringify({ start: wd ? wd.value.trim() : "" }),
    });
    if (j.ok && j.path) {
      if (wd) wd.value = j.path;
      showToast("Folder selected", "success");
      return true;
    }
    if (!j.canceled) showToast(j.error || "Could not open the folder dialog", "error");
  } catch (e) {
    console.error("native folder picker", e);
  } finally {
    if (btn) btn.disabled = false;
  }
  return false;
}

async function pickFolderBrowser() {
  let chosen = null;
  if (window.showDirectoryPicker) {
    try {
      const handle = await window.showDirectoryPicker();
      chosen = handle.name || "";
    } catch (e) {
      if (e.name !== "AbortError") console.error("folder picker", e);
    }
  }
  if (!chosen) {
    chosen = await new Promise((resolve) => {
      const input = document.createElement("input");
      input.type = "file";
      input.webkitdirectory = true;
      input.directory = true;
      input.multiple = false;
      input.style.display = "none";
      document.body.appendChild(input);
      input.onchange = () => {
        const val = input.value;
        document.body.removeChild(input);
        resolve(val);
      };
      input.oncancel = () => { document.body.removeChild(input); resolve(null); };
      input.click();
    });
  }
  if (!chosen) return false;
  const cleaned = chosen.replace(/^.*\\fakepath\\/i, "").replace(/[\\/]+$/, "");
  const wd = $("fieldWorkDir");
  if (wd) wd.value = /^([/~.]|[A-Za-z]:)/.test(cleaned) ? cleaned : "./" + cleaned;
  return true;
}

async function pickFolder() {
  const ok = await pickFolderNative();
  if (!ok) await pickFolderBrowser();
}

// ---------- status ----------
async function fetchStatus() {
  try {
    const j = await apiFetch("/agent/status");
    const badge = $("statusBadge");
    const badge2 = $("statusBadge2");
    const updateBadge = (el, status) => {
      if (!el) return;
      el.textContent = status;
      el.className = "badge " + status;
    };
    updateBadge(badge, j.status);
    updateBadge(badge2, j.status);
    const info = $("modelInfo");
    if (info) {
      const m1 = j.m1 ? `M1: ${j.m1}` : "M1: –";
      const m2 = j.m2 ? `M2: ${j.m2}` : "M2: –";
      info.textContent = m1 + "  |  " + m2;
    }
    const running = j.status === "running";
    const paused = j.status === "paused";
    setBtn("btnStart", running || paused);
    setBtn("btnPause", !running);
    setBtn("btnResume", !paused);
    setBtn("btnStop", !running && !paused);
    setBtn("btnReset", j.status !== "running" && j.status !== "paused");
    const errBox = $("agentError");
    if (errBox) {
      if (j.error) {
        errBox.textContent = "Error: " + j.error;
        errBox.classList.remove("hidden");
      } else {
        errBox.classList.add("hidden");
      }
    }
    pollFailures = 0;
  } catch (e) {
    pollFailures++;
    console.error("status", e);
    if (pollFailures >= MAX_POLL_FAILURES) {
      showToast("Server not responding. Is GPS running?", "error");
    }
  }
}

// ---------- logs ----------
async function fetchLogs() {
  try {
    const j = await apiFetch(`/agent/logs?since=${logSeq}`);
    if (typeof j.seq === "number") logSeq = j.seq;
    const pane = $("logs");
    if (!pane) return;
    const atBottom = pane.scrollTop >= pane.scrollHeight - pane.clientHeight - 6;
    const incoming = Array.isArray(j.logs) ? j.logs : [];
    for (const [seq, text] of incoming) {
      const div = document.createElement("div");
      div.className = "log-line";
      const lower = text.toLowerCase();
      if (lower.startsWith("[system]")) div.classList.add("system");
      else if (lower.includes("warn") || lower.includes("pending")) div.classList.add("warn");
      else if (lower.includes("error") || lower.includes("blocked")) div.classList.add("error");
      else if (lower.startsWith("[tool]")) div.classList.add("tool");
      else if (lower.startsWith("[tool result]") || lower.includes("written") || lower.includes("recorded")) div.classList.add("tool-result");
      div.textContent = text;
      pane.appendChild(div);
    }
    if (atBottom) pane.scrollTop = pane.scrollHeight;
    const lc = $("logCount");
    if (lc) lc.textContent = logSeq + " lines";
    pollFailures = 0;
  } catch (e) {
    pollFailures++;
    console.error("logs", e);
  }
}

// ---------- approvals ----------
async function fetchApprovals() {
  try {
    const j = await apiFetch("/approvals");
    const section = $("approvalsSection");
    const list = $("approvalsList");
    if (!section || !list) return;
    if (!j.pending || j.pending.length === 0) {
      section.classList.add("hidden");
      return;
    }
    section.classList.remove("hidden");
    list.innerHTML = "";
    for (const a of j.pending) {
      const row = document.createElement("div");
      row.className = "card";
      row.style.padding = "10px";
      row.style.marginBottom = "8px";
      row.innerHTML = `<div style="font-family:monospace;font-size:0.85rem;color:#f1c40f">${escapeHtml(a.command)}</div>
        <div class="toolbar-row" style="margin-top:6px;">
          <button class="btn btn-success small" onclick="decideApproval('${a.id}', true)">Allow</button>
          <button class="btn btn-danger small" onclick="decideApproval('${a.id}', false)">Block</button>
        </div>`;
      list.appendChild(row);
    }
    pollFailures = 0;
  } catch (e) {
    pollFailures++;
    console.error("approvals", e);
  }
}

async function decideApproval(aid, decision) {
  try {
    await apiFetch(`/approvals/${aid}`, { method: "POST", body: JSON.stringify({ decision }) });
    await fetchApprovals();
    showToast(decision ? "Command allowed" : "Command blocked", "success");
  } catch (e) {
    showToast("Failed to send approval", "error");
  }
}

// ---------- files ----------
async function listRoot() {
  try {
    const j = await apiFetch("/files/root");
    renderFileList("root", j.items || j.files || []);
  } catch (e) {
    const pane = $("fileList");
    if (pane) pane.innerHTML = `<div class="muted">Error loading files: ${escapeHtml(String(e))}</div>`;
  }
}

async function listExp(path = "") {
  try {
    const j = await apiFetch(`/files/exp?path=${encodeURIComponent(path)}`);
    let items = Array.isArray(j.items) ? j.items : [];
    if (path) items = [{ name: "..", is_dir: true, up: true }, ...items];
    renderFileList("exp", items, path);
  } catch (e) {
    const pane = $("fileList");
    if (pane) pane.innerHTML = `<div class="muted">Error loading files: ${escapeHtml(String(e))}</div>`;
  }
}

function renderFileList(type, items, expPath = "") {
  const pane = $("fileList");
  if (!pane) return;
  pane.innerHTML = "";
  const header = document.createElement("div");
  header.className = "file-item";
  header.innerHTML = `<span class="name"><strong>Name</strong></span><span class="size">${type === "exp" ? "ExperDir" : "Workspace root"}</span>`;
  pane.appendChild(header);
  for (const item of items) {
    const name = typeof item === "string" ? item : item.name;
    const isDir = typeof item === "object" && (item.is_dir || item.up);
    const el = document.createElement("div");
    el.className = "file-item";
    el.innerHTML = `<span class="name">${isDir ? "📂 " : "📄 "}${escapeHtml(name)}</span><span class="size">${isDir ? "folder" : "file"}</span>`;
    el.onclick = () => {
      if (type === "exp") {
        if (isDir) {
          const next = name === ".."
            ? expPath.split("/").filter(Boolean).slice(0, -1).join("/")
            : (expPath ? expPath + "/" + name : name);
          listExp(next);
        } else {
          openFile(type, name, expPath);
        }
      } else if (isDir) {
        if (name === "ExperDir") selectTab("exp");
        else showToast("Only ExperDir is browsable by the agent.", "info");
      } else {
        openFile(type, name, expPath);
      }
    };
    pane.appendChild(el);
  }
}

function selectTab(name) {
  document.querySelectorAll(".tab").forEach(x => x.classList.toggle("active", x.dataset.tab === name));
  if (name === "root") listRoot();
  else listExp();
}

async function openFile(type, name, expPath) {
  currentFile = { type, path: expPath ? expPath + "/" + name : name };
  let url;
  if (type === "root") url = `/files/root/read?name=${encodeURIComponent(currentFile.path)}`;
  else url = `/files/exp/read?path=${encodeURIComponent(currentFile.path)}`;
  try {
    const j = await apiFetch(url);
    if (j.error) { showToast("Error: " + j.error, "error"); return; }
    if ($("filePath")) $("filePath").textContent = currentFile.path;
    if ($("fileContent")) $("fileContent").value = j.content;
    if ($("fileEditor")) $("fileEditor").classList.remove("hidden");
    if ($("fileList")) $("fileList").classList.add("hidden");
  } catch (e) {
    showToast("Failed to read file", "error");
  }
}

async function saveFile() {
  try {
    const url = currentFile.type === "root" ? "/files/root/write" : "/files/exp/write";
    const key = currentFile.type === "root" ? "name" : "path";
    const payload = { [key]: currentFile.path, content: $("fileContent").value };
    const j = await apiFetch(url, { method: "POST", body: JSON.stringify(payload) });
    if (j.ok) { showToast("Saved", "success"); cancelFile(); }
    else showToast("Save failed: " + j.error, "error");
  } catch (e) {
    showToast("Save failed: " + e.message, "error");
  }
}

function cancelFile() {
  if ($("fileEditor")) $("fileEditor").classList.add("hidden");
  if ($("fileList")) $("fileList").classList.remove("hidden");
  currentFile = { type: null, path: "" };
}

// ---------- agent actions ----------
async function postAction(path, successMsg) {
  try {
    const j = await apiFetch(path, { method: "POST" });
    if (!j.ok) {
      showToast(j.error || "Action failed", "error");
      await poll();
      return false;
    }
    if (successMsg) showToast(successMsg, "success");
    await poll();
    return true;
  } catch (e) {
    showToast((successMsg ? successMsg + " failed: " : "") + (e.message || "Action failed"), "error");
    await poll();
    return false;
  }
}

// ---------- poll ----------
async function poll() {
  await Promise.all([fetchStatus(), fetchLogs(), fetchApprovals()]);
}

function startPolling() {
  if (pollInterval) clearInterval(pollInterval);
  pollInterval = setInterval(() => { if (polling) poll(); }, 1000);
}

// ---------- init ----------
function init() {
  applyTheme(theme);
  const btnTheme = $("btnTheme");
  if (btnTheme) btnTheme.onclick = toggleTheme;

  if (window.__SETUP__) {
    // Setup page — form validation + working buttons
    const form = $("setupForm");
    const btnSubmit = $("btnSubmit");
    const submitHint = $("submitHint");

    // All required field IDs
    const requiredFields = [
      "fieldProblem", "fieldWorkDir",
      "fieldM1Api", "fieldM1Model",
      "fieldM2Api", "fieldM2Model",
      "fieldMaxIter", "fieldPrivilege", "fieldTheme",
    ];

    const fieldErrorIds = {
      "fieldProblem": "errProblem",
      "fieldWorkDir": "errWorkDir",
      "fieldM1Api": "errM1Api",
      "fieldM1Model": "errM1Model",
      "fieldM2Api": "errM2Api",
      "fieldM2Model": "errM2Model",
    };

    function showFieldError(fieldId, show) {
      const errId = fieldErrorIds[fieldId];
      const el = errId ? $(errId) : null;
      const input = $(fieldId);
      if (el) el.style.display = show ? "block" : "none";
      if (input) {
        if (show) input.classList.add("error");
        else input.classList.remove("error");
      }
    }

    function requiredFieldIds() {
      const ids = requiredFields.slice();
      ["1", "2"].forEach(n => {
        const sel = $(`fieldM${n}Api`);
        const p = providers.find(x => x.id === (sel && sel.value));
        if (p && p.needs_key) {
          ids.push(`fieldM${n}ApiKey`);
          if ($(`fieldM${n}ApiKey`)) $(`fieldM${n}ApiKey`).placeholder = "API key (required)";
        }
      });
      return ids;
    }

    function validateForm() {
      let allValid = true;
      ["fieldM1ApiKey", "fieldM2ApiKey"].forEach(id => {
        const el = $(id);
        if (el) el.classList.remove("error");
      });
      requiredFieldIds().forEach(fid => {
        const el = $(fid);
        if (!el) { allValid = false; return; }
        const val = el.value.trim();
        const empty = val === "";
        showFieldError(fid, empty);
        if (empty) allValid = false;
      });
      btnSubmit.disabled = !allValid;
      submitHint.textContent = allValid ? "All fields complete — ready to launch." : "Fill in all required fields above to enable.";
      return allValid;
    }

    [...requiredFields, "fieldM1ApiKey", "fieldM2ApiKey"].forEach(fid => {
      const el = $(fid);
      if (el) {
        el.addEventListener("input", validateForm);
        el.addEventListener("change", validateForm);
      }
    });

    // Provider defaults + live model discovery
    function setModelStatus(n, text) {
      const el = $(`modelStatus${n}`);
      if (el) el.textContent = text || "";
    }

    function currentProvider(n) {
      const sel = $(`fieldM${n}Api`);
      return providers.find(p => p.id === (sel && sel.value)) || null;
    }

    function applyProvider(n, clear) {
      const p = currentProvider(n);
      const base = $(`fieldM${n}BaseUrl`);
      const key = $(`fieldM${n}ApiKey`);
      if (base) {
        base.placeholder = (p && p.base_url) || "https://api.example.com/v1";
        if (clear) base.value = (p && p.base_url) || "";
      }
      const endpoint = $(`endpoint${n}`);
      if (endpoint) endpoint.textContent = (p && p.base_url) || "provider default";
      if (key) key.placeholder = p && p.needs_key ? "API key (required)" : "API key (optional)";
      if (clear) {
        const model = $(`fieldM${n}Model`);
        const list = $(`modelList${n}`);
        if (model) model.value = "";
        if (list) list.innerHTML = "";
        setModelStatus(n, "");
      }
    }

    async function fetchModels(n) {
      const p = currentProvider(n);
      const base = $(`fieldM${n}BaseUrl`);
      const key = $(`fieldM${n}ApiKey`);
      const list = $(`modelList${n}`);
      if (!p || !list) return;
      const apiKey = key ? key.value.trim() : "";
      if (p.needs_key && !apiKey) {
        setModelStatus(n, "Enter the API key to load models.");
        return;
      }
      setModelStatus(n, "Loading models…");
      const refresh = $(`btnModels${n}`);
      if (refresh) refresh.disabled = true;
      try {
        const j = await apiFetch("/api/models", {
          method: "POST",
          body: JSON.stringify({
            api: p.id,
            base_url: base ? base.value.trim() : "",
            api_key: apiKey,
          }),
        });
        const models = (j && Array.isArray(j.models)) ? j.models : [];
        list.innerHTML = "";
        models.forEach(m => {
          const opt = document.createElement("option");
          opt.value = m;
          list.appendChild(opt);
        });
        if (!j || !j.ok) {
          setModelStatus(n, (j && j.error) || "Could not load models.");
        } else {
          setModelStatus(n, `${models.length} model${models.length === 1 ? "" : "s"} available — click the field to pick one.`);
          const model = $(`fieldM${n}Model`);
          if (model && !model.value.trim() && models.length === 1) model.value = models[0];
        }
      } catch (e) {
        console.error("models", e);
        setModelStatus(n, "Could not load models — type the model name.");
      } finally {
        if (refresh) refresh.disabled = false;
        validateForm();
      }
    }

    // Load providers
    loadProviders().then(() => {
      renderProviderSelects();
      ["1", "2"].forEach(n => {
        applyProvider(n, false);
        const sel = $(`fieldM${n}Api`);
        if (sel) {
          sel.onchange = () => {
            applyProvider(n, true);
            validateForm();
            fetchModels(n);
          };
        }
        const base = $(`fieldM${n}BaseUrl`);
        if (base) base.addEventListener("input", debounce(() => fetchModels(n), 700));
        const key = $(`fieldM${n}ApiKey`);
        if (key) key.addEventListener("input", debounce(() => fetchModels(n), 700));
        const refresh = $(`btnModels${n}`);
        if (refresh) refresh.onclick = () => fetchModels(n);
        fetchModels(n);
      });
      validateForm();
    }).catch(() => validateForm());

    // Folder picker button
    $("btnPickFolder").onclick = async () => {
      await pickFolder();
      validateForm();
    };

    // Custom provider card
    const card = $("customProviderCard");
    const btnAdd1 = $("btnAddProv1");
    const btnAdd2 = $("btnAddProv2");
    const btnSave = $("btnSaveProv");
    const btnCancel = $("btnCancelProv");
    const errProvCard = $("errProvCard");

    let addSlot = "1";
    function showCard() { if (card) card.style.display = "block"; }
    function hideCard() { if (card) card.style.display = "none"; if (errProvCard) errProvCard.style.display = "none"; }

    if (btnAdd1) btnAdd1.onclick = () => { addSlot = "1"; showCard(); };
    if (btnAdd2) btnAdd2.onclick = () => { addSlot = "2"; showCard(); };
    if (btnCancel) btnCancel.onclick = hideCard;

    if (btnSave) {
      btnSave.onclick = async () => {
        const id = $("cProvId").value.trim();
        const name = $("cProvName").value.trim();
        const base_url = $("cProvBaseUrl").value.trim();
        const default_model = $("cProvModel").value.trim();
        const needs_key = $("cProvKey").checked;

        if (!id || !name || !base_url) {
          errProvCard.textContent = "Provider ID, Display name, and Base URL are required.";
          errProvCard.style.display = "block";
          return;
        }
        errProvCard.style.display = "none";

        const data = { id, name, base_url, default_model, needs_key };
        try {
          const j = await apiFetch("/api/providers", { method: "POST", body: JSON.stringify(data) });
          if (j.ok) {
            providers = await apiFetch("/api/providers");
            renderProviderSelects();
            const newId = j.provider && j.provider.id;
            const sel = $(`fieldM${addSlot}Api`);
            if (newId && sel) {
              sel.value = newId;
              applyProvider(addSlot, true);
              validateForm();
              fetchModels(addSlot);
            }
            hideCard();
            [ $("cProvId"), $("cProvName"), $("cProvBaseUrl"), $("cProvModel") ].forEach(el => el.value = "");
            if ($("cProvKey")) $("cProvKey").checked = false;
            showToast("Provider added: " + name, "success");
          } else {
            errProvCard.textContent = j.error || "Failed to add provider.";
            errProvCard.style.display = "block";
          }
        } catch (e) {
          showToast("Error adding provider", "error");
          errProvCard.textContent = "Error adding provider.";
          errProvCard.style.display = "block";
        }
      };
    }

    // Form submit — client-side validation before POST
    form.onsubmit = (e) => {
      if (!validateForm()) {
        e.preventDefault();
        showToast("Please fill in all required fields.", "error");
        return false;
      }
    };

    return;
  }

  // Dashboard page
  const status = window.__INIT_STATUS__ || "idle";
  const badge = $("statusBadge");
  const badge2 = $("statusBadge2");
  if (badge) { badge.textContent = status; badge.className = "badge " + status; }
  if (badge2) { badge2.textContent = status; badge2.className = "badge " + status; }
  if ($("problemText")) $("problemText").textContent = window.__INIT_PROBLEM__ || "";
  const running = status === "running";
  const paused = status === "paused";
  setBtn("btnStart", running || paused);
  setBtn("btnPause", !running);
  setBtn("btnResume", !paused);
  setBtn("btnStop", !running && !paused);
  setBtn("btnReset", !running && !paused);

  // Button wiring
  if ($("btnStart")) $("btnStart").onclick = async () => { await postAction("/agent/start", "Agent started"); };
  if ($("btnPause")) $("btnPause").onclick = async () => { await postAction("/agent/pause", "Paused"); };
  if ($("btnResume")) $("btnResume").onclick = async () => { await postAction("/agent/resume", "Resumed"); };
  if ($("btnStop")) $("btnStop").onclick = async () => { await postAction("/agent/stop", "Stopped"); };
  if ($("btnReset")) $("btnReset").onclick = async () => {
    const ok = await postAction("/agent/reset", "Reset");
    if (ok) { if ($("logs")) $("logs").innerHTML = ""; logSeq = 0; if ($("logCount")) $("logCount").textContent = "0 lines"; }
  };
  if ($("btnSetup")) $("btnSetup").onclick = () => { location.href = "/setup"; };
  if ($("btnClearLogs")) $("btnClearLogs").onclick = async () => {
    try {
      const j = await apiFetch("/agent/logs/clear", { method: "POST" });
      logSeq = typeof j.seq === "number" ? j.seq : 0;
      if ($("logs")) $("logs").innerHTML = "";
      if ($("logCount")) $("logCount").textContent = "0 lines";
      showToast("Logs cleared", "success");
    } catch (e) {
      showToast("Failed to clear logs: " + e.message, "error");
    }
  };
  if ($("btnRefreshFiles")) $("btnRefreshFiles").onclick = () => { const active = document.querySelector(".tab.active"); if (active && active.dataset.tab === "root") listRoot(); else listExp(); };
  if ($("btnCancelFile")) $("btnCancelFile").onclick = cancelFile;
  if ($("btnSaveFile")) $("btnSaveFile").onclick = saveFile;
  document.querySelectorAll(".tab").forEach(t => t.onclick = () => selectTab(t.dataset.tab));

  startPolling();
  poll();
  listRoot();
}
init();

// Handle page visibility - pause polling when hidden (dashboard only)
if (!window.__SETUP__) {
  document.addEventListener("visibilitychange", () => {
    polling = !document.hidden;
    if (!document.hidden) poll();
  });
}
