"""Run make draft every Thursday at 21:00 Asia/Riyadh on this computer (make schedule).

uv run python scripts/install_schedule.py [--sector ID]   # install (or update) the job
uv run python scripts/install_schedule.py --dry-run       # show what would be installed
uv run python scripts/install_schedule.py --uninstall     # remove it

macOS: a launchd agent in ~/Library/LaunchAgents. Windows: a Task Scheduler task. The job runs
scripts/run_draft.py, which runs make draft and shows a desktop notification when it finishes
or fails. Both use the computer's own clock, so the time is converted from TIMEZONE (default
Asia/Riyadh) to local time when you install: install again after moving to another time zone.
The computer must be on; launchd runs a missed job when the Mac wakes up. On macOS the job
runs under `caffeinate -i`, so the Mac does not go to sleep while the draft is being written
(the screen may still turn off). Nothing else is closed or changed: other apps keep running.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import subprocess
import sys
from datetime import datetime, time, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from anywhere

from newsinsimple.config import load_settings  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
RUNNER = REPO / "agent" / "scripts" / "run_draft.py"
WEEKDAY = 3  # Thursday (Monday is 0)
AT = time(21, 0)
CAFFEINATE = ["/usr/bin/caffeinate", "-i"]  # macOS: no idle sleep until the job exits
DAYS = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def local_slot(
    zone: str, local: tzinfo | None = None, now: datetime | None = None
) -> tuple[int, int, int]:
    """(weekday Monday=0, hour, minute) on this computer's clock for the next Thursday 21:00
    in `zone`."""
    tz = ZoneInfo(zone)
    now = (now or datetime.now(tz)).astimezone(tz)
    days = (WEEKDAY - now.weekday()) % 7
    when = datetime.combine(now.date() + timedelta(days=days), AT, tzinfo=tz)
    here = when.astimezone(local) if local else when.astimezone()
    return here.weekday(), here.hour, here.minute


def label(sector: str | None) -> str:
    return "com.naebai.newsinsimple.draft" + (f".{sector}" if sector else "")


def runner_args(sector: str | None) -> list[str]:
    uv = os.environ.get("UV", "uv")
    args = [uv, "run", "--project", str(REPO / "agent"), "python", str(RUNNER)]
    return args + (["--sector", sector] if sector else [])


def plist(sector: str | None, slot: tuple[int, int, int]) -> bytes:
    weekday, hour, minute = slot
    logs = REPO / "data" / "logs"
    return plistlib.dumps(
        {
            "Label": label(sector),
            "ProgramArguments": [*CAFFEINATE, *runner_args(sector)],
            "WorkingDirectory": str(REPO),
            # launchd counts weekdays from Sunday = 0.
            "StartCalendarInterval": {"Weekday": (weekday + 1) % 7, "Hour": hour, "Minute": minute},
            # launchd starts with a bare PATH: keep the one make, uv and ollama were found on.
            "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
            "StandardOutPath": str(logs / "schedule.log"),
            "StandardErrorPath": str(logs / "schedule.log"),
        }
    )


def plist_path(sector: str | None) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label(sector)}.plist"


def schtasks(sector: str | None, slot: tuple[int, int, int]) -> list[str]:
    weekday, hour, minute = slot
    command = " ".join(f'"{a}"' for a in runner_args(sector))
    name = "News In Simple draft" + (f" {sector}" if sector else "")
    return ["schtasks", "/Create", "/F", "/TN", name, "/SC", "WEEKLY", "/D", DAYS[weekday],
            "/ST", f"{hour:02d}:{minute:02d}", "/TR", command]  # fmt: skip


def install(sector: str | None, dry_run: bool) -> int:
    zone = load_settings().timezone
    slot = local_slot(zone)
    when = f"{DAYS[slot[0]].title()} {slot[1]:02d}:{slot[2]:02d} local time (Thursday 21:00 {zone})"
    if sys.platform == "darwin":
        path, data = plist_path(sector), plist(sector, slot)
        if dry_run:
            print(f"Would write {path} ({when}):\n{data.decode()}")
            return 0
        (REPO / "data" / "logs").mkdir(parents=True, exist_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", domain, str(path)], capture_output=True)
        path.write_bytes(data)
        subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True)
        print(f"Installed {path}: make draft runs {when}.")
        return 0
    if sys.platform == "win32":
        cmd = schtasks(sector, slot)
        if dry_run:
            print(f"Would run ({when}):\n{subprocess.list2cmdline(cmd)}")
            return 0
        subprocess.run(cmd, check=True)
        print(f"Installed the task: make draft runs {when}.")
        return 0
    print("Only macOS (launchd) and Windows (Task Scheduler) are supported. On Linux add a cron "
          f"line for {when}: {' '.join(runner_args(sector))}")  # fmt: skip
    return 1


def uninstall(sector: str | None) -> int:
    if sys.platform == "darwin":
        path = plist_path(sector)
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}", str(path)],
                       capture_output=True)  # fmt: skip
        path.unlink(missing_ok=True)
        print(f"Removed {path}")
        return 0
    if sys.platform == "win32":
        name = "News In Simple draft" + (f" {sector}" if sector else "")
        subprocess.run(["schtasks", "/Delete", "/F", "/TN", name], check=False)
        return 0
    return 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--sector", help="sector id (default: the job uses SECTOR from .env)")
    ap.add_argument("--dry-run", action="store_true", help="show what would be installed")
    ap.add_argument("--uninstall", action="store_true", help="remove the job")
    args = ap.parse_args(argv)
    return uninstall(args.sector) if args.uninstall else install(args.sector, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
