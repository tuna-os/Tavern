# test_application.py
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import os
import pytest
import signal
import socket
import subprocess
import sys
import tempfile
from gi.repository import GLib, Gio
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


def _open_over_session_bus(tmp_path, uris, timeout=60, **env):
    """Run session_bus_open_probe.py and return its result. Kill it after ``timeout``."""
    result_file = tmp_path / 'result.json'
    log_file = tmp_path / 'probe.log'
    command = [
        sys.executable, '-X', 'faulthandler',
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'session_bus_open_probe.py'),
        str(result_file), *uris]
    probe_env = {
        **os.environ,
        'XDG_CACHE_HOME': str(tmp_path),
        # GTK startup waits for these services when the bus can activate them.
        'ADW_DISABLE_PORTAL': '1',
        'GDK_DEBUG': 'no-portals',
        'GTK_A11Y': 'none',
        'GSETTINGS_BACKEND': 'memory',
        **env,
    }
    # A file, not a pipe: nothing the probe starts can keep us waiting for EOF.
    with log_file.open('wb') as log:
        probe = subprocess.Popen(command, env=probe_env, stdout=log, stderr=log)
        try:
            returncode = probe.wait(timeout)
        except subprocess.TimeoutExpired:
            returncode = None
            probe.send_signal(signal.SIGABRT)  # faulthandler logs where it was stuck
            try:
                probe.wait(5)
            except subprocess.TimeoutExpired:
                pass
        finally:
            if probe.poll() is None:
                probe.kill()
                probe.wait()
    output = log_file.read_text(errors='replace')
    if returncode is None:
        pytest.fail(f'session bus probe timed out after {timeout} s:\n{output}')
    assert returncode == 0, output
    result = json.loads(result_file.read_text())
    if 'skip' in result:
        pytest.skip(f'no session bus available: {result["skip"]}')
    return result


def test_session_bus_open_delivers_links_to_window(tmp_path):
    """org.freedesktop.Application.Open reaches the window from another connection."""
    result = _open_over_session_bus(
        tmp_path, ['brew://cask/docker', 'brew://search/video%20editor'])
    assert result == {
        'errors': [],
        'received': [['package', 'cask', 'docker'], ['search', 'video editor']],
    }


def test_session_bus_open_skips_without_a_bus(tmp_path):
    address = f'unix:path={tmp_path}/no-bus'
    with pytest.raises(pytest.skip.Exception, match='no session bus available'):
        _open_over_session_bus(
            tmp_path, ['brew://cask/docker'], DBUS_SESSION_BUS_ADDRESS=address)


def test_session_bus_open_is_killed_when_the_bus_never_answers(tmp_path):
    """A blocked D-Bus call stops the main loop, so only a kill bounds the wait."""
    with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as silent:
        path = os.path.join(directory, 'bus')  # tmp_path can exceed the socket path limit
        silent.bind(path)
        silent.listen()
        with pytest.raises(pytest.fail.Exception, match='timed out after 3 s'):
            _open_over_session_bus(
                tmp_path, ['brew://cask/docker'], timeout=3,
                DBUS_SESSION_BUS_ADDRESS=f'unix:path={path}')
