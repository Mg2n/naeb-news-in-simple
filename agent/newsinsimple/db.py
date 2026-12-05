"""SQLite pipeline database at data/pipeline.db."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from newsinsimple.config import DB_PATH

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
    published_at   TEXT,
    lang           TEXT CHECK (lang IN ('ar', 'en')),
    publisher      TEXT,
    week           TEXT,
    coverage       INTEGER NOT NULL DEFAULT 1,
    text_hash      TEXT,
    status         TEXT NOT NULL DEFAULT 'new'
                   CHECK (status IN ('new', 'candidate', 'fetched', 'duplicate', 'ranked',
                                     'rejected', 'picked', 'skipped')),
    scores_json    TEXT,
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


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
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
    conn.commit()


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


if __name__ == "__main__":
    with connect() as c:
        names = [r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    print(f"{DB_PATH}: {', '.join(names)}")
