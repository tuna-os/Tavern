# cache_policy.py - bounded, versioned cache lifecycle
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import os
import tempfile
import time
from pathlib import Path

# How long each cached file stays fresh, in seconds. docs/CACHE.md describes
# these lifetimes; change them here and there, not at a call site.
HOUR = 60 * 60
CATALOG_TTL = 12 * HOUR  # formulae.json and casks.json, read at catalog load
# The background refresher replaces formulae.json and casks.json sooner than
# a catalog load would, so a long-running app does not wait 12 hours.
CATALOG_BACKGROUND_REFRESH_AGE = 4 * HOUR
CURATION_TTL = 6 * HOUR
ANALYTICS_TTL = 24 * HOUR
POPULAR_TAPS_TTL = 24 * HOUR
VERSION_HISTORY_TTL = 24 * HOUR


# The open SQLite database (src/state_db.py) lives in the cache directory but is
# owned by StateDB. Unlinking it under the live connection leaves the app
# reading and writing a deleted inode, so clear() and eviction skip it; clear
# its contents through StateDB.clear() instead.
STATE_DB_FILES = frozenset({'state.db', 'state.db-wal', 'state.db-shm'})


class CacheManager:
    """Own Tavern cache writes, accounting, eviction, and safe clearing."""

    SCHEMA_VERSION = 1

    def __init__(self, root, max_bytes=256 * 1024 * 1024):
        self.root = Path(root).resolve()
        self.max_bytes = int(max_bytes)
        self.root.mkdir(parents=True, exist_ok=True)
        self._write_version_marker()

    def _write_version_marker(self):
        marker = self.root / 'CACHE_VERSION'
        if marker.exists() and marker.read_text(encoding='utf-8').strip() == str(self.SCHEMA_VERSION):
            return
        self.clear()
        marker.write_text(f'{self.SCHEMA_VERSION}\n', encoding='utf-8')

    def _safe_path(self, path):
        candidate = Path(path).resolve()
        if candidate != self.root and self.root not in candidate.parents:
            raise ValueError('cache path escapes Tavern cache directory')
        return candidate

    def atomic_write_json(self, path, data):
        target = self._safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode='w', encoding='utf-8', dir=target.parent, delete=False
        ) as handle:
            temp_path = Path(handle.name)
            try:
                json.dump(data, handle, separators=(',', ':'))
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                _discard_temp(handle, temp_path)
                raise
        _replace_or_discard(temp_path, target)
        self.enforce_quota(protected={target, self.root / 'CACHE_VERSION'})

    def atomic_write_bytes(self, path, data):
        target = self._safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode='wb', dir=target.parent, delete=False) as handle:
            temp_path = Path(handle.name)
            try:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            except BaseException:
                _discard_temp(handle, temp_path)
                raise
        _replace_or_discard(temp_path, target)
        self.enforce_quota(protected={target, self.root / 'CACHE_VERSION'})

    def read_json(self, path, max_age, *, now=None):
        """Read JSON and report staleness, removing corrupt cache entries."""
        target = self._safe_path(path)
        if not target.exists():
            return None, True
        try:
            with target.open(encoding='utf-8') as handle:
                stat = os.fstat(handle.fileno())
                data = json.load(handle)
                # LRU reads must not renew the download timestamp used for
                # TTL. Touch the open inode so a concurrent atomic replacement
                # cannot receive timestamps from the older file.
                os.utime(handle.fileno(), ns=(time.time_ns(), stat.st_mtime_ns))
            age = (time.time() if now is None else now) - stat.st_mtime
            return data, age > max_age
        except (OSError, UnicodeError, json.JSONDecodeError):
            try:
                target.unlink()
            except OSError:
                pass
            return None, True

    def _is_state_db(self, path):
        return path.parent == self.root and path.name in STATE_DB_FILES

    def files(self):
        return [path for path in self.root.rglob('*') if path.is_file()]

    def size_bytes(self):
        total = 0
        for path in self.files():
            try:
                total += path.stat().st_size
            except OSError:
                continue
        return total

    def enforce_quota(self, protected=None):
        protected = {self._safe_path(path) for path in (protected or set())}
        files = []
        total = 0
        for path in self.files():
            try:
                stat = path.stat()
            except OSError:
                continue
            total += stat.st_size
            if path.resolve() not in protected and not self._is_state_db(path):
                files.append((stat.st_atime, stat.st_mtime, stat.st_size, path))
        for _atime, _mtime, size, path in sorted(files):
            if total <= self.max_bytes:
                break
            try:
                path.unlink()
                total -= size
            except OSError:
                continue
        return total

    def clear(self):
        if not self.root.exists():
            return
        for path in sorted(self.root.rglob('*'), reverse=True):
            safe = self._safe_path(path)
            if self._is_state_db(safe):
                continue
            try:
                if safe.is_file() or safe.is_symlink():
                    safe.unlink()
                elif safe.is_dir():
                    safe.rmdir()
            except OSError:
                continue


def cache_manager_for(owner):
    """Return a manager bound to an owner's current cache directory."""
    root = Path(owner._cache_dir).resolve()
    manager = getattr(owner, '_cache_manager', None)
    if manager is None or manager.root != root:
        manager = CacheManager(root)
        owner._cache_manager = manager
    return manager


def _discard_temp(handle, temp_path):
    """Close and remove a temporary file whose write failed."""
    handle.close()
    temp_path.unlink(missing_ok=True)


def _replace_or_discard(temp_path, target):
    """Rename a written temporary file over ``target``; remove it on failure."""
    try:
        os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
