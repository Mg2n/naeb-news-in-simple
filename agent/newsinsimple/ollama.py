"""Local LLM calls through Ollama, with JSON output and retries. No paid AI APIs."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx

from newsinsimple.config import PROMPTS_DIR, Settings
from newsinsimple.sector import Sector

log = logging.getLogger("ollama")

JSON_RETRIES = 2  # extra attempts after the first when the reply is not valid JSON
SERVER_WAITS = (30.0, 90.0)  # seconds before each retry after a 5xx (a model that failed to load)


class InvalidReply(ValueError):
    """The model's reply was not valid JSON or failed validation."""


class LLM(Protocol):
    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        """Return the raw text of a reply that should be JSON matching `schema`."""
        ...


class Ollama:
    def __init__(
        self,
        settings: Settings,
        timeout: float = 600.0,
        model: str | None = None,
        waits: tuple[float, ...] = SERVER_WAITS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.url = f"{settings.ollama_url}/api/chat"
        self.model = model or settings.ollama_model
        self.timeout = timeout
        self.waits = waits
        self.sleep = sleep

    def generate_json(self, prompt: str, schema: dict[str, Any]) -> str:
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "format": schema,  # Ollama structured output: constrains the reply to this schema
            "stream": False,
            "think": False,  # qwen3: no reasoning tokens (much faster); every call goes here
            "keep_alive": "15m",
            "options": {"temperature": 0.1, "num_ctx": 8192},
        }
        content = ""
        for wait in (*self.waits, None):
            r = httpx.post(self.url, json=body, timeout=self.timeout)
            if r.status_code < 500:
                r.raise_for_status()
                content = str(r.json().get("message", {}).get("content", ""))
                if content.strip() or wait is None:
                    break
                problem = "an empty reply"  # seen right after the Mac woke from sleep
            elif wait is None:
                r.raise_for_status()
            else:
                problem = f"{r.status_code}"  # usually a model that could not load in time
            # Wait for Ollama to free memory or finish loading, instead of losing the step.
            log.warning("Ollama answered %s for %s; trying again in %.0fs", problem, self.model,
                        wait)  # fmt: skip
            self.sleep(wait)
        return content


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


def load_prompt(name: str, sector: Sector) -> str:
    """A prompt template with the sector's placeholders filled in.

    agent/sectors/<id>/prompts/<name> replaces the shared agent/prompts/<name> when it exists.
    Placeholders for each story ({{title}} ...) are left for render().
    """
    override = sector.prompts_dir / name
    path = override if override.exists() else PROMPTS_DIR / name
    text = path.read_text(encoding="utf-8")
    return render(text, partial=True, **sector.prompt_values(name))


def render(template: str, partial: bool = False, **values: object) -> str:
    """Fill {{name}} placeholders. Unknown placeholders raise (so typos are caught),
    unless partial=True, which leaves them for a later render."""

    def sub(m: re.Match[str]) -> str:
        key = m.group(1)
        if key not in values:
            if partial:
                return m.group(0)
            raise KeyError(f"prompt placeholder {{{{{key}}}}} has no value")
        return str(values[key])

    filled = re.sub(r"\{\{(\w+)\}\}", sub, template)
    return re.sub(r"\n{3,}", "\n\n", filled)  # an empty block leaves no gap


def prompt_version(template: str) -> str:
    return hashlib.sha1(template.encode()).hexdigest()[:10]
