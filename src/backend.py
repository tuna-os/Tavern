# backend.py - Homebrew backend using the formulae.brew.sh JSON API + local brew CLI
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Thin facade (tuna-os/Tavern#81) that composes the focused mixin modules and
# wires them together; the heavy lifting lives in:
#   - taps.py           -> TapsMixin    (tap scanning/trust/operations)
#   - media.py          -> MediaMixin   (icons/screenshots/readmes)
#   - backend_cache.py  -> CacheMixin   (cache I/O, JWS host caches, Brewfile parsing)
#   - backend_remote.py -> RemoteMixin  (JSON catalog/detail/analytics fetches)
#   - backend_state.py  -> StateMixin   (installed/outdated/pinned state)
#   - backend_ui.py     -> UiMixin      (async loading/search + status/progress)

import gettext
import io
import json
import os
import struct
import subprocess
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.request import urlopen, Request
from urllib.error import URLError

import gi

_ = gettext.gettext
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import Gio, GLib, GObject, GdkPixbuf

from .logging_util import get_logger, profile, log_timing

_log = get_logger('backend')


from .backend_icons import ico_to_png as _ico_to_png  # noqa: F401  (re-exported)
from .brew_env import (  # noqa: F401  (re-exported for compat)
    IN_FLATPAK, BREW_BIN, _is_flatpak, _find_brew, build_command,
)


def _brew_cmd(args):
    """Compatibility wrapper; command construction is owned by brew_env."""
    return build_command(args, in_flatpak=IN_FLATPAK, brew_bin=BREW_BIN)
from .package import Package  # noqa: F401  (re-exported)
from .taps import TapsMixin
from .media import MediaMixin
from .backend_cache import CacheMixin
from .backend_remote import RemoteMixin
from .backend_state import StateMixin
from .backend_ui import UiMixin
from .catalog_store import CatalogStore

from .cache_policy import CacheManager
from .state_db import StateDB
from .visual_fixture import fixture_dir, seed_cache


class BrewBackend(TapsMixin, MediaMixin, CacheMixin, RemoteMixin, StateMixin, UiMixin, GObject.Object):
    """Backend that communicates with both the Homebrew JSON API and local brew CLI."""

    __gtype_name__ = 'TavernBrewBackend'

    loading = GObject.Property(type=bool, default=False)
    loading_status = GObject.Property(type=str, default=_('Loading Homebrew Content…'))
    loading_progress = GObject.Property(type=float, default=0.0)
    _refresh_lock = threading.Lock()

    __gsignals__ = {
        'formulae-loaded': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'casks-loaded': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'installed-loaded': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'taps-loaded': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'outdated-changed': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'pinned-changed': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'cache-refreshed': (GObject.SignalFlags.RUN_LAST, None, (object,)),
    }

    def shutdown(self):
        """Shut down worker executors and background resources owned by this backend."""
        _log.info('Shutting down BrewBackend background worker executors')
        if hasattr(self, '_search_executor'):
            self._search_executor.shutdown(wait=False, cancel_futures=True)
        if hasattr(self, '_icon_executor'):
            self._icon_executor.shutdown(wait=False, cancel_futures=True)
        if hasattr(self, '_state_db') and self._state_db is not None:
            self._state_db.close()
        if getattr(self, '_fixture_cache', None) is not None:
            self._fixture_cache.cleanup()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # Stage 1 of tuna-os/Tavern#172: the catalog and package state below are
        # owned by a single thread-safe CatalogStore. The properties defined on the
        # class delegate reads/writes to it; mixins keep accessing self._formulae,
        # self._pinned, etc., now transparently store-backed.
        self._store = CatalogStore()
        self._search_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='tavern-search')
        self._search_generation = 0
        self._icon_executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix='tavern-icon')
        self._icon_inflight = {}  # package name -> [(package, callback), ...]
        self._icon_lock = threading.Lock()
        self._fixture_cache = None
        if fixture_dir():
            # Visual fixture mode must not read or write the user's cache.
            self._fixture_cache = tempfile.TemporaryDirectory(
                prefix='tavern-fixture-', ignore_cleanup_errors=True)
            self._cache_dir = self._fixture_cache.name
        else:
            self._cache_dir = os.path.join(GLib.get_user_cache_dir(), 'tavern')
        os.makedirs(self._cache_dir, exist_ok=True)
        self._cache_manager = CacheManager(self._cache_dir)
        self._state_db = StateDB(os.path.join(self._cache_dir, 'state.db'))
        if self._cache_manager.schema_reset:
            # A schema bump discards the JSON files; state.db holds the same
            # data in the old schema and must not outlive them.
            self._state_db.clear()
        if self._fixture_cache is not None:
            seed_cache(self)
        _log.debug('BrewBackend init  cache_dir=%s', self._cache_dir)

    @property
    def formulae(self):
        return self._formulae

    @property
    def casks(self):
        return self._casks

    @property
    def taps(self):
        return self._tap_list

    def get_packages_for_tap(self, tap_name):
        return self._tap_packages.get(tap_name, [])

    def set_package_installed(self, package, installed):
        """Update a package model and the shared installed-package catalog."""
        package.installed = installed
        self._store.update_installed(package.pkg_type, package.name, installed)

    # -- store-backed catalog + state (stage 1 of tuna-os/Tavern#172) --------
    # These delegate to the single CatalogStore so it is the genuine owner. The
    # mixin methods read/write self._formulae, self._pinned, etc. unchanged; they
    # now flow through these properties into the store.

    @property
    def _formulae(self):
        return self._store.get_formulae()

    @_formulae.setter
    def _formulae(self, value):
        self._store.set_formulae(value)

    @property
    def _casks(self):
        return self._store.get_casks()

    @_casks.setter
    def _casks(self, value):
        self._store.set_casks(value)

    @property
    def _installed_formulae(self):
        return self._store.get_installed_formulae()

    @_installed_formulae.setter
    def _installed_formulae(self, value):
        self._store.set_installed(value, self._store.get_installed_casks())

    @property
    def _installed_casks(self):
        return self._store.get_installed_casks()

    @_installed_casks.setter
    def _installed_casks(self, value):
        self._store.set_installed(self._store.get_installed_formulae(), value)

    @property
    def _pinned(self):
        return self._store.get_pinned()

    @_pinned.setter
    def _pinned(self, value):
        self._store.set_pinned(value)

    @property
    def _outdated_formulae(self):
        return self._store.get_outdated_formulae()

    @_outdated_formulae.setter
    def _outdated_formulae(self, value):
        self._store.set_outdated(value, self._store.get_outdated_casks())

    @property
    def _outdated_casks(self):
        return self._store.get_outdated_casks()

    @_outdated_casks.setter
    def _outdated_casks(self, value):
        self._store.set_outdated(self._store.get_outdated_formulae(), value)

    @property
    def _tap_packages(self):
        return self._store.get_tap_packages()

    @_tap_packages.setter
    def _tap_packages(self, value):
        self._store.set_tap_packages(value)

    @property
    def _tap_list(self):
        return self._store.get_tap_list()

    @_tap_list.setter
    def _tap_list(self, value):
        self._store.set_tap_list(value)

    @property
    def _pinned_lock(self):
        return self._store.pinned_lock

    @property
    def _outdated_lock(self):
        return self._store.outdated_lock
