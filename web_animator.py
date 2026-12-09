"""Web-friendly animator: stores feedback in memory instead of stdout."""
from __future__ import annotations

import threading
from collections import deque


class WebAnimator:
    web = True

    def __init__(self, control=None, maxlen: int = 2000):
        self.enabled = True
        self.control = control
        self._lock = threading.Lock()
        self.lines: deque[str] = deque(maxlen=maxlen)

    def log_line(self, text: str) -> None:
        with self._lock:
            self.lines.append(text)
        # Forward tool-level messages into the dashboard log stream.
        if self.control is not None:
            self.control.log(text)

    def reasoning(self, model_name: str, action: str):
        return WebReasoningContext(self, f"{model_name} {action}")

    def success(self, text: str) -> None:
        self.log_line(f"✅ {text}")

    def error(self, text: str) -> None:
        self.log_line(f"❌ {text}")

    def get_lines(self) -> list[str]:
        with self._lock:
            return list(self.lines)

    def clear(self) -> None:
        with self._lock:
            self.lines.clear()


class WebReasoningContext:
    def __init__(self, animator: WebAnimator, text: str):
        self.animator = animator
        self.text = text

    def __enter__(self):
        self.animator.log_line(f"⏳ {self.text}...")
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        status = "error" if exc_type is not None else "done"
        self.animator.log_line(f"✅ {self.text} ({status})")
        return False
