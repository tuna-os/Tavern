"""CacheMixin size and clear contracts against a temporary cache directory."""

from tavern.backend_cache import CacheMixin
from tavern.cache_policy import CacheManager


class CacheHarness(CacheMixin):
    def __init__(self, cache_dir):
        self._cache_dir = str(cache_dir)


def test_cache_size_bytes_counts_every_cached_file(tmp_path):
    host = CacheHarness(tmp_path)
    assert host.cache_size_bytes() == len(f"{CacheManager.SCHEMA_VERSION}\n")

    host._save_cache("formulae", [{"name": "git"}])
    (tmp_path / "icons").mkdir()
    (tmp_path / "icons" / "git.png").write_bytes(b"x" * 100)

    expected = sum(p.stat().st_size for p in tmp_path.rglob("*") if p.is_file())
    assert expected > 100
    assert host.cache_size_bytes() == expected


def test_cache_size_bytes_follows_cache_dir_changes(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    host = CacheHarness(first)
    host._save_cache("casks", ["a" * 50])
    first_size = host.cache_size_bytes()

    host._cache_dir = str(second)
    assert host.cache_size_bytes() < first_size
    assert host._cache_manager.root == second.resolve()


def test_clear_cache_removes_entries_and_restores_version_marker(tmp_path):
    host = CacheHarness(tmp_path)
    host._save_cache("formulae", [{"name": "git"}])
    nested = tmp_path / "screenshots" / "git"
    nested.mkdir(parents=True)
    (nested / "shot.png").write_bytes(b"png")

    host.clear_cache()

    assert tmp_path.is_dir()
    remaining = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*"))
    assert remaining == ["CACHE_VERSION"]
    marker = tmp_path / "CACHE_VERSION"
    assert marker.read_text(encoding="utf-8").strip() == str(CacheManager.SCHEMA_VERSION)
    assert host._load_cached("formulae") == (None, True)
    assert host.cache_size_bytes() == marker.stat().st_size


def test_clear_cache_on_empty_cache_is_idempotent(tmp_path):
    host = CacheHarness(tmp_path)
    host.clear_cache()
    host.clear_cache()
    assert [p.name for p in tmp_path.iterdir()] == ["CACHE_VERSION"]


class DBHarness(CacheHarness):
    def __init__(self, cache_dir):
        super().__init__(cache_dir)
        from tavern.cache_policy import cache_manager_for
        from tavern.state_db import StateDB
        cache_manager_for(self)  # write CACHE_VERSION before any fixture file
        self._state_db = StateDB(str(cache_dir) + "/state.db")


def _age_file(path, hours):
    import os
    import time
    old = time.time() - hours * 3600
    os.utime(path, (old, old))


def test_backfilled_blob_keeps_source_file_age(tmp_path):
    import json
    host = DBHarness(tmp_path)
    (tmp_path / "formulae.json").write_text(json.dumps([{"name": "git"}]))
    _age_file(tmp_path / "formulae.json", 10)

    data, stale = host._load_cached("formulae", max_age=12 * 3600)
    assert data == [{"name": "git"}] and not stale
    assert host.catalog_age("formulae") > 9.9 * 3600
    _, stale = host._load_cached("formulae", max_age=4 * 3600)
    assert stale


def test_precheck_and_refresh_agree_with_only_one_store(tmp_path):
    host = DBHarness(tmp_path)
    (tmp_path / "formulae.json").write_text("[]")
    _age_file(tmp_path / "formulae.json", 10)
    assert host.catalog_is_stale()  # JSON only, 10h old

    host._load_cached("formulae")  # back-fill; same answer afterwards
    assert host.catalog_is_stale()

    (tmp_path / "formulae.json").unlink()  # blob only
    assert host.catalog_is_stale()

    host._save_cache("formulae", [{"name": "git"}])
    assert not host.catalog_is_stale()
    host._state_db.clear()
    (tmp_path / "formulae.json").unlink()
    assert host.catalog_age("formulae") is None and host.catalog_is_stale()


def test_schema_bump_flags_reset_for_state_db(tmp_path):
    CacheManager(tmp_path)
    assert not CacheManager(tmp_path).schema_reset
    (tmp_path / "CACHE_VERSION").write_text("0\n")
    assert CacheManager(tmp_path).schema_reset


def test_backend_init_clears_state_db_on_schema_reset(tmp_path, monkeypatch):
    from gi.repository import GLib
    from tavern.backend import BrewBackend
    from tavern.state_db import StateDB

    monkeypatch.setattr(GLib, "get_user_cache_dir", lambda: str(tmp_path))
    cache_dir = tmp_path / "tavern"
    CacheManager(cache_dir)
    db = StateDB(str(cache_dir / "state.db"))
    db.set_blob("catalog_formulae", [{"name": "git"}])
    db.set("installed", ["git"])
    db.close()
    (cache_dir / "CACHE_VERSION").write_text("0\n")

    backend = BrewBackend()
    try:
        assert backend._state_db.get_blob("catalog_formulae") == (None, True)
        assert backend._state_db.get("installed") == (None, True)
    finally:
        backend._state_db.close()
