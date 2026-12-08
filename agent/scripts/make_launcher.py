"""make launcher: (re)create "News In Simple.app" on the Desktop (macOS). Double-clicked, it
starts the review app if it is not running (make review, log in data/logs/review-app.log) and
opens the latest issue's Ready to send page in the browser (agent/scripts/open_review.sh)."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

SCRIPT = Path(__file__).resolve().parent / "open_review.sh"
NAME = "News In Simple.app"


def applescript(script: Path) -> str:
    """The app's source: run the shell script, show its error in a dialog if it fails."""
    path = str(script).replace("\\", "\\\\").replace('"', '\\"')
    return (
        "try\n"
        f'  do shell script "/bin/zsh " & quoted form of "{path}"\n'
        "on error message\n"
        '  display dialog message buttons {"OK"} default button "OK" with title "News In Simple"'
        " with icon caution\n"
        "end try\n"
    )


def build(target: Path, script: Path = SCRIPT, run: Callable[..., Any] = subprocess.run) -> Path:
    if target.exists():
        shutil.rmtree(target)
    run(["osacompile", "-o", str(target), "-e", applescript(script)], check=True)
    return target


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dest", type=Path, default=Path.home() / "Desktop", help="folder for the app")
    args = ap.parse_args(argv)
    if sys.platform != "darwin":
        print("make launcher is for macOS. Elsewhere run: make review, then open "
              "http://127.0.0.1:8000/latest")  # fmt: skip
        return 1
    app = build(args.dest / NAME)
    print(f"Created {app}: double-click it to open the latest issue's Ready to send page.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
