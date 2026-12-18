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



@pytest.mark.parametrize('name', ['Brewfile', 'work.Brewfile'])
def test_do_open_opens_brewfile_names_the_mime_type_claims(tmp_path, monkeypatch, name):
    # data/org.tunaos.tavern-mime.xml claims both "Brewfile" and "*.Brewfile",
    # so a file manager hands either one to Tavern through do_open.
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestOpen")
    opened = []

    class FakeWindow:
        def open_brewfile(self, path):
            opened.append(path)

    monkeypatch.setattr(app, 'do_activate', lambda: None)
    monkeypatch.setattr(TavernApplication, 'props', type('P', (), {'active_window': FakeWindow()})())
    path = tmp_path / name
    path.write_text('brew "wget"\n', encoding='utf-8')

    app.do_open([Gio.File.new_for_path(str(path))], 1, '')

    assert opened == [str(path)]


def test_do_open_ignores_files_that_are_not_brewfiles(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestOpenOther")
    opened = []

    class FakeWindow:
        def open_brewfile(self, path):
            opened.append(path)

    monkeypatch.setattr(app, 'do_activate', lambda: None)
    monkeypatch.setattr(TavernApplication, 'props', type('P', (), {'active_window': FakeWindow()})())
    for name in ('notes.txt', 'MyBrewfile'):
        path = tmp_path / name
        path.write_text('', encoding='utf-8')
        app.do_open([Gio.File.new_for_path(str(path))], 1, '')

    assert opened == []


class _RemoteCommandLine:
    """A Gio.ApplicationCommandLine from a second `tavern` process."""

    def __init__(self, args, cwd):
        self._args = args
        self._cwd = cwd

    def get_arguments(self):
        return list(self._args)

    def get_cwd(self):
        return self._cwd


@pytest.mark.parametrize('args', [
    ['tavern', '--brewfile', 'Brewfile'],
    ['tavern', '-b', 'Brewfile'],
    ['tavern', '--brewfile=Brewfile'],
])
def test_command_line_brewfile_is_relative_to_the_callers_directory(tmp_path, monkeypatch, args):
    # When Tavern is already running, the primary instance handles the second
    # process's command line. Its own working directory is not the caller's.
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestCwd")
    monkeypatch.setattr(app, 'activate', lambda: None)
    caller_dir = tmp_path / 'project'
    caller_dir.mkdir()
    monkeypatch.chdir(tmp_path)

    app.do_command_line(_RemoteCommandLine(args, str(caller_dir)))

    assert app._brewfile_to_open == str(caller_dir / 'Brewfile')


def test_command_line_absolute_brewfile_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestCwdAbs")
    monkeypatch.setattr(app, 'activate', lambda: None)
    path = str(tmp_path / 'elsewhere' / 'work.Brewfile')

    app.do_command_line(_RemoteCommandLine(['tavern', '--brewfile', path], '/nonexistent'))

    assert app._brewfile_to_open == path


@pytest.mark.parametrize('args', [
    ['tavern', '--brewfile=~/work.Brewfile'],   # the shell does not expand ~ after =
    ['tavern', '--brewfile', '~/work.Brewfile'],  # quoted, or from a launcher
])
def test_command_line_brewfile_expands_the_home_directory(tmp_path, monkeypatch, args):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestTilde")
    monkeypatch.setattr(app, 'activate', lambda: None)

    app.do_command_line(_RemoteCommandLine(args, str(tmp_path / 'caller')))

    assert app._brewfile_to_open == str(tmp_path / 'home' / 'work.Brewfile')
