# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from tavern.brew_links import brew_link_target, brew_link_uri, parse_argument_uri


@pytest.mark.parametrize(('kind', 'name', 'uri'), [
    ('formula', 'owner/tap/python@3.12', 'brew://formula/owner/tap/python@3.12'),
    ('cask', 'firefox', 'brew://cask/firefox'),
    ('tap', 'owner/repo', 'brew://tap/owner/repo'),
    ('package', 'ripgrep', 'brew://ripgrep'),
    ('package', 'tap/owner/repo', 'brew://tap%2Fowner%2Frepo'),
    ('search', 'video editor', 'brew://search/video%20editor'),
    ('search', 'tap/owner/repo + café? #%2F',
     'brew://search/tap%2Fowner%2Frepo%20%2B%20caf%C3%A9%3F%20%23%252F'),
    ('search', '', 'brew://search/'),
])
def test_brew_link_round_trip(kind, name, uri):
    assert brew_link_uri(brew_link_target(kind, name)) == uri
    assert parse_argument_uri(uri) == (kind, name)


@pytest.mark.parametrize(('uri', 'expected'), [
    ('BREW://FoRmUlAe/ripgrep', ('formula', 'ripgrep')),
    ('brew://casks/firefox', ('cask', 'firefox')),
    ('brew://search', ('package', 'search')),
    ('brew://owner/tap/name', ('package', 'owner/tap/name')),
    ('https://formulae.brew.sh/formula/ripgrep', ('package', 'ripgrep')),
    ('https://formulae.brew.sh/cask/firefox/', ('package', 'firefox')),
    ('https://google.com', (None, None)),
    ('', (None, None)),
])
def test_parse_legacy_links(uri, expected):
    assert parse_argument_uri(uri) == expected
