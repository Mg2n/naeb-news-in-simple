import httpx
import pytest

from newsinsimple import doctor
from newsinsimple.config import Settings


def test_model_check_matches_tag() -> None:
    s = Settings(ollama_model="qwen3:14b")
    assert doctor.check_model(s, ["qwen3:14b", "qwen3:8b"]).ok
    assert not doctor.check_model(s, ["qwen3:8b"]).ok


def test_model_check_adds_latest() -> None:
    assert doctor.check_model(Settings(ollama_model="mymodel"), ["mymodel:latest"]).ok


def test_ollama_down(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(doctor.httpx, "get", boom)
    check, models = doctor.check_ollama(Settings())
    assert not check.ok
    assert models == []


def test_generation_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    req = httpx.Request("POST", "http://x")
    reply = httpx.Response(200, json={"message": {"content": "word " * 100}}, request=req)
    monkeypatch.setattr(doctor.httpx, "post", lambda *_a, **_k: reply)
    check = doctor.check_generation(Settings())
    assert check.ok
    assert check.detail.startswith("100 words")


def test_empty_phase4_vars_warn_not_fail(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    checks = [doctor.Check(True, "a", "x"), doctor.Check(False, "b", "y", warn=True)]
    monkeypatch.setattr(doctor, "run_checks", lambda _sector=None: checks)
    assert doctor.main([]) == 0
    assert "1 OK, 1 WARN, 0 FAIL" in capsys.readouterr().out


def test_real_failure_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(doctor, "run_checks", lambda _sector=None: [doctor.Check(False, "b", "y")])
    assert doctor.main([]) == 1


def test_env_checks_warn_when_empty() -> None:
    env_checks = doctor.check_env(Settings())
    phase4 = [c for c in env_checks if c.name.removeprefix("env ") in doctor.REQUIRED_VARS]
    assert len(phase4) == 5
    assert all(c.label == "WARN" for c in phase4)


def test_doctor_shows_the_active_sector() -> None:
    check = doctor.check_sector("cars")
    assert check.ok
    assert check.name == "Active sector"
    assert check.detail.startswith("cars (Cars), data in data/cars")


def test_doctor_fails_on_an_unknown_sector() -> None:
    check = doctor.check_sector("nope")
    assert not check.ok
    assert "Unknown sector 'nope'" in check.detail
