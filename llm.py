"""LLM provider abstraction.

Supports OpenAI-compatible APIs (OpenAI, Groq, LM Studio, custom providers),
Anthropic Messages API, Google Gemini generateContent, and Ollama.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Iterator, List

from config import ModelEntry


class LLMError(RuntimeError):
    pass


class RateLimitError(LLMError):
    pass


def _post_json(url: str, payload: dict, headers: dict, timeout: int = 300) -> dict:
    """POST JSON and decode the response, mapping HTTP failures to LLM errors."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as exc:
        code = exc.code
        err_body = exc.read().decode("utf-8", "ignore")
        lowered = err_body.lower()
        if code == 429 or "rate limit" in lowered or "quota" in lowered:
            raise RateLimitError(f"HTTP {code}: {err_body[:300]}") from exc
        raise LLMError(f"HTTP {code}: {err_body[:300]}") from exc
    except urllib.error.URLError as exc:
        raise LLMError(f"Connection error: {exc}") from exc
    except TimeoutError as exc:
        raise LLMError(f"Connection timeout: {exc}") from exc

    try:
        obj = json.loads(body)
    except json.JSONDecodeError as exc:
        raise LLMError(f"Invalid JSON response: {body[:500]}") from exc
    if isinstance(obj, dict) and "error" in obj:
        err = obj["error"]
        msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
        if isinstance(err, dict) and err.get("type") in ("rate_limit_error", "insufficient_quota"):
            raise RateLimitError(msg)
        raise LLMError(msg)
    return obj


def _get_json(url: str, headers: dict, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "ignore")
    return json.loads(body)


def _merge_consecutive(messages: List[dict]) -> List[dict]:
    """Collapse consecutive same-role turns (Anthropic/Gemini require alternation)."""
    merged: List[dict] = []
    for m in messages:
        role = m.get("role")
        if role not in ("user", "assistant"):
            continue
        content = m.get("content", "")
        if merged and merged[-1]["role"] == role:
            merged[-1]["content"] += "\n\n" + content
        else:
            merged.append({"role": role, "content": content})
    return merged


class BaseLLM:
    def __init__(self, entry: ModelEntry, temperature: float = 0.3, max_tokens: int = 4096):
        self.entry = entry
        self.temperature = float(temperature or 0.3)
        self.max_tokens = int(max_tokens or 4096)

    def chat(self, messages: List[dict], temperature: float | None = None) -> str:
        raise NotImplementedError

    def chat_stream(self, messages: List[dict], temperature: float | None = None) -> Iterator[str]:
        # Non-streaming fallback: yield the completed answer once.
        yield self.chat(messages, temperature)


class OpenAICompatibleLLM(BaseLLM):
    """OpenAI-compatible chat/completions API (OpenAI, Groq, LM Studio, custom)."""

    def __init__(self, entry: ModelEntry, temperature: float = 0.3, max_tokens: int = 4096):
        super().__init__(entry, temperature, max_tokens)
        self._url = f"{entry.base_url.rstrip('/')}/chat/completions"

    def _headers(self) -> dict:
        headers = {"Content-Type": "application/json"}
        if self.entry.api_key:
            headers["Authorization"] = f"Bearer {self.entry.api_key}"
        return headers

    def chat(self, messages: List[dict], temperature: float | None = None) -> str:
        payload = {
            "model": self.entry.model,
            "messages": messages,
            "temperature": self.temperature if temperature is None else temperature,
            "max_tokens": self.max_tokens,
            "stream": False,
        }
        obj = _post_json(self._url, payload, self._headers())

        choices = obj.get("choices") or []
        if not choices:
            raise LLMError(f"No choices in response: {json.dumps(obj)[:500]}")
        content = (choices[0].get("message") or {}).get("content")
        return content or ""


class OllamaLLM(BaseLLM):
    """Ollama /api/chat endpoint."""

    def __init__(self, entry: ModelEntry, temperature: float = 0.3, max_tokens: int = 4096):
        super().__init__(entry, temperature, max_tokens)
        self._url = f"{entry.base_url.rstrip('/')}/api/chat"

    def chat(self, messages: List[dict], temperature: float | None = None) -> str:
        payload = {
            "model": self.entry.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": self.temperature if temperature is None else temperature,
                "num_predict": self.max_tokens,
            },
        }
        obj = _post_json(self._url, payload, {"Content-Type": "application/json"})

        message = obj.get("message") or {}
        return message.get("content", "") or ""


class AnthropicLLM(BaseLLM):
    """Anthropic Messages API (POST /v1/messages)."""

    def __init__(self, entry: ModelEntry, temperature: float = 0.3, max_tokens: int = 4096):
        super().__init__(entry, temperature, max_tokens)
        self._url = f"{entry.base_url.rstrip('/')}/messages"

    def _headers(self) -> dict:
        if not self.entry.api_key:
            raise LLMError("Anthropic API key is required.")
        return {
            "Content-Type": "application/json",
            "x-api-key": self.entry.api_key,
            "anthropic-version": "2023-06-01",
        }

    def chat(self, messages: List[dict], temperature: float | None = None) -> str:
        system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        convo = _merge_consecutive(messages)
        if not convo:
            convo = [{"role": "user", "content": "(continue)"}]
        payload = {
            "model": self.entry.model,
            "max_tokens": self.max_tokens,
            "temperature": self.temperature if temperature is None else temperature,
            "messages": convo,
        }
        if system_parts:
            payload["system"] = "\n\n".join(system_parts)
        obj = _post_json(self._url, payload, self._headers())

        parts = obj.get("content") or []
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text")
        if not text and parts:
            text = "".join(p.get("text", "") for p in parts if isinstance(p, dict))
        return text


class GoogleLLM(BaseLLM):
    """Google Gemini generateContent API."""

    def __init__(self, entry: ModelEntry, temperature: float = 0.3, max_tokens: int = 4096):
        super().__init__(entry, temperature, max_tokens)
        model = entry.model or "gemini-1.5-flash"
        base = entry.base_url.rstrip("/")
        self._url = f"{base}/models/{model}:generateContent"
        if entry.api_key:
            self._url += "?" + urllib.parse.urlencode({"key": entry.api_key})

    def _headers(self) -> dict:
        return {"Content-Type": "application/json"}

    def chat(self, messages: List[dict], temperature: float | None = None) -> str:
        system_parts = [m["content"] for m in messages if m.get("role") == "system" and m.get("content")]
        contents = []
        for m in _merge_consecutive(messages):
            contents.append({
                "role": "model" if m["role"] == "assistant" else "user",
                "parts": [{"text": m.get("content", "")}],
            })
        if not contents:
            contents = [{"role": "user", "parts": [{"text": "(continue)"}]}]
        payload = {
            "contents": contents,
            "generationConfig": {
                "temperature": self.temperature if temperature is None else temperature,
                "maxOutputTokens": self.max_tokens,
            },
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_parts)}]}
        obj = _post_json(self._url, payload, self._headers())

        candidates = obj.get("candidates") or []
        if not candidates:
            raise LLMError(f"No candidates in response: {json.dumps(obj)[:500]}")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        return "".join(p.get("text", "") for p in parts if isinstance(p, dict))


def build_llm(entry: ModelEntry, temperature: float = 0.3, max_tokens: int = 4096) -> BaseLLM:
    api = (entry.api or "").strip().lower()
    if api == "ollama":
        return OllamaLLM(entry, temperature, max_tokens)
    if api == "anthropic":
        return AnthropicLLM(entry, temperature, max_tokens)
    if api == "google":
        return GoogleLLM(entry, temperature, max_tokens)
    if api in ("openai", "lmstudio", "groq"):
        return OpenAICompatibleLLM(entry, temperature, max_tokens)
    # Treat custom providers as OpenAI-compatible endpoints.
    if entry.base_url:
        return OpenAICompatibleLLM(entry, temperature, max_tokens)
    raise LLMError(f"Unsupported API kind: {entry.api}")


def list_models(entry: ModelEntry) -> list[str]:
    """Fetch available models from the provider. Returns empty list on failure."""
    api = (entry.api or "").strip().lower()
    try:
        if api == "ollama":
            return _ollama_models(entry)
        if api == "anthropic":
            return _anthropic_models(entry)
        if api == "google":
            return _google_models(entry)
        return _openai_models(entry)
    except Exception:  # noqa: BLE001
        return []


def _ollama_models(entry: ModelEntry) -> list[str]:
    obj = _get_json(f"{entry.base_url.rstrip('/')}/api/tags", {"Content-Type": "application/json"})
    return [m.get("name", "") for m in obj.get("models", []) if m.get("name")]


def _openai_models(entry: ModelEntry) -> list[str]:
    headers = {"Content-Type": "application/json"}
    if entry.api_key:
        headers["Authorization"] = f"Bearer {entry.api_key}"
    obj = _get_json(f"{entry.base_url.rstrip('/')}/models", headers)
    models = []
    for m in obj.get("data", []):
        name = m.get("id") or m.get("name")
        if name:
            models.append(name)
    return models


def _anthropic_models(entry: ModelEntry) -> list[str]:
    if not entry.api_key:
        return []
    headers = {
        "Content-Type": "application/json",
        "x-api-key": entry.api_key,
        "anthropic-version": "2023-06-01",
    }
    obj = _get_json(f"{entry.base_url.rstrip('/')}/models", headers)
    return [m.get("id", "") for m in obj.get("data", []) if m.get("id")]


def _google_models(entry: ModelEntry) -> list[str]:
    url = f"{entry.base_url.rstrip('/')}/models"
    if entry.api_key:
        url += "?" + urllib.parse.urlencode({"key": entry.api_key})
    obj = _get_json(url, {"Content-Type": "application/json"})
    models = []
    for m in obj.get("models", []):
        name = m.get("name", "")
        if name:
            models.append(name.split("/")[-1])
    return models


def format_system(system: str) -> List[dict]:
    return [{"role": "system", "content": system}]


def user_msg(content: str) -> dict:
    return {"role": "user", "content": content}


def assistant_msg(content: str) -> dict:
    return {"role": "assistant", "content": content}
