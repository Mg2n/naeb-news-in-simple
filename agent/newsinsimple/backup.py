"""make backup / make backup-check: one folder per sector and day under data/backups/.

data/backups/<sector>-<YYYY-MM-DD>/
  pipeline.db   the sector's database, copied with SQLite's backup API (safe while the review
                app or a draft is using it)
  output.zip    data/<sector>/output/ (every draft: content.json, report.md, cards, photos)
  kits.zip      data/<sector>/kits/ (every exported copy kit)

A second backup on the same day replaces that day's folder. Only the last KEEP folders of each
sector are kept; other files in data/backups/ are never touched.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sqlite3
import sys
import zipfile
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from newsinsimple.config import DATA_DIR
from newsinsimple.sector import Sector, SectorError, load_active

KEEP = 8
FILES = ("pipeline.db", "output.zip", "kits.zip")


class BackupError(RuntimeError):
    pass


@dataclass(frozen=True)
class Backup:
    path: Path
    day: date

    def sizes(self) -> dict[str, int]:
        return {f: (self.path / f).stat().st_size for f in FILES if (self.path / f).exists()}

    @property
    def complete(self) -> bool:
        return all((self.path / f).exists() for f in FILES)


def backups_dir() -> Path:
    return DATA_DIR / "backups"


def _pattern(sector_id: str) -> re.Pattern[str]:
    return re.compile(rf"^{re.escape(sector_id)}-(\d{{4}}-\d{{2}}-\d{{2}})$")


def list_backups(sector_id: str, root: Path | None = None) -> list[Backup]:
    """The sector's backup folders, oldest first (other sectors and other files ignored)."""
    root = root or backups_dir()
    pat = _pattern(sector_id)
    found = []
    for p in root.glob(f"{sector_id}-*"):
        m = pat.match(p.name)
        if m and p.is_dir():
            found.append(Backup(p, date.fromisoformat(m.group(1))))
    return sorted(found, key=lambda b: b.day)


def copy_db(src: Path, dest: Path) -> None:
    """A consistent copy of a live SQLite database (WAL included)."""
    source = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    try:
        out = sqlite3.connect(dest)
        try:
            source.backup(out)
        finally:
            out.close()
    finally:
        source.close()


def zip_folder(folder: Path, dest: Path) -> int:
    """Zip a folder (paths relative to it); an empty zip when it does not exist. File count."""
    n = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        if folder.exists():
            for f in sorted(folder.rglob("*")):
                if f.is_file() and not f.name.endswith(".tmp"):
                    z.write(f, f.relative_to(folder))
                    n += 1
    return n


def prune(sector_id: str, keep: int = KEEP, root: Path | None = None) -> list[Path]:
    """Remove all but the newest `keep` backup folders of the sector. The removed paths."""
    old = list_backups(sector_id, root)[:-keep] if keep > 0 else []
    for b in old:
        shutil.rmtree(b.path)
    return [b.path for b in old]


def make_backup(
    sector: Sector, today: date | None = None, root: Path | None = None, keep: int = KEEP
) -> tuple[Backup, list[Path]]:
    """Back up the sector into <root>/<sector>-<today>/ and prune. (backup, removed folders)."""
    if not sector.db_path.exists():
        raise BackupError(f"No {sector.db_path} yet: run make fetch SECTOR={sector.id}")
    root = root or backups_dir()
    day = today or date.today()
    final = root / f"{sector.id}-{day.isoformat()}"
    work = root / f".{final.name}.tmp"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    try:
        copy_db(sector.db_path, work / "pipeline.db")
        zip_folder(sector.output_dir, work / "output.zip")
        zip_folder(sector.data_dir / "kits", work / "kits.zip")
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
    if final.exists():  # same day: the newer backup replaces it
        shutil.rmtree(final)
    work.rename(final)
    return Backup(final, day), prune(sector.id, keep, root)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def describe(backups: list[Backup]) -> str:
    if not backups:
        return "No backups yet: run make backup"
    lines = []
    for b in reversed(backups):
        sizes = b.sizes()
        parts = ", ".join(f"{name} {human(size)}" for name, size in sizes.items())
        flag = "" if b.complete else "  INCOMPLETE"
        lines.append(f"{b.day}  {human(sum(sizes.values())):>9}  {b.path}  ({parts}){flag}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    ap.add_argument("--list", action="store_true", help="list the backups with their sizes")
    args = ap.parse_args(argv)
    try:
        sector = load_active(args.sector)
    except SectorError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 2
    if not args.list:
        try:
            b, removed = make_backup(sector)
        except BackupError as e:
            print(f"ERROR {e}", file=sys.stderr)
            return 1
        print(f"Backed up {sector.id} to {b.path}")
        for p in removed:
            print(f"Removed old backup {p} (keeping the last {KEEP})")
    backups = list_backups(sector.id)
    print(f"\nBackups of {sector.id} in {backups_dir()} (newest first, last {KEEP} kept):")
    print(describe(backups))
    return 0


if __name__ == "__main__":
    sys.exit(main())
