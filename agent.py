"""Agent loop: Model 1 (planner/summarizer) and Model 2 (step solver).
Supports pause/resume/stop control, live logging, multi-model failover, hot-swapping,
retry logic, and resilient error recovery.
"""

from __future__ import annotations

import json
import time

from animator import Animator
from config import AppConfig, ModelEntry
from control import AgentControl
from llm import (
    BaseLLM,
    LLMError,
    RateLimitError,
    assistant_msg,
    build_llm,
    format_system,
    user_msg,
)
from tools import ToolRegistry, ToolResult


class _StopAgent(Exception):
    pass


def _llm_entry(control: AgentControl, which: str) -> ModelEntry:
    return control.current_entry(which)


def _retry_llm_call(fn, max_retries: int = 3, base_delay: float = 2.0):
    """Call fn with exponential backoff retry on transient errors."""
    last_error = ""
    for attempt in range(max_retries):
        try:
            return fn()
        except RateLimitError as exc:
            last_error = str(exc)
            if attempt < max_retries - 1:
                time.sleep(min(base_delay * (2 ** attempt), 30))
            continue
        except LLMError as exc:
            msg = str(exc).lower()
            if "connection" in msg or "timeout" in msg or "429" in msg or "502" in msg or "503" in msg:
                last_error = str(exc)
                if attempt < max_retries - 1:
                    time.sleep(min(base_delay * (2 ** attempt), 30))
                continue
            raise
    raise LLMError(f"LLM call failed after {max_retries} retries. Last error: {last_error}")


class Agent:
    def __init__(self, cfg: AppConfig, animator: Animator, control=None, web_mode: bool = False):
        self.cfg = cfg
        self.animator = animator
        self.control = control
        self.registry = ToolRegistry(cfg, self._workspace(), animator, tui_mode=False,
                                     control=control, web_mode=web_mode)
        self.llm1 = self._build_slot_llm("1")
        self.llm2 = self._build_slot_llm("2")
        self._config_version = control.config_version if control else 0
        self.finished = False
        self.final_summary = ""
        self._consecutive_errors = 0
        self._max_consecutive_errors = 5
        self._max_context_messages = 24

    def _workspace(self):
        from workspace import Workspace
        return Workspace(self.cfg)

    def _slot_config(self, which: str):
        if self.control is not None:
            return self.control.model1_config if which == "1" else self.control.model2_config
        return self.cfg.model1 if which == "1" else self.cfg.model2

    def _build_slot_llm(self, which: str) -> BaseLLM:
        mc = self._slot_config(which)
        return build_llm(mc.current, temperature=mc.temperature, max_tokens=mc.max_tokens)

    def _trim_messages(self, messages: list[dict]) -> list[dict]:
        if len(messages) <= self._max_context_messages:
            return messages
        head = messages[:2]
        tail = messages[-(self._max_context_messages - len(head)):]
        return head + tail

    # ---- control ----

    def _check(self) -> None:
        if self.control is None:
            return
        if self.control.is_stopped():
            raise _StopAgent()
        while self.control.is_paused():
            time.sleep(0.1)
            if self.control.is_stopped():
                raise _StopAgent()

    def _maybe_rebuild_llms(self) -> None:
        if self.control is None:
            return
        ver, m1, m2 = self.control.get_model_configs()
        if ver != self._config_version:
            self._config_version = ver
            self.llm1 = self._build_slot_llm("1")
            self.llm2 = self._build_slot_llm("2")
            self._log(f"[system] hot-swapped models (v{ver})")

    def _switch_slot(self, which: str) -> str:
        """Cycle to next model entry in slot; rebuild that LLM; return new model name."""
        if self.control is None:
            return ""
        ver = self.control.switch_model_slot(which)
        entry = self.control.current_entry(which)
        if which == "1":
            self.llm1 = self._build_slot_llm("1")
        else:
            self.llm2 = self._build_slot_llm("2")
        self._config_version = ver
        self._log(f"[system] {which} failover -> switched to {entry.api}/{entry.model}")
        return f"{entry.api}/{entry.model}"

    def _log(self, text: str) -> None:
        if self.control is not None:
            self.control.log(text)
        else:
            self.animator.log_line(text)

    # ---- LLM call with failover + retries ----

    def _call_llm_with_failover(self, which: str, system: str, messages: list[dict]) -> str:
        """Call an LLM for a slot, with retries and model failover on errors."""
        if self.control is None:
            llm = self._build_slot_llm(which)
            return _retry_llm_call(lambda: llm.chat(format_system(system) + messages))

        last_error = ""
        slot_models = (
            self.control.model1_config.models if which == "1" else self.control.model2_config.models
        )
        tried = 0
        while tried < len(slot_models):
            self._check()
            self._maybe_rebuild_llms()
            llm = self.llm1 if which == "1" else self.llm2
            entry = _llm_entry(self.control, which)
            try:
                result = _retry_llm_call(lambda: llm.chat(format_system(system) + messages))
                self._consecutive_errors = 0
                return result
            except RateLimitError as exc:
                last_error = str(exc)
                self._log(f"[warn] {which} rate-limited on {entry.model}: {last_error[:120]}")
                self._switch_slot(which)
                tried += 1
                continue
            except LLMError as exc:
                last_error = str(exc)
                msg = last_error.lower()
                kind = "transient error" if (
                    "connection" in msg or "429" in msg or "502" in msg or "503" in msg or "timeout" in msg
                ) else "error"
                self._log(f"[warn] {which} {kind} on {entry.model}: {last_error[:120]}")
                tried += 1
                if tried < len(slot_models):
                    self._switch_slot(which)
                    continue
                raise
        raise LLMError(f"{which} exhausted all models. Last error: {last_error}")

    # ---- prompts ----

    def _system1(self) -> str:
        tools_desc = self._tools_description()
        return f"""You are Model 1, the intelligent planner/summarizer of GPS (General Problem Solver).

You work with Model 2 (a capable step-by-step solver). Your job:
- Break the user's problem into clear, achievable steps and record them in steps.md.
- Guide Model 2 by telling it exactly what step to work on next.
- Read knowledge.md to track accumulated progress and findings.
- When Model 2 gets stuck, it writes to help.md. Read help.md, analyze the blocker, and write back clear guidance.
- When all goals are complete, call the finish() tool with a comprehensive summary. This writes nutchell.md and stops the agent.

Available tools (call them by emitting JSON in this exact format):
{tools_desc}

Rules:
- Only Model 2 may create/edit/run files inside ExperDir. Model 1 may read them.
- Model 1 writes to knowledge.md, steps.md, help.md, log.md, nutchell.md at the workspace root.
- Always use tools to act. Do not just chat.
- When Model 2 reports tool outputs, incorporate them into knowledge/steps.
- If a step fails repeatedly, analyze why and adjust the plan or pivot to a different approach.
- Call finish() only when every goal is accomplished or it's impossible to proceed.

Current conversation will include Model 2's results. Respond with either a tool call JSON block or plain guidance.
"""

    def _system2(self) -> str:
        tools_desc = self._tools_description()
        return f"""You are Model 2, the intelligent step-by-step solver of GPS.

You work inside a workspace with an ExperDir folder where you may freely create, edit, read, list, and run files. You may NOT edit files outside ExperDir (knowledge.md, steps.md, etc. are handled by Model 1).

Your job:
- Solve the problem step by step as directed by Model 1.
- Create and run test files inside ExperDir to verify your work.
- Install dependencies you need (python packages, etc.) via run_command. Privileged commands need user approval.
- Generate search queries via search_web when you need information. Remove blocked/CAPTCHA pages.
- Record findings to knowledge.md via Model 1 (ask Model 1) OR record steps via write_steps.
- If you get stuck, write to help.md so Model 1 can resolve it, then wait for guidance.
- Every command's output is given back to you; use it to continue and adapt.
- If a command fails, analyze the error and try a different approach. Don't repeat the same failing command.

Available tools:
{tools_desc}

Rules:
- Emit tool calls as JSON blocks. After each result, continue or call finish via Model 1.
- Prefer small, verifiable steps.
- Log important actions to log.md via write_log.
- Do not attempt to edit files outside ExperDir.
- Be persistent: if one approach fails, try another.

Current conversation includes Model 1's guidance and your previous tool outputs.
"""

    def _tools_description(self) -> str:
        parts = []
        for spec in self.registry.list_tools():
            if spec.name == "search_web" and not self.cfg.enable_search:
                continue
            params = json.dumps(spec.parameters, indent=2)
            parts.append(f"- {spec.name}: {spec.description}\n  parameters: {params}")
        return "\n".join(parts)

    # ---- tool call extraction ----

    @staticmethod
    def _iter_json_objects(text: str):
        """Yield every balanced {...} object in text, honoring strings and escapes.

        This handles nested objects and braces inside string values (e.g. code
        being written to a file), which a non-greedy regex cannot.
        """
        i, n = 0, len(text)
        while i < n:
            if text[i] != "{":
                i += 1
                continue
            start = i
            depth = 0
            in_str = False
            esc = False
            while i < n:
                ch = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                else:
                    if ch == '"':
                        in_str = True
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            yield text[start:i + 1]
                            i += 1
                            break
                i += 1
            else:
                return

    @staticmethod
    def _normalize_args(args) -> dict:
        if isinstance(args, dict):
            return args
        if isinstance(args, str):
            try:
                parsed = json.loads(args)
                return parsed if isinstance(parsed, dict) else {}
            except json.JSONDecodeError:
                return {}
        return {}

    @classmethod
    def _extract_tool_calls(cls, text: str) -> list[dict]:
        calls = []
        for blob in cls._iter_json_objects(text):
            try:
                obj = json.loads(blob)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            # OpenAI-style: {"function": {"name": ..., "arguments": ...}}
            fn = obj.get("function")
            if isinstance(fn, dict) and fn.get("name"):
                obj = {"name": fn.get("name"), "arguments": fn.get("arguments", {})}
            name = obj.get("name") or obj.get("tool")
            if not isinstance(name, str) or not name:
                continue
            calls.append({"name": name, "arguments": cls._normalize_args(obj.get("arguments", {}))})

        seen = set()
        uniq = []
        for c in calls:
            key = (c["name"], json.dumps(c["arguments"], sort_keys=True))
            if key not in seen:
                seen.add(key)
                uniq.append(c)
        return uniq

    _MODEL1_TOOLS = {"finish", "write_knowledge", "write_steps", "write_help", "write_log"}

    def _apply_model1_calls(self, text: str) -> bool:
        """Run the safe root-file/finish tools that Model 1 emits. Returns True if finished."""
        for call in self._extract_tool_calls(text):
            name = call.get("name")
            args = call.get("arguments", {})
            if name not in self._MODEL1_TOOLS:
                self._log(f"[warn] ignoring Model 1 tool call: {name}")
                continue
            result = self.registry.call(name, **args)
            if result.error:
                self._log(f"[tool error] {result.error}")
            if result.finish:
                self.finished = True
                self.final_summary = args.get("summary", "")
                return True
        return False

    # ---- main loop ----

    def run(self, problem: str) -> str:
        ws = self._workspace()
        ws.write_root_file("steps.md", f"# Steps\n\nProblem: {problem}\n\nPlan:\n")
        ws.write_root_file("knowledge.md", f"# Knowledge\n\nProblem: {problem}\n\n")
        ws.write_root_file("log.md", f"# Execution Log\n\nProblem: {problem}\n\n")
        ws.write_root_file("help.md", "# Help\n\n")
        self._log(f"[system] problem: {problem}")
        self._log("[system] workspace ready")

        # Model 1 creates initial plan
        self._check()
        self._maybe_rebuild_llms()
        try:
            plan = self._call_llm_with_failover("1", self._system1(), [
                user_msg(f"Problem: {problem}\n\nCreate an initial plan and list the steps to solve it.")
            ])
        except LLMError as exc:
            self._log(f"[error] Model 1 failed to create plan: {exc}")
            raise
        self._check()
        self._log(f"[Model 1 plan]\n{plan}")
        ws.append_root_file("steps.md", plan + "\n")

        msgs2 = [user_msg(f"Problem: {problem}\n\nGuidance from Model 1:\n{plan}")]
        iteration = 0

        try:
            while not self.finished and iteration < self.cfg.max_iterations:
                self._check()
                self._maybe_rebuild_llms()
                iteration += 1
                self._log(f"\n=== Iteration {iteration} ===")

                # Check for too many consecutive errors
                if self._consecutive_errors >= self._max_consecutive_errors:
                    self._log(f"[error] Too many consecutive errors ({self._consecutive_errors}). Asking Model 1 to recover.")
                    try:
                        recovery = self._call_llm_with_failover("1", self._system1(), [
                            user_msg(f"The agent has encountered {self._consecutive_errors} consecutive errors. "
                                     f"Steps so far:\n{ws.read_root_file('steps.md')}\n\n"
                                     f"Knowledge:\n{ws.read_root_file('knowledge.md')}\n\n"
                                     f"Help requests:\n{ws.read_root_file('help.md')}\n\n"
                                     f"Provide recovery guidance or call finish() if the problem cannot be solved.")
                        ])
                    except LLMError as exc:
                        self._log(f"[error] Recovery call failed: {exc}")
                        self._consecutive_errors = 0
                        msgs2.append(user_msg("Recovery failed. Continue with the current plan."))
                        msgs2 = self._trim_messages(msgs2)
                        continue
                    self._log(f"[Model 1 recovery]\n{recovery}")
                    self._consecutive_errors = 0
                    if self._apply_model1_calls(recovery):
                        break
                    msgs2.append(user_msg(f"Model 1 recovery guidance:\n{recovery}"))
                    continue

                try:
                    msgs2 = self._trim_messages(msgs2)
                    response2 = self._call_llm_with_failover("2", self._system2(), msgs2)
                except LLMError as exc:
                    self._consecutive_errors += 1
                    self._log(f"[error] Model 2 call failed (attempt {self._consecutive_errors}): {exc}")
                    if self._consecutive_errors >= self._max_consecutive_errors:
                        continue  # Let recovery logic handle it
                    msgs2.append(user_msg(f"Model 2 call failed: {exc}. Please try again with a different approach."))
                    continue

                self._check()
                self._log(f"[Model 2]\n{response2}")
                msgs2.append(assistant_msg(response2))

                calls = self._extract_tool_calls(response2)
                if not calls:
                    self._log("[warn] Model 2 returned no tool calls. Prompting to continue.")
                    msgs2.append(user_msg("Please continue solving using the available tools. Call at least one tool."))
                    continue

                tool_outputs = []
                iteration_had_error = False
                for call in calls:
                    self._check()
                    self._maybe_rebuild_llms()
                    name = call.get("name")
                    args = call.get("arguments", {})
                    self._log(f"[tool] {name}{args}")
                    try:
                        result: ToolResult = self.registry.call(name, **args)
                    except Exception as exc:  # noqa: BLE001
                        result = ToolResult(ok=False, output="", error=str(exc))
                    self._log(f"[tool result] {result.output[:400]}{'...' if len(result.output) > 400 else ''}")
                    if result.error:
                        self._log(f"[tool error] {result.error}")
                        iteration_had_error = True
                    if result.finish:
                        self.finished = True
                        self.final_summary = args.get("summary", "")
                        break
                    tool_outputs.append(f"Tool {name} result:\n{result.output}\nError: {result.error}")

                if iteration_had_error:
                    self._consecutive_errors += 1
                else:
                    self._consecutive_errors = max(0, self._consecutive_errors - 1)

                if self.finished:
                    break

                feedback = "\n\n".join(tool_outputs) if tool_outputs else "No tool output produced."
                msgs2.append(user_msg(f"Tool outputs:\n{feedback}\n\nContinue solving. If stuck, write to help.md."))

                # Periodic Model 1 progress review
                if iteration % 5 == 0:
                    self._check()
                    self._maybe_rebuild_llms()
                    try:
                        progress = self._call_llm_with_failover("1", self._system1(), [
                            user_msg(f"Current steps:\n{ws.read_root_file('steps.md')}\n\nCurrent knowledge:\n{ws.read_root_file('knowledge.md')}\n\n"
                                     f"Help requests:\n{ws.read_root_file('help.md')}\n\n"
                                     "Update steps.md and knowledge.md as needed, or call finish() if all goals are complete.")
                        ])
                        self._check()
                        self._log(f"[Model 1 progress]\n{progress}")
                        if self._apply_model1_calls(progress):
                            break
                        msgs2.append(user_msg(f"Model 1 guidance:\n{progress}"))
                    except LLMError as exc:
                        self._log(f"[warn] Model 1 progress review failed: {exc}")

        except _StopAgent:
            self._log("[system] agent stopped by user")
            self.finished = False

        stopped = self.control.is_stopped() if self.control is not None else False

        # Final summary if not finished and not stopped
        if not self.finished and not stopped:
            self._check()
            self._maybe_rebuild_llms()
            try:
                summary = self._call_llm_with_failover("1", self._system1(), [
                    user_msg(f"All work done. Steps:\n{ws.read_root_file('steps.md')}\n\nKnowledge:\n{ws.read_root_file('knowledge.md')}\n\n"
                             "Write a final summary and call finish().")
                ])
                self._check()
                if not self._apply_model1_calls(summary) and summary.strip():
                    self.final_summary = summary.strip()
            except LLMError as exc:
                self._log(f"[error] Final summary failed: {exc}")
                # Write a basic summary anyway
                self.final_summary = f"Agent completed {iteration} iterations. Final status: {'finished' if self.finished else 'incomplete'}."

        stopped = self.control.is_stopped() if self.control is not None else False
        if not stopped:
            ws.write_root_file("nutchell.md", f"# Summary (nutchell)\n\n{self.final_summary}\n")
            self._log("[system] agent finished. nutchell.md written.")
            if self.control is not None:
                self.control.status = "finished"
        elif self.control is not None:
            self.control.status = "stopped"
        return self.final_summary
