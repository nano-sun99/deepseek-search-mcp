"""Small SQLite-backed TTL cache (stdlib only, thread-safe)."""

import json
import os
import sqlite3
import threading
import time

from . import config


class Cache:
    def __init__(self, path=None, enabled=None):
        self.path = path or config.cache_path()
        self.enabled = config.cache_enabled() if enabled is None else enabled
        self._lock = threading.Lock()
        self._conn = None

    def _connect(self):
        if self._conn is not None:
            return self._conn
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        conn = sqlite3.connect(self.path, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS cache ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL, "
            "created_at REAL NOT NULL, expires_at REAL NOT NULL)"
        )
        conn.commit()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        self._conn = conn
        return conn

    def get(self, key):
        if not self.enabled:
            return None
        with self._lock:
            try:
                conn = self._connect()
                row = conn.execute(
                    "SELECT value, expires_at FROM cache WHERE key = ?", (key,)
                ).fetchone()
                if not row:
                    return None
                if row[1] < time.time():
                    conn.execute("DELETE FROM cache WHERE key = ?", (key,))
                    conn.commit()
                    return None
                return json.loads(row[0])
            except Exception:
                return None

    def set(self, key, value, ttl):
        if not self.enabled or ttl <= 0:
            return
        with self._lock:
            try:
                conn = self._connect()
                now = time.time()
                conn.execute(
                    "INSERT OR REPLACE INTO cache (key, value, created_at, expires_at) "
                    "VALUES (?, ?, ?, ?)",
                    (key, json.dumps(value, ensure_ascii=False), now, now + ttl),
                )
                conn.execute("DELETE FROM cache WHERE expires_at < ?", (now,))
                conn.commit()
            except Exception:
                pass

    def close(self):
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None
