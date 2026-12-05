"""One-off: move the pre-sector data (data/pipeline.db, data/output/) into data/<sector>/.

uv run python scripts/migrate_to_sectors.py --sector cars

Copies the database with SQLite's backup API (WAL contents included), checks that every table
has the same number of rows, then moves the old file to data/backups/pre-sectors-pipeline.db.
Refuses to overwrite an existing data/<sector>/pipeline.db.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # run from anywhere

from newsinsimple.config import DATA_DIR  # noqa: E402
from newsinsimple.sector import load_sector  # noqa: E402

OLD_DB = DATA_DIR / "pipeline.db"
OLD_OUTPUT = DATA_DIR / "output"


def row_counts(path: Path) -> dict[str, int]:
    with sqlite3.connect(path) as c:
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {t: c.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sector", required=True, help="sector that owns the old data")
    args = ap.parse_args()
    sector = load_sector(args.sector)

    if not OLD_DB.exists():
        print(f"Nothing to migrate: {OLD_DB} does not exist.")
        return 0
    if sector.db_path.exists():
        print(f"Refusing: {sector.db_path} already exists. Move it away first.")
        return 1

    with sqlite3.connect(OLD_DB) as c:  # fold the WAL into the main file first
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    before = row_counts(OLD_DB)
    sector.data_dir.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(OLD_DB)
    with sqlite3.connect(sector.db_path) as dest:
        src.backup(dest)
    src.close()
    after = row_counts(sector.db_path)
    if before != after:
        print(f"Row counts differ, keeping {OLD_DB}: before {before}, after {after}")
        return 1
    for table, n in sorted(before.items()):
        print(f"  {table:<10} {n:>6} rows")

    backups = DATA_DIR / "backups"
    backups.mkdir(exist_ok=True)
    moved = backups / "pre-sectors-pipeline.db"
    shutil.move(OLD_DB, moved)
    for suffix in ("-wal", "-shm"):  # normally gone after the checkpoint; keep them with the file
        if Path(f"{OLD_DB}{suffix}").exists():
            shutil.move(f"{OLD_DB}{suffix}", f"{moved}{suffix}")

    if OLD_OUTPUT.is_dir():
        sector.output_dir.mkdir(parents=True, exist_ok=True)
        for item in OLD_OUTPUT.iterdir():
            shutil.move(item, sector.output_dir / item.name)
        OLD_OUTPUT.rmdir()
    sector.output_dir.mkdir(parents=True, exist_ok=True)
    print(f"Migrated to {sector.db_path} (all row counts match). Old file kept at {moved}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
