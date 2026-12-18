# test_search_provider.py - Tests for GNOME Shell Search Provider
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import os
from io import BytesIO
from types import SimpleNamespace

import pytest

from gi.repository import GdkPixbuf, Gio, GLib

from tavern import media, search_service
from tavern.backend import BrewBackend, Package
from tavern.brew_links import brew_link_uri
from tavern.search_provider import TavernSearchProvider


@pytest.fixture
def shell_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    cache = tmp_path / 'tavern'
    cache.mkdir()
    return cache


def call_provider(provider, method, signature, args):
    replies = []
    invocation = SimpleNamespace(return_value=replies.append)
    provider._handle_method_call(None, None, None, None, method,
                                 GLib.Variant(signature, args), invocation)
    reply, = replies
    return reply.unpack()[0] if reply is not None else None


def test_build_search_provider_cache(tmp_path, fresh_logging, monkeypatch):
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


def test_search_provider_logic(shell_cache):
    """Search matches names, display names and descriptions in rank order."""
    test_data = [
        {'name': 'ripgrep', 'display_name': 'ripgrep', 'description': 'Search tool', 'pkg_type': 'formula'},
        {'name': 'grep', 'display_name': 'grep', 'description': 'Standard grep', 'pkg_type': 'formula'},
        {'name': 'postgresql', 'display_name': 'postgresql', 'description': 'Relational database', 'pkg_type': 'formula'},
        {'name': 'firefox', 'display_name': 'Mozilla Firefox', 'description': 'Web browser', 'pkg_type': 'cask'},
    ]
    (shell_cache / 'linux_packages.json').write_text(json.dumps(test_data))
    provider = search_service.TavernSearchService()._provider
    
    # Test search
    results = provider._search(["grep"])
    # "grep" exact match should be first, then "ripgrep"
    assert results == ["formula/grep", "formula/ripgrep"]
    
    results = provider._search(["fire"])
    assert results == ["cask/firefox"]
    
    results = provider._search(["SQL"])
    assert results == ["formula/postgresql"]


def test_search_service_dbus_methods(shell_cache, monkeypatch):
    (shell_cache / 'linux_packages.json').write_text(json.dumps([
        {'name': 'same', 'display_name': 'Same formula', 'description': 'CLI', 'pkg_type': 'formula'},
        {'name': 'same', 'display_name': 'Same cask', 'description': 'Desktop', 'pkg_type': 'cask'},
    ]))
    opened = []
    monkeypatch.setattr(search_service, 'open_brew_link',
                        lambda target: opened.append(brew_link_uri(target)))
    provider = search_service.TavernSearchService()._provider

    ids = call_provider(provider, 'GetInitialResultSet', '(as)', (['same'],))
    assert sorted(ids) == ['cask/same', 'formula/same']
    assert call_provider(provider, 'GetSubsearchResultSet', '(asas)',
                         (ids, ['desktop'])) == ['cask/same']

    metas = call_provider(provider, 'GetResultMetas', '(as)',
                          (['formula/same', 'cask/same', 'unknown'],))
    assert [(meta['id'], meta['name'], meta['description']) for meta in metas] == [
        ('formula/same', 'Same formula', 'CLI'),
        ('cask/same', 'Same cask', 'Desktop'),
        ('unknown', 'unknown', ''),
    ]
    assert metas[-1]['icon'][0] == 'themed'
    for result_id in ids:
        call_provider(provider, 'ActivateResult', '(sasu)', (result_id, [], 0))
    assert sorted(opened) == ['brew://cask/same', 'brew://formula/same']

    call_provider(provider, 'LaunchSearch', '(asu)', (['video', 'editor'], 0))
    assert opened[-1] == 'brew://search/video%20editor'

    call_provider(provider, 'LaunchSearch', '(asu)', (['tap/owner/repo', 'café+?'], 0))
    assert opened[-1] == 'brew://search/tap%2Fowner%2Frepo%20caf%C3%A9%2B%3F'

    errors = []
    invocation = SimpleNamespace(return_error_literal=lambda *error: errors.append(error))
    provider._handle_method_call(None, None, None, None, 'UnknownMethod', None, invocation)
    assert errors == [(Gio.DBusError.UNKNOWN_METHOD, 'Unknown method')]


@pytest.mark.parametrize(('name', 'filename'), [
    ('python@3.12', 'icon_python_3.12.png'),
    ('owner/tap/name', 'icon_owner_tap_name.png'),
])
def test_search_provider_finds_icon_written_by_media(shell_cache, monkeypatch, name, filename):
    pixbuf = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 32, 32)
    pixbuf.fill(0x44AA22FF)
    _, png = pixbuf.save_to_bufferv('png', ['compression'], ['0'])
    response = BytesIO(png)
    response.headers = {'Content-Type': 'image/png'}
    monkeypatch.setattr(media, 'urlopen', lambda request, timeout: response)

    backend = BrewBackend()
    try:
        pkg = Package({'name': name}, 'formula')
        pkg.icon_url = 'https://example.com/icon.png'
        backend._formulae = [pkg]
        backend._fetch_icon(pkg)
        backend._build_search_provider_cache()
    finally:
        backend.shutdown()

    provider = search_service.TavernSearchService()._provider
    ids = call_provider(provider, 'GetInitialResultSet', '(as)', ([name],))
    assert ids == [f'formula/{name}']
    meta, = call_provider(provider, 'GetResultMetas', '(as)', (ids,))
    assert meta['icon'] == ('file', (shell_cache / filename).as_uri())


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

