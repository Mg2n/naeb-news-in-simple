"""make backup: a consistent database copy, zipped drafts and kits, the last 8 kept."""

import sqlite3
import zipfile
from datetime import date, timedelta
from pathlib import Path

import pytest

from newsinsimple import backup
from newsinsimple.db import connect
from newsinsimple.sector import Sector


@pytest.fixture
def filled(cars: Sector) -> Sector:
    with connect(cars.db_path) as conn:
        conn.execute("INSERT INTO issues (number, slug) VALUES (1, '2026-12-06')")
        conn.commit()
    (cars.output_dir / "2026-12-06" / "cards").mkdir(parents=True)
    (cars.output_dir / "2026-12-06" / "content.json").write_text("{}")
    (cars.output_dir / "2026-12-06" / "cards" / "1_ar.png").write_bytes(b"png")
    (cars.data_dir / "kits" / "2026-12-06" / "ar").mkdir(parents=True)
    (cars.data_dir / "kits" / "2026-12-06" / "ar" / "kit.md").write_text("# kit")
    return cars


def test_backup_copies_the_db_and_zips_drafts_and_kits(filled: Sector, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    with connect(filled.db_path):  # an open connection (the review app) does not block it
        b, removed = backup.make_backup(filled, date(2026, 12, 7), root)
    assert b.path == root / "cars-2026-12-07" and removed == [] and b.complete
    with sqlite3.connect(b.path / "pipeline.db") as db:
        assert db.execute("SELECT slug FROM issues").fetchall() == [("2026-12-06",)]
    with zipfile.ZipFile(b.path / "output.zip") as z:
        assert sorted(z.namelist()) == ["2026-12-06/cards/1_ar.png", "2026-12-06/content.json"]
    with zipfile.ZipFile(b.path / "kits.zip") as z:
        assert z.namelist() == ["2026-12-06/ar/kit.md"]
    assert not list(root.glob(".*.tmp"))


def test_a_second_backup_on_the_same_day_replaces_it(filled: Sector, tmp_path: Path) -> None:
    root = tmp_path / "backups"
    backup.make_backup(filled, date(2026, 12, 7), root)
    (filled.output_dir / "2026-12-06" / "report.md").write_text("new")
    backup.make_backup(filled, date(2026, 12, 7), root)
    assert [b.path.name for b in backup.list_backups("cars", root)] == ["cars-2026-12-07"]
    with zipfile.ZipFile(root / "cars-2026-12-07" / "output.zip") as z:
        assert "2026-12-06/report.md" in z.namelist()


def test_only_the_last_8_are_kept_and_nothing_else_is_touched(
    filled: Sector, tmp_path: Path
) -> None:
    root = tmp_path / "backups"
    (root / "finance-2026-01-01").mkdir(parents=True)  # another sector
    (root / "2026-12-06-before-review-demo").mkdir()  # a hand-made copy
    (root / "cars-pipeline-20261201-100000.db").write_bytes(b"old style")
    start = date(2026, 10, 4)
    removed_all: list[Path] = []
    for week in range(10):
        _, removed = backup.make_backup(filled, start + timedelta(weeks=week), root)
        removed_all += removed
    kept = backup.list_backups("cars", root)
    assert len(kept) == 8
    assert kept[0].day == start + timedelta(weeks=2) and kept[-1].day == start + timedelta(weeks=9)
    assert [p.name for p in removed_all] == ["cars-2026-10-04", "cars-2026-10-11"]
    for name in ("finance-2026-01-01", "2026-12-06-before-review-demo",
                 "cars-pipeline-20261201-100000.db"):  # fmt: skip
        assert (root / name).exists(), name


def test_prune_and_listing(tmp_path: Path) -> None:
    root = tmp_path / "backups"
    for d in ("cars-2026-11-01", "cars-2026-11-08", "cars-2026-11-15", "cars-extra"):
        (root / d).mkdir(parents=True)
    (root / "cars-2026-11-15" / "pipeline.db").write_bytes(b"x" * 2048)
    assert [p.name for p in backup.prune("cars", keep=2, root=root)] == ["cars-2026-11-01"]
    text = backup.describe(backup.list_backups("cars", root))
    assert text.splitlines()[0].startswith("2026-11-15") and "pipeline.db 2.0 KB" in text
    assert "INCOMPLETE" in text and "cars-extra" not in text
    assert backup.describe([]) == "No backups yet: run make backup"


def test_no_database_is_an_error(cars: Sector, tmp_path: Path) -> None:
    with pytest.raises(backup.BackupError, match="make fetch"):
        backup.make_backup(cars, date(2026, 12, 7), tmp_path / "b")
