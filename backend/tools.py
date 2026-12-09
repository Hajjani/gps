"""Tools available to the models: search, command execution, file operations."""

from __future__ import annotations

import html
import os
import re
import shlex
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from animator import Animator
from config import AppConfig
from workspace import Workspace


def _as_text(value) -> str:
    """Normalize captured process output (str or bytes) to text."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "ignore")
    return str(value)


@dataclass
class ToolResult:
    ok: bool
    output: str
    error: str = ""
    privileged: bool = False
    finish: bool = False


class PrivilegeGate:
    """Handles privilege escalation prompts for model commands."""

    def __init__(self, mode: str, animator: Animator, tui_mode: bool = False,
                 control=None, web_mode: bool = False):
        self.mode = mode  # "ask" | "allow_all" | "block_all"
        self.animator = animator
        self.tui_mode = tui_mode
        self.control = control
        self.web_mode = web_mode
        self._allow_all = mode == "allow_all"
        self._block_all = mode == "block_all"

    def request(self, command: str) -> bool:
        if self._block_all:
            self.animator.log_line(f"🔒 Blocked privileged command: {command}")
            return False
        if self._allow_all:
            self.animator.log_line(f"🔓 Allowed privileged command (auto): {command}")
            return True
        if self.web_mode and self.control is not None:
            aid = self.control.request_approval(command)
            self.animator.log_line(f"🔑 Privileged command pending approval: {command} (id={aid})")
            return self.control.wait_for_approval(aid)
        if self.tui_mode:
            # In TUI mode we cannot block on terminal input; auto-allow and log.
            self.animator.log_line(f"🔓 Auto-allowed privileged command (TUI): {command}")
            return True
        self.animator.log_line(f"🔑 Privileged command requested: {command}")
        ans = input("  Allow this privileged command? [y]es / [n]o / [a]llow all / [b]lock all: ").strip().lower()
        if ans in ("a", "allow", "allow all"):
            self._allow_all = True
            self.animator.log_line("🔓 Switching to allow-all mode for remaining commands.")
            return True
        if ans in ("b", "block", "block all"):
            self._block_all = True
            self.animator.log_line("🔒 Switching to block-all mode for remaining commands.")
            return False
        return ans in ("y", "yes", "")


class CommandRunner:
    def __init__(self, cfg: AppConfig, workspace: Workspace, animator: Animator, gate: PrivilegeGate):
        self.cfg = cfg
        self.workspace = workspace
        self.animator = animator
        self.gate = gate

    def is_privileged(self, cmd: str) -> bool:
        try:
            tokens = shlex.split(cmd)
        except ValueError:
            return True  # malformed command: make the user confirm it
        if not tokens:
            return False
        binary = os.path.basename(tokens[0])
        privileged_bins = {"sudo", "su", "doas", "pkexec", "runas"}
        if binary in privileged_bins:
            return True
        # Writes to system paths: match whole prefixes, not substrings.
        joined = " ".join(tokens)
        system_roots = ("/etc", "/usr", "/bin", "/sbin", "/boot", "/root", "/var/lib", "/opt")
        for root in system_roots:
            if re.search(rf"(?<![\w/]){re.escape(root)}(?:/|\b)", joined):
                return True
        return False

    def run(self, command: str, timeout: int = 120, cwd: Optional[str] = None) -> ToolResult:
        work_cwd = cwd or self.cfg.work_dir
        privileged = self.is_privileged(command)
        if privileged and not self.gate.request(command):
            return ToolResult(ok=False, output="", error="Blocked by user (privilege gate).", privileged=True)

        self.animator.log_line(f"$ {command}")
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=work_cwd,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            out = _as_text(getattr(exc, "stdout", None))
            err = _as_text(getattr(exc, "stderr", None))
            return ToolResult(ok=False, output=out, error=f"Command timed out after {timeout}s. {err}".strip(), privileged=privileged)
        except FileNotFoundError as exc:
            return ToolResult(ok=False, output="", error=f"Command not found: {exc}", privileged=privileged)

        combined = proc.stdout
        if proc.stderr:
            combined += "\n--- STDERR ---\n" + proc.stderr
        ok = proc.returncode == 0
        self.animator.log_line(f"exit code: {proc.returncode}")
        return ToolResult(ok=ok, output=combined, error="" if ok else f"exit code {proc.returncode}", privileged=privileged)


def is_blocked_page(text: str) -> bool:
    """Detect CAPTCHA / bot blocking / error pages from DuckDuckGo HTML."""
    low = text.lower()
    indicators = [
        "captcha",
        "unusual traffic",
        "automated queries",
        "robot",
        "bot detected",
        "access denied",
        "forbidden",
        "403",
        "429",
        "too many requests",
        "blocked",
        "verify you are human",
        "anomaly",
    ]
    return any(ind in low for ind in indicators)


class DuckDuckGoSearch:
    def __init__(self, animator: Animator):
        self.animator = animator
        self._ua = (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
        )

    def search(self, query: str, max_results: int = 5) -> ToolResult:
        self.animator.log_line(f"[search] {query}")
        url = "https://duckduckgo.com/html/?q=" + urllib.parse.quote(query)
        req = urllib.request.Request(url, headers={"User-Agent": self._ua})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as exc:
            return ToolResult(ok=False, output="", error=f"HTTP {exc.code}")
        except urllib.error.URLError as exc:
            return ToolResult(ok=False, output="", error=f"Connection error: {exc}")

        if is_blocked_page(body):
            return ToolResult(ok=False, output="", error="Search page blocked (CAPTCHA/bot detection). Removed page.")

        results = self._parse_results(body, max_results)
        if not results:
            return ToolResult(ok=True, output="No results found.", error="")
        lines = []
        for i, r in enumerate(results, 1):
            lines.append(f"{i}. {r['title']}\n   {r['url']}\n   {r['snippet']}")
        return ToolResult(ok=True, output="\n\n".join(lines))

    @staticmethod
    def _parse_results(body: str, max_results: int) -> list[dict]:
        results = []
        # Simple regex extraction of result links/snippets
        for m in re.finditer(
            r'<a rel="nofollow" class="result__a" href="([^"]+)">(.*?)</a>.*?<a class="result__snippet".*?>(.*?)</a>',
            body,
            re.DOTALL,
        ):
            url = html.unescape(m.group(1))
            title = re.sub(r"<.*?>", "", m.group(2))
            title = html.unescape(title).strip()
            snippet = re.sub(r"<.*?>", "", m.group(3))
            snippet = html.unescape(snippet).strip()
            if url and title:
                results.append({"url": url, "title": title, "snippet": snippet})
            if len(results) >= max_results:
                break
        return results


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict
    handler: Callable[..., ToolResult]


class ToolRegistry:
    def __init__(self, cfg: AppConfig, workspace: Workspace, animator: Animator, tui_mode: bool = False,
                 control=None, web_mode: bool = False):
        self.cfg = cfg
        self.workspace = workspace
        self.animator = animator
        self.gate = PrivilegeGate(cfg.privilege_mode, animator, tui_mode=tui_mode,
                                  control=control, web_mode=web_mode)
        self.runner = CommandRunner(cfg, workspace, animator, self.gate)
        self.search = DuckDuckGoSearch(animator)
        self._tools: dict[str, ToolSpec] = {}
        self._register()

    def _register(self) -> None:
        # File tools (restricted to ExperDir)
        self._add(
            "write_file",
            "Write content to a file inside ExperDir.",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside ExperDir"},
                    "content": {"type": "string", "description": "File content"},
                },
                "required": ["path", "content"],
            },
            self._write_file,
        )
        self._add(
            "read_file",
            "Read a file from ExperDir.",
            {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Relative path inside ExperDir"}},
                "required": ["path"],
            },
            self._read_file,
        )
        self._add(
            "append_file",
            "Append content to a file in ExperDir.",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Relative path inside ExperDir"},
                    "content": {"type": "string", "description": "Content to append"},
                },
                "required": ["path", "content"],
            },
            self._append_file,
        )
        self._add(
            "list_dir",
            "List contents of a directory inside ExperDir.",
            {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Relative path inside ExperDir (default '.')"}},
            },
            self._list_dir,
        )
        # Command execution
        self._add(
            "run_command",
            "Run a shell command inside the work directory. May require privilege approval.",
            {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to run"},
                    "timeout": {"type": "integer", "description": "Timeout in seconds (default 120)"},
                },
                "required": ["command"],
            },
            self._run_command,
        )
        # Search
        self._add(
            "search_web",
            "Search the web using DuckDuckGo. Returns titles, URLs, snippets.",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query"},
                    "max_results": {"type": "integer", "description": "Max results (default 5)"},
                },
                "required": ["query"],
            },
            self._search_web,
        )
        # Knowledge / steps / help / log root files
        self._add(
            "write_knowledge",
            "Append a finding/result to knowledge.md at workspace root.",
            {
                "type": "object",
                "properties": {"content": {"type": "string", "description": "Knowledge to record"}},
                "required": ["content"],
            },
            self._write_knowledge,
        )
        self._add(
            "write_steps",
            "Append a plan step to steps.md at workspace root.",
            {
                "type": "object",
                "properties": {"content": {"type": "string", "description": "Step to record"}},
                "required": ["content"],
            },
            self._write_steps,
        )
        self._add(
            "write_help",
            "Write a stuck message to help.md so Model 1 can resolve it.",
            {
                "type": "object",
                "properties": {"content": {"type": "string", "description": "Help request describing the stuck point"}},
                "required": ["content"],
            },
            self._write_help,
        )
        self._add(
            "write_log",
            "Append a detailed log entry to log.md.",
            {
                "type": "object",
                "properties": {"content": {"type": "string", "description": "Log entry"}},
                "required": ["content"],
            },
            self._write_log,
        )
        self._add(
            "finish",
            "Signal that all goals are completed. Produces nutchell.md summary and stops the agent.",
            {
                "type": "object",
                "properties": {"summary": {"type": "string", "description": "Final summary of what was accomplished"}},
                "required": ["summary"],
            },
            self._finish,
        )

    def _add(self, name, description, parameters, handler):
        self._tools[name] = ToolSpec(name, description, parameters, handler)

    def list_tools(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def get(self, name: str) -> ToolSpec:
        return self._tools[name]

    def call(self, name: str, **kwargs) -> ToolResult:
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(ok=False, output="", error=f"Unknown tool: {name}")
        if getattr(self.animator, "web", False):
            return spec.handler(**kwargs)
        with self.animator.reasoning("Tool", f"calling {name}"):
            return spec.handler(**kwargs)

    # ---- handlers ----

    def _write_file(self, path: str, content: str) -> ToolResult:
        try:
            full = self.workspace.write_exp_file(path, content)
            return ToolResult(ok=True, output=f"Written to {full}")
        except Exception as exc:  # noqa: BLE001
            return ToolResult(ok=False, output="", error=str(exc))

    def _read_file(self, path: str) -> ToolResult:
        try:
            content = self.workspace.read_exp_file(path)
            return ToolResult(ok=True, output=content)
        except Exception as exc:
            return ToolResult(ok=False, output="", error=str(exc))

    def _append_file(self, path: str, content: str) -> ToolResult:
        try:
            full = self.workspace.append_exp_file(path, content)
            return ToolResult(ok=True, output=f"Appended to {full}")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=str(exc))

    def _list_dir(self, path: str = ".") -> ToolResult:
        try:
            items = self.workspace.list_exp_dir(path)
            return ToolResult(ok=True, output="\n".join(items) if items else "(empty)")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=str(exc))

    def _run_command(self, command: str, timeout: int = 120) -> ToolResult:
        return self.runner.run(command, timeout=timeout)

    def _search_web(self, query: str, max_results: int = 5) -> ToolResult:
        if not self.cfg.enable_search:
            return ToolResult(ok=False, output="", error="Web search is disabled in the configuration.")
        return self.search.search(query, max_results=max_results)

    def _write_knowledge(self, content: str) -> ToolResult:
        self.workspace.append_root_file("knowledge.md", f"\n---\n{content}\n")
        return ToolResult(ok=True, output="Knowledge recorded.")

    def _write_steps(self, content: str) -> ToolResult:
        self.workspace.append_root_file("steps.md", f"\n- [ ] {content}\n")
        return ToolResult(ok=True, output="Step recorded.")

    def _write_help(self, content: str) -> ToolResult:
        self.workspace.append_root_file("help.md", f"\n---\n{content}\n")
        return ToolResult(ok=True, output="Help request recorded.")

    def _write_log(self, content: str) -> ToolResult:
        self.workspace.append_root_file("log.md", f"\n---\n{content}\n")
        return ToolResult(ok=True, output="Logged.")

    def _finish(self, summary: str) -> ToolResult:
        self.workspace.write_root_file("nutchell.md", f"# Summary (nutchell)\n\n{summary}\n")
        return ToolResult(ok=True, output="Finished. nutchell.md written. Agent stopping.", finish=True)
