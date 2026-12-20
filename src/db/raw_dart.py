from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator

from src.config import RAW_DART_DB_PATH

RAW_DART_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS raw_dart_responses (
    endpoint TEXT NOT NULL,
    partition_key TEXT NOT NULL,
    bsns_year INTEGER,
    reprt_code TEXT,
    payload_zlib BLOB NOT NULL,
    item_count INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (endpoint, partition_key)
) WITHOUT ROWID;
"""


def get_raw_dart_connection(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or RAW_DART_DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(target), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA page_size = 8192;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    return conn


@contextmanager
def raw_dart_session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = get_raw_dart_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_raw_dart_db(db_path: Path | None = None) -> None:
    with raw_dart_session(db_path) as conn:
        conn.executescript(RAW_DART_SCHEMA_SQL)
