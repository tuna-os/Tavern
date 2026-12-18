# brew_links.py - GTK-free launch target grammar
# SPDX-License-Identifier: GPL-3.0-or-later

from urllib.parse import quote, unquote

PACKAGE_KINDS = ('formula', 'cask')
_BREW_PREFIX = 'brew://'
_HOMEBREW_PREFIX = 'https://formulae.brew.sh/'
_BREW_ROUTES = {kind: kind for kind in (*PACKAGE_KINDS, 'tap', 'search')}
_BREW_ROUTES.update(formulae='formula', casks='cask')


def brew_link_target(kind, name):
    """Build a scheme-less target; typed package targets also serve as result IDs."""
    if kind == 'package':
        # Escape slashes so a shorthand name cannot introduce a route.
        return quote(name, safe='@')
    route = _BREW_ROUTES[kind]
    return f'{route}/{quote(name, safe="" if route == "search" else "/@")}'


def brew_link_uri(target):
    """Add Tavern's scheme to a scheme-less target."""
    return _BREW_PREFIX + target


def parse_argument_uri(arg):
    """Return (kind, target) for a Tavern launch URI, or (None, None)."""
    if not arg:
        return None, None
    if arg[:len(_BREW_PREFIX)].lower() == _BREW_PREFIX:
        target = arg[len(_BREW_PREFIX):]
        route, sep, name = target.partition('/')
        kind = _BREW_ROUTES.get(route.lower()) if sep else None
        return (kind, unquote(name)) if kind else ('package', unquote(target))
    if arg[:len(_HOMEBREW_PREFIX)].lower() == _HOMEBREW_PREFIX:
        route, sep, name = arg[len(_HOMEBREW_PREFIX):].partition('/')
        if sep and route.lower() in PACKAGE_KINDS:
            return 'package', name.rstrip('/')
    return None, None
