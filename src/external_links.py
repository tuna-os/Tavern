# external_links.py - The only module that hands a URI to the desktop
# SPDX-License-Identifier: GPL-3.0-or-later

"""Open links outside Tavern.

The desktop opens a URI with the application that claims its scheme. Text from
a README, a tap, a Brewfile or command output must not choose that scheme or
the rest of the URI freely, so each function here checks its argument first.
No other module calls a launcher API;
tests/test_dependency_boundaries.py makes sure of this.

Gtk is imported inside the functions that need it: the search provider process
imports this module and does not load GTK.
"""

import re
import subprocess
from urllib.parse import quote, unquote, urlsplit

from gi.repository import Gio

from .logging_util import get_logger
from .readme_renderer import is_external_link_allowed

_log = get_logger('external_links')

# A Flatpak application ID: three or more elements joined by periods, where an
# element starts with a letter or an underscore.
_FLATPAK_APP_ID = re.compile(r'[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*){2,}')
_FLATPAK_APP_ID_MAX_LENGTH = 255

# The grammar of the links that Tavern opens (README.md, "Command-line and links").
_BREW_SCHEME = 'brew://'
_BREW_WEB_PREFIX = 'https://formulae.brew.sh/'
_LINK_KINDS = {
    'formula': 'formula',
    'formulae': 'formula',
    'cask': 'cask',
    'casks': 'cask',
    'tap': 'tap',
    'search': 'search',
}
# GTK text cannot hold NUL or a surrogate, and the search entry has one line.
_CONTROL_CHARACTERS = re.compile('[\x00-\x1f\x7f\ud800-\udfff]+')


def web_link_uri(uri):
    """``uri`` when it is an http, https or mailto URI (scheme first), else ValueError."""
    if not is_external_link_allowed(uri):
        raise ValueError('Not a web link')
    return uri


def open_web_link(uri, parent=None):
    """Open an http, https or mailto link. Return False when ``uri`` is not one."""
    try:
        uri = web_link_uri(uri)
    except ValueError:
        _log.debug('Did not open a link that is not a web link: %s', uri)
        return False
    from gi.repository import Gtk
    Gtk.UriLauncher.new(uri).launch(parent, None, None, None)
    return True


def web_link_button(uri, label):
    """Return a link button that opens ``uri`` only when it is a web link."""
    from gi.repository import Gtk
    button = Gtk.LinkButton.new_with_label(uri, label)
    button.set_sensitive(is_external_link_allowed(uri))
    button.connect('activate-link', _on_link_button_activated)
    return button


def _on_link_button_activated(button):
    if open_web_link(button.get_uri(), button.get_root()):
        button.set_visited(True)
    # True stops the default handler, which opens a URI of any scheme.
    return True


def is_flatpak_app_id(app_id):
    """True when ``app_id`` has the form of a Flatpak application ID."""
    return (
        isinstance(app_id, str)
        and len(app_id) <= _FLATPAK_APP_ID_MAX_LENGTH
        and _FLATPAK_APP_ID.fullmatch(app_id) is not None
    )


def appstream_open_argv(app_id):
    """argv that shows ``app_id`` in the software center; the ID is part of a URI."""
    if not is_flatpak_app_id(app_id):
        raise ValueError('Not a Flatpak application ID')
    return ['xdg-open', f'appstream://{app_id}']


def open_flatpak_app_page(app_id):
    """Show a Flatpak application in the software center.

    Return False when ``app_id`` is not an application ID.
    """
    if not is_flatpak_app_id(app_id):
        _log.debug('Did not open a software center page for %r', app_id)
        return False
    subprocess.Popen(appstream_open_argv(app_id))
    return True


def brew_link_uri(target):
    """The ``brew://`` URI for ``target``; the scheme comes first, so no option can."""
    return f'{_BREW_SCHEME}{target}'


def package_target(kind, name):
    """The link target of a package; ``kind`` is ``formula`` or ``cask``."""
    return f'{kind}/{name}'


def search_target(query):
    """The link target that opens the search page with ``query`` filled in."""
    return f"search/{quote(query, safe='')}"


def parse_link(uri):
    """Return ``(kind, value)`` for a link that Tavern opens, else ``(None, None)``.

    This is the inverse of ``brew_link_uri``. ``kind`` is ``formula``, ``cask``,
    ``tap``, ``search``, or ``package`` for a name that can be either package type.
    """
    uri = uri or ''
    if uri.lower().startswith(_BREW_SCHEME):
        target = uri[len(_BREW_SCHEME):]
        prefix, slash, value = target.partition('/')
        kind = _LINK_KINDS.get(prefix.lower()) if slash else None
        if kind is None:
            value = target.split('?', 1)[0].split('#', 1)[0].rstrip('/')
            return 'package', value
        if kind in ('formula', 'cask'):
            value = value.split('?', 1)[0].split('#', 1)[0].rstrip('/')
        if kind == 'search':
            value = _CONTROL_CHARACTERS.sub(' ', unquote(value))
        return kind, value

    if uri.lower().startswith(_BREW_WEB_PREFIX):
        # The query and the fragment are not part of the package name.
        prefix, _slash, value = urlsplit(uri).path[1:].partition('/')
        if prefix.lower() in ('formula', 'cask') and value:
            return 'package', value.rstrip('/')
    return None, None


def open_brew_link(target):
    """Open ``brew://<target>``, which the desktop gives to Tavern."""
    Gio.AppInfo.launch_default_for_uri(brew_link_uri(target), None)
