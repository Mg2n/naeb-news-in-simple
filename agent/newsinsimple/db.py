"""SQLite pipeline database. Each sector has its own: data/<sector>/pipeline.db."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from newsinsimple.config import DATA_DIR

ARTICLES_DDL = """
CREATE TABLE IF NOT EXISTS {name} (
    id             INTEGER PRIMARY KEY,
    source_id      INTEGER REFERENCES sources(id),
    url            TEXT NOT NULL UNIQUE,
    canonical_url  TEXT,
    title          TEXT NOT NULL,
    summary        TEXT,
    text           TEXT,
    text_source    TEXT CHECK (text_source IN ('full', 'summary')),
    lead           TEXT,
    published_at   TEXT,
    lang           TEXT CHECK (lang IN ('ar', 'en')),
    publisher      TEXT,
    week           TEXT,
    coverage       INTEGER NOT NULL DEFAULT 1,
    text_hash      TEXT,
    status         TEXT NOT NULL DEFAULT 'new'
                   CHECK (status IN ('new', 'candidate', 'fetched', 'duplicate', 'ranked',
                                     'rejected', 'picked', 'skipped')),
    scores_json    TEXT,  -- this run's scores only; cleared at the start of each rank run
    score_total    REAL,
    fetched_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id          INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    url         TEXT NOT NULL UNIQUE,
    lang        TEXT NOT NULL CHECK (lang IN ('ar', 'en')),
    region      TEXT,
    weight      REAL NOT NULL DEFAULT 1.0,
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

{articles}
CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(published_at);
CREATE INDEX IF NOT EXISTS idx_articles_text_hash ON articles(text_hash);
CREATE INDEX IF NOT EXISTS idx_articles_week ON articles(week, status);

-- Every score the model gave, by prompt/model version, so a rerun can reuse it.
CREATE TABLE IF NOT EXISTS score_cache (
    article_id   INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    cache_key    TEXT NOT NULL,
    scores_json  TEXT NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (article_id, cache_key)
);

-- Every triage answer (importance 1-5, or 0 when not picked), by model/prompt version, so a
-- rerun skips the headlines it has already read.
CREATE TABLE IF NOT EXISTS triage_cache (
    article_id   INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    cache_key    TEXT NOT NULL,
    importance   INTEGER NOT NULL,
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (article_id, cache_key)
);

CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    step         TEXT NOT NULL,
    week         TEXT,
    status       TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'failed')),
    message      TEXT,
    started_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finished_at  TEXT
);

CREATE TABLE IF NOT EXISTS issues (
    id            INTEGER PRIMARY KEY,
    number        INTEGER NOT NULL UNIQUE,
    slug          TEXT NOT NULL UNIQUE,
    status        TEXT NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'approved', 'published', 'sent')),
    intro_ar      TEXT,
    intro_en      TEXT,
    meme_ar       TEXT,
    meme_en       TEXT,
    puzzle_seed   INTEGER,
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    approved_at   TEXT,
    published_at  TEXT,
    sent_at       TEXT
);

CREATE TABLE IF NOT EXISTS stories (
    id            INTEGER PRIMARY KEY,
    issue_id      INTEGER NOT NULL REFERENCES issues(id) ON DELETE CASCADE,
    position      INTEGER NOT NULL CHECK (position BETWEEN 1 AND 3),
    article_id    INTEGER REFERENCES articles(id),
    headline_ar   TEXT,
    body_ar       TEXT,
    headline_en   TEXT,
    body_en       TEXT,
    card_ar_path  TEXT,
    card_en_path  TEXT,
    source_name   TEXT,
    source_url    TEXT,
    UNIQUE (issue_id, position)
);

CREATE TABLE IF NOT EXISTS sends (
    id                INTEGER PRIMARY KEY,
    issue_id          INTEGER NOT NULL REFERENCES issues(id),
    subscriber_id     TEXT NOT NULL,
    lang              TEXT NOT NULL CHECK (lang IN ('ar', 'en')),
    brevo_message_id  TEXT,
    status            TEXT NOT NULL DEFAULT 'queued'
                      CHECK (status IN ('queued', 'sent', 'failed', 'skipped')),
    sent_at           TEXT,
    UNIQUE (issue_id, subscriber_id)
);
"""
SCHEMA = _SCHEMA.replace("{articles}", ARTICLES_DDL.replace("{name}", "articles"))


def connect(path: Path) -> sqlite3.Connection:
    """Open the database, creating the file, folder and tables if needed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    """Create all tables. Safe to run more than once."""
    _migrate_articles(conn)
    conn.executescript(SCHEMA)
    _add_columns(conn)
    conn.commit()


# Columns added after a table was first created: (table, column, type).
ADDED_COLUMNS = (("articles", "lead", "TEXT"),)


def _add_columns(conn: sqlite3.Connection) -> None:
    for table, column, kind in ADDED_COLUMNS:
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


def _migrate_articles(conn: sqlite3.Connection) -> None:
    """Rebuild an articles table made before Phase 1 (new statuses and columns), keeping rows."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'articles'").fetchone()
    if row is None or "'candidate'" in row[0]:
        return
    old_cols = {r[1] for r in conn.execute("PRAGMA table_info(articles)")}
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        conn.executescript(ARTICLES_DDL.replace("{name}", "articles_new"))
        new_cols = {r[1] for r in conn.execute("PRAGMA table_info(articles_new)")}
        cols = ", ".join(sorted(old_cols & new_cols))
        conn.execute(f"INSERT INTO articles_new ({cols}) SELECT {cols} FROM articles")
        conn.execute("DROP TABLE articles")
        conn.execute("ALTER TABLE articles_new RENAME TO articles")
        conn.commit()
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def backup(db_path: Path, dest_dir: Path, label: str) -> Path:
    """Copy a live database (WAL included) to dest_dir/<label>-pipeline-<time>.db."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / f"{label}-pipeline-{datetime.now():%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(db_path)
    try:
        with sqlite3.connect(dest) as out:
            src.backup(out)
    finally:
        src.close()
    return dest


def main(argv: list[str] | None = None) -> int:
    from newsinsimple.sector import SectorError, load_active

    ap = argparse.ArgumentParser(description="Create or back up a sector's pipeline database.")
    ap.add_argument("--sector", help="sector id (default: SECTOR from .env)")
    ap.add_argument("--backup", action="store_true", help="copy it to data/backups/")
    args = ap.parse_args(argv)
    try:
        sector = load_active(args.sector)
    except SectorError as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 2
    if args.backup:
        if not sector.db_path.exists():
            print(f"No {sector.db_path} yet: run make fetch SECTOR={sector.id}", file=sys.stderr)
            return 1
        print(backup(sector.db_path, DATA_DIR / "backups", sector.id))
        return 0
    sector.output_dir.mkdir(parents=True, exist_ok=True)
    with connect(sector.db_path) as c:
        names = [r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    print(f"{sector.db_path}: {', '.join(names)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
