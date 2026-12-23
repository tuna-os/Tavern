# test_application.py
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import pytest
import sys
from gi.repository import GLib, Gio, Gtk
from tavern.application import TavernApplication

def test_application_command_line(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestApp")
    
    # Mock activate
    activated = []
    monkeypatch.setattr(app, 'activate', lambda: activated.append(True))
    
    # Test --package and --brewfile and brew:// tap URI
    monkeypatch.setattr(sys, 'argv', ['tavern', '--package', 'ripgrep', '--brewfile', 'my.Brewfile', 'brew://tap/hanthor/tap'])
    app.do_command_line(None)
    
    assert app._package_to_open == "ripgrep"
    assert app._brewfile_to_open == "my.Brewfile"
    assert app._tap_to_open == "hanthor/tap"
    assert len(activated) == 1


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



class _FakeCmdline:
    def __init__(self, args, cwd):
        self._args = ['tavern'] + args
        self._cwd = cwd

    def get_arguments(self):
        return self._args

    def get_cwd(self):
        return self._cwd


def _brewfile_app(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestApp")
    monkeypatch.setattr(app, 'activate', lambda: None)
    return app


@pytest.mark.parametrize('args', [
    ['--brewfile', 'Brewfile'], ['-b', 'Brewfile'], ['--brewfile=Brewfile']])
def test_brewfile_relative_uses_caller_cwd(tmp_path, monkeypatch, args):
    app = _brewfile_app(tmp_path, monkeypatch)
    app.do_command_line(_FakeCmdline(args, '/home/u/project'))
    assert app._brewfile_to_open == '/home/u/project/Brewfile'


def test_brewfile_absolute_kept(tmp_path, monkeypatch):
    app = _brewfile_app(tmp_path, monkeypatch)
    app.do_command_line(_FakeCmdline(['-b', '/x/Brewfile'], '/home/u'))
    assert app._brewfile_to_open == '/x/Brewfile'


@pytest.mark.parametrize('args', [
    ['--brewfile=~/work.Brewfile'], ['--brewfile', '~/work.Brewfile']])
def test_brewfile_tilde_expanded(tmp_path, monkeypatch, args):
    import os
    monkeypatch.setenv('HOME', '/home/tester')
    app = _brewfile_app(tmp_path, monkeypatch)
    app.do_command_line(_FakeCmdline(args, '/elsewhere'))
    assert app._brewfile_to_open == os.path.join('/home/tester', 'work.Brewfile')


@pytest.mark.parametrize('path,opened', [
    ('/tmp/x/Brewfile', True), ('/tmp/x/work.Brewfile', True),
    ('/tmp/x/notes.txt', False), ('/tmp/x/MyBrewfile', False)])
def test_do_open_brewfile_names(tmp_path, monkeypatch, path, opened):
    from unittest.mock import MagicMock
    app = _brewfile_app(tmp_path, monkeypatch)
    win = MagicMock()
    monkeypatch.setattr(app, 'do_activate', lambda: None)
    monkeypatch.setattr(TavernApplication, 'props', MagicMock(active_window=win), raising=False)
    app.do_open([Gio.File.new_for_path(path)], 1, '')
    assert win.open_brewfile.called == opened


def test_do_open_sorts_files_and_links(tmp_path, monkeypatch):
    """Desktop activation over D-Bus delivers links to do_open, not to argv."""
    from unittest.mock import MagicMock
    app = _brewfile_app(tmp_path, monkeypatch)
    win = MagicMock()
    seen = []
    monkeypatch.setattr(app, 'do_activate', lambda: seen.append(
        (app._package_to_open, app._package_kind, app._tap_to_open, app._search_to_open)))
    monkeypatch.setattr(TavernApplication, 'props', MagicMock(active_window=win), raising=False)
    uris = ['brew://cask/docker', 'brew://tap/owner/repo', 'brew://search/video%20editor']
    app.do_open([Gio.File.new_for_uri(uri) for uri in uris], len(uris), '')
    assert seen == [('docker', 'cask', 'owner/repo', 'video editor')]
    win.open_brewfile.assert_not_called()


@pytest.mark.parametrize('args, package, kind, query', [
    (['brew://cask/docker'], 'docker', 'cask', None),
    (['brew://formula/docker'], 'docker', 'formula', None),
    (['brew://docker'], 'docker', None, None),
    (['brew://cask/docker', '--package', 'wget'], 'wget', None, None),
    (['brew://cask/docker', '--package=wget'], 'wget', None, None),
    (['brew://search/video%20editor'], None, None, 'video editor'),
    (['brew://search/'], None, None, ''),
])
def test_command_line_links_keep_their_kind(tmp_path, monkeypatch, args, package, kind, query):
    app = _brewfile_app(tmp_path, monkeypatch)
    app.do_command_line(_FakeCmdline(args, '/'))
    assert (app._package_to_open, app._package_kind, app._search_to_open) == (package, kind, query)


@pytest.fixture
def session_bus_client():
    """A private session bus connection, separate from the one GApplication uses."""
    try:
        address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
        connection = Gio.DBusConnection.new_for_address_sync(
            address,
            Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
            | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
            None, None)
    except GLib.Error as error:
        pytest.skip(f'no session bus available: {error.message}')
    yield connection
    connection.close_sync(None)


def test_session_bus_open_delivers_links_to_window(tmp_path, monkeypatch, session_bus_client):
    """org.freedesktop.Application.Open reaches the window from another connection."""
    received = []

    class StubWindow(Gtk.ApplicationWindow):
        def __init__(self, application, package_to_open, package_kind):
            super().__init__(application=application)
            received.append(('package', package_kind, package_to_open))

        def open_search(self, query):
            received.append(('search', query))

        def get_display(self):
            return None  # keeps the app stylesheet off the shared test display

        def present(self):
            pass

    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    monkeypatch.setattr('tavern.application.TavernWindow', StubWindow)
    # Its timers would outlive this test and refresh the real catalog.
    monkeypatch.setattr(TavernApplication, 'start_background_refresher', lambda self: None)
    app = TavernApplication(application_id=f'org.tunaos.tavern.TestOpen{os.getpid()}')

    uris = ['brew://cask/docker', 'brew://search/video%20editor']
    errors = []

    def open_next():
        if not uris:
            app.quit()
            return GLib.SOURCE_REMOVE
        session_bus_client.call(
            app.get_application_id(), app.get_dbus_object_path(),
            'org.freedesktop.Application', 'Open',
            GLib.Variant('(asa{sv})', ([uris.pop(0)], {})),
            None, Gio.DBusCallFlags.NO_AUTO_START, 5000, None, on_reply)
        return GLib.SOURCE_REMOVE

    def on_reply(connection, result):
        try:
            connection.call_finish(result)
        except GLib.Error as error:
            errors.append(error.message)
            app.quit()
        else:
            open_next()

    def on_timeout():
        errors.append('timed out')
        app.quit()
        return GLib.SOURCE_CONTINUE  # the finally block removes it

    # The idle callback runs once the main loop does, after the name is owned.
    GLib.idle_add(open_next)
    timeout_id = GLib.timeout_add_seconds(15, on_timeout)
    try:
        # Same argument as the D-Bus service file: register, but do not activate.
        app.run(['tavern', '--gapplication-service'])
    finally:
        GLib.source_remove(timeout_id)
        for window in app.get_windows():
            window.destroy()

    assert errors == []
    assert received == [('package', 'cask', 'docker'), ('search', 'video editor')]
