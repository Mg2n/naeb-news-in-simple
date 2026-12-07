"""`make doctor`: check the local toolchain, Ollama and settings. Prints OK/FAIL per line."""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass

import httpx

from newsinsimple.config import ENV_FILE, REPO_ROOT, REQUIRED_VARS, Settings, load_settings
from newsinsimple.sector import SectorError, active_sector_id, load_sector

MIN_NODE = (22, 23)  # Astro 7 needs Node >= 22.23
TEST_PROMPT = "In about 100 words, explain what a weekly newsletter is. Plain English, no lists."


@dataclass
class Check:
    ok: bool
    name: str
    detail: str
    warn: bool = False  # a problem that does not fail doctor (yet)

    @property
    def label(self) -> str:
        if self.ok:
            return "OK"
        return "WARN" if self.warn else "FAIL"


def _run(cmd: list[str]) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return (out.stdout or out.stderr).strip()


def check_python() -> Check:
    v = sys.version_info
    return Check(v[:2] == (3, 12), "Python 3.12", f"{v.major}.{v.minor}.{v.micro}")


def check_uv() -> Check:
    out = _run(["uv", "--version"]) if shutil.which("uv") else None
    return Check(out is not None, "uv", out or "not found (brew install uv)")


def check_node() -> Check:
    out = _run(["node", "--version"]) if shutil.which("node") else None
    if out is None:
        return Check(False, "Node", "not found (brew install node)")
    m = re.match(r"v(\d+)\.(\d+)", out)
    ok = bool(m) and (int(m[1]), int(m[2])) >= MIN_NODE
    need = ".".join(map(str, MIN_NODE))
    return Check(ok, "Node", out if ok else f"{out} (need >= {need})")


def check_ollama(s: Settings) -> tuple[Check, list[str]]:
    try:
        r = httpx.get(f"{s.ollama_url}/api/tags", timeout=5)
        r.raise_for_status()
    except httpx.HTTPError as e:
        return Check(False, "Ollama running", f"{s.ollama_url} ({e.__class__.__name__})"), []
    models = [m["name"] for m in r.json().get("models", [])]
    return Check(True, "Ollama running", s.ollama_url), models


def check_model(s: Settings, models: list[str], name: str | None = None) -> Check:
    name = name or s.ollama_model
    want = name if ":" in name else f"{name}:latest"
    if want in models:
        return Check(True, f"Model {name}", "pulled")
    return Check(False, f"Model {name}", f"not pulled (run: ollama pull {name})")


def check_generation(s: Settings) -> Check:
    body = {
        "model": s.ollama_model,
        "messages": [{"role": "user", "content": TEST_PROMPT}],
        "stream": False,
        "think": False,
    }
    start = time.monotonic()
    try:
        r = httpx.post(f"{s.ollama_url}/api/chat", json=body, timeout=600)
        r.raise_for_status()
    except httpx.HTTPError as e:
        return Check(False, "100-word answer", f"failed ({e.__class__.__name__})")
    secs = time.monotonic() - start
    words = len(r.json().get("message", {}).get("content", "").split())
    return Check(words > 20, "100-word answer", f"{words} words in {secs:.1f}s")


def check_env(s: Settings) -> list[Check]:
    exists = ENV_FILE.exists()
    detail = str(ENV_FILE) if exists else f"{ENV_FILE} missing (cp .env.example .env)"
    checks = [Check(exists, ".env file", detail)]
    missing = set(s.missing())
    # Email and subscriber settings are only used from Phase 4, so empty is a warning for now.
    checks += [
        Check(name not in missing, f"env {name}", "set")
        if name not in missing
        else Check(False, f"env {name}", "empty (fine: only the parked website uses it)", warn=True)
        for name in REQUIRED_VARS
    ]
    checks.append(Check(True, "env OLLAMA_MODEL", s.ollama_model))
    checks.append(Check(True, "env TRIAGE_MODEL", s.triage_model or f"(not set: {s.ollama_model})"))
    checks.append(Check(True, "env WRITE_MODEL", s.write_model or f"(not set: {s.ollama_model})"))
    checks.append(Check(s.daily_cap > 0, "env DAILY_CAP", str(s.daily_cap)))
    checks.append(Check(True, "env TIMEZONE", s.timezone))
    checks.append(Check(True, "env SECTOR", s.sector or "(not set: agent/sectors/default.txt)"))
    return checks


def check_sector(sector_id: str | None = None) -> Check:
    """The active sector (SECTOR / --sector / agent/sectors/default.txt) and whether it is valid."""
    try:
        sid = active_sector_id(sector_id)
        sector = load_sector(sid)
    except SectorError as e:
        lines = str(e).splitlines()
        detail = lines[0] + (
            f" (+{len(lines) - 1} lines: make sector-check)" if len(lines) > 1 else ""
        )
        return Check(False, "Active sector", detail)
    data = (
        sector.data_dir.relative_to(REPO_ROOT)
        if REPO_ROOT in sector.data_dir.parents
        else sector.data_dir
    )
    return Check(True, "Active sector", f"{sector.id} ({sector.name_en}), data in {data}/")


def run_checks(sector_id: str | None = None) -> list[Check]:
    s = load_settings()
    checks = [check_sector(sector_id), check_python(), check_uv(), check_node()]
    ollama, models = check_ollama(s)
    checks.append(ollama)
    if ollama.ok:
        model = check_model(s, models)
        checks.append(model)
        if s.triage != s.ollama_model:
            checks.append(check_model(s, models, s.triage))
        if s.writer not in (s.ollama_model, s.triage):
            checks.append(check_model(s, models, s.writer))
        if model.ok:
            print("  ... timing a 100-word answer (first load can take a minute)", flush=True)
            checks.append(check_generation(s))
    checks += check_env(s)
    return checks


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    args = ap.parse_args(argv)
    checks = run_checks(args.sector)
    for c in checks:
        print(f"{c.label:<4}  {c.name:<28} {c.detail}")
    counts = {label: sum(c.label == label for c in checks) for label in ("OK", "WARN", "FAIL")}
    print(f"\n{counts['OK']} OK, {counts['WARN']} WARN, {counts['FAIL']} FAIL")
    return 1 if counts["FAIL"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
