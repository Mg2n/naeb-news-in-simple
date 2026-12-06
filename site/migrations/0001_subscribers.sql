-- Subscribers and their per-sector subscriptions.
-- One person (subscribers row, unique email) can subscribe to several sectors; each
-- subscription is confirmed (double opt-in) and unsubscribed on its own, with its own tokens.

CREATE TABLE subscribers (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  email         TEXT    NOT NULL UNIQUE COLLATE NOCASE,
  created_at    TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  signup_source TEXT
);

CREATE TABLE subscriptions (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  subscriber_id   INTEGER NOT NULL REFERENCES subscribers(id) ON DELETE CASCADE,
  sector          TEXT    NOT NULL,
  lang            TEXT    NOT NULL CHECK (lang IN ('ar', 'en', 'both')),
  status          TEXT    NOT NULL DEFAULT 'pending'
                          CHECK (status IN ('pending', 'active', 'unsubscribed', 'bounced')),
  confirm_token   TEXT    NOT NULL UNIQUE,
  unsub_token     TEXT    NOT NULL UNIQUE,
  created_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
  confirmed_at    TEXT,
  unsubscribed_at TEXT,
  UNIQUE (subscriber_id, sector)
);

CREATE INDEX idx_subscriptions_sector_status ON subscriptions (sector, status);
CREATE INDEX idx_subscriptions_confirm_token ON subscriptions (confirm_token);
CREATE INDEX idx_subscriptions_unsub_token ON subscriptions (unsub_token);
