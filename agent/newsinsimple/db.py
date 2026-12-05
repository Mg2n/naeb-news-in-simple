"""SQLite pipeline database at data/pipeline.db."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from newsinsimple.config import DB_PATH

SCHEMA = """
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

CREATE TABLE IF NOT EXISTS articles (
    id            INTEGER PRIMARY KEY,
    source_id     INTEGER REFERENCES sources(id),
    url           TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    summary       TEXT,
    text          TEXT,
    published_at  TEXT,
    lang          TEXT CHECK (lang IN ('ar', 'en')),
    text_hash     TEXT,
    status        TEXT NOT NULL DEFAULT 'new'
                  CHECK (status IN ('new', 'fetched', 'duplicate', 'ranked', 'picked', 'skipped')),
    scores_json   TEXT,
    fetched_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_articles_published ON articles(published_at);
CREATE INDEX IF NOT EXISTS idx_articles_text_hash ON articles(text_hash);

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
    conn.executescript(SCHEMA)
    conn.commit()


if __name__ == "__main__":
    with connect() as c:
        names = [r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    print(f"{DB_PATH}: {', '.join(names)}")
