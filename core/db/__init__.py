"""Modular database package for Campus-Bibliothek."""

from core.db.connection import DB_PATH, _db_write_lock, get_db_connection

__all__ = ["DB_PATH", "_db_write_lock", "get_db_connection"]
