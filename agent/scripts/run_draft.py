"""Run make draft once and say how it went in a desktop notification (the scheduled job runs this).

uv run python scripts/run_draft.py [--sector ID]

The output goes to data/logs/draft-<date>.log. The notification says "Draft ready: N failures to
review" (open the review app: make review) or that the draft failed, with the log's path. Nothing
is sent to subscribers: the draft waits for the founder's review.
"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TITLE = "News In Simple"
READY = re.compile(r"Draft ready: (\d+) failures? to review")


def outcome(code: int, output: str, log_path: Path) -> str:
    """The notification text for one run."""
    m = READY.search(output)
    if code == 0 and m:
        n = int(m.group(1))
        return f"Draft ready: {n} failure{'s' if n != 1 else ''} to review. Open: make review"
    if code == 0:
        return "Draft ready. Open: make review"
    return f"make draft failed (exit {code}). Log: {log_path}"


def notify(message: str, run: Callable[..., object] = subprocess.run) -> None:
    """A desktop notification on macOS, Windows or Linux; printed when there is none."""
    print(message)
    try:
        if sys.platform == "darwin":
            text = message.replace("\\", "\\\\").replace('"', '\\"')
            run(["osascript", "-e", f'display notification "{text}" with title "{TITLE}"'])
        elif sys.platform == "win32":
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms;"
                "$n=New-Object System.Windows.Forms.NotifyIcon;"
                "$n.Icon=[System.Drawing.SystemIcons]::Information;$n.Visible=$true;"
                f"$n.ShowBalloonTip(10000,'{TITLE}','{message.replace(chr(39), '')}',"
                "[System.Windows.Forms.ToolTipIcon]::Info);Start-Sleep -Seconds 11;$n.Dispose()"
            )
            run(["powershell", "-NoProfile", "-Command", ps])
        elif shutil.which("notify-send"):
            run(["notify-send", TITLE, message])
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    args = ap.parse_args(argv)
    logs = REPO / "data" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / f"draft-{datetime.now():%Y-%m-%d-%H%M}.log"
    cmd = ["make", "draft", *([f"SECTOR={args.sector}"] if args.sector else [])]
    try:
        proc = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, check=False)
        code, output = proc.returncode, proc.stdout + proc.stderr
    except OSError as e:
        code, output = 127, f"could not run {' '.join(cmd)}: {e}"
    log_path.write_text(output, encoding="utf-8")
    notify(outcome(code, output, log_path))
    return code


if __name__ == "__main__":
    sys.exit(main())
