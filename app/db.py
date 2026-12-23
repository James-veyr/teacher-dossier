"""SQLite 连接与数据库结构。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from app.config import Library

SCHEMA_VERSION = 1

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    aliases TEXT NOT NULL DEFAULT '[]',
    department TEXT NOT NULL DEFAULT '',
    school TEXT NOT NULL DEFAULT '',
    exclude_names TEXT NOT NULL DEFAULT '[]',
    current_title TEXT NOT NULL DEFAULT '',
    target_title TEXT NOT NULL DEFAULT '',
    appointment_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS materials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_md5 TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    standard_name TEXT NOT NULL DEFAULT '',
    stored_path TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL,
    effective_date TEXT,
    start_date TEXT,
    end_date TEXT,
    project_group TEXT NOT NULL DEFAULT '',
    scenarios TEXT NOT NULL DEFAULT '[]',
    claimed_records TEXT NOT NULL DEFAULT '[]',
    score_or_amount REAL,
    amount_unit TEXT NOT NULL DEFAULT '',
    fields TEXT NOT NULL DEFAULT '{}',
    subject_name TEXT NOT NULL DEFAULT '',
    ownership TEXT NOT NULL DEFAULT 'own',
    ownership_evidence TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'upload',
    source_path TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '[]',
    file_size INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_materials_category ON materials(category);
CREATE INDEX IF NOT EXISTS idx_materials_effective_date ON materials(effective_date);
CREATE INDEX IF NOT EXISTS idx_materials_created_at ON materials(created_at);

CREATE TABLE IF NOT EXISTS review_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_md5 TEXT NOT NULL,
    original_name TEXT NOT NULL DEFAULT '',
    proposal TEXT NOT NULL DEFAULT '{}',
    source_type TEXT NOT NULL DEFAULT 'upload',
    source_ref TEXT NOT NULL DEFAULT '',
    source_path TEXT NOT NULL DEFAULT '',
    staging_path TEXT NOT NULL DEFAULT '',
    preview_path TEXT NOT NULL DEFAULT '',
    ownership TEXT NOT NULL DEFAULT 'uncertain',
    subject_name TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0,
    hint_category TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    reason TEXT NOT NULL DEFAULT '',
    archived_material_id INTEGER,
    quarantine_path TEXT NOT NULL DEFAULT '',
    file_size INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (archived_material_id) REFERENCES materials(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_review_status ON review_items(status);
CREATE INDEX IF NOT EXISTS idx_review_md5 ON review_items(file_md5);
CREATE UNIQUE INDEX IF NOT EXISTS uq_review_pending_md5 ON review_items(file_md5) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS scan_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mode TEXT NOT NULL DEFAULT 'manual',
    scope TEXT NOT NULL DEFAULT 'incremental',
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT NOT NULL DEFAULT '',
    progress REAL NOT NULL DEFAULT 0,
    stats TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    triggered_by TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scan_jobs_created ON scan_jobs(created_at);

CREATE TABLE IF NOT EXISTS scanned_files (
    path_key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    file_md5 TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    last_job_id INTEGER,
    decision TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_scanned_job ON scanned_files(last_job_id);

CREATE TABLE IF NOT EXISTS inbox_seen (
    path_key TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    file_md5 TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    review_id INTEGER,
    status TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'info',
    title TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_created ON events(created_at);

CREATE TABLE IF NOT EXISTS runtime_heartbeats (
    service TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',
    pid INTEGER,
    updated_at TEXT NOT NULL
);
"""


def connect(lib: Library) -> sqlite3.Connection:
    lib.root.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(lib.db_path), timeout=30.0)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA busy_timeout = 30000")
    con.execute("PRAGMA journal_mode = WAL")
    con.execute("PRAGMA synchronous = NORMAL")
    return con


@contextmanager
def session(lib: Library) -> Iterator[sqlite3.Connection]:
    con = connect(lib)
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db(lib: Library) -> None:
    with session(lib) as con:
        con.executescript(SCHEMA_SQL)
        current = int(con.execute("PRAGMA user_version").fetchone()[0])
        if current <= 0:
            con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        elif current > SCHEMA_VERSION:
            raise RuntimeError(
                f"数据库版本 {current} 高于当前程序支持的版本 {SCHEMA_VERSION}，请升级程序后再打开。"
            )
