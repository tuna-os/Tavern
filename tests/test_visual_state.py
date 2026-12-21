# SPDX-License-Identifier: GPL-3.0-or-later
import json

from tavern.visual_state import ENV_VAR, write_visual_state


def test_disabled_without_env(monkeypatch, tmp_path):
    monkeypatch.delenv(ENV_VAR, raising=False)
    assert write_visual_state('org.tunaos.tavern', False, True, 'x', 'main') is None
    assert list(tmp_path.iterdir()) == []


def test_writes_no_homebrew_readback(monkeypatch, tmp_path):
    out = tmp_path / 'state.json'
    monkeypatch.setenv(ENV_VAR, str(out))
    write_visual_state('org.tunaos.tavern', False, True, 'Homebrew is not installed.', 'main')
    state = json.loads(out.read_text())
    assert state['readback'] is True
    assert state['window_owner'] == 'org.tunaos.tavern'
    assert state['brew_available'] is False
    assert state['brew_missing_banner_revealed'] is True
    assert state['no_homebrew_message'] == 'Homebrew is not installed.'
    assert 'fixture_loaded' not in state  # never synthesized


def test_hidden_banner_is_not_a_message(monkeypatch, tmp_path):
    out = tmp_path / 'state.json'
    monkeypatch.setenv(ENV_VAR, str(out))
    write_visual_state('org.tunaos.tavern', True, False, 'Homebrew is not installed.', 'main')
    assert json.loads(out.read_text())['no_homebrew_message'] == ''


def test_unwritable_path_returns_none(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV_VAR, str(tmp_path / 'nope' / 'state.json'))
    assert write_visual_state('a', False, True, 't', 'main') is None


def test_screen_is_recorded_as_given_and_omitted_when_unknown(tmp_path, monkeypatch):
    import json
    out = tmp_path / 's.json'
    monkeypatch.setenv(ENV_VAR, str(out))
    write_visual_state('a', True, False, 't', 'taps')
    assert json.loads(out.read_text())['screen'] == 'taps'
    write_visual_state('a', True, False, 't', None)
    assert 'screen' not in json.loads(out.read_text())


def test_failed_replace_removes_tmp(monkeypatch, tmp_path):
    import os

    from tavern import visual_state as vs

    path = tmp_path / 's.json'
    monkeypatch.setenv(vs.ENV_VAR, str(path))

    def boom(*a):
        raise OSError('x')
    monkeypatch.setattr(os, 'replace', boom)
    assert vs.write_visual_state('a', True, False, 't', 's') is None
    assert not (tmp_path / 's.json.tmp').exists()
