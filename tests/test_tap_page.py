# test_tap_page.py
# SPDX-License-Identifier: GPL-3.0-or-later

from types import SimpleNamespace

import pytest
from gi.repository import Gtk, GLib, Adw
from tavern import backend_transport
from tavern.tap_page import TavernTapPage, _fetch_avatar_pixbuf
from tavern.backend import Package, BrewBackend
from tavern.package_tile import TavernPackageTile


@pytest.fixture(autouse=True)
def no_avatar_downloads(monkeypatch):
    """Keep the page's avatar worker threads off the network.

    The page fetches an avatar on a daemon thread and then calls
    ``GLib.idle_add``. A download that outlives its test calls that patched
    ``idle_add`` in whichever test runs next, so the result depends on how
    fast github.com answers (#378). Returning None makes each thread end
    without scheduling anything.
    """
    monkeypatch.setattr(BrewBackend, 'fetch_avatar_pixbuf', lambda self, user, size=48: None)

def test_avatar_fetch_delegates_to_backend():
    calls = []
    backend = SimpleNamespace(
        fetch_avatar_pixbuf=lambda user, size=48: calls.append((user, size)) or 'pixbuf')
    assert _fetch_avatar_pixbuf(backend, 'testuser', size=36) == 'pixbuf'
    assert calls == [('testuser', 36)]


def test_avatar_fetch_without_backend_returns_none():
    assert _fetch_avatar_pixbuf(None, 'testuser') is None

# src/task_panel.py constructs Adw.Spinner, which arrived in libadwaita 1.6.
# Ubuntu 24.04 (GitHub's current ubuntu-latest) ships 1.5, where that raises
# "AttributeError: 'gi.repository.Adw' object has no attribute 'Spinner'"
# before the test asserts anything. Skipping rather than failing means these
# run automatically wherever libadwaita is new enough — including the GNOME
# runtime the Flatpak ships against — with nobody needing to re-enable them.
requires_adw_spinner = pytest.mark.skipif(
    not hasattr(Adw, 'Spinner'),
    reason='needs libadwaita >= 1.6 for Adw.Spinner (used by src/task_panel.py)',
)

def test_popular_tap_row_shows_github_text_as_text():
    from tavern.tap_page import _popular_tap_row

    desc = 'Formulae & casks <a href="file:///etc/passwd">Official tap</a>'
    row = _popular_tap_row('owner/tap', desc)

    assert row.get_use_markup() is False
    assert row.get_title() == 'owner/tap'
    assert row.get_subtitle() == desc
    assert row._tap_name == 'owner/tap'
    assert _popular_tap_row('owner/tap', '').get_subtitle() == 'owner/tap'


@requires_adw_spinner
def test_add_tap_entry_is_labelled_by_its_visible_label(monkeypatch):
    dialogs = []
    monkeypatch.setattr(Adw.AlertDialog, 'present', lambda self, *_a: dialogs.append(self))
    page = TavernTapPage()
    page._backend = SimpleNamespace(fetch_popular_taps_async=lambda _done: None)
    page._on_add_tap_clicked(None)

    entry = dialogs[0].get_extra_child().get_last_child()
    assert isinstance(entry, Gtk.Entry)
    assert Gtk.test_accessible_has_relation(
        entry, Gtk.AccessibleRelation.LABELLED_BY)


def test_empty_trust_list_shows_sidebar_warning(monkeypatch):
    import tavern.taps as taps_mod

    backend = BrewBackend()
    backend._tap_list = [{'name': 'user/tap', 'path': '/fake/path'}]
    backend._tap_packages = {}
    monkeypatch.setattr(backend_transport, '_brew_cmd', lambda args: ['brew'] + args)
    monkeypatch.setattr(taps_mod.subprocess, 'run', lambda cmd, **kwargs:
                        SimpleNamespace(returncode=0, stdout='{"taps": []}')
                        if cmd[1] == 'trust' else SimpleNamespace(returncode=1, stdout=''))
    monkeypatch.setattr(taps_mod.GLib, 'idle_add', lambda fn, *args: fn(*args))

    # Build the same real GTK sidebar row without requiring the full page's
    # Adw.Spinner, which is unavailable on older supported host runtimes.
    page = SimpleNamespace(_backend=backend)
    page._apply_trust_icon = lambda row, info: TavernTapPage._apply_trust_icon(page, row, info)
    rows = []
    backend.connect('taps-loaded', lambda _backend, _packages:
                    rows.append(TavernTapPage._make_tap_row(page, 'user/tap', [])))
    backend._load_tap_trust_status_thread()

    assert len(rows) == 1
    icon = rows[0]._trust_icon
    assert icon.get_visible()
    assert icon.get_icon_name() == 'changes-prevent-symbolic'
    assert icon.has_css_class('warning')
    assert 'not trusted' in icon.get_tooltip_text()


@requires_adw_spinner
def test_tap_page_workflows(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    # Mock Adw.AlertDialog.present to prevent crash in headless testing
    monkeypatch.setattr(Adw.AlertDialog, 'present', lambda *args: None)
    
    backend = BrewBackend()
    
    # Mock backend async methods
    monkeypatch.setattr(backend, 'fetch_icon_async', lambda pkg, cb: cb(pkg, None))
    monkeypatch.setattr(backend, 'fetch_popular_taps_async', lambda cb: cb([
        {'name': 'homebrew/cask-fonts', 'gh_user': 'homebrew', 'desc': 'Fonts!'},
        {'name': 'already/tapped', 'gh_user': 'already', 'desc': 'Already'}
    ]))
    monkeypatch.setattr(backend, 'check_tap_trust_async', lambda name, cb: cb(True))
    
    monkeypatch.setattr(backend, 'tap_async', lambda name, cb: setattr(backend, '_tap_cb', (name, cb)))
    monkeypatch.setattr(backend, 'untap_async', lambda name, cb: setattr(backend, '_untap_cb', (name, cb)))
    
    page = TavernTapPage()
    
    # Cover line 410: _load_tile_icon without backend
    pkg_rg = Package({'name': 'ripgrep', 'desc': 'rg'}, 'formula')
    page._load_tile_icon(TavernPackageTile(pkg_rg), pkg_rg)
    
    page.set_backend(backend)
    
    # Emit taps loaded (no taps path)
    backend.emit('taps-loaded', {})
    assert page.tap_page_stack.get_visible_child_name() == 'no-taps'
    assert page.tap_page_stack.get_visible_child().has_css_class('compact')
    
    # Emit taps loaded with 1 tap (populated path)
    pkg_rg = Package({'name': 'ripgrep', 'desc': 'rg'}, 'formula')
    taps_data = {
        'homebrew/cask-fonts': [pkg_rg],
        'already/tapped': []
    }
    backend.emit('taps-loaded', taps_data)
    assert page.tap_page_stack.get_visible_child_name() == 'content'
    
    # Verify rows
    rows = []
    row = page.tap_list.get_first_child()
    while row is not None:
        rows.append(row)
        row = row.get_next_sibling()
    assert len(rows) == 2
    
    # Trigger row selected
    page._on_tap_row_selected(page.tap_list, rows[0])
    assert page._selected_tap == 'already/tapped' # Sorted order
    assert page.remove_tap_button.get_sensitive() is True
    
    # Trigger row selected with None
    page._on_tap_row_selected(page.tap_list, None)
    assert page._selected_tap is None
    assert page.remove_tap_button.get_sensitive() is False
    
    # Select first row again
    page._on_tap_row_selected(page.tap_list, rows[0])
    
    # Test tile event signals
    activated_pkgs = []
    install_reqs = []
    remove_reqs = []
    page.connect('package-activated', lambda page, pkg: activated_pkgs.append(pkg))
    page.connect('install-requested', lambda page, pkg: install_reqs.append(pkg))
    page.connect('remove-requested',  lambda page, pkg: remove_reqs.append(pkg))
    
    # Re-select row 1 (which contains ripgrep)
    page._on_tap_row_selected(page.tap_list, rows[1])
    target_tile = page.packages_flow.get_first_child().get_child()
    
    page._on_tile_clicked(target_tile)
    assert len(activated_pkgs) == 1
    
    page._on_tile_install_requested(target_tile)
    assert len(install_reqs) == 1
    
    page._on_tile_remove_requested(target_tile)
    assert len(remove_reqs) == 1
    
    # Test add tap clicked to verify dialog creation
    page._on_add_tap_clicked(None)
    
    # Test add tap dialog response
    # 1. response is cancel (should do nothing)
    page._on_add_dialog_response(None, 'cancel', lambda: 'test/tap')
    # 2. response is add, invalid name
    page.connect('tap-operation', lambda page, msg: setattr(page, '_last_op', msg))
    page._on_add_dialog_response(None, 'add', lambda: 'invalid_tap_name')
    assert 'Invalid' in page._last_op
    
    # 3. response is add, valid name
    page._on_add_dialog_response(None, 'add', lambda: 'test/tap')
    assert 'Adding tap test/tap' in page._last_op
    
    # Trigger tap_async callback
    assert backend._tap_cb is not None
    name, cb = backend._tap_cb
    assert name == 'test/tap'
    # Trigger successful cb
    cb(True, 'Success')
    assert 'Added tap test/tap' in page._last_op
    # Trigger failed cb
    cb(False, 'Failed output\nerror log')
    assert 'Failed to add tap: Failed output' in page._last_op
    
    # Test remove tap
    page._selected_tap = 'test/tap'
    page._on_remove_tap_clicked(None)
    
    # Trigger remove response
    page._on_remove_tap_response(None, 'cancel', 'test/tap')
    page._on_remove_tap_response(None, 'remove', 'test/tap')
    assert 'Removing tap test/tap' in page._last_op
    
    # Trigger untap_async callback
    assert backend._untap_cb is not None
    name, cb = backend._untap_cb
    assert name == 'test/tap'
    # Trigger successful cb
    cb(True, 'Success')
    assert 'Removed tap test/tap' in page._last_op
    # Trigger failed cb
    cb(False, 'Untap failed\nerror')
    assert 'Failed to remove tap: Untap failed' in page._last_op

@requires_adw_spinner
def test_tap_removal_while_open_retains_custom_taps_screen(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    monkeypatch.setattr(Adw.AlertDialog, 'present', lambda *args: None)

    backend = BrewBackend()
    page = TavernTapPage()
    page.set_backend(backend)

    pkg1 = Package({'name': 'pkg1', 'desc': 'p1'}, 'formula')
    pkg2 = Package({'name': 'pkg2', 'desc': 'p2'}, 'formula')
    taps_data = {
        'user1/open_tap': [pkg1],
        'user2/stay_tap': [pkg2],
    }
    backend.emit('taps-loaded', taps_data)
    assert page.tap_page_stack.get_visible_child_name() == 'content'

    # Select the first tap (make it open)
    row0 = page.tap_list.get_row_at_index(0)
    page._on_tap_row_selected(page.tap_list, row0)
    assert page._selected_tap == 'user1/open_tap'

    # Simulate tap removal: user1/open_tap removed, user2/stay_tap still present
    remaining_taps = {
        'user2/stay_tap': [pkg2],
    }
    backend.emit('taps-loaded', remaining_taps)

    # Must stay on content stack, NOT go to no-taps!
    assert page.tap_page_stack.get_visible_child_name() == 'content'
    assert page._selected_tap == 'user2/stay_tap'
    assert page.remove_tap_button.get_sensitive() is True

    # Now remove the remaining tap so no custom taps remain
    backend.emit('taps-loaded', {})
    assert page.tap_page_stack.get_visible_child_name() == 'no-taps'
    assert page._selected_tap is None
    assert page.remove_tap_button.get_sensitive() is False


@requires_adw_spinner
def test_tap_with_empty_packages_shown_when_in_backend_taps(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    monkeypatch.setattr(Adw.AlertDialog, 'present', lambda *args: None)

    backend = BrewBackend()
    backend._tap_list = [{'name': 'user/empty-tap', 'path': '/fake/path'}]
    page = TavernTapPage()
    page.set_backend(backend)

    # taps-loaded emitted with empty dict (no packages in tap)
    backend.emit('taps-loaded', {})

    # Despite having no packages, the installed tap is present, so show content
    assert page.tap_page_stack.get_visible_child_name() == 'content'
    assert 'user/empty-tap' in page._tap_data
    row = page.tap_list.get_first_child()
    assert row is not None
    assert getattr(row, '_tap_name', None) == 'user/empty-tap'
