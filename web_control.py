"""Thread-safe control state for the web GUI, with a privilege-approval queue."""
from __future__ import annotations

import threading
import time
import uuid
from collections import deque

from control import AgentControl


class WebControl(AgentControl):
    """AgentControl extended with sequenced logs and pending-command approvals."""

    def __init__(self, model1_config, model2_config):
        super().__init__(model1_config, model2_config)
        # Bound memory on long runs; clients keep everything they already fetched.
        self.logs: deque = deque(maxlen=5000)
        self._log_seq = 0
        self._pending: dict[str, dict] = {}
        self._pending_lock = threading.Lock()

    # --- logs with sequence numbers (for client polling) ---
    def log(self, text: str) -> None:
        with self._lock:
            self._log_seq += 1
            seq = self._log_seq
            self.logs.append((seq, text))

    def get_logs_since(self, seq: int = 0) -> list[tuple[int, str]]:
        with self._lock:
            out = []
            for entry in self.logs:
                if isinstance(entry, tuple):
                    if entry[0] > seq:
                        out.append(entry)
                else:  # tolerate plain strings from the base class
                    out.append((self._log_seq, entry))
            return out

    def last_seq(self) -> int:
        with self._lock:
            return self._log_seq

    def clear_logs(self) -> None:
        with self._lock:
            self.logs.clear()
            self._log_seq = 0

    def reset(self) -> None:
        super().reset()
        with self._lock:
            self._log_seq = 0
        with self._pending_lock:
            self._pending.clear()

    # --- privilege approvals (web mode, "ask") ---
    def request_approval(self, command: str) -> str:
        aid = uuid.uuid4().hex[:12]
        with self._pending_lock:
            self._pending[aid] = {"command": command, "approved": None}
        return aid

    def get_pending(self) -> list[dict]:
        with self._pending_lock:
            return [
                {"id": aid, "command": v["command"], "approved": v["approved"]}
                for aid, v in self._pending.items()
                if v["approved"] is None
            ]

    def approve(self, aid: str, decision: bool) -> bool:
        with self._pending_lock:
            entry = self._pending.get(aid)
            if entry is None:
                return False
            entry["approved"] = bool(decision)
            return True

    def wait_for_approval(self, aid: str, timeout: float = 300) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.is_stopped():
                return False
            with self._pending_lock:
                entry = self._pending.get(aid)
                if entry is not None and entry["approved"] is not None:
                    return bool(entry["approved"])
            time.sleep(0.5)
        # Timed out: treat as blocked
        with self._pending_lock:
            entry = self._pending.get(aid)
            if entry is not None and entry["approved"] is None:
                entry["approved"] = False
        return False
