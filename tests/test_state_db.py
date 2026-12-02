# test_state_db.py
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import sqlite3
import zlib

import pytest

from tavern.state_db import StateDB


@pytest.fixture
def db(tmp_path):
    store = StateDB(tmp_path / 'nested' / 'state.db')
    yield store
    try:
        store.close()
    except sqlite3.Error:
        pass


def _raw(db, sql, params=()):
    with db._lock:
        db._conn.execute(sql, params)
        db._conn.commit()


def test_creates_missing_parent_directory(tmp_path):
    path = tmp_path / 'a' / 'b' / 'state.db'
    store = StateDB(path)
    try:
        assert path.exists()
    finally:
        store.close()


def test_get_miss_is_none_and_stale(db):
    assert db.get('absent') == (None, True)
    assert db.get_blob('absent') == (None, True)


def test_set_get_roundtrip_without_max_age_is_never_stale(db):
    db.set('installed', {'formulae': ['git']}, updated_at=1.0)
    assert db.get('installed') == ({'formulae': ['git']}, False)


def test_set_replaces_existing_value(db):
    db.set('k', 1)
    db.set('k', 2)
    assert db.get('k')[0] == 2


def test_staleness_follows_max_age_with_injected_clock(db):
    db.set('k', ['x'], updated_at=100.0)
    assert db.get('k', max_age=50, now=120.0) == (['x'], False)
    # Exactly at the limit is still fresh; only strictly older is stale.
    assert db.get('k', max_age=50, now=150.0) == (['x'], False)
    assert db.get('k', max_age=50, now=150.5) == (['x'], True)


def test_get_uses_wall_clock_when_now_not_given(db):
    db.set('k', 1)
    assert db.get('k', max_age=3600)[1] is False
    db.set('old', 1, updated_at=1.0)
    assert db.get('old', max_age=3600)[1] is True


def test_corrupt_json_row_is_dropped_and_reported_as_miss(db):
    _raw(db, 'INSERT INTO state_cache VALUES (?, ?, ?)', ('bad', '{not json', 1.0))
    assert db.get('bad') == (None, True)
    # The corrupt row was deleted, so the next read is a plain miss.
    with db._lock:
        row = db._conn.execute(
            'SELECT 1 FROM state_cache WHERE key = ?', ('bad',)
        ).fetchone()
    assert row is None


def test_delete_removes_key_from_both_tables(db):
    db.set('k', 1)
    db.set_blob('k', [1, 2, 3])
    db.delete('k')
    assert db.get('k') == (None, True)
    assert db.get_blob('k') == (None, True)


def test_delete_leaves_other_keys(db):
    db.set('keep', 1)
    db.set('drop', 2)
    db.delete('drop')
    assert db.get('keep')[0] == 1


def test_blob_roundtrip_and_staleness(db):
    payload = [{'name': 'wget', 'desc': 'é' * 10}]
    db.set_blob('catalog_formulae', payload, updated_at=100.0)
    assert db.get_blob('catalog_formulae') == (payload, False)
    assert db.get_blob('catalog_formulae', max_age=10, now=105.0) == (payload, False)
    assert db.get_blob('catalog_formulae', max_age=10, now=111.0) == (payload, True)


def test_blob_is_stored_compressed(db):
    payload = ['x' * 1000]
    db.set_blob('k', payload)
    with db._lock:
        stored = db._conn.execute(
            'SELECT payload FROM blob_cache WHERE key = ?', ('k',)
        ).fetchone()[0]
    assert len(stored) < len(json.dumps(payload))
    assert json.loads(zlib.decompress(stored)) == payload


def test_blob_and_state_namespaces_are_independent(db):
    db.set('k', 'state')
    db.set_blob('k', 'blob')
    assert db.get('k')[0] == 'state'
    assert db.get_blob('k')[0] == 'blob'


@pytest.mark.parametrize('garbage', [
    b'not zlib at all',                       # zlib.error
    zlib.compress(b'\xff\xfe\xfd'),            # UnicodeError on decode
    zlib.compress(b'{truncated'),              # ValueError (JSONDecodeError)
])
def test_corrupt_blob_is_dropped_and_reported_as_miss(db, garbage):
    _raw(db, 'INSERT INTO blob_cache VALUES (?, ?, ?)', ('bad', garbage, 1.0))
    assert db.get_blob('bad') == (None, True)
    with db._lock:
        row = db._conn.execute(
            'SELECT 1 FROM blob_cache WHERE key = ?', ('bad',)
        ).fetchone()
    assert row is None


def test_clear_empties_both_tables_but_keeps_connection(db):
    db.set('a', 1)
    db.set_blob('b', [2])
    db.clear()
    assert db.get('a') == (None, True)
    assert db.get_blob('b') == (None, True)
    db.set('c', 3)
    assert db.get('c')[0] == 3


def test_data_persists_across_reopen(tmp_path):
    path = tmp_path / 'state.db'
    first = StateDB(path)
    first.set('k', {'v': 1})
    first.set_blob('b', [1])
    first.close()
    second = StateDB(path)
    try:
        assert second.get('k')[0] == {'v': 1}
        assert second.get_blob('b')[0] == [1]
    finally:
        second.close()


def test_sqlite_errors_never_raise_from_read_write_delete_clear(tmp_path):
    store = StateDB(tmp_path / 'state.db')
    store.set('k', 1)
    store.set_blob('b', [1])
    store.close()
    # Every public operation on a closed connection hits sqlite3.Error
    # (ProgrammingError); the cache degrades to a miss instead of crashing.
    assert store.get('k') == (None, True)
    assert store.get_blob('b') == (None, True)
    store.set('k', 2)
    store.set_blob('b', [2])
    store.delete('k')
    store.clear()

