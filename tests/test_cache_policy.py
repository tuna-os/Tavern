# test_cache_policy.py
# SPDX-License-Identifier: GPL-3.0-or-later

import ast
import io
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from tavern.cache_policy import CacheManager, cache_manager_for, cache_slug, icon_cache_name


def test_atomic_json_roundtrip(tmp_path):
    manager = CacheManager(tmp_path)
    path = tmp_path / 'catalog.json'
    manager.atomic_write_json(path, {'packages': ['git']})
    assert json.loads(path.read_text()) == {'packages': ['git']}


def test_quota_evicts_oldest_file(tmp_path):
    manager = CacheManager(tmp_path, max_bytes=12)
    old = tmp_path / 'old.bin'
    new = tmp_path / 'new.bin'
    manager.atomic_write_bytes(old, b'12345678')
    manager.atomic_write_bytes(new, b'abcdefgh')
    assert new.exists()
    assert not old.exists()


def test_clear_preserves_root(tmp_path):
    manager = CacheManager(tmp_path)
    manager.atomic_write_bytes(tmp_path / 'icon.png', b'png')
    manager.clear()
    assert tmp_path.exists()
    assert list(tmp_path.iterdir()) == []


def test_path_escape_is_rejected(tmp_path):
    manager = CacheManager(tmp_path / 'cache')
    with pytest.raises(ValueError):
        manager.atomic_write_bytes(tmp_path / 'outside', b'nope')


def test_manager_rebinds_when_owner_cache_directory_changes(tmp_path):
    class Owner:
        pass

    owner = Owner()
    owner._cache_dir = str(tmp_path / 'first')
    first = cache_manager_for(owner)
    owner._cache_dir = str(tmp_path / 'second')
    second = cache_manager_for(owner)
    assert first is not second
    assert second.root == (tmp_path / 'second').resolve()


def test_read_json_reports_stale_and_updates_access_time(tmp_path):
    manager = CacheManager(tmp_path)
    path = tmp_path / 'catalog.json'
    manager.atomic_write_json(path, {'packages': ['git']})
    assert manager.read_json(path, 60, now=path.stat().st_mtime + 30) == (
        {'packages': ['git']}, False,
    )
    assert manager.read_json(path, 60, now=path.stat().st_mtime + 90)[1] is True


def test_read_json_removes_corrupt_entry(tmp_path):
    manager = CacheManager(tmp_path)
    path = tmp_path / 'catalog.json'
    path.write_text('{broken', encoding='utf-8')
    assert manager.read_json(path, 60) == (None, True)
    assert not path.exists()


def test_reads_do_not_renew_download_freshness(tmp_path):
    manager = CacheManager(tmp_path)
    path = tmp_path / 'catalog.json'
    manager.atomic_write_json(path, {'packages': ['git']})
    os.utime(path, (1000, 1000))
    written_ns = path.stat().st_mtime_ns
    assert manager.read_json(path, 60, now=1050)[1] is False
    assert path.stat().st_atime > 1000
    assert path.stat().st_mtime_ns == written_ns
    assert manager.read_json(path, 60, now=1070)[1] is True
    assert path.stat().st_mtime_ns == written_ns


def test_cache_lifetimes_match_cache_md():
    from tavern import cache_policy

    # docs/CACHE.md states these numbers; a change here is a change there.
    assert cache_policy.CATALOG_TTL == 12 * 60 * 60
    assert cache_policy.CATALOG_BACKGROUND_REFRESH_AGE == 4 * 60 * 60
    assert cache_policy.CURATION_TTL == 6 * 60 * 60
    assert cache_policy.ANALYTICS_TTL == 24 * 60 * 60
    assert cache_policy.POPULAR_TAPS_TTL == 24 * 60 * 60
    assert cache_policy.VERSION_HISTORY_TTL == 24 * 60 * 60


def _numeric_cache_ages(tree):
    """Yield the line of each ``max_age=`` argument that is a number, not a name."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg != 'max_age':
                continue
            literals = [
                n for n in ast.walk(keyword.value)
                if isinstance(n, ast.Constant) and isinstance(n.value, (int, float))
            ]
            names = [n for n in ast.walk(keyword.value) if isinstance(n, (ast.Name, ast.Attribute))]
            if literals and not names:
                yield keyword.value.lineno


def test_cache_reads_use_a_named_lifetime():
    # Each catalog lifetime was once a literal repeated at several call sites,
    # and docs/CACHE.md described only one of them. A cache read names its
    # lifetime from cache_policy.py so that one place holds each rule.
    source_dir = Path(__file__).parents[1] / 'src'
    violations = []
    for path in sorted(source_dir.glob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        violations.extend(f'{path.name}:{line}' for line in _numeric_cache_ages(tree))

    assert not violations, (
        'max_age= is a number (name it in cache_policy.py): ' + ', '.join(violations)
    )


def test_numeric_cache_age_check_reports_literals_only():
    source = '\n'.join((
        "load('a', max_age=43200)",
        "load('b', max_age=12 * 60 * 60)",
        "load('c', max_age=CATALOG_TTL)",
        "load('d', max_age=2 * HOUR)",
        "load('e', max_age=cache_policy.CURATION_TTL)",
    ))
    assert list(_numeric_cache_ages(ast.parse(source))) == [1, 2]


def test_clear_cache_keeps_open_state_db_usable(tmp_path):
    from types import SimpleNamespace

    from tavern.backend_cache import CacheMixin
    from tavern.state_db import StateDB

    db = StateDB(tmp_path / 'state.db')
    db.set_blob('catalog_formulae', [{'name': 'wget'}])
    host = SimpleNamespace(_cache_dir=str(tmp_path), _state_db=db)
    (tmp_path / 'formulae.json').write_text('[]')

    CacheMixin.clear_cache(host)

    assert (tmp_path / 'state.db').exists()
    assert not (tmp_path / 'formulae.json').exists()
    assert db.get_blob('catalog_formulae', max_age=3600) == (None, True)
    db.set_blob('catalog_casks', [{'name': 'x'}])
    fresh = StateDB(tmp_path / 'state.db')
    assert fresh.get_blob('catalog_casks')[0] == [{'name': 'x'}]
    fresh.close()
    db.close()


def test_quota_never_evicts_state_db(tmp_path):
    cache = CacheManager(tmp_path, max_bytes=10)
    for name in ('state.db', 'state.db-wal', 'state.db-shm'):
        (tmp_path / name).write_bytes(b'x' * 100)
    cache.atomic_write_bytes(tmp_path / 'other.bin', b'y' * 100)
    cache.enforce_quota()
    assert all((tmp_path / n).exists() for n in ('state.db', 'state.db-wal', 'state.db-shm'))


def test_size_bytes_counts_nested_files(tmp_path):
    cache = CacheManager(tmp_path)
    before = cache.size_bytes()
    cache.atomic_write_bytes(tmp_path / 'a.bin', b'x' * 5)
    cache.atomic_write_bytes(tmp_path / 'sub' / 'b.bin', b'y' * 7)
    assert cache.size_bytes() == before + 12


def test_quota_spares_protected_paths_even_when_oldest(tmp_path):
    cache = CacheManager(tmp_path, max_bytes=1000)
    keep = tmp_path / 'keep.bin'
    drop = tmp_path / 'drop.bin'
    cache.atomic_write_bytes(keep, b'k' * 100)
    cache.atomic_write_bytes(drop, b'd' * 100)
    os.utime(keep, (1, 1))
    os.utime(drop, (2, 2))
    cache.max_bytes = 100
    cache.enforce_quota(protected={keep})
    assert keep.exists()
    assert not drop.exists()


def test_quota_keeps_evicting_after_one_entry_cannot_be_removed(tmp_path, monkeypatch):
    cache = CacheManager(tmp_path, max_bytes=1000)
    stuck = tmp_path / 'stuck.bin'
    older = tmp_path / 'older.bin'
    newer = tmp_path / 'newer.bin'
    for path, stamp in ((stuck, 1), (older, 2), (newer, 3)):
        cache.atomic_write_bytes(path, b'z' * 100)
        os.utime(path, (stamp, stamp))
    cache.max_bytes = 150
    real_unlink = Path.unlink

    def fail_for_stuck(self, *args, **kwargs):
        if self.name == 'stuck.bin':
            raise PermissionError('cannot remove')
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fail_for_stuck)
    remaining = cache.enforce_quota()

    assert stuck.exists()
    assert not older.exists()
    # The failed removal is not counted as freed space.
    assert remaining == cache.size_bytes()


def test_clear_is_a_no_op_when_the_root_is_gone(tmp_path):
    root = tmp_path / 'cache'
    cache = CacheManager(root)
    shutil.rmtree(root)
    cache.clear()
    assert not root.exists()


def test_atomic_write_json_cleans_up_temp_file_on_serialize_error(tmp_path):
    manager = CacheManager(tmp_path)
    target = tmp_path / 'catalog.json'
    manager.atomic_write_json(target, {'packages': ['git']})

    with pytest.raises(TypeError):
        manager.atomic_write_json(target, {'x': object()})

    assert list(tmp_path.glob('tmp*')) == []
    assert json.loads(target.read_text(encoding='utf-8')) == {'packages': ['git']}


@pytest.mark.parametrize(
    ('method_name', 'initial', 'updated'),
    [
        ('atomic_write_json', {'packages': ['git']}, {'packages': ['rg']}),
        ('atomic_write_bytes', b'original', b'replacement'),
    ],
)
def test_atomic_write_cleans_up_temp_file_on_fsync_error(
    tmp_path, monkeypatch, method_name, initial, updated
):
    manager = CacheManager(tmp_path)
    target = tmp_path / 'entry'
    getattr(manager, method_name)(target, initial)
    expected_bytes = target.read_bytes()

    def fail_fsync(_fd):
        raise OSError('fsync failed')

    monkeypatch.setattr(os, 'fsync', fail_fsync)

    with pytest.raises(OSError, match='fsync failed'):
        getattr(manager, method_name)(target, updated)

    assert list(tmp_path.glob('tmp*')) == []
    assert target.read_bytes() == expected_bytes


@pytest.mark.parametrize(
    ('method_name', 'initial', 'updated'),
    [
        ('atomic_write_json', {'packages': ['git']}, {'packages': ['rg']}),
        ('atomic_write_bytes', b'original', b'replacement'),
    ],
)
def test_atomic_write_cleans_up_temp_file_on_replace_error(
    tmp_path, monkeypatch, method_name, initial, updated
):
    manager = CacheManager(tmp_path)
    target = tmp_path / 'entry'
    getattr(manager, method_name)(target, initial)
    expected_bytes = target.read_bytes()

    def fail_replace(_src, _dst):
        raise OSError('replace failed')

    monkeypatch.setattr(os, 'replace', fail_replace)

    with pytest.raises(OSError, match='replace failed'):
        getattr(manager, method_name)(target, updated)

    assert list(tmp_path.glob('tmp*')) == []
    assert target.read_bytes() == expected_bytes


def test_atomic_write_bytes_cleans_up_temp_file_on_write_error(tmp_path):
    manager = CacheManager(tmp_path)
    target = tmp_path / 'blob.bin'
    manager.atomic_write_bytes(target, b'original')

    with pytest.raises(TypeError):
        manager.atomic_write_bytes(target, 'not-bytes')

    assert list(tmp_path.glob('tmp*')) == []
    assert target.read_bytes() == b'original'


def test_atomic_write_cleans_up_temp_file_on_flush_error(tmp_path, monkeypatch):
    manager = CacheManager(tmp_path)
    target = tmp_path / 'blob.bin'
    manager.atomic_write_bytes(target, b'original')
    real_ntf = tempfile.NamedTemporaryFile
    handles = []

    def fail_flush():
        raise OSError('flush failed')

    def ntf_with_failing_flush(*args, **kwargs):
        handle = real_ntf(*args, **kwargs)
        handles.append(handle)
        monkeypatch.setattr(handle, 'flush', fail_flush)
        return handle

    monkeypatch.setattr(tempfile, 'NamedTemporaryFile', ntf_with_failing_flush)

    with pytest.raises(OSError, match='flush failed'):
        manager.atomic_write_bytes(target, b'replacement')

    assert len(handles) == 1
    assert handles[0].closed
    assert list(tmp_path.glob('tmp*')) == []
    assert target.read_bytes() == b'original'


@pytest.mark.parametrize('name, expected', [
    ('firefox', 'icon_firefox.png'),
    ('python@3.12', 'icon_python_3.12.png'),
    ('owner/tap/name', 'icon_owner_tap_name.png'),
    ('../../etc/passwd', 'icon_etc_passwd.png'),
])
def test_icon_cache_name_is_one_safe_component(name, expected):
    assert icon_cache_name(name) == expected


@pytest.mark.parametrize('name, expected', [
    ('', 'unnamed'),
    (None, 'unnamed'),
    ('..', 'unnamed'),
    ('a..b', 'a_b'),
    ('Xcode-X', 'Xcode-X'),
])
def test_cache_slug_edge_cases(name, expected):
    assert cache_slug(name) == expected


def test_new_cache_creates_missing_parents_and_reports_a_reset(tmp_path):
    root = tmp_path / 'a' / 'b' / 'cache'
    first = CacheManager(root)
    assert first.schema_reset is True
    assert (root / 'CACHE_VERSION').read_bytes() == b'1\n'
    first.atomic_write_bytes(root / 'kept', b'data')

    again = CacheManager(root)

    assert again.schema_reset is False
    assert (root / 'kept').read_bytes() == b'data'


def test_other_schema_version_discards_the_cache(tmp_path):
    (tmp_path / 'CACHE_VERSION').write_bytes(b'0\n')
    (tmp_path / 'old.json').write_bytes(b'{}')

    manager = CacheManager(tmp_path)

    assert manager.schema_reset is True
    assert not (tmp_path / 'old.json').exists()
    assert (tmp_path / 'CACHE_VERSION').read_bytes() == b'1\n'


def test_cache_files_are_utf8_whatever_the_locale_encoding(tmp_path, monkeypatch):
    # pathlib and tempfile ask io.text_encoding() for the default encoding.
    monkeypatch.setattr(io, 'text_encoding', lambda encoding, stacklevel=2: encoding or 'utf-16')
    manager = CacheManager(tmp_path)
    path = tmp_path / 'catalog.json'
    manager.atomic_write_json(path, {'a': [1, 2]})

    assert (tmp_path / 'CACHE_VERSION').read_bytes() == b'1\n'
    assert path.read_bytes() == b'{"a":[1,2]}'
    assert CacheManager(tmp_path).schema_reset is False
    path.write_bytes('"é"'.encode())
    assert manager.read_json(path, 60)[0] == 'é'


def test_path_escape_error_names_the_reason(tmp_path):
    manager = CacheManager(tmp_path / 'cache')
    with pytest.raises(ValueError, match='^cache path escapes Tavern cache directory$'):
        manager.read_json(tmp_path / 'outside', 60)


def test_atomic_write_stages_beside_a_nested_target(tmp_path, monkeypatch):
    manager = CacheManager(tmp_path)
    target = tmp_path / 'a' / 'b' / 'entry'
    real_replace = os.replace
    sources, removed = [], []

    def record_replace(src, dst):
        sources.append(Path(src))
        real_replace(src, dst)

    monkeypatch.setattr(os, 'replace', record_replace)
    monkeypatch.setattr(Path, 'unlink', lambda self, *a, **kw: removed.append(self))
    manager.atomic_write_bytes(target, b'data')

    assert target.read_bytes() == b'data'
    assert [source.parent for source in sources] == [target.parent]
    # The staged file became the target, so there is nothing to clean up.
    assert removed == []


def test_atomic_write_reports_a_temp_file_creation_error(tmp_path, monkeypatch):
    manager = CacheManager(tmp_path)

    def fail(*args, **kwargs):
        raise OSError('no space')

    monkeypatch.setattr(tempfile, 'NamedTemporaryFile', fail)
    with pytest.raises(OSError, match='no space'):
        manager.atomic_write_bytes(tmp_path / 'entry', b'data')


def test_write_over_quota_keeps_the_new_entry_and_version_marker(tmp_path):
    manager = CacheManager(tmp_path, max_bytes=0)
    manager.atomic_write_bytes(tmp_path / 'entry', b'data')
    assert sorted(path.name for path in tmp_path.iterdir()) == ['CACHE_VERSION', 'entry']


def test_quota_keeps_a_cache_that_is_exactly_full(tmp_path):
    manager = CacheManager(tmp_path)
    manager.atomic_write_bytes(tmp_path / 'entry', b'data')
    manager.max_bytes = manager.size_bytes()
    assert manager.enforce_quota() == manager.max_bytes
    assert (tmp_path / 'entry').exists()


def test_accounting_continues_past_a_vanished_file(tmp_path, monkeypatch):
    manager = CacheManager(tmp_path)
    real = tmp_path / 'entry'
    manager.atomic_write_bytes(real, b'data')
    monkeypatch.setattr(manager, 'files', lambda: [tmp_path / 'vanished', real])
    assert manager.size_bytes() == 4
    assert manager.enforce_quota() == 4


def test_read_json_of_a_missing_entry_is_stale(tmp_path):
    assert CacheManager(tmp_path).read_json(tmp_path / 'absent.json', 60) == (None, True)


def test_read_json_age_uses_the_clock_and_includes_the_limit(tmp_path):
    manager = CacheManager(tmp_path)
    path = tmp_path / 'catalog.json'
    manager.atomic_write_json(path, [])
    assert manager.read_json(path, 3600) == ([], False)
    os.utime(path, (1000, 1000))
    assert manager.read_json(path, 60, now=1060) == ([], False)


def test_clear_removes_nested_directories(tmp_path):
    manager = CacheManager(tmp_path)
    manager.atomic_write_bytes(tmp_path / 'a' / 'b' / 'entry', b'data')
    manager.clear()
    assert list(tmp_path.iterdir()) == []


def test_clear_continues_after_one_entry_cannot_be_removed(tmp_path, monkeypatch):
    manager = CacheManager(tmp_path)
    for name in ('a', 'z'):
        manager.atomic_write_bytes(tmp_path / name, b'data')
    real_unlink = Path.unlink

    def fail_for_z(self, *args, **kwargs):
        if self.name == 'z':
            raise PermissionError('cannot remove')
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'unlink', fail_for_z)
    manager.clear()

    assert sorted(path.name for path in tmp_path.iterdir()) == ['z']


def test_manager_is_reused_while_the_cache_directory_is_unchanged(tmp_path):
    class Owner:
        _cache_dir = str(tmp_path)

    owner = Owner()
    assert cache_manager_for(owner) is cache_manager_for(owner)
