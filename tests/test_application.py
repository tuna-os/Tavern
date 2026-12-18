# test_application.py
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest
import sys
from gi.repository import GLib, Gio
from tavern.application import TavernApplication

def test_application_parse_argument_uri(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestApp")
    
    # Test brew:// URIs
    t_type, t_val = app._parse_argument_uri("brew://formula/ripgrep")
    assert t_type == "package"
    assert t_val == "ripgrep"
    
    t_type, t_val = app._parse_argument_uri("brew://formulae/ripgrep")
    assert t_type == "package"
    assert t_val == "ripgrep"

    t_type, t_val = app._parse_argument_uri("brew://cask/firefox")
    assert t_type == "package"
    assert t_val == "firefox"

    t_type, t_val = app._parse_argument_uri("brew://casks/firefox")
    assert t_type == "package"
    assert t_val == "firefox"

    t_type, t_val = app._parse_argument_uri("brew://tap/hanthor/tap")
    assert t_type == "tap"
    assert t_val == "hanthor/tap"

    t_type, t_val = app._parse_argument_uri("brew://ripgrep")
    assert t_type == "package"
    assert t_val == "ripgrep"

    # Test web URLs
    t_type, t_val = app._parse_argument_uri("https://formulae.brew.sh/formula/ripgrep")
    assert t_type == "package"
    assert t_val == "ripgrep"

    t_type, t_val = app._parse_argument_uri("https://formulae.brew.sh/cask/firefox")
    assert t_type == "package"
    assert t_val == "firefox"

    # Test non-matching URLs
    t_type, t_val = app._parse_argument_uri("https://google.com")
    assert t_type is None
    assert t_val is None

    t_type, t_val = app._parse_argument_uri("")
    assert t_type is None
    assert t_val is None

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
