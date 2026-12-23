# test_brewfile_page.py
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest
import os
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from gi.repository import Gtk, GLib, Adw
from tavern.brewfile_page import TavernBrewfilePage
from tavern.backend import Package, BrewBackend
from tavern.task_manager import TaskManager
from tavern.package_tile import TavernPackageTile

# ─── Mock Helpers ─────────────────────────────────────────────────────────────

class MockFuture:
    def __init__(self, res):
        self._res = res
    def result(self):
        return self._res

class SynchronousExecutor:
    def __init__(self, max_workers=None):
        pass
    def __enter__(self):
        return self
    def __exit__(self, exc_type, exc_val, exc_tb):
        pass
    def submit(self, fn, *args, **kwargs):
        res = fn(*args, **kwargs)
        return MockFuture(res)

class SynchronousThread:
    def __init__(self, target, args=(), kwargs={}, daemon=True):
        self.target = target
        self.args = args
        self.kwargs = kwargs
    
    def start(self):
        self.target(*self.args, **self.kwargs)

class MockCompletedProcess:
    def __init__(self, returncode=0, stdout='', stderr=''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr

# ─── Tests ────────────────────────────────────────────────────────────────────

def test_brewfile_page_workflows(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    # 1. Setup Mocking for synchronous test execution
    monkeypatch.setattr('tavern.brewfile_page.ThreadPoolExecutor', SynchronousExecutor)
    monkeypatch.setattr('tavern.brewfile_page.as_completed', lambda futures: list(futures))
    monkeypatch.setattr(threading, 'Thread', SynchronousThread)
    
    # Executing GLib.idle_add synchronously
    def mock_idle_add(callback, *args, **kwargs):
        callback(*args, **kwargs)
        return False
    monkeypatch.setattr(GLib, 'idle_add', mock_idle_add)
    
    # Prevent graphical MessageDialogs from popping up on the user's desktop
    monkeypatch.setattr(Adw.MessageDialog, 'present', lambda self: None)
    
    # Mock subprocess runs
    subprocess_calls = []
    def mock_subprocess_run(args, **kwargs):
        subprocess_calls.append(args)
        if 'tap' in args:
            if 'fail-tap' in args:
                return MockCompletedProcess(1, '', 'Failed to tap')
            return MockCompletedProcess(0, 'Tapped successfully', '')
        return MockCompletedProcess(0, 'Done', '')
    
    monkeypatch.setattr(subprocess, 'run', mock_subprocess_run)
    monkeypatch.setattr(subprocess, 'Popen', lambda args, **kwargs: subprocess_calls.append(args))
    
    # 2. Setup Tavern Backend and Task Manager
    backend = BrewBackend()
    task_manager = TaskManager(backend)
    
    # Mock Backend methods to return mock packages
    mock_pkg_f = Package({'name': 'ripgrep', 'desc': 'rg'}, 'formula')
    mock_pkg_c = Package({'token': 'firefox', 'name': ['Firefox'], 'desc': 'browser'}, 'cask')
    
    backend._formulae = [mock_pkg_f]
    backend._casks = [mock_pkg_c]
    
    # Mock parse_brewfile
    def mock_parse(path):
        return {
            'taps': ['homebrew/cask-fonts', 'fail-tap'],
            'formulae': ['ripgrep', 'wget'],
            'casks': ['firefox', 'iterm2'],
            'flatpaks': ['org.mozilla.firefox', 'fail-flatpak']
        }
    monkeypatch.setattr(backend, 'parse_brewfile', mock_parse)
    
    # Mock get_flatpak_info
    def mock_get_flatpak_info(app_id):
        if app_id == 'fail-flatpak':
            raise Exception('Flathub API Error')
        return {
            'id': app_id,
            'name': 'Firefox Flatpak',
            'summary': 'Mozilla Firefox',
            'urls': {'homepage': 'https://firefox.org'}
        }
    monkeypatch.setattr(backend, 'get_flatpak_info', mock_get_flatpak_info)
    
    # Mock get_package_info
    def mock_get_package_info(name, pkg_type):
        if name == 'wget':
            return {'name': 'wget', 'desc': 'GNU wget', 'versions': {'stable': '1.21'}}
        if name == 'iterm2':
            return None # Trigger None metadata fallback
        raise Exception('API error') # Trigger Exception metadata fallback

    monkeypatch.setattr(backend, 'get_package_info', mock_get_package_info)
    
    # Mock fetch_icon_async
    def mock_fetch_icon(pkg, callback):
        callback(pkg, object()) # Return dummy pixbuf
    monkeypatch.setattr(backend, 'fetch_icon_async', mock_fetch_icon)
    
    # 3. Instantiate Brewfile Page
    page = TavernBrewfilePage()
    page.set_backend_and_manager(backend, task_manager)
    
    # Load brewfile path
    dummy_brewfile = tmp_path / 'my.Brewfile'
    dummy_brewfile.write_text('tap "homebrew/cask-fonts"\nbrew "ripgrep"\ncask "firefox"\n')
    
    page.load_brewfile(str(dummy_brewfile))
    
    # 4. Verify Loaded Data & UI State
    assert page.parsed_data is not None
    assert len(page._packages) == 6 # ripgrep, wget, firefox, iterm2, firefox flatpak, fail-flatpak
    
    # Verify taps were added to taps_flow
    taps_in_flow = []
    child = page.taps_flow.get_first_child()
    while child is not None:
        taps_in_flow.append(child)
        child = child.get_next_sibling()
    assert len(taps_in_flow) == 2
    
    # Verify formulae, casks, and flatpaks tiles are created
    formula_tiles = []
    child = page.formulae_flow.get_first_child()
    while child is not None:
        formula_tiles.append(child)
        child = child.get_next_sibling()
    assert len(formula_tiles) == 2
    
    cask_tiles = []
    child = page.casks_flow.get_first_child()
    while child is not None:
        cask_tiles.append(child)
        child = child.get_next_sibling()
    assert len(cask_tiles) == 2
    
    flatpak_tiles = []
    child = page.flatpaks_flow.get_first_child()
    while child is not None:
        flatpak_tiles.append(child)
        child = child.get_next_sibling()
    assert len(flatpak_tiles) == 2
    
    # 5. Verify Click Actions & Dialog Popups
    activated_pkgs = []
    install_reqs = []
    page.connect('package-activated', lambda page, pkg: activated_pkgs.append(pkg))
    page.connect('install-requested', lambda page, pkg: install_reqs.append(pkg))
    
    # Test formula tile activation & install signals
    rg_tile = formula_tiles[0].get_child()
    page._on_tile_clicked(rg_tile)
    assert len(activated_pkgs) == 1
    assert activated_pkgs[0].name == 'ripgrep'
    
    page._on_tile_install_requested(rg_tile)
    assert len(install_reqs) == 1
    assert install_reqs[0].name == 'ripgrep'
    
    # Test flatpak tile clicked (routes to open in Bazaar)
    flatpak_tile = flatpak_tiles[0].get_child()
    page._on_tile_clicked(flatpak_tile)
    # Check that xdg-open was popped
    assert any('appstream://org.mozilla.firefox' in c for c in subprocess_calls)
    
    # Opening a file renders declarations without attempting to add any taps.
    assert not any('tap' in c for c in subprocess_calls)
    mock_window = Gtk.Window()
    monkeypatch.setattr(page, 'get_root', lambda: mock_window)
    confirmations = []
    queued = []
    monkeypatch.setattr('tavern.brewfile_page.show_command', lambda *a, **kw: confirmations.append(kw))
    monkeypatch.setattr(task_manager, 'submit_command', lambda *a, **kw: queued.append((a, kw)))
    page._on_install_all_clicked(None)
    assert not queued
    assert confirmations[-1]['text'] == dummy_brewfile.read_text()
    confirmations[-1]['confirm']()
    assert queued[0][0][0] == ('bundle', 'install', '--no-upgrade', '--file', str(dummy_brewfile))
    assert queued[0][1]['preflight']() is None
    queued.clear()
    page._on_remove_all_clicked(None)
    assert not queued
    confirmations[-1]['confirm']()
    assert [args[0] for args, kw in queued] == [
        ('uninstall', '--formula', 'ripgrep', 'wget'),
        ('uninstall', '--cask', 'firefox', 'iterm2'),
    ]
    assert not any('flatpak' in c and 'uninstall' in c for c in subprocess_calls)

def test_brewfile_page_empty_load(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    backend = BrewBackend()
    task_manager = TaskManager(backend)
    monkeypatch.setattr(backend, 'parse_brewfile', lambda p: None)
    
    page = TavernBrewfilePage()
    page.set_backend_and_manager(backend, task_manager)
    
    page.load_brewfile('/nonexistent.Brewfile')
    assert len(page._packages) == 0
    
    # Install / remove on empty parsed data
    page._on_install_all_clicked(None)
    page._on_remove_all_clicked(None)


def test_brewfile_that_the_review_cannot_show_is_not_opened(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    backend = BrewBackend()
    task_manager = TaskManager(backend)
    confirmations = []
    queued = []
    monkeypatch.setattr('tavern.brewfile_page.show_command', lambda *a, **kw: confirmations.append(kw))
    monkeypatch.setattr(task_manager, 'submit_command', lambda *a, **kw: queued.append((a, kw)))

    page = TavernBrewfilePage()
    page.set_backend_and_manager(backend, task_manager)
    monkeypatch.setattr(page, 'get_root', Gtk.Window)

    brewfile = tmp_path / 'team.Brewfile'
    brewfile.write_bytes(b'brew "git"\n# tools \x00\nsystem "true"\n')
    page.load_brewfile(str(brewfile))

    assert page._document is None
    assert page.parsed_data is None
    assert 'U+0000' in page.source_notice.get_subtitle()
    page._on_install_all_clicked(None)
    page._show_dependencies(None)
    page._show_source(None)
    page._on_remove_all_clicked(None)
    assert confirmations == []
    assert queued == []


@pytest.mark.parametrize('app_id', [
    'org.example.App/../../other?x=1',
    'org.example.App extra',
    'not-an-app-id',
])
def test_flatpak_line_that_is_not_an_app_id_opens_nothing(tmp_path, monkeypatch, app_id):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    opened = []
    monkeypatch.setattr(subprocess, 'Popen', lambda args, **kwargs: opened.append(args))

    # The text of a `flatpak "..."` line in the opened Brewfile is the name.
    pkg = Package(data={'id': app_id, 'name': app_id, 'summary': ''}, pkg_type='flatpak')
    page = TavernBrewfilePage()
    page._on_tile_clicked(SimpleNamespace(get_package=lambda: pkg))

    assert opened == []


def test_brewfile_tile_flows_use_one_to_three_columns():
    page = TavernBrewfilePage()

    for flow in (page.formulae_flow, page.casks_flow, page.flatpaks_flow):
        assert flow.get_min_children_per_line() == 1
        assert flow.get_max_children_per_line() == 3


def test_notice_and_actions_share_one_boxed_list(monkeypatch):
    """The notice and both actions are rows of one group (#441, F2)."""
    page = TavernBrewfilePage()
    rows = (page.source_notice, page.source_row, page.deps_row)

    assert all(isinstance(row, Adw.ActionRow) for row in rows)
    assert {row.get_parent() for row in rows} == {page.source_notice.get_parent()}
    assert page.source_notice.get_parent().has_css_class('boxed-list')
    # An unreadable Brewfile puts text from outside in the notice.
    assert not page.source_notice.get_use_markup()

    opened = []
    monkeypatch.setattr(page, 'get_root', lambda: None)
    monkeypatch.setattr('tavern.brewfile_page.show_command',
                        lambda _root, title, *_args, **_kwargs: opened.append(title))
    page._document = SimpleNamespace(source='brew "git"')
    page.source_row.activate()
    page.deps_row.activate()
    assert opened == ['Complete Brewfile', 'Trust This Brewfile?']
