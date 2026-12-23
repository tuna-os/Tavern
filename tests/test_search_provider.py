# test_search_provider.py - Tests for GNOME Shell Search Provider
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import os
from types import SimpleNamespace

import pytest

from gi.repository import Gio, GLib

from tavern import media, search_service
from tavern.backend import Package
from tavern.search_provider import TavernSearchProvider


def test_build_search_provider_cache(tmp_path, fresh_logging, monkeypatch):
    """Test that the backend correctly builds the search provider cache."""
    from tavern.backend import BrewBackend
    
    # Mock system platform to test linux filtering
    monkeypatch.setattr('sys.platform', 'linux')
    
    backend = BrewBackend()
    backend._cache_dir = str(tmp_path)
    
    # Add some mock packages
    backend._formulae = [
        Package({
            'name': 'ripgrep',
            'desc': 'Fast grep alternative',
            'versions': {'stable': '14.1'}
        }, 'formula')
    ]
    
    backend._casks = [
        Package({
            'token': 'firefox',
            'name': ['Mozilla Firefox'],
            'desc': 'Web browser'
        }, 'cask'),
        # Casks that are macOS only should not be in the cache if filtered properly
    ]
    
    # Build cache
    backend._build_search_provider_cache()
    
    cache_path = os.path.join(str(tmp_path), 'linux_packages.json')
    assert os.path.exists(cache_path)
    
    with open(cache_path, 'r') as f:
        data = json.load(f)
        
    assert len(data) == 2
    
    rg = next(p for p in data if p['name'] == 'ripgrep')
    assert rg['pkg_type'] == 'formula'
    assert rg['description'] == 'Fast grep alternative'
    
    ff = next(p for p in data if p['name'] == 'firefox')
    assert ff['pkg_type'] == 'cask'
    assert ff['display_name'] == 'Mozilla Firefox'


class MockInvocation:
    def __init__(self):
        self.returned = None
        self.error = None

    def return_value(self, variant):
        self.returned = variant

    def return_error_literal(self, code, message):
        self.error = (code, message)


@pytest.fixture
def shell(tmp_path, monkeypatch):
    """The real search service, with a catalog on disk and links recorded."""
    cache_dir = tmp_path / 'tavern'
    cache_dir.mkdir()
    (cache_dir / 'linux_packages.json').write_text(json.dumps([
        {'name': 'ripgrep', 'display_name': 'ripgrep', 'description': 'Search tool', 'pkg_type': 'formula'},
        {'name': 'grep', 'display_name': 'grep', 'description': 'Standard grep', 'pkg_type': 'formula'},
        {'name': 'postgresql', 'display_name': 'postgresql', 'description': 'Relational database',
         'pkg_type': 'formula'},
        {'name': 'python@3.12', 'display_name': 'python@3.12', 'description': 'Interpreter', 'pkg_type': 'formula'},
        {'name': 'docker', 'display_name': 'docker', 'description': 'Container CLI', 'pkg_type': 'formula'},
        {'name': 'docker', 'display_name': 'Docker Desktop', 'description': 'Container app', 'pkg_type': 'cask'},
        {'name': 'firefox', 'display_name': 'Mozilla Firefox', 'description': 'Web browser', 'pkg_type': 'cask'},
    ]))
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    links = []
    monkeypatch.setattr(search_service, 'open_brew_link', links.append)
    service = search_service.TavernSearchService('org.tunaos.tavern.TestShell')

    def call(method, signature=None, *args):
        invocation = MockInvocation()
        parameters = GLib.Variant(signature, args) if signature else None
        service._provider._handle_method_call(None, None, None, None, method, parameters, invocation)
        return invocation

    def metas(*ids):
        return call('GetResultMetas', '(as)', list(ids)).returned.unpack()[0]

    return SimpleNamespace(call=call, metas=metas, links=links, cache_dir=cache_dir)


@pytest.mark.parametrize('term, expected', [
    ('grep', ['formula/grep', 'formula/ripgrep']),  # the exact match is first
    ('fire', ['cask/firefox']),
    ('SQL', ['formula/postgresql']),
    ('docker', ['formula/docker', 'cask/docker']),
])
def test_result_ids_name_the_kind(shell, term, expected):
    assert shell.call('GetInitialResultSet', '(as)', [term]).returned.unpack() == (expected,)
    assert shell.call('GetSubsearchResultSet', '(asas)', [], [term]).returned.unpack() == (expected,)


def test_formula_and_cask_with_one_name_stay_separate(shell):
    formula, cask = shell.metas('formula/docker', 'cask/docker')
    assert (formula['id'], formula['description']) == ('formula/docker', 'Container CLI')
    assert (cask['id'], cask['name'], cask['description']) == ('cask/docker', 'Docker Desktop', 'Container app')

    for result in ('formula/docker', 'cask/docker'):
        shell.call('ActivateResult', '(sasu)', result, [], 0)
    assert shell.links == ['formula/docker', 'cask/docker']


def test_unknown_result_gets_a_minimal_meta(shell):
    # One meta per requested id, or the results of GNOME Shell misalign.
    known, unknown = shell.metas('cask/firefox', 'formula/gone')
    assert known['name'] == 'Mozilla Firefox'
    assert unknown['id'] == 'formula/gone'
    assert unknown['name'] == 'gone'
    assert unknown['icon'][0] == 'themed'


@pytest.mark.parametrize('result, name', [
    ('cask/firefox', 'firefox'),
    ('formula/python@3.12', 'python@3.12'),
    ('formula/owner/tap/tool', 'owner/tap/tool'),
])
def test_icon_that_the_app_cached_is_found(shell, result, name):
    assert shell.metas(result)[0]['icon'][0] == 'themed'
    # media.py names the file; the provider must find that same file.
    path = shell.cache_dir / f'icon_{media._cache_slug(name)}.png'
    path.write_bytes(b'\x89PNG fake icon bytes')
    assert shell.metas(result)[0]['icon'][0] == 'file'


def test_launch_search_sends_the_search_route(shell):
    shell.call('LaunchSearch', '(asu)', ['video', 'editor'], 0)
    shell.call('LaunchSearch', '(asu)', ['tap/x', '100%'], 0)
    assert shell.links == ['search/video%20editor', 'search/tap%2Fx%20100%25']


def test_unknown_method_returns_an_error(shell):
    assert shell.call('UnknownMethod').error is not None


def test_search_provider_export():
    class MockConnection:
        def __init__(self):
            self.registered = []
        def register_object(self, path, interface, method_call, get_property, set_property):
            self.registered.append(path)
            return 123
        def unregister_object(self, reg_id):
            pass

    provider = TavernSearchProvider(None)
    conn = MockConnection()
    
    # Export first time
    provider.export(conn)
    assert provider.registration_id == 123
    # Valid D-Bus object path (dots are illegal in path elements)
    assert "/org/tunaos/tavern/SearchProvider" in conn.registered

    # Export again (should be no-op)
    provider.export(conn)
    
    # Unexport
    provider.unexport()
    assert provider.registration_id == 0

