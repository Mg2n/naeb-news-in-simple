"""Settings loaded from the repo-root .env file (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[2]
# Each sector uses DATA_DIR / <sector id>. The DATA_DIR environment variable points it elsewhere
# (e.g. data/pilot/data for pilot runs that must not touch the real issues).
DATA_DIR = Path(os.environ.get("DATA_DIR") or REPO_ROOT / "data").resolve()
PROMPTS_DIR = REPO_ROOT / "agent" / "prompts"
ENV_FILE = REPO_ROOT / ".env"

# Settings with no sensible default. OLLAMA_URL, OLLAMA_MODEL, TRIAGE_MODEL, WRITE_MODEL, DAILY_CAP,
# TIMEZONE and SECTOR have defaults (TRIAGE_MODEL: OLLAMA_MODEL; SECTOR: agent/sectors/default.txt).
REQUIRED_VARS: tuple[str, ...] = (
    "BREVO_API_KEY",
    "SENDER_EMAIL",
    "SITE_URL",
    "SUBSCRIBERS_API_URL",
    "SUBSCRIBERS_API_TOKEN",
)


def _split_list(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen3:14b"
    triage_model: str = ""  # empty means ollama_model
    write_model: str = ""  # empty means ollama_model
    brevo_api_key: str = ""
    sender_email: str = ""
    site_url: str = ""
    subscribers_api_url: str = ""
    subscribers_api_token: str = ""
    daily_cap: int = 300
    test_recipients: list[str] = field(default_factory=list)
    timezone: str = "Asia/Riyadh"
    sector: str = ""  # empty means agent/sectors/default.txt

    def missing(self) -> list[str]:
        """Names of required settings that are empty."""
        values = {
            "BREVO_API_KEY": self.brevo_api_key,
            "SENDER_EMAIL": self.sender_email,
            "SITE_URL": self.site_url,
            "SUBSCRIBERS_API_URL": self.subscribers_api_url,
            "SUBSCRIBERS_API_TOKEN": self.subscribers_api_token,
        }
        return [name for name in REQUIRED_VARS if not values[name]]

    @property
    def triage(self) -> str:
        """The model for the fast headline triage (TRIAGE_MODEL, else OLLAMA_MODEL)."""
        return self.triage_model or self.ollama_model

    @property
    def writer(self) -> str:
        """The model that writes the editions, intro and meme (WRITE_MODEL, else OLLAMA_MODEL).
        The factcheck and the Arabic-English comparison keep OLLAMA_MODEL."""
        return self.write_model or self.ollama_model


def load_settings(env_file: Path | None = ENV_FILE) -> Settings:
    """Read settings from the environment, after loading .env if it exists.

    Real environment variables win over values in .env.
    """
    if env_file is not None and env_file.exists():
        load_dotenv(env_file, override=False)
    env = os.environ
    return Settings(
        ollama_url=env.get("OLLAMA_URL", "").strip() or "http://127.0.0.1:11434",
        ollama_model=env.get("OLLAMA_MODEL", "").strip() or "qwen3:14b",
        triage_model=env.get("TRIAGE_MODEL", "").strip(),
        write_model=env.get("WRITE_MODEL", "").strip(),
        brevo_api_key=env.get("BREVO_API_KEY", "").strip(),
        sender_email=env.get("SENDER_EMAIL", "").strip(),
        site_url=env.get("SITE_URL", "").strip().rstrip("/"),
        subscribers_api_url=env.get("SUBSCRIBERS_API_URL", "").strip().rstrip("/"),
        subscribers_api_token=env.get("SUBSCRIBERS_API_TOKEN", "").strip(),
        daily_cap=int(env.get("DAILY_CAP", "").strip() or 300),
        test_recipients=_split_list(env.get("TEST_RECIPIENTS", "")),
        timezone=env.get("TIMEZONE", "").strip() or "Asia/Riyadh",
        sector=env.get("SECTOR", "").strip(),
    )
