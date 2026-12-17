"""SQLite storage.

Crawled data (jobs, job_locations, job_tags, jobs_fts) is rewritten by the
crawler. Your own data (user_state) lives in a separate table keyed by
job id, so a re-crawl never overwrites stars, stages or notes.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS sources (
  id             INTEGER PRIMARY KEY,
  key            TEXT UNIQUE NOT NULL,      -- 'google'
  name           TEXT NOT NULL,             -- 'Google'
  kind           TEXT NOT NULL,             -- adapter type
  enabled        INTEGER NOT NULL DEFAULT 1,
  cooldown_until TEXT,                      -- set after a 429 / captcha
  baseline_at    TEXT,                      -- when the first full pass finished
  created_at     TEXT NOT NULL
);

-- One row per posting. A row exists as soon as the posting is listed
-- (sitemap); fetched_at stays NULL until its detail page has been read.
CREATE TABLE IF NOT EXISTS jobs (
  id               INTEGER PRIMARY KEY,
  source_id        INTEGER NOT NULL REFERENCES sources(id),
  external_id      TEXT NOT NULL,
  url              TEXT NOT NULL,
  apply_url        TEXT,
  title            TEXT,
  org              TEXT,                    -- Google / YouTube / DeepMind ...
  locations_text   TEXT,                    -- 'Mountain View, CA, USA; New York, NY, USA'
  remote           INTEGER NOT NULL DEFAULT 0,
  level            INTEGER,                 -- 0 intern 1 early 2 mid 3 advanced 4 director+
  min_years        INTEGER,                 -- years in the minimum qualifications
  degree           INTEGER,                 -- lowest accepted degree, 1..4
  salary_min       INTEGER,
  salary_max       INTEGER,
  salary_currency  TEXT,
  summary          TEXT,                    -- short extractive summary
  responsibilities TEXT,                    -- html
  min_quals        TEXT,                    -- html
  pref_quals       TEXT,                    -- html
  about            TEXT,                    -- html
  notes_html       TEXT,                    -- html (location notes etc.)
  posted_at        TEXT,                    -- from the source
  updated_at       TEXT,                    -- from the source
  listed_lastmod   TEXT,                    -- lastmod in the listing
  fetched_lastmod  TEXT,                    -- listed_lastmod when last fetched
  first_seen       TEXT NOT NULL,
  last_seen        TEXT NOT NULL,
  fetched_at       TEXT,
  status           TEXT NOT NULL DEFAULT 'open',   -- open / closed
  closed_at        TEXT,
  missed_count     INTEGER NOT NULL DEFAULT 0,
  fetch_errors     INTEGER NOT NULL DEFAULT 0,
  content_hash     TEXT,
  raw              TEXT,                    -- source record as JSON, for re-parsing
  UNIQUE (source_id, external_id)
);
CREATE INDEX IF NOT EXISTS jobs_status  ON jobs(status, fetched_at);
CREATE INDEX IF NOT EXISTS jobs_posted  ON jobs(posted_at);
CREATE INDEX IF NOT EXISTS jobs_first   ON jobs(first_seen);

CREATE TABLE IF NOT EXISTS job_locations (
  job_id  INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  label   TEXT,
  city    TEXT,
  region  TEXT,
  country TEXT                              -- ISO 3166 alpha-2
);
CREATE INDEX IF NOT EXISTS job_locations_job     ON job_locations(job_id);
CREATE INDEX IF NOT EXISTS job_locations_country ON job_locations(country);

CREATE TABLE IF NOT EXISTS job_tags (
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  tag    TEXT NOT NULL,
  PRIMARY KEY (job_id, tag)
);
CREATE INDEX IF NOT EXISTS job_tags_tag ON job_tags(tag);

-- History: new / updated / closed / reopened / stage
CREATE TABLE IF NOT EXISTS job_events (
  id     INTEGER PRIMARY KEY,
  job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  ts     TEXT NOT NULL,
  kind   TEXT NOT NULL,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS job_events_job ON job_events(job_id, ts);
CREATE INDEX IF NOT EXISTS job_events_ts  ON job_events(ts);

-- Your own data. Never touched by the crawler.
CREATE TABLE IF NOT EXISTS user_state (
  job_id     INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  stage      TEXT,      -- starred / applying / applied / interview / offer / closed / hidden
  note       TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS crawl_runs (
  id          INTEGER PRIMARY KEY,
  source_id   INTEGER NOT NULL REFERENCES sources(id),
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  status      TEXT NOT NULL,     -- running / ok / partial / blocked / error
  listed      INTEGER DEFAULT 0, -- postings in the listing
  requests    INTEGER DEFAULT 0,
  fetched     INTEGER DEFAULT 0,
  new         INTEGER DEFAULT 0,
  updated     INTEGER DEFAULT 0,
  closed      INTEGER DEFAULT 0,
  reopened    INTEGER DEFAULT 0,
  errors      INTEGER DEFAULT 0,
  message     TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS jobs_fts USING fts5(
  title, org, locations, body,
  tokenize = 'unicode61 remove_diacritics 2'
);

-- v2: AI review. One row per (job, content version, engine) attempt.
CREATE TABLE IF NOT EXISTS job_reviews (
  id            INTEGER PRIMARY KEY,
  job_id        INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  content_hash  TEXT NOT NULL,          -- jobs.content_hash the review was made against
  run_id        INTEGER,                -- review_runs.id
  batch_key     TEXT,                   -- which call produced it
  engine        TEXT NOT NULL,          -- agy | claude
  model         TEXT NOT NULL,
  status        TEXT NOT NULL,          -- verified (applied) | test (benchmark, never used)
  evidence_ok   INTEGER, evidence_total INTEGER,
  result_json   TEXT,                   -- the model's review for this job
  created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS job_reviews_job ON job_reviews(job_id, content_hash);

-- v2: field-level outcome of a review. Source fields in jobs are never overwritten;
-- the dashboard prefers an accepted derived value where the source has none.
CREATE TABLE IF NOT EXISTS derived_fields (
  job_id     INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  field      TEXT NOT NULL,
  value      TEXT,                      -- JSON-encoded value
  status     TEXT,                      -- ok | corrected | filled | unknown
  evidence   TEXT,
  verified   INTEGER,                   -- 1 evidence found in the JD, 0 not found, NULL not needed
  accepted   INTEGER NOT NULL,          -- 1 = usable
  review_id  INTEGER REFERENCES job_reviews(id) ON DELETE CASCADE,
  PRIMARY KEY (job_id, field)
);

-- v2: one row per review run (benchmark or production), for progress tracking.
CREATE TABLE IF NOT EXISTS review_runs (
  id          INTEGER PRIMARY KEY,
  kind        TEXT NOT NULL,            -- bench | run
  started_at  TEXT NOT NULL,
  finished_at TEXT,
  status      TEXT NOT NULL,            -- running | done | paused | error
  config      TEXT,
  total_jobs  INTEGER DEFAULT 0,
  done_jobs   INTEGER DEFAULT 0,
  failed_jobs INTEGER DEFAULT 0,
  message     TEXT
);

-- v2: per crawl run, how many open postings of the source have each field filled.
CREATE TABLE IF NOT EXISTS source_metrics (
  run_id  INTEGER NOT NULL REFERENCES crawl_runs(id) ON DELETE CASCADE,
  field   TEXT NOT NULL,
  filled  INTEGER NOT NULL,
  total   INTEGER NOT NULL,
  PRIMARY KEY (run_id, field)
);

-- v2: every model call, for token / usage accounting.
CREATE TABLE IF NOT EXISTS review_calls (
  id            INTEGER PRIMARY KEY,
  run_id        INTEGER,
  batch_key     TEXT,
  engine        TEXT, model TEXT, batch_size INTEGER,
  ok            INTEGER, error TEXT,
  input_tokens  INTEGER, output_tokens INTEGER, thinking_tokens INTEGER,
  cache_read_tokens INTEGER, cache_write_tokens INTEGER,
  cost_usd      REAL,                   -- Claude's list-price equivalent (subscription: not billed)
  five_hour_util REAL, seven_day_util REAL,
  duration_s    REAL,
  created_at    TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def connect(path=None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


MIGRATIONS = [
    # (table, column, definition)
    ("crawl_runs", "scope_total", "INTEGER"),   # how many in-scope postings the site reports
    ("crawl_runs", "mode", "TEXT"),             # full (listing + details) | details (backlog only)
    # v2 job fields
    ("jobs", "requisition_id", "TEXT"),
    ("jobs", "employment_type", "TEXT"),        # full_time | part_time | contract | intern | temporary
    ("jobs", "workplace_type", "TEXT"),         # onsite | hybrid | remote
    ("jobs", "salary_period", "TEXT"),          # month | year | hour
    ("jobs", "salary_basis", "TEXT"),           # stated (in the JD) | estimated (AI market estimate)
    ("jobs", "posted_at_basis", "TEXT"),        # source | derived_id | first_seen
    ("jobs", "dedup_key", "TEXT"),
    ("jobs", "repost_of", "INTEGER"),
    ("jobs", "parser_version", "TEXT"),
    # v2 review marking
    ("jobs", "review_status", "TEXT"),          # verified | invalid | NULL (not reviewed)
    ("jobs", "reviewed_hash", "TEXT"),          # content_hash that was reviewed
    ("jobs", "reviewed_at", "TEXT"),
    ("jobs", "review_engine", "TEXT"),          # e.g. agy:gemini-4-neon-low
]


def init(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    for table, col, decl in MIGRATIONS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    conn.execute(
        "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),)
    )
    conn.commit()


def ensure_source(conn, key: str, name: str, kind: str) -> sqlite3.Row:
    conn.execute(
        "INSERT OR IGNORE INTO sources(key, name, kind, created_at) VALUES (?,?,?,?)",
        (key, name, kind, now_iso()),
    )
    conn.commit()
    return conn.execute("SELECT * FROM sources WHERE key=?", (key,)).fetchone()


def meta_get(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def meta_set(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def add_event(conn, job_id: int, kind: str, detail: str | None = None, ts: str | None = None):
    conn.execute(
        "INSERT INTO job_events(job_id, ts, kind, detail) VALUES (?,?,?,?)",
        (job_id, ts or now_iso(), kind, detail),
    )
