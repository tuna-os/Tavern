"""State discovery contracts with no dependency on the host Homebrew install."""
import subprocess
import threading
from types import SimpleNamespace

import pytest

from tavern import backend_state, backend_transport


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

    monkeypatch.setattr(backend_transport, '_brew_cmd', lambda args: ['brew', *args])
    monkeypatch.setattr(backend_state.subprocess, 'run', run)
    formulae, casks = backend_state.StateMixin()._get_installed()
    expected = {'git', 'python'} if getattr(formula_result, 'returncode', None) == 0 else set()
    assert formulae == expected
    assert casks == {'tavern'}
    assert calls == [['brew', 'list', '--formula', '-1'], ['brew', 'list', '--cask', '-1']]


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


def _fake_run(monkeypatch, formula_failure):
    def run(args, **kwargs):
        if '--formula' in args:
            if isinstance(formula_failure, Exception):
                raise formula_failure
            return formula_failure
        return subprocess.CompletedProcess(args, 0, 'tavern\n', '')

    monkeypatch.setattr(backend_transport, '_brew_cmd', lambda args: ['brew', *args])
    monkeypatch.setattr(backend_state.subprocess, 'run', run)


@pytest.mark.parametrize('failure', [
    subprocess.CompletedProcess([], 1, '', 'another brew process is running'),
    subprocess.TimeoutExpired('brew', 30),
])
def test_failed_formula_list_keeps_previous_formulae(monkeypatch, failure):
    _fake_run(monkeypatch, failure)
    formulae, casks = backend_state.StateMixin()._get_installed(
        previous=({'git'}, {'old-cask'}))
    assert formulae == {'git'}
    assert casks == {'tavern'}


def test_failed_cask_list_keeps_previous_casks_only(monkeypatch):
    def run(args, **kwargs):
        if '--cask' in args:
            raise subprocess.TimeoutExpired('brew', 30)
        return subprocess.CompletedProcess(args, 0, 'wget\n', '')

    monkeypatch.setattr(backend_transport, '_brew_cmd', lambda args: ['brew', *args])
    monkeypatch.setattr(backend_state.subprocess, 'run', run)
    formulae, casks = backend_state.StateMixin()._get_installed(
        previous=({'git'}, {'tavern'}))
    assert formulae == {'wget'}
    assert casks == {'tavern'}


def test_successful_empty_list_replaces_previous(monkeypatch):
    _fake_run(monkeypatch, subprocess.CompletedProcess([], 0, '', ''))
    formulae, _casks = backend_state.StateMixin()._get_installed(
        previous=({'git'}, set()))
    assert formulae == set()


def test_refresh_installed_thread_keeps_git_on_timeout(tmp_path, monkeypatch):
    from gi.repository import GLib
    from tavern.backend import BrewBackend
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    _fake_run(monkeypatch, subprocess.TimeoutExpired('brew', 30))
    backend = BrewBackend()
    backend._installed_formulae = {'git'}
    monkeypatch.setattr(GLib, 'idle_add', lambda *a, **k: None)
    for name in ('_load_pinned', '_check_outdated'):
        monkeypatch.setattr(backend, name, lambda *a, **k: None, raising=False)
    try:
        backend._refresh_installed_thread()
    except Exception:
        pass
    assert backend._installed_formulae == {'git'}
