"""Thread-safe persistent SQLite cache (with L1 RAM LRU) & sliding-window rate tracker."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from config import CACHE_DIR

_L1_MAX_ENTRIES = 2048
_CLEANUP_INTERVAL_SECONDS = 300.0


class DiskResponseCache:
    """Fast L1 in-memory LRU + L2 WAL SQLite TTL cache and rate-limit log."""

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
        self._l1: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._last_cleanup = time.time()
        try:
            self._conn = sqlite3.connect(
                self.db_path, check_same_thread=False, timeout=15.0
            )
            if self.db_path != ":memory:":
                self._conn.execute("PRAGMA journal_mode=WAL")
                self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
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
                CREATE INDEX IF NOT EXISTS idx_api_cache_expires
                    ON api_cache (expires_at);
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

    def _l1_get(self, key: str, now: float) -> tuple[bool, Any]:
        entry = self._l1.get(key)
        if entry is None:
            return (False, None)
        expires_at, value = entry
        if expires_at <= now:
            self._l1.pop(key, None)
            return (False, None)
        self._l1.move_to_end(key)
        return (True, value)

    def _l1_set(self, key: str, value: Any, expires_at: float) -> None:
        self._l1[key] = (expires_at, value)
        self._l1.move_to_end(key)
        while len(self._l1) > _L1_MAX_ENTRIES:
            self._l1.popitem(last=False)

    def _maybe_prune_expired(self, now: float) -> None:
        if (now - self._last_cleanup) < _CLEANUP_INTERVAL_SECONDS:
            return
        self._last_cleanup = now
        self._conn.execute("DELETE FROM api_cache WHERE expires_at <= ?", (now,))
        self._conn.commit()

    def get(self, key: str) -> Any | None:
        """Return cached JSON value if present and not expired, else None."""
        now = time.time()
        with self._lock:
            hit, value = self._l1_get(key, now)
            if hit:
                return value
            row = self._conn.execute(
                "SELECT payload_json, expires_at FROM api_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
        if row is None:
            return None
        payload_json, expires_at = row
        if expires_at <= now:
            # Defer SQLite DELETE/commit to periodic write cleanup to keep read path lock-free
            return None
        try:
            decoded = json.loads(payload_json)
        except ValueError:
            return None
        with self._lock:
            self._l1_set(key, decoded, float(expires_at))
        return decoded

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        """Store JSON-serializable value with a TTL in seconds."""
        if ttl_seconds <= 0:
            return
        now = time.time()
        expires_at = now + ttl_seconds
        serialized = json.dumps(value)
        with self._lock:
            self._l1_set(key, value, expires_at)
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
            self._maybe_prune_expired(now)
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
            self._l1.clear()
            self._conn.execute("DELETE FROM api_cache")
            self._conn.execute("DELETE FROM rate_log")
            self._conn.commit()

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        with self._lock:
            self._l1.clear()
            self._conn.close()
