from pathlib import Path

import pytest

from newsinsimple.config import REQUIRED_VARS, load_settings

OPTIONAL_VARS = ("OLLAMA_URL", "OLLAMA_MODEL", "DAILY_CAP", "TEST_RECIPIENTS", "TIMEZONE", "SECTOR")
ALL_VARS = (*REQUIRED_VARS, *OPTIONAL_VARS)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ALL_VARS:
        monkeypatch.delenv(name, raising=False)


def test_defaults_when_env_empty(tmp_path: Path) -> None:
    s = load_settings(tmp_path / "missing.env")
    assert s.ollama_model == "qwen3:14b"
    assert s.triage == "qwen3:14b"  # TRIAGE_MODEL empty: the main model
    assert s.ollama_url == "http://127.0.0.1:11434"
    assert s.daily_cap == 300
    assert s.timezone == "Asia/Riyadh"
    assert s.test_recipients == []
    assert s.sector == ""
    assert s.missing() == list(REQUIRED_VARS)


def test_reads_env_file(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "OLLAMA_MODEL=qwen3:8b\nDAILY_CAP=50\nTEST_RECIPIENTS=a@x.com, b@x.com\n"
        "BREVO_API_KEY=k\nSENDER_EMAIL=s@x.com\nSITE_URL=https://x.com/\n"
        "SUBSCRIBERS_API_URL=https://x.com/api\nSUBSCRIBERS_API_TOKEN=t\n"
    )
    s = load_settings(env)
    assert s.ollama_model == "qwen3:8b"
    assert s.daily_cap == 50
    assert s.test_recipients == ["a@x.com", "b@x.com"]
    assert s.site_url == "https://x.com"
    assert s.missing() == []


def test_real_env_beats_env_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = tmp_path / ".env"
    env.write_text("OLLAMA_MODEL=from-file\n")
    monkeypatch.setenv("OLLAMA_MODEL", "from-env")
    assert load_settings(env).ollama_model == "from-env"
