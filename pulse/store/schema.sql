-- Schema version 1. Later changes are appended to MIGRATIONS in pulse/store/db.py.

CREATE TABLE reviews (
  review_key      TEXT PRIMARY KEY,          -- sha256(source|source_review_id), no raw IDs
  source          TEXT NOT NULL,             -- play_store | app_store | file_import
  rating          INTEGER,                   -- 1..5
  title           TEXT,
  text            TEXT NOT NULL,             -- normalized, verbatim wording
  review_date     DATE NOT NULL,
  app_version     TEXT,
  language        TEXT,
  word_count      INTEGER,
  pii_flag        INTEGER NOT NULL DEFAULT 0,
  low_content     INTEGER NOT NULL DEFAULT 0,
  ingested_at     TIMESTAMP NOT NULL
);

CREATE INDEX idx_reviews_review_date ON reviews (review_date);

CREATE TABLE runs (
  run_id          TEXT PRIMARY KEY,          -- e.g. 2026-W52
  window_start    DATE,
  window_end      DATE,
  status          TEXT,                      -- running | validated | delivered | failed
  manifest_json   TEXT,                      -- counts, sources, model, prompt versions
  doc_id          TEXT,
  doc_url         TEXT,                      -- Google Doc created/updated via MCP
  draft_id        TEXT,                      -- Gmail draft id via MCP
  created_at      TIMESTAMP,
  updated_at      TIMESTAMP
);

CREATE TABLE themes (
  run_id          TEXT NOT NULL,
  theme_id        TEXT NOT NULL,
  label           TEXT,
  description     TEXT,
  review_count    INTEGER,
  avg_rating      REAL,
  neg_share       REAL,
  score           REAL,
  rank            INTEGER,
  PRIMARY KEY (run_id, theme_id)
);

CREATE TABLE review_themes (
  run_id          TEXT NOT NULL,
  review_key      TEXT NOT NULL,
  theme_id        TEXT,
  confidence      REAL,
  PRIMARY KEY (run_id, review_key)
);
