"""SQLite store: the source of truth for roots, sources, sections, builds, links and jobs.

WAL mode lets the API and MCP tools read while the ingest worker writes. Each thread gets
its own connection; writes are kept to short transactions.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    added_at REAL NOT NULL,
    last_scan_at REAL
);

CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    root_id INTEGER REFERENCES roots(id) ON DELETE SET NULL,
    path TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,              -- markdown | text | code
    size INTEGER NOT NULL,
    mtime REAL NOT NULL,
    sha256 TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',  -- active | error
    error TEXT,
    n_sections INTEGER NOT NULL DEFAULT 0,
    added_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS sources_root ON sources(root_id);

CREATE TABLE IF NOT EXISTS sections (
    id INTEGER PRIMARY KEY,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    ordinal INTEGER NOT NULL,
    heading TEXT NOT NULL DEFAULT '',  -- heading path, e.g. "Intro > Setup"
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sections_source ON sections(source_id);

CREATE VIRTUAL TABLE IF NOT EXISTS sections_fts USING fts5(
    text, heading, content='sections', content_rowid='id', tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS sections_ai AFTER INSERT ON sections BEGIN
    INSERT INTO sections_fts(rowid, text, heading) VALUES (new.id, new.text, new.heading);
END;
CREATE TRIGGER IF NOT EXISTS sections_ad AFTER DELETE ON sections BEGIN
    INSERT INTO sections_fts(sections_fts, rowid, text, heading)
    VALUES ('delete', old.id, old.text, old.heading);
END;

CREATE TABLE IF NOT EXISTS builds (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    embed_backend TEXT NOT NULL,
    embed_model TEXT NOT NULL,
    dims INTEGER NOT NULL,            -- stored vector dimension
    model_dims INTEGER NOT NULL,      -- the model's native dimension
    active INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    metrics TEXT                      -- JSON: eval and ingest-cost results
);

-- Which source content (by hash) each build has embedded: lets builds index incrementally.
CREATE TABLE IF NOT EXISTS build_sources (
    build_id INTEGER NOT NULL REFERENCES builds(id) ON DELETE CASCADE,
    source_id INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    sha256 TEXT NOT NULL,
    PRIMARY KEY (build_id, source_id)
);

CREATE TABLE IF NOT EXISTS links (
    id INTEGER PRIMARY KEY,
    a_source INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    b_source INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    UNIQUE (a_source, b_source)
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,               -- scan | ingest_file | index_build | eval
    params TEXT NOT NULL,             -- JSON
    status TEXT NOT NULL,             -- queued | running | done | failed | cancelled
    total INTEGER NOT NULL DEFAULT 0,
    done INTEGER NOT NULL DEFAULT 0,
    current TEXT,
    summary TEXT,                     -- JSON
    errors TEXT NOT NULL DEFAULT '[]',  -- JSON list
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL
);
"""


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self.conn().executescript(SCHEMA)  # executescript manages its own transaction
        self._migrate()

    def _migrate(self) -> None:
        """Additive schema changes for databases created by earlier versions."""
        columns = {
            "sources": {"text_sha": "TEXT"},  # blob of the extracted text when it differs from the file
            "builds": {"context": "TEXT NOT NULL DEFAULT 'file'"},  # embedding context: file | path
        }
        for table, cols in columns.items():
            have = {r[1] for r in self.conn().execute(f"PRAGMA table_info({table})")}
            for name, decl in cols.items():
                if name not in have:
                    self.conn().execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def conn(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None,
                                check_same_thread=False)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA synchronous=NORMAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=30000")
            self._local.conn = c
        return c

    @contextmanager
    def tx(self):
        c = self.conn()
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        else:
            c.execute("COMMIT")

    def all(self, sql: str, params=()) -> list[dict]:
        return [dict(r) for r in self.conn().execute(sql, params).fetchall()]

    def one(self, sql: str, params=()) -> dict | None:
        r = self.conn().execute(sql, params).fetchone()
        return dict(r) if r else None

    def scalar(self, sql: str, params=()):
        r = self.conn().execute(sql, params).fetchone()
        return r[0] if r else None


def now() -> float:
    return time.time()
