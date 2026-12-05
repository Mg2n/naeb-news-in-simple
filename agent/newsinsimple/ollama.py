"""Local LLM calls through Ollama, with JSON output and retries. No paid AI APIs."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Callable
from typing import Any, Protocol

import httpx

from newsinsimple.config import PROMPTS_DIR, Settings

log = logging.getLogger("ollama")

JSON_RETRIES = 2  # extra attempts after the first when the reply is not valid JSON


class InvalidReply(ValueError):
    """The model's reply was not valid JSON or failed validation."""


class LLM(Protocol):
    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        """Return the raw text of a reply that should be JSON matching `schema`."""
        ...


class Ollama:
    def __init__(self, settings: Settings, timeout: float = 600.0) -> None:
        self.url = f"{settings.ollama_url}/api/chat"
        self.model = settings.ollama_model
        self.timeout = timeout

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "format": schema,  # Ollama structured output: constrains the reply to this schema
            "stream": False,
            "think": False,
            "keep_alive": "15m",
            "options": {"temperature": 0.1, "num_ctx": 8192},
        }
        r = httpx.post(self.url, json=body, timeout=self.timeout)
        r.raise_for_status()
        return str(r.json().get("message", {}).get("content", ""))


def ask_json[T](
    llm: LLM,
    prompt: str,
    schema: dict[str, Any],
    validate: Callable[[dict[str, Any]], T],
    retries: int = JSON_RETRIES,
) -> T:
    """Ask for JSON and validate it; retry invalid replies `retries` times, then raise."""
    last = ""
    for attempt in range(retries + 1):
        raw = llm.generate_json(prompt, schema)
        try:
            data = json.loads(_strip_fences(raw))
            if not isinstance(data, dict):
                raise InvalidReply("reply is not a JSON object")
            return validate(data)
        except (json.JSONDecodeError, InvalidReply, KeyError, TypeError) as e:
            last = f"{e.__class__.__name__}: {e}"
            log.warning("Invalid JSON (attempt %d/%d): %s", attempt + 1, retries + 1, last)
    raise InvalidReply(f"no valid JSON after {retries + 1} attempts ({last})")


def _strip_fences(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    return re.sub(r"^```(?:json)?\s*|\s*```$", "", text)


def load_prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8")


def render(template: str, **values: object) -> str:
    """Fill {{name}} placeholders. Unknown placeholders raise, so typos are caught."""

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in values:
            raise KeyError(f"prompt placeholder {{{{{key}}}}} has no value")
        return str(values[key])

    return re.sub(r"\{\{(\w+)\}\}", sub, template)


def prompt_version(template: str) -> str:
    return hashlib.sha1(template.encode()).hexdigest()[:10]
