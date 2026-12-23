# backend_transport.py - brew command and HTTP transport for the backend mixins
# SPDX-License-Identifier: GPL-3.0-or-later
#
# This module sits below backend.py. The mixins import it, never backend.py.
# Call its functions through the module (`backend_transport.urlopen(...)`), so
# a test that patches a name here reaches every caller.

from urllib.request import Request, urlopen  # noqa: F401  (urlopen: for fixed API hosts)

from . import brew_env
from .url_security import assert_safe_media_url, build_safe_opener


def _brew_cmd(args):
    """Return the command line for ``brew`` with ``args``."""
    return brew_env.build_command(args)


# Media fetches go through this redirect-aware opener (see
# url_security.build_safe_opener): it re-validates every 3xx target, so a
# public HTTPS site cannot hand the client off to http://127.0.0.1 or an
# RFC1918 range. Built once at import — urllib openers are thread-safe.
_MEDIA_OPENER = build_safe_opener()


def media_urlopen(req, timeout=None):
    """Validate the request URL against the SSRF policy, then fetch it.

    The URL is rejected before any connection when it is not https, carries
    userinfo, uses a non-default port, or resolves to a loopback / private /
    link-local / multicast / reserved address. The approved resolved IP is
    bound to the socket connection, and redirects are re-validated by
    _MEDIA_OPENER, so a public HTTPS site cannot rebind DNS or 3xx-drop to a
    local address.
    Fetch callers wrap this in try/except and skip the failed source, so an
    unsafe metadata URL is simply never fetched.
    """
    url = req.full_url if hasattr(req, 'full_url') else str(req)
    pinned_ip = assert_safe_media_url(url)
    if isinstance(req, str):
        req = Request(req)
    if hasattr(req, '_pinned_ip') or isinstance(req, Request):
        req._pinned_ip = pinned_ip
    return _MEDIA_OPENER.open(req, timeout=timeout)
