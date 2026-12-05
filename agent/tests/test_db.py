import sqlite3
from pathlib import Path

import pytest

from newsinsimple.db import connect

TABLES = {"sources", "articles", "score_cache", "runs", "issues", "stories", "sends"}


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    return connect(tmp_path / "sub" / "pipeline.db")


def test_creates_all_tables(conn: sqlite3.Connection) -> None:
    names = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert TABLES <= names


def test_init_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "pipeline.db"
    connect(path).close()
    connect(path).close()


def test_article_url_unique(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO articles (url, title) VALUES ('https://a/1', 'A')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO articles (url, title) VALUES ('https://a/1', 'B')")


def test_issue_status_restricted(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO issues (number, slug) VALUES (1, '2026-12-13')")
    assert conn.execute("SELECT status FROM issues").fetchone()["status"] == "draft"
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE issues SET status = 'bogus'")


def test_story_position_1_to_3(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO issues (number, slug) VALUES (1, '2026-12-13')")
    conn.execute("INSERT INTO stories (issue_id, position) VALUES (1, 3)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO stories (issue_id, position) VALUES (1, 4)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO stories (issue_id, position) VALUES (1, 3)")


def test_send_once_per_subscriber(conn: sqlite3.Connection) -> None:
    conn.execute("INSERT INTO issues (number, slug) VALUES (1, '2026-12-13')")
    conn.execute("INSERT INTO sends (issue_id, subscriber_id, lang) VALUES (1, 's1', 'ar')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO sends (issue_id, subscriber_id, lang) VALUES (1, 's1', 'en')")


def test_migrates_pre_phase1_articles_table(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        """CREATE TABLE articles (id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE,
           title TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new'
           CHECK (status IN ('new', 'fetched')));
           INSERT INTO articles (url, title) VALUES ('https://a/1', 'Kept');"""
    )
    old.close()
    conn = connect(path)
    assert conn.execute("SELECT title FROM articles").fetchone()["title"] == "Kept"
    conn.execute("UPDATE articles SET status = 'candidate', week = '2026-12-06', coverage = 2")


def test_adds_lead_column_and_score_cache_to_an_older_database(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    old = connect(path)
    old.execute("ALTER TABLE articles DROP COLUMN lead")
    old.execute("DROP TABLE score_cache")
    old.execute("INSERT INTO articles (url, title) VALUES ('https://a/1', 'Kept')")
    old.commit()
    old.close()
    conn = connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(articles)")}
    assert "lead" in cols
    assert conn.execute("SELECT title FROM articles").fetchone()["title"] == "Kept"
    conn.execute(
        "INSERT INTO score_cache (article_id, cache_key, scores_json) VALUES (1, 'k', '{}')"
    )
