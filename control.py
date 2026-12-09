"""Thread-safe control state shared between the TUI and the agent."""

from __future__ import annotations

import threading

from config import ModelConfig


class AgentControl:
    def __init__(self, model1_config: ModelConfig, model2_config: ModelConfig):
        self._lock = threading.Lock()
        self._paused = False
        self._stopped = False
        self._config_version = 0
        self.status = "running"  # running | paused | stopped | finished
        self.model1_config = model1_config
        self.model2_config = model2_config
        self.logs: list[str] = []

    # --- pause/stop ---
    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def is_stopped(self) -> bool:
        with self._lock:
            return self._stopped

    def pause(self) -> None:
        with self._lock:
            self._paused = True
            self.status = "paused"

    def resume(self) -> None:
        with self._lock:
            self._paused = False
            self.status = "running"

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._paused = False
            self.status = "stopped"

    # --- model config ---
    @property
    def config_version(self) -> int:
        with self._lock:
            return self._config_version

    def get_model_configs(self):
        with self._lock:
            return self._config_version, self.model1_config, self.model2_config

    def set_model_config(self, which: str, cfg: ModelConfig) -> int:
        with self._lock:
            if which == "1":
                self.model1_config = cfg
            else:
                self.model2_config = cfg
            self._config_version += 1
            return self._config_version

    def switch_model_slot(self, which: str) -> int:
        """Cycle to the next model entry in the given slot. Returns new version."""
        with self._lock:
            cfg = self.model1_config if which == "1" else self.model2_config
            entry = cfg.next()
            self._config_version += 1
            ver = self._config_version
        return ver

    def current_entry(self, which: str):
        with self._lock:
            cfg = self.model1_config if which == "1" else self.model2_config
            return cfg.current

    # --- reset ---
    def reset(self) -> None:
        with self._lock:
            self._paused = False
            self._stopped = False
            self.status = "idle"
            self.logs.clear()

    # --- logs ---
    def log(self, text: str) -> None:
        with self._lock:
            self.logs.append(text)

    def get_logs(self, n: int | None = None) -> list[str]:
        with self._lock:
            return list(self.logs) if n is None else list(self.logs[-n:])
