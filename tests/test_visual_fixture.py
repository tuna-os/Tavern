# SPDX-License-Identifier: GPL-3.0-or-later
"""The opt-in fixture mode behind the populated-fixture evidence (#315)."""
import json
import os
import subprocess
import time
from pathlib import Path

import pytest
from gi.repository import Gio, GLib

import tavern.brew_env as be
from tavern.application import TavernApplication
from tavern.backend import BrewBackend
from tavern.window import TavernWindow

ENV = 'TAVERN_VISUAL_FIXTURE_DIR'
STATE_ENV = 'TAVERN_VISUAL_STATE_FILE'
FIXTURE = Path(__file__).resolve().parents[1] / 'tools/fixtures/visual-populated'


def fixture_names(file, key):
    return sorted(item[key] for item in json.loads((FIXTURE / file).read_text()))


@pytest.fixture
def user_cache(monkeypatch, tmp_path):
    root = tmp_path / 'user-cache'
    root.mkdir()
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(root))
    return root


@pytest.fixture
def fixture_mode(monkeypatch, user_cache):
    def refuse(*args, **_kwargs):
        raise AssertionError(f'fixture mode used the network: {args}')
    for module in ('backend_remote', 'taps', 'media'):
        monkeypatch.setattr(f'tavern.{module}.urlopen', refuse)
    monkeypatch.setenv(ENV, str(FIXTURE))
    monkeypatch.setattr(be, 'IN_FLATPAK', True)
    monkeypatch.setattr(be, 'BREW_BIN', str(FIXTURE / 'brew'))


# ─── brew selection ──────────────────────────────────────────────────────────

@pytest.mark.parametrize('value', [None, ''])
def test_unset_keeps_brew_discovery_and_commands(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(ENV, raising=False)
    else:
        monkeypatch.setenv(ENV, value)
    monkeypatch.setattr(be, 'IN_FLATPAK', False)
    found = '/opt/homebrew/bin/brew'
    monkeypatch.setattr(os.path, 'isfile', lambda path: path == found)
    monkeypatch.setattr(os, 'access', lambda path, _mode: path == found)

    assert be._find_brew() == found
    assert be.build_command(['list'], brew_bin=found) == [found, 'list']
    assert be.build_command(['list'], in_flatpak=True, brew_bin=found)[:2] == [
        'flatpak-spawn', '--host']


@pytest.mark.parametrize('in_flatpak', [False, True])
def test_fixture_mode_uses_only_the_stub(monkeypatch, in_flatpak):
    def no_probe(*args, **_kwargs):
        raise AssertionError(f'fixture mode probed the host: {args}')
    monkeypatch.setenv(ENV, str(FIXTURE))
    monkeypatch.setattr(be, 'IN_FLATPAK', in_flatpak)
    monkeypatch.setattr(subprocess, 'run', no_probe)

    stub = str(FIXTURE / 'brew')
    assert be._find_brew() == stub
    assert be.is_brew_available(be._find_brew())
    # Even a caller that passes the real brew gets the stub.
    assert be.build_command(['list', '-1'], brew_bin='/usr/local/bin/brew') == [
        stub, 'list', '-1']


@pytest.mark.parametrize('present', [False, True])
def test_unusable_stub_never_falls_back_to_a_real_brew(
        monkeypatch, tmp_path, present):
    if present:
        (tmp_path / 'brew').write_text('#!/bin/sh\n')
        (tmp_path / 'brew').chmod(0o644)
    monkeypatch.setenv(ENV, str(tmp_path))
    monkeypatch.setattr(be, 'IN_FLATPAK', False)

    assert be._find_brew() == 'brew'
    assert not be.is_brew_available(be._find_brew())
    # A bare 'brew' here would run whatever PATH has.
    assert be.build_command(['list'], brew_bin='brew') == [
        str(tmp_path / 'brew'), 'list']


# ─── cache ───────────────────────────────────────────────────────────────────

def test_unset_keeps_the_user_cache_directory(monkeypatch, user_cache):
    monkeypatch.delenv(ENV, raising=False)
    backend = BrewBackend()
    try:
        assert backend._cache_dir == str(user_cache / 'tavern')
        assert backend._load_cached('formulae') == (None, True)
    finally:
        backend.shutdown()
    assert (user_cache / 'tavern').is_dir()


def test_fixture_mode_seeds_a_temporary_cache(fixture_mode, user_cache):
    backend = BrewBackend()
    cache_dir = backend._cache_dir
    try:
        assert os.path.isdir(cache_dir)
        for name in ('formulae', 'casks'):
            data, stale = backend._load_cached(name)
            assert data == json.loads((FIXTURE / f'{name}.json').read_text())
            assert not stale
        assert backend.get_curation()['sections']
        assert not backend.catalog_is_stale()
    finally:
        backend.shutdown()
    assert not os.path.exists(cache_dir)
    assert list(user_cache.iterdir()) == []


def test_fixture_mode_fails_without_a_catalog(monkeypatch, fixture_mode, tmp_path):
    """It must not continue with an empty cache and download the real one."""
    monkeypatch.setenv(ENV, str(tmp_path / 'absent'))
    with pytest.raises(OSError):
        BrewBackend()


def test_fixture_mode_does_not_scan_host_taps(monkeypatch, fixture_mode):
    backend = BrewBackend()
    try:
        monkeypatch.setattr(os.path, 'isdir', lambda path: pytest.fail(
            f'fixture mode looked for host taps in {path}'))
        backend._load_tap_packages()
    finally:
        monkeypatch.undo()
        backend.shutdown()


# ─── readback ────────────────────────────────────────────────────────────────

class _Settings:
    """The schema defaults that matter here; conftest's mock has no updates."""

    def __init__(self, _schema_id):
        pass

    def get_int(self, name):
        return {'window-width': 1024, 'window-height': 768}.get(name, 24)

    def get_boolean(self, name):
        return name == 'outdated-check-enabled'

    def set_int(self, *_args):
        pass

    set_boolean = set_int


def _iterate_until(done, seconds=20):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not done() and time.monotonic() < deadline:
        if not context.iteration(False):
            time.sleep(0.01)
    return done()


@pytest.fixture
def make_window(monkeypatch):
    monkeypatch.setattr(Gio, 'Settings', type('Settings', (), {'new': _Settings}))
    opened = []

    def make(suffix):
        app = TavernApplication(
            version='1.0.0', application_id=f'org.tunaos.tavern.Fixture{suffix}')
        app.register(None)
        win = TavernWindow(application=app)
        opened.append(win)
        return win
    yield make
    for win in opened:
        win.close()
        win.backend.shutdown()


def test_app_reports_the_settled_fixture_state(
        monkeypatch, tmp_path, fixture_mode, make_window):
    state_file = tmp_path / 'state.json'
    monkeypatch.setenv(STATE_ENV, str(state_file))
    win = make_window('Settled')

    def read():
        return json.loads(state_file.read_text())

    assert read()['fixture_loaded'] is False  # nothing is loaded yet
    assert _iterate_until(lambda: read()['fixture'].get('outdated')
                          and read()['screen'] == 'browse')

    state = read()
    assert state['fixture_loaded'] is True
    assert state['brew_available'] is True
    assert state['brew_missing_banner_revealed'] is False
    assert state['fixture'] == {
        'formulae': fixture_names('formulae.json', 'name'),
        'casks': fixture_names('casks.json', 'token'),
        'installed': ['bat', 'firefox', 'jq', 'oniguruma', 'ripgrep'],
        'outdated': ['ripgrep'],
    }

    # The lists come from the backend, so a backend that differs shows it.
    win.backend._formulae = win.backend.formulae[1:]
    win.backend.emit('formulae-loaded', win.backend.formulae)
    state = read()
    assert state['fixture_loaded'] is False
    assert state['fixture']['formulae'] == fixture_names(
        'formulae.json', 'name')[1:]


def test_fixture_is_not_loaded_while_browse_shows_no_content(
        monkeypatch, tmp_path, fixture_mode, make_window):
    state_file = tmp_path / 'state.json'
    monkeypatch.setenv(STATE_ENV, str(state_file))
    win = make_window('Loading')
    assert _iterate_until(
        lambda: json.loads(state_file.read_text())['fixture_loaded'])

    win.browse_page.set_loading()
    win._write_visual_state()

    assert json.loads(state_file.read_text())['fixture_loaded'] is False


@pytest.mark.parametrize('signal', [
    'formulae-loaded', 'casks-loaded', 'installed-loaded', 'outdated-changed'])
def test_backend_signals_rewrite_the_state_without_fixture_keys(
        monkeypatch, tmp_path, user_cache, make_window, signal):
    monkeypatch.delenv(ENV, raising=False)
    monkeypatch.setattr(be, 'BREW_BIN', 'brew')
    monkeypatch.setattr(BrewBackend, 'load_all_async', lambda self: None)
    win = make_window(signal.title().replace('-', ''))
    state_file = tmp_path / 'state.json'
    win.backend.emit(signal, [])
    assert not state_file.exists()

    monkeypatch.setenv(STATE_ENV, str(state_file))
    win.backend.emit(signal, [])

    state = json.loads(state_file.read_text())
    assert state['readback'] is True
    assert not [key for key in state if key.startswith('fixture')]
