# test_application.py
# SPDX-License-Identifier: GPL-3.0-or-later

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from gi.repository import Adw, Gio, GLib, Gtk
from tavern.application import TavernApplication
from tavern.backend import BrewBackend, Package
from tavern.window import TavernWindow


@pytest.mark.parametrize('flags', [
    ['--package', 'ripgrep', '--brewfile', 'my.Brewfile'],
    ['-p', 'ripgrep', '-b', 'my.Brewfile'],
    ['--package=ripgrep', '--brewfile=my.Brewfile'],
])
def test_application_command_line(tmp_path, monkeypatch, flags):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestApp")
    
    win = Mock()
    monkeypatch.setattr(app, 'props', SimpleNamespace(active_window=win))
    monkeypatch.setattr(app, 'activate', app.do_activate)
    monkeypatch.setattr(app, '_ensure_css', lambda display: None)
    monkeypatch.setattr(sys, 'argv', ['tavern', *flags, 'brew://tap/hanthor/tap'])

    assert app.do_command_line(None) == 0
    win.open_package_by_name.assert_called_once_with('ripgrep', kind=None)
    win.open_brewfile.assert_called_once_with('my.Brewfile')
    win.open_tap_by_name.assert_called_once_with('hanthor/tap')


@pytest.fixture
def deep_link_app(tmp_path, monkeypatch, request):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    monkeypatch.setattr(BrewBackend, 'load_all_async', lambda self: None)
    monkeypatch.setattr(TavernApplication, 'start_background_refresher', lambda self: None)
    monkeypatch.setattr('tavern.brew_env.is_brew_available', lambda brew_bin=None: False)
    app = TavernApplication(application_id=f'org.tunaos.tavern.{request.node.name}')
    app.register(None)
    yield app
    win = app.props.active_window
    if win is not None:
        win.search_page.set_query('')
        win.close()
    app.get_backend().shutdown()


def test_search_link_opens_search_on_cold_and_warm_launch(deep_link_app):
    app = deep_link_app
    command_line = SimpleNamespace(
        get_arguments=lambda: ['tavern', 'brew://search/video%20editor'],
    )
    app.do_command_line(command_line)
    win = app.props.active_window
    win._on_backend_loading_changed(win.backend, None)
    assert win.main_stack.get_visible_child() == win.search_page
    assert win.search_page.search_entry.get_text() == 'video editor'

    win.navigation_view.push(Adw.NavigationPage.new(Gtk.Box(), 'Package details'))
    app.open([Gio.File.new_for_uri('brew://search/tap%2Fowner%2Frepo%20%2B%20caf%C3%A9')], '')
    assert win.navigation_view.get_visible_page().get_tag() == 'main'
    assert win.main_stack.get_visible_child() == win.search_page
    assert win.search_page.search_entry.get_text() == 'tap/owner/repo + café'


def test_cask_link_waits_for_casks_and_preserves_shorthand(deep_link_app, monkeypatch):
    app = deep_link_app
    backend = app.get_backend()
    formula = Package({'name': 'same'}, 'formula')
    cask = Package({'token': 'same', 'name': ['Same Cask']}, 'cask')
    backend._formulae = [formula]
    shown = []
    monkeypatch.setattr(TavernWindow, '_on_package_activated',
                        lambda win, page, package: shown.append(package))

    app.open([Gio.File.new_for_uri('brew://cask/same')], '')
    win = app.props.active_window
    win._check_deeplink()
    assert shown == []

    backend._casks = [cask]
    win._on_backend_loading_changed(backend, None)
    assert shown == [cask]
    app.open([Gio.File.new_for_uri('brew://formula/same')], '')
    app.open([Gio.File.new_for_uri('brew://same')], '')
    app.open([Gio.File.new_for_uri('brew://casks/same')], '')
    assert shown == [cask, formula, formula, cask]


def test_application_backend_lifecycle(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestAppLifecycle")
    
    # Lazy backend creation
    assert app._backend is None
    backend1 = app.get_backend()
    assert backend1 is not None
    backend2 = app.get_backend()
    assert backend1 is backend2

    # Shutdown shuts down the backend
    shutdown_called = []
    monkeypatch.setattr(backend1, 'shutdown', lambda: shutdown_called.append(True))
    
    app.do_shutdown()
    assert len(shutdown_called) == 1
    assert app._backend is None


def test_application_refresh_cache_thread_reuses_backend(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestAppRefresher")
    
    refreshed = []
    backend = app.get_backend()
    monkeypatch.setattr(backend, 'refresh_cache_files', lambda: refreshed.append(True))
    
    # Run _refresh_cache_thread with no cache file present
    app._refresh_cache_thread()
    assert len(refreshed) == 1

