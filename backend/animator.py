"""Terminal animations and live feedback during agent reasoning."""

from __future__ import annotations

import itertools
import sys
import threading
import time
from typing import Optional


class Spinner:
    """Simple CLI spinner running in a background thread."""

    def __init__(self, text: str = "thinking", delay: float = 0.1):
        self.text = text
        self.delay = delay
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._frames = itertools.cycle(["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"])

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            frame = next(self._frames)
            sys.stdout.write(f"\r{frame} {self.text}...")
            sys.stdout.flush()
            time.sleep(self.delay)

    def stop(self, final_text: Optional[str] = None) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1)
        line = f"\r{final_text or self.text}.         \n"
        sys.stdout.write(line)
        sys.stdout.flush()


class Animator:
    """Coordinates feedback animations with optional callbacks."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._spinner: Optional[Spinner] = None

    def reasoning(self, model_name: str, action: str) -> "ReasoningContext":
        return ReasoningContext(self, f"{model_name} {action}")

    def log_line(self, text: str) -> None:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    def success(self, text: str) -> None:
        sys.stdout.write(f"\r✅ {text}\n")
        sys.stdout.flush()

    def error(self, text: str) -> None:
        sys.stdout.write(f"\r❌ {text}\n")
        sys.stdout.flush()


class ReasoningContext:
    def __init__(self, animator: Animator, text: str):
        self.animator = animator
        self.text = text
        self._spinner: Optional[Spinner] = None

    def __enter__(self):
        if self.animator.enabled:
            self._spinner = Spinner(self.text)
            self._spinner.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self._spinner is not None:
            status = "error" if exc_type is not None else "done"
            self._spinner.stop(f"{self.text} ({status})")
        return False
