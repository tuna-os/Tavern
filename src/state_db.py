# state_db.py - Persistent SQLite cache for Tavern background state
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import sqlite3
import threading
import time
import zlib
from pathlib import Path

from .logging_util import get_logger

_log = get_logger('state_db')


class StateDB:
    """Thread-safe SQLite key-value store for cached Homebrew state."""

    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=5.0,
            check_same_thread=False,
        )
        with self._lock:
            self._conn.execute('PRAGMA journal_mode=WAL')
            self._conn.execute(
                'CREATE TABLE IF NOT EXISTS state_cache ('
                'key TEXT PRIMARY KEY, '
                'payload TEXT NOT NULL, '
                'updated_at REAL NOT NULL)'
            )
            self._conn.execute(
                'CREATE TABLE IF NOT EXISTS blob_cache ('
                'key TEXT PRIMARY KEY, '
                'payload BLOB NOT NULL, '
                'updated_at REAL NOT NULL)'
            )
            self._conn.commit()

    def get(self, key, max_age=None, *, now=None):
        """Return ``(data, is_stale)`` for ``key``, or ``(None, True)`` on miss/error."""
        try:
            with self._lock:
                row = self._conn.execute(
                    'SELECT payload, updated_at FROM state_cache WHERE key = ?',
                    (key,),
                ).fetchone()
        except sqlite3.Error as err:
            _log.warning('StateDB read failed for %s: %s', key, err)
            return None, True

        if row is None:
            return None, True

        payload_str, updated_at = row
        try:
            data = json.loads(payload_str)
        except (TypeError, ValueError) as err:
            _log.warning('StateDB corrupt JSON for %s: %s', key, err)
            self.delete(key)
            return None, True

        if max_age is None:
            return data, False
        current = time.time() if now is None else now
        return data, (current - float(updated_at)) > max_age

    def set(self, key, data, updated_at=None):
        """Persist ``data`` under ``key`` with the current timestamp."""
        ts = time.time() if updated_at is None else float(updated_at)
        payload = json.dumps(data, separators=(',', ':'))
        try:
            with self._lock:
                self._conn.execute(
                    'INSERT OR REPLACE INTO state_cache (key, payload, updated_at) '
                    'VALUES (?, ?, ?)',
                    (key, payload, ts),
                )
                self._conn.commit()
        except sqlite3.Error as err:
            _log.warning('StateDB write failed for %s: %s', key, err)

    def delete(self, key):
        """Remove ``key`` from the cache."""
        try:
            with self._lock:
                self._conn.execute('DELETE FROM state_cache WHERE key = ?', (key,))
                self._conn.execute('DELETE FROM blob_cache WHERE key = ?', (key,))
                self._conn.commit()
        except sqlite3.Error as err:
            _log.warning('StateDB delete failed for %s: %s', key, err)

    def get_blob(self, key, max_age=None, *, now=None):
        """Return ``(data, is_stale)`` for a compressed JSON blob, or ``(None, True)``."""
        try:
            with self._lock:
                row = self._conn.execute(
                    'SELECT payload, updated_at FROM blob_cache WHERE key = ?',
                    (key,),
                ).fetchone()
        except sqlite3.Error as err:
            _log.warning('StateDB blob read failed for %s: %s', key, err)
            return None, True

        if row is None:
            return None, True

        compressed, updated_at = row
        try:
            data = json.loads(zlib.decompress(compressed).decode('utf-8'))
        except (zlib.error, UnicodeError, TypeError, ValueError) as err:
            _log.warning('StateDB corrupt blob for %s: %s', key, err)
            self.delete(key)
            return None, True

        if max_age is None:
            return data, False
        current = time.time() if now is None else now
        return data, (current - float(updated_at)) > max_age

    def blob_updated_at(self, key):
        """Return the blob's ``updated_at`` timestamp, or ``None`` on miss/error.

        Reads the timestamp column only; the payload is not decompressed.
        """
        try:
            with self._lock:
                row = self._conn.execute(
                    'SELECT updated_at FROM blob_cache WHERE key = ?',
                    (key,),
                ).fetchone()
        except sqlite3.Error as err:
            _log.warning('StateDB blob age read failed for %s: %s', key, err)
            return None
        return None if row is None else float(row[0])

    def set_blob(self, key, data, updated_at=None):
        """Compress and persist ``data`` as a SQLite BLOB under ``key``."""
        ts = time.time() if updated_at is None else float(updated_at)
        compressed = zlib.compress(
            json.dumps(data, separators=(',', ':')).encode('utf-8'),
            level=1,
        )
        try:
            with self._lock:
                self._conn.execute(
                    'INSERT OR REPLACE INTO blob_cache (key, payload, updated_at) '
                    'VALUES (?, ?, ?)',
                    (key, sqlite3.Binary(compressed), ts),
                )
                self._conn.commit()
        except sqlite3.Error as err:
            _log.warning('StateDB blob write failed for %s: %s', key, err)

    def clear(self):
        """Remove every cached row while keeping the connection and file."""
        try:
            with self._lock:
                self._conn.execute('DELETE FROM state_cache')
                self._conn.execute('DELETE FROM blob_cache')
                self._conn.commit()
                self._conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                self._conn.execute('VACUUM')
        except sqlite3.Error as err:
            _log.warning('StateDB clear failed: %s', err)

    def close(self):
        """Close the underlying SQLite connection."""
        with self._lock:
            self._conn.close()
