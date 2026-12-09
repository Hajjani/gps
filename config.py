"""Configuration and constants for GPS."""

import os
from dataclasses import dataclass
from typing import Literal

APIKind = str  # built-in ids plus any custom OpenAI-compatible provider id

PROVIDER_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "google": "https://generativelanguage.googleapis.com/v1beta",
    "groq": "https://api.groq.com/openai/v1",
}

DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-3-haiku-20240307",
    "google": "gemini-1.5-flash",
    "ollama": "llama3.2",
    "lmstudio": "local-model",
    "groq": "llama-3.1-8b-instant",
}


@dataclass
class ModelEntry:
    api: APIKind
    base_url: str
    api_key: str
    model: str


@dataclass
class ModelConfig:
    """A slot with one or more model entries. On rate-limit/error, cycles to next."""
    models: list[ModelEntry]
    current_index: int = 0
    temperature: float = 0.3
    max_tokens: int = 4096

    @property
    def current(self) -> ModelEntry:
        return self.models[self.current_index % len(self.models)]

    def next(self) -> ModelEntry:
        self.current_index = (self.current_index + 1) % len(self.models)
        return self.current


@dataclass
class AppConfig:
    work_dir: str
    model1: ModelConfig
    model2: ModelConfig
    privilege_mode: Literal["ask", "allow_all", "block_all"] = "ask"
    enable_search: bool = True
    max_iterations: int = 50
    experience_dir: str = "ExperDir"

    @property
    def exp_dir(self) -> str:
        return os.path.join(self.work_dir, self.experience_dir)

    @property
    def steps_path(self) -> str:
        return os.path.join(self.work_dir, "steps.md")

    @property
    def knowledge_path(self) -> str:
        return os.path.join(self.work_dir, "knowledge.md")

    @property
    def help_path(self) -> str:
        return os.path.join(self.work_dir, "help.md")

    @property
    def log_path(self) -> str:
        return os.path.join(self.work_dir, "log.md")

    @property
    def nutchell_path(self) -> str:
        return os.path.join(self.work_dir, "nutchell.md")


FILES_WITH_INITIAL_CONTENT = [
    ("steps.md", "# Steps\n\nPlan and track progress here.\n"),
    ("knowledge.md", "# Knowledge\n\nFindings and results go here.\n"),
    ("help.md", "# Help\n\nModel 2 writes here when stuck; Model 1 responds.\n"),
    ("log.md", "# Execution Log\n\nAll actions and outputs are logged here.\n"),
]
