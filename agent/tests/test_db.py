import sqlite3
from pathlib import Path

import pytest

from newsinsimple.db import connect

TABLES = {"sources", "articles", "runs", "issues", "stories", "sends"}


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
