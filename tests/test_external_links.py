"""Only checked links reach the desktop launcher."""
import subprocess
from types import SimpleNamespace

import pytest
from gi.repository import Gtk

from tavern import external_links


@pytest.fixture
def launched(monkeypatch):
    uris = []
    monkeypatch.setattr(Gtk.UriLauncher, 'launch',
                        lambda self, parent, *args: uris.append(self.get_uri()))
    return uris


@pytest.fixture
def commands(monkeypatch):
    argv = []
    monkeypatch.setattr(subprocess, 'Popen', lambda args, **kwargs: argv.append(args))
    return argv


@pytest.mark.parametrize('uri', [
    'https://example.com/project',
    'http://example.com',
    'mailto:a@example.com',
])
def test_web_link_is_opened(launched, uri):
    assert external_links.open_web_link(uri) is True
    assert launched == [uri]


@pytest.mark.parametrize('uri', [
    'file:///etc/passwd',
    'smb://host/share',
    'brew://tap/owner/name',
    'appstream://org.example.App',
    'javascript:alert(1)',
    'example.com',
    '',
    None,
])
def test_link_that_is_not_a_web_link_is_not_opened(launched, uri):
    assert external_links.open_web_link(uri) is False
    assert launched == []


def test_link_button_opens_a_web_link(launched):
    button = external_links.web_link_button('https://example.com/docs', 'Open')

    assert button.get_sensitive()
    # True means the default handler, which opens any scheme, did not run.
    assert button.emit('activate-link') is True
    assert launched == ['https://example.com/docs']
    assert button.get_visited()


def test_link_button_does_not_open_other_schemes(launched):
    button = external_links.web_link_button('file:///etc/passwd', 'Open')

    assert not button.get_sensitive()
    assert button.emit('activate-link') is True
    assert launched == []
    assert not button.get_visited()


@pytest.mark.parametrize('app_id', [
    'org.mozilla.firefox',
    'org.gnome.font-viewer',
    'io.github.some-user.App_2',
])
def test_flatpak_app_page_is_opened_for_an_app_id(commands, app_id):
    assert external_links.open_flatpak_app_page(app_id) is True
    assert commands == [['xdg-open', f'appstream://{app_id}']]


@pytest.mark.parametrize('app_id', [
    'fail-flatpak',
    'org.example',
    'org..App',
    'org.example.1App',
    'org.example.App/../../other',
    'org.example.App?x=1',
    'org.example.App#fragment',
    'org.example.App other',
    'org.example.App\n',
    '-org.example.App',
    'org.example.' + 'a' * 250,
    '',
    None,
])
def test_flatpak_app_page_is_not_opened_for_other_text(commands, app_id):
    assert external_links.open_flatpak_app_page(app_id) is False
    assert commands == []


def test_brew_link_keeps_the_brew_scheme(monkeypatch):
    opened = []
    app_info = SimpleNamespace(launch_default_for_uri=lambda uri, context: opened.append(uri))
    monkeypatch.setattr(external_links, 'Gio', SimpleNamespace(AppInfo=app_info))

    external_links.open_brew_link('formula/ripgrep')
    external_links.open_brew_link('file:///etc/passwd')

    assert opened == ['brew://formula/ripgrep', 'brew://file:///etc/passwd']


@pytest.mark.parametrize('uri, expected', [
    ('brew://formula/ripgrep', ('formula', 'ripgrep')),
    ('brew://formulae/ripgrep', ('formula', 'ripgrep')),
    ('brew://formula/ripgrep?x=1', ('formula', 'ripgrep')),
    ('brew://formula/ripgrep#frag', ('formula', 'ripgrep')),
    ('brew://cask/firefox', ('cask', 'firefox')),
    ('brew://cask/firefox/', ('cask', 'firefox')),
    ('brew://casks/firefox', ('cask', 'firefox')),
    ('BREW://Cask/firefox', ('cask', 'firefox')),
    ('brew://tap/hanthor/tap', ('tap', 'hanthor/tap')),
    ('brew://tap/hanthor/tap?x=1#frag/', ('tap', 'hanthor/tap?x=1#frag/')),
    ('brew://ripgrep', ('package', 'ripgrep')),
    ('brew://owner/tap/name?x=1#frag/', ('package', 'owner/tap/name')),
    ('brew://search', ('package', 'search')),
    ('brew://search/video%20editor', ('search', 'video editor')),
    ('brew://search/a?b#c', ('search', 'a?b#c')),
    ('brew://search/', ('search', '')),
    # GTK text cannot hold NUL, and a link comes from outside.
    ('brew://search/a%00b%0Ac', ('search', 'a b c')),
    ('https://formulae.brew.sh/formula/ripgrep', ('package', 'ripgrep')),
    ('https://formulae.brew.sh/cask/firefox/', ('package', 'firefox')),
    ('https://formulae.brew.sh/formula/ripgrep?x=1', ('package', 'ripgrep')),
    ('https://formulae.brew.sh/formula/ripgrep#frag', ('package', 'ripgrep')),
    ('https://formulae.brew.sh/cask/firefox/?x=1#frag', ('package', 'firefox')),
    ('https://formulae.brew.sh/formula/?x=1', (None, None)),
    ('https://formulae.brew.sh/analytics/', (None, None)),
    ('https://google.com', (None, None)),
    ('--package', (None, None)),
    ('', (None, None)),
    (None, (None, None)),
])
def test_parse_link(uri, expected):
    assert external_links.parse_link(uri) == expected


@pytest.mark.parametrize('kind', ['formula', 'cask'])
@pytest.mark.parametrize('name', ['ripgrep', 'python@3.12', 'gtk+3', 'owner/tap/name', 'tap/x/y'])
def test_package_links_round_trip(kind, name):
    uri = external_links.brew_link_uri(external_links.package_target(kind, name))
    assert external_links.parse_link(uri) == (kind, name)


@pytest.mark.parametrize('query', [
    'video editor', 'tap/owner/repo', 'formula/x', '100% a&b?c#d', 'caf\u00e9', '%20', 'c++', ''])
def test_search_links_round_trip(query):
    uri = external_links.brew_link_uri(external_links.search_target(query))
    assert external_links.parse_link(uri) == ('search', query)
