#!/usr/bin/env python3
"""GPS Web GUI — Flask server. Localhost web interface for the General Problem Solver."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from flask import Flask, render_template, request, redirect, url_for, jsonify

from config import AppConfig, ModelConfig, ModelEntry
from llm import list_models
from agent import Agent
from web_control import WebControl
from web_animator import WebAnimator
from workspace import Workspace

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

app = Flask(
    __name__,
    template_folder=os.path.join(FRONTEND_DIR, "templates"),
    static_folder=os.path.join(FRONTEND_DIR, "static"),
)
app.secret_key = os.environ.get("GPS_SECRET_KEY", "gps-dev-secret-change-me")

# --- built-in providers ---
DEFAULT_PROVIDERS = {
    "openai": {"name": "OpenAI", "default_base_url": "https://api.openai.com/v1", "default_model": "gpt-4o-mini", "needs_key": True},
    "ollama": {"name": "Ollama", "default_base_url": "http://localhost:11434", "default_model": "llama3.2", "needs_key": False},
    "lmstudio": {"name": "LM Studio", "default_base_url": "http://localhost:1234/v1", "default_model": "local-model", "needs_key": False},
    "anthropic": {"name": "Anthropic", "default_base_url": "https://api.anthropic.com/v1", "default_model": "claude-3-haiku-20240307", "needs_key": True},
    "google": {"name": "Google", "default_base_url": "https://generativelanguage.googleapis.com/v1beta", "default_model": "gemini-1.5-flash", "needs_key": True},
    "groq": {"name": "Groq", "default_base_url": "https://api.groq.com/openai/v1", "default_model": "llama-3.1-8b-instant", "needs_key": True},
}

CUSTOM_PROVIDERS = []


def list_providers():
    providers = []
    for pid, info in DEFAULT_PROVIDERS.items():
        providers.append({"id": pid, "name": info["name"], "base_url": info["default_base_url"],
                          "default_model": info["default_model"], "needs_key": info["needs_key"], "custom": False})
    for p in CUSTOM_PROVIDERS:
        providers.append({**p, "custom": True})
    return providers


class AppState:
    """Thread-safe application state."""
    def __init__(self):
        # RLock: lifecycle methods call other guarded methods (e.g. start_agent
        # -> is_configured), which would deadlock with a plain Lock.
        self._lock = threading.RLock()
        self.control = None
        self.animator = None
        self.agent_thread = None
        self.config = None
        self.problem = None
        self.theme = "dark"
        self.status = "idle"  # idle | running | paused | stopped | finished | error
        self.log_seq = 0
        self.started_at = None
        self.error_message = None

    # ---- config / setup ----
    def set_config(self, config, problem, theme):
        with self._lock:
            self.config = config
            self.problem = problem
            self.theme = theme
            self.control = WebControl(config.model1, config.model2)
            self.animator = WebAnimator(control=self.control)
            self.status = "idle"
            self.agent_thread = None
            self.log_seq = 0
            self.started_at = None
            self.error_message = None

    def is_configured(self):
        with self._lock:
            return self.config is not None and self.control is not None

    def is_running(self):
        with self._lock:
            return self.agent_thread is not None and self.agent_thread.is_alive()

    def get_config(self):
        with self._lock:
            return self.config

    def get_view(self):
        with self._lock:
            return self.config, self.problem, self.status, self.theme

    # ---- agent lifecycle ----
    def start_agent(self):
        with self._lock:
            if self.agent_thread is not None and self.agent_thread.is_alive():
                return False, "Agent already running"
            if not self.is_configured():
                return False, "Not configured"
            if self.control.is_stopped():
                self.control.reset()
            self.status = "running"
            self.error_message = None
            self.started_at = time.time()
            t = threading.Thread(target=self._run_agent, daemon=True)
            self.agent_thread = t
            t.start()
            return True, None

    def _run_agent(self):
        errored = False
        try:
            with self._lock:
                cfg = self.config
                problem = self.problem
                control = self.control
                animator = self.animator
            agent = Agent(cfg, animator, control, web_mode=True)
            agent.run(problem)
        except Exception as exc:  # noqa: BLE001
            errored = True
            with self._lock:
                if self.control:
                    self.control.log(f"[system] agent error: {exc}")
                self.error_message = str(exc)
        finally:
            with self._lock:
                if errored:
                    self.status = "error"
                elif self.control is not None:
                    self.status = "stopped" if self.control.is_stopped() else "finished"
                self.agent_thread = None

    def pause_agent(self):
        with self._lock:
            if not self.control or self.status != "running":
                return False, "Agent is not running"
            self.control.pause()
            self.status = "paused"
            return True, None

    def resume_agent(self):
        with self._lock:
            if not self.control or self.status != "paused":
                return False, "Agent is not paused"
            self.control.resume()
            self.status = "running"
            return True, None

    def stop_agent(self):
        with self._lock:
            if not self.control or self.status not in ("running", "paused"):
                return False, "Agent is not running"
            self.control.stop()
            self.status = "stopped"
            return True, None

    def reset(self):
        with self._lock:
            if self.agent_thread is not None and self.agent_thread.is_alive():
                return False, "Stop the agent before resetting"
            if self.control is not None:
                self.control.reset()
            if self.animator is not None:
                self.animator.clear()
            self.status = "idle"
            self.error_message = None
            self.log_seq = 0
            return True, None

    def clear_logs(self) -> int:
        with self._lock:
            if self.control is not None:
                self.control.clear_logs()
            if self.animator is not None:
                self.animator.clear()
            self.log_seq = 0
        return 0

    def get_status(self):
        with self._lock:
            control = self.control
        m1 = m2 = None
        if control:
            try:
                m1 = control.current_entry("1")
                m2 = control.current_entry("2")
            except Exception:
                pass
        with self._lock:
            return {
                "status": self.status,
                "m1": f"{m1.api}/{m1.model}" if m1 else None,
                "m2": f"{m2.api}/{m2.model}" if m2 else None,
                "problem": self.problem,
                "error": self.error_message,
                "started_at": self.started_at,
            }

    def get_logs(self, since=0):
        with self._lock:
            control = self.control
        if not control:
            return {"logs": [], "seq": 0}
        new_logs = control.get_logs_since(since)
        last = control.last_seq()
        with self._lock:
            self.log_seq = last
        return {"logs": new_logs, "seq": last}

    def get_approvals(self):
        with self._lock:
            control = self.control
        if not control:
            return {"pending": []}
        return {"pending": control.get_pending()}

    def decide_approval(self, aid, decision):
        with self._lock:
            control = self.control
        if control:
            control.approve(aid, decision)
        return {"ok": True}


state = AppState()


# ---------- routes ----------

@app.route("/")
def index():
    if state.is_configured():
        return redirect(url_for("dashboard"))
    return redirect(url_for("setup"))


ALLOWED_PRIVILEGE = {"ask", "allow_all", "block_all"}
ALLOWED_THEME = {"dark", "light"}


def _setup_context(form) -> dict:
    providers = list_providers()
    return {"providers": providers, "provider_map": {p["id"]: p for p in providers}, "form": form}


def _form_error(message: str, status: int = 400):
    return render_template("setup.html", **_setup_context(request.form), error=message), status


@app.route("/setup", methods=["GET", "POST"])
def setup():
    if request.method == "GET":
        return render_template("setup.html", **_setup_context({}))

    if state.is_running():
        return _form_error("Stop the running agent before changing the configuration.")

    work_dir = os.path.expanduser((request.form.get("work_dir") or "").strip() or "./gps_workspace")
    problem = (request.form.get("problem") or "").strip()
    if not problem:
        return _form_error("Problem is required.")
    if os.path.exists(work_dir) and not os.path.isdir(work_dir):
        return _form_error("Working directory points to a file, not a folder.")

    privilege = request.form.get("privilege", "allow_all")
    if privilege not in ALLOWED_PRIVILEGE:
        return _form_error("Invalid privilege mode.")

    theme = request.form.get("theme", "dark")
    if theme not in ALLOWED_THEME:
        return _form_error("Invalid theme.")

    provider_ids = {p["id"] for p in list_providers()}

    def _model_config(prefix: str, label: str):
        api = (request.form.get(f"{prefix}_api") or "").strip()
        if api not in provider_ids:
            return None, f"{label}: choose a valid API provider."
        base_url = (request.form.get(f"{prefix}_base_url") or "").strip()
        api_key = (request.form.get(f"{prefix}_api_key") or "").strip()
        model = (request.form.get(f"{prefix}_model") or "").strip()
        try:
            temperature = float(request.form.get(f"{prefix}_temperature", "0.3"))
        except (TypeError, ValueError):
            return None, f"{label}: temperature must be a number."
        try:
            max_tokens = int(request.form.get(f"{prefix}_max_tokens", "4096"))
        except (TypeError, ValueError):
            return None, f"{label}: max tokens must be a whole number."
        if temperature < 0:
            return None, f"{label}: temperature cannot be negative."
        if max_tokens <= 0:
            return None, f"{label}: max tokens must be positive."
        prov = next(p for p in list_providers() if p["id"] == api)
        base_url = base_url or prov["base_url"]
        model = model or prov["default_model"]
        if not base_url:
            return None, f"{label}: base URL is required."
        if not model:
            return None, f"{label}: model name is required."
        if prov["needs_key"] and not api_key:
            return None, f"{label}: API key is required for {prov['name']}."
        entry = ModelEntry(api=api, base_url=base_url, api_key=api_key, model=model)
        return ModelConfig(models=[entry], current_index=0,
                            temperature=temperature, max_tokens=max_tokens), None

    model1, err1 = _model_config("m1", "Model 1")
    if err1:
        return _form_error(err1)
    model2, err2 = _model_config("m2", "Model 2")
    if err2:
        return _form_error(err2)

    try:
        max_iterations = int(request.form.get("max_iterations", "50"))
    except (TypeError, ValueError):
        max_iterations = 50
    max_iterations = max(1, min(max_iterations, 1000))

    enable_search = request.form.get("enable_search") == "on"

    cfg = AppConfig(
        work_dir=work_dir,
        model1=model1,
        model2=model2,
        privilege_mode=privilege,
        enable_search=enable_search,
        max_iterations=max_iterations,
    )

    try:
        Workspace(cfg)
    except OSError as exc:
        return _form_error(f"Cannot use working directory: {exc}")

    state.set_config(cfg, problem, theme)
    return redirect(url_for("dashboard"))


@app.route("/dashboard")
def dashboard():
    if not state.is_configured():
        return redirect(url_for("setup"))
    cfg, problem, status, theme = state.get_view()
    return render_template("dashboard.html", config=cfg, problem=problem, status=status, theme=theme)


# ---------- providers API ----------

@app.route("/api/providers", methods=["GET"])
def api_providers():
    return jsonify(list_providers())


@app.route("/api/models", methods=["POST"])
def api_models():
    data = request.get_json(silent=True) or {}
    api = (data.get("api") or "").strip()
    prov = next((p for p in list_providers() if p["id"] == api), None)
    if prov is None:
        return jsonify({"ok": False, "models": [], "error": "Unknown provider."})
    base_url = (data.get("base_url") or "").strip() or prov["base_url"]
    api_key = (data.get("api_key") or "").strip()
    if not base_url:
        return jsonify({"ok": False, "models": [], "error": "API URL is required."})
    if prov["needs_key"] and not api_key:
        return jsonify({"ok": False, "models": [], "error": "Enter the API key to load models."})
    models = sorted({m for m in list_models(ModelEntry(
        api=api, base_url=base_url, api_key=api_key, model="")) if m})
    if not models:
        return jsonify({"ok": False, "models": [],
                        "error": "No models returned — check the URL/key, or type a model name."})
    return jsonify({"ok": True, "models": models})


@app.route("/api/providers", methods=["POST"])
def api_add_provider():
    data = request.get_json(silent=True) or {}
    pid = (data.get("id") or "").strip().lower().replace(" ", "-")
    name = (data.get("name") or "").strip()
    base_url = (data.get("base_url") or "").strip()
    default_model = (data.get("default_model") or "").strip()
    needs_key = bool(data.get("needs_key", False))
    if not pid or not name or not base_url:
        return jsonify({"ok": False, "error": "id, name and base_url are required"}), 400
    if pid in DEFAULT_PROVIDERS or any(p["id"] == pid for p in CUSTOM_PROVIDERS):
        return jsonify({"ok": False, "error": "provider id already exists"}), 400
    CUSTOM_PROVIDERS.append({
        "id": pid, "name": name, "base_url": base_url,
        "default_model": default_model, "needs_key": needs_key,
    })
    return jsonify({"ok": True, "provider": CUSTOM_PROVIDERS[-1]})


# ---------- native folder picker ----------

def _pick_folder_native(start_dir: str):
    """Open a native folder chooser on the local desktop.

    Returns (ok, path, error). error=None with ok=False means the user cancelled.
    """
    start_dir = os.path.expanduser(start_dir or "~")
    if not os.path.isdir(start_dir):
        start_dir = os.path.expanduser("~")
    start_dir = start_dir.rstrip("/") or "/"

    # KDE first (kdialog), then GNOME/generic (zenity).
    candidates = [
        ("kdialog", ["kdialog", "--title", "Choose GPS working folder",
                     "--getexistingdirectory", start_dir]),
        ("zenity", ["zenity", "--file-selection", "--directory",
                    "--title=Choose GPS working folder", f"--filename={start_dir}/"]),
    ]
    problems = []
    for tool, cmd in candidates:
        if shutil.which(tool) is None:
            continue
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            return False, None, "Folder dialog timed out."
        except OSError as exc:  # no display, missing runtime dir, etc.
            problems.append(f"{tool}: {exc}")
            continue
        if proc.returncode == 0:
            path = proc.stdout.strip()
            if path and os.path.isdir(path):
                return True, path, None
            return False, None, "Selected path is not a folder."
        stderr = (proc.stderr or "").strip()
        # Exit code 1 is "cancel" for both dialogs; a silent failure is cancelled too.
        if proc.returncode == 1 and ("cancel" in stderr.lower() or not stderr):
            return False, None, None
        problems.append(f"{tool}: {stderr or f'exit code {proc.returncode}'}")
    if problems:
        return False, None, "Folder dialog failed: " + "; ".join(problems)
    return False, None, "No native folder dialog found (install kdialog or zenity)."


@app.route("/api/pick-folder", methods=["POST"])
def api_pick_folder():
    data = request.get_json(silent=True) or {}
    ok, path, err = _pick_folder_native(data.get("start", ""))
    return jsonify({"ok": ok, "path": path, "error": err, "canceled": (not ok and err is None)})


# ---------- agent lifecycle ----------

@app.route("/agent/start", methods=["POST"])
def agent_start():
    ok, err = state.start_agent()
    if not ok:
        return jsonify({"ok": False, "error": err}), 400
    return jsonify({"ok": True})


@app.route("/agent/status")
def agent_status():
    return jsonify(state.get_status())


@app.route("/agent/logs")
def agent_logs():
    try:
        since = max(0, int(request.args.get("since", "0")))
    except (TypeError, ValueError):
        since = 0
    return jsonify(state.get_logs(since))


@app.route("/agent/logs/clear", methods=["POST"])
def agent_logs_clear():
    return jsonify({"ok": True, "seq": state.clear_logs()})


@app.route("/agent/pause", methods=["POST"])
def agent_pause():
    ok, err = state.pause_agent()
    return jsonify({"ok": ok, "error": err}), (200 if ok else 400)


@app.route("/agent/resume", methods=["POST"])
def agent_resume():
    ok, err = state.resume_agent()
    return jsonify({"ok": ok, "error": err}), (200 if ok else 400)


@app.route("/agent/stop", methods=["POST"])
def agent_stop():
    ok, err = state.stop_agent()
    return jsonify({"ok": ok, "error": err}), (200 if ok else 400)


@app.route("/agent/reset", methods=["POST"])
def agent_reset():
    ok, err = state.reset()
    payload = {"ok": ok, "error": err, "seq": state.get_logs(0)["seq"]}
    return jsonify(payload), (200 if ok else 400)


# ---------- privilege approvals ----------

@app.route("/approvals")
def approvals():
    return jsonify(state.get_approvals())


@app.route("/approvals/<aid>", methods=["POST"])
def approval_decision(aid):
    data = request.get_json(silent=True) or {}
    raw = data.get("decision", False)
    if isinstance(raw, str):
        decision = raw.strip().lower() in ("1", "true", "yes", "allow", "approved")
    else:
        decision = bool(raw)
    state.decide_approval(aid, decision)
    return jsonify({"ok": True})


# ---------- files ----------

@app.route("/files/root")
def files_root():
    cfg = state.get_config()
    if not cfg:
        return jsonify({"error": "not configured"}), 400
    ws = Workspace(cfg)
    names = ws.list_root()
    items = [{"name": n, "is_dir": os.path.isdir(os.path.join(cfg.work_dir, n))} for n in names]
    return jsonify({"files": names, "items": items})


@app.route("/files/root/read")
def files_root_read():
    name = request.args.get("name", "")
    cfg = state.get_config()
    if not cfg:
        return jsonify({"error": "not configured"}), 400
    ws = Workspace(cfg)
    try:
        content = ws.read_root_file(name)
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400
    return jsonify({"name": name, "content": content})


@app.route("/files/root/write", methods=["POST"])
def files_root_write():
    data = request.get_json(silent=True) or {}
    name = data.get("name", "")
    content = data.get("content", "")
    cfg = state.get_config()
    if not cfg:
        return jsonify({"error": "not configured"}), 400
    ws = Workspace(cfg)
    try:
        ws.write_root_file(name, content)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True})


@app.route("/files/exp")
def files_exp():
    path = request.args.get("path", "")
    cfg = state.get_config()
    if not cfg:
        return jsonify({"error": "not configured"}), 400
    ws = Workspace(cfg)
    try:
        names = ws.list_exp_dir(path)
        base = os.path.join(cfg.exp_dir, path)
        items = [{"name": n, "is_dir": os.path.isdir(os.path.join(base, n))} for n in names]
    except Exception as exc:  # noqa: BLE001
        return jsonify({"error": str(exc)}), 400
    return jsonify({"path": path, "items": items})


@app.route("/files/exp/read")
def files_exp_read():
    path = request.args.get("path", "")
    cfg = state.get_config()
    if not cfg:
        return jsonify({"error": "not configured"}), 400
    ws = Workspace(cfg)
    try:
        content = ws.read_exp_file(path)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400
    return jsonify({"path": path, "content": content})


@app.route("/files/exp/write", methods=["POST"])
def files_exp_write():
    data = request.get_json(silent=True) or {}
    path = data.get("path") or data.get("name") or ""
    content = data.get("content", "")
    cfg = state.get_config()
    if not cfg:
        return jsonify({"error": "not configured"}), 400
    ws = Workspace(cfg)
    try:
        ws.write_exp_file(path, content)
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    return jsonify({"ok": True})


@app.route("/health")
def health():
    status = state.get_status()["status"]
    return jsonify({"ok": True, "status": status, "configured": state.is_configured()})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
