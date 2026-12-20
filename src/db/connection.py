from contextlib import contextmanager
from pathlib import Path
import sqlite3
from typing import Iterator

from src.config import DB_PATH


def get_connection(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(str(target), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA page_size = 8192;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    return conn


@contextmanager
def db_session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = get_connection(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def vacuum_db(db_path: Path | None = None) -> tuple[int, int]:
    """Run WAL checkpoint + VACUUM to reclaim fragmented B-tree space. Returns (before_bytes, after_bytes)."""
    target = db_path or DB_PATH
    before = target.stat().st_size if target.exists() else 0
    conn = get_connection(target)
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.execute("VACUUM;")
    finally:
        conn.close()
    after = target.stat().st_size if target.exists() else 0
    return before, after
