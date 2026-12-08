"""Thread-safe SQLite connection factory and write lock for Campus-Bibliothek."""

import sqlite3
import threading
from core.config import get_database_path

DB_PATH = get_database_path()

_local = threading.local()
_db_write_lock = threading.Lock()


def get_db_connection() -> sqlite3.Connection:
    """Thread-safe SQLite connection factory with high-performance WAL and memory caching."""
    if not hasattr(_local, "conn") or _local.conn is None:
        conn = sqlite3.connect(DB_PATH, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 30000;")
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA synchronous = NORMAL;")
        conn.execute("PRAGMA cache_size = -64000;")  # 64 MB SQLite RAM cache
        conn.execute("PRAGMA temp_store = MEMORY;")
        conn.execute("PRAGMA mmap_size = 268435456;")  # 256 MB memory-mapped I/O
        conn.execute("PRAGMA foreign_keys = ON;")
        _local.conn = conn
    return _local.conn
