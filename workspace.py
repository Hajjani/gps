"""Workspace and file management. Model editing is restricted to ExperDir."""

from __future__ import annotations

import os
from pathlib import Path

from config import AppConfig, FILES_WITH_INITIAL_CONTENT


class Workspace:
    def __init__(self, cfg: AppConfig):
        self.cfg = cfg
        self._ensure_structure()

    def _ensure_structure(self) -> None:
        os.makedirs(self.cfg.work_dir, exist_ok=True)
        os.makedirs(self.cfg.exp_dir, exist_ok=True)
        for name, content in FILES_WITH_INITIAL_CONTENT:
            path = os.path.join(self.cfg.work_dir, name)
            if not os.path.exists(path):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(content)

    # ---- restricted path helpers ----

    def _in_exp(self, rel_path: str) -> str:
        """Resolve a path relative to ExperDir, preventing escape."""
        base = Path(self.cfg.exp_dir).resolve()
        target = (base / rel_path).resolve()
        if base not in target.parents and target != base:
            raise PermissionError(f"Path escapes ExperDir: {rel_path}")
        return str(target)

    def _in_root(self, name: str) -> str:
        """Resolve a bare filename inside the workspace root (no traversal)."""
        if not name or name in (".", "..") or os.path.basename(name) != name:
            raise PermissionError(f"Invalid workspace file name: {name!r}")
        base = Path(self.cfg.work_dir).resolve()
        target = (base / name).resolve()
        if target.parent != base:
            raise PermissionError(f"Path escapes workspace root: {name}")
        return str(target)

    def write_exp_file(self, rel_path: str, content: str) -> str:
        full = self._in_exp(rel_path)
        if os.path.isdir(full):
            raise IsADirectoryError(f"Is a directory, not a file: {rel_path}")
        os.makedirs(os.path.dirname(full) or self.cfg.exp_dir, exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)
        return full

    def read_exp_file(self, rel_path: str) -> str:
        full = self._in_exp(rel_path)
        if not os.path.exists(full):
            raise FileNotFoundError(f"Not found in ExperDir: {rel_path}")
        with open(full, "r", encoding="utf-8") as f:
            return f.read()

    def list_exp_dir(self, rel_path: str = "") -> list[str]:
        full = self._in_exp(rel_path)
        if not os.path.isdir(full):
            raise NotADirectoryError(f"Not a directory in ExperDir: {rel_path}")
        return sorted(os.listdir(full))

    def append_exp_file(self, rel_path: str, content: str) -> str:
        full = self._in_exp(rel_path)
        os.makedirs(os.path.dirname(full) or self.cfg.exp_dir, exist_ok=True)
        with open(full, "a", encoding="utf-8") as f:
            f.write(content)
        return full

    # ---- workspace root files (knowledge, steps, log, help, nutchell) ----

    def write_root_file(self, name: str, content: str) -> str:
        path = self._in_root(name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return path

    def append_root_file(self, name: str, content: str) -> str:
        path = self._in_root(name)
        with open(path, "a", encoding="utf-8") as f:
            f.write(content)
        return path

    def read_root_file(self, name: str) -> str:
        path = self._in_root(name)
        if not os.path.exists(path):
            return ""
        with open(path, "r", encoding="utf-8") as f:
            return f.read()

    def list_root(self) -> list[str]:
        return sorted(os.listdir(self.cfg.work_dir))

    def cleanup(self) -> None:
        """Remove GPS-created files from the work directory (used on stop)."""
        for name in ["steps.md", "knowledge.md", "help.md", "log.md", "nutchell.md"]:
            path = os.path.join(self.cfg.work_dir, name)
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
        if os.path.isdir(self.cfg.exp_dir):
            for root, dirs, files in os.walk(self.cfg.exp_dir, topdown=False):
                for f in files:
                    try:
                        os.remove(os.path.join(root, f))
                    except OSError:
                        pass
                for d in dirs:
                    try:
                        os.rmdir(os.path.join(root, d))
                    except OSError:
                        pass
            try:
                os.rmdir(self.cfg.exp_dir)
            except OSError:
                pass
