"""State discovery contracts with no dependency on the host Homebrew install."""
import subprocess
import threading
from types import SimpleNamespace

import pytest

from tavern import backend_state


@pytest.mark.parametrize('formula_result', [
    subprocess.CompletedProcess([], 0, 'git\npython\ngit\n', ''),
    subprocess.CompletedProcess([], 1, '', 'unavailable'),
    subprocess.TimeoutExpired('brew', 30),
])
def test_installed_discovery_keeps_casks_when_formulae_fail(monkeypatch, formula_result):
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert kwargs == {'capture_output': True, 'text': True, 'timeout': 30}
        if '--formula' in args:
            if isinstance(formula_result, Exception):
                raise formula_result
            return formula_result
        return subprocess.CompletedProcess(args, 0, 'tavern\n', '')

    monkeypatch.setattr(backend_state, '_brew_cmd', lambda args: ['brew', *args])
    monkeypatch.setattr(backend_state.subprocess, 'run', run)
    formulae, casks = backend_state.StateMixin()._get_installed()
    expected = {'git', 'python'} if getattr(formula_result, 'returncode', None) == 0 else set()
    assert formulae == expected
    assert casks == {'tavern'}
    assert calls == [['brew', 'list', '--formula', '-1'], ['brew', 'list', '--cask', '-1']]


@pytest.mark.parametrize('failure', [
    subprocess.CompletedProcess([], 1, '', 'Error: another brew process is running'),
    subprocess.TimeoutExpired('brew', 30),
])
def test_installed_discovery_keeps_previous_set_when_listing_fails(monkeypatch, failure):
    def run(args, **kwargs):
        if '--formula' in args:
            if isinstance(failure, Exception):
                raise failure
            return failure
        return subprocess.CompletedProcess(args, 0, 'firefox\n', '')

    monkeypatch.setattr(backend_state, '_brew_cmd', lambda args: ['brew', *args])
    monkeypatch.setattr(backend_state.subprocess, 'run', run)
    previous = ({'git', 'python'}, {'old-cask'})
    formulae, casks = backend_state.StateMixin()._get_installed(previous=previous)
    assert formulae == {'git', 'python'}
    assert casks == {'firefox'}
    assert formulae is not previous[0]


def test_installed_refresh_keeps_packages_installed_when_brew_list_fails(tmp_path, monkeypatch):
    # A refresh after a task, or at startup from the SQLite seed, must not
    # mark every package as removed because one `brew list` call timed out.
    from gi.repository import GLib
    from tavern.backend import BrewBackend
    from tavern.package import Package
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    backend = BrewBackend()
    git = Package({'name': 'git'}, 'formula', {'git'})
    backend._formulae = [git]
    backend._installed_formulae = {'git'}
    backend._installed_casks = set()

    def run(args, **kwargs):
        if '--formula' in args:
            raise subprocess.TimeoutExpired('brew', 30)
        return subprocess.CompletedProcess(args, 0, '', '')

    applied = []
    monkeypatch.setattr(backend_state, '_brew_cmd', lambda args: ['brew', *args])
    monkeypatch.setattr(backend_state.subprocess, 'run', run)
    monkeypatch.setattr(backend, '_load_pinned', lambda: None)
    monkeypatch.setattr(backend, '_check_outdated', lambda: None)
    monkeypatch.setattr(GLib, 'idle_add', lambda fn, *args: applied.append(args))

    backend._refresh_installed_thread()

    assert backend._installed_formulae == {'git'}
    assert applied == [([],)]
    assert git.installed is True


def test_get_pinned_returns_a_snapshot():
    host = SimpleNamespace(_pinned={'git'}, _pinned_lock=threading.Lock())
    snapshot = backend_state.StateMixin.get_pinned(host)
    snapshot.clear()
    assert host._pinned == {'git'}


def test_installed_names_is_immutable_snapshot(tmp_path, monkeypatch):
    from gi.repository import GLib
    from tavern.backend import BrewBackend
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    backend = BrewBackend()
    backend._installed_formulae = {'hello'}
    snapshot = backend.installed_names('formula')
    assert snapshot == frozenset({'hello'})
    backend._installed_formulae.add('other')
    assert 'other' not in snapshot
    assert backend.installed_names('flatpak') == frozenset()

def test_set_package_installed_updates_model_and_store(tmp_path, monkeypatch):
    from gi.repository import GLib
    from tavern.backend import BrewBackend
    from tavern.package import Package

    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    backend = BrewBackend()
    package = Package({'name': 'ripgrep'}, 'formula')

    backend.set_package_installed(package, True)
    assert package.installed is True
    assert backend.installed_names('formula') == frozenset({'ripgrep'})

    backend.set_package_installed(package, False)
    assert package.installed is False
    assert backend.installed_names('formula') == frozenset()
