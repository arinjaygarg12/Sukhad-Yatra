"""Thread-safe persistent SQLite cache & sliding-window rate tracker."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from config import CACHE_DIR


class DiskResponseCache:
    """Simple TTL key-value JSON cache and rate-limit log backed by SQLite."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        if db_path is None:
            try:
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                resolved = str(CACHE_DIR / "api_cache.sqlite")
            except OSError:
                resolved = ":memory:"
        elif str(db_path) == ":memory:":
            resolved = ":memory:"
        else:
            path_obj = Path(db_path)
            try:
                path_obj.parent.mkdir(parents=True, exist_ok=True)
                resolved = str(path_obj)
            except OSError:
                resolved = ":memory:"

        self.db_path = resolved
        self._lock = threading.Lock()
        try:
            self._conn = sqlite3.connect(
                self.db_path, check_same_thread=False, timeout=15.0
            )
        except sqlite3.Error:
            self.db_path = ":memory:"
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS api_cache (
                    cache_key TEXT PRIMARY KEY,
                    payload_json TEXT NOT NULL,
                    expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rate_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT NOT NULL,
                    called_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rate_log_provider_ts
                    ON rate_log (provider, called_at);
                """
            )
            self._conn.commit()

    def get(self, key: str) -> Any | None:
        """Return cached JSON value if present and not expired, else None."""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json, expires_at FROM api_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return None
            payload_json, expires_at = row
            if expires_at <= now:
                self._conn.execute("DELETE FROM api_cache WHERE cache_key = ?", (key,))
                self._conn.commit()
                return None
        try:
            return json.loads(payload_json)
        except ValueError:
            return None

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        """Store JSON-serializable value with a TTL in seconds."""
        if ttl_seconds <= 0:
            return
        expires_at = time.time() + ttl_seconds
        serialized = json.dumps(value)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO api_cache (cache_key, payload_json, expires_at)
                VALUES (?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    expires_at = excluded.expires_at
                """,
                (key, serialized, expires_at),
            )
            self._conn.commit()

    def remaining_rate_budget(
        self,
        provider: str,
        limit: int,
        window_seconds: float = 62.0,
    ) -> tuple[int, float]:
        """Return (remaining_slots, wait_seconds_until_next_slot) in the sliding window."""
        if limit <= 0:
            return (0, window_seconds)
        now = time.time()
        cutoff = now - window_seconds
        with self._lock:
            self._conn.execute(
                "DELETE FROM rate_log WHERE provider = ? AND called_at <= ?",
                (provider, cutoff),
            )
            rows = self._conn.execute(
                "SELECT called_at FROM rate_log WHERE provider = ? ORDER BY called_at ASC",
                (provider,),
            ).fetchall()
            self._conn.commit()

        used = len(rows)
        if used < limit:
            return (limit - used, 0.0)
        oldest = float(rows[0][0])
        wait_sec = max(1.0, (oldest + window_seconds) - now)
        return (0, wait_sec)

    def record_rate_call(self, provider: str) -> None:
        """Record one live API call timestamp for rate limiting."""
        with self._lock:
            self._conn.execute(
                "INSERT INTO rate_log (provider, called_at) VALUES (?, ?)",
                (provider, time.time()),
            )
            self._conn.commit()

    def clear(self) -> None:
        """Remove all cached entries and rate-limit logs."""
        with self._lock:
            self._conn.execute("DELETE FROM api_cache")
            self._conn.execute("DELETE FROM rate_log")
            self._conn.commit()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()
