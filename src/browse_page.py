# browse_page.py - Browse / discover page
# SPDX-License-Identifier: GPL-3.0-or-later

import sys

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk, GObject
from .backend import BrewBackend
from .package_tile import TavernPackageTile, clear_flow
from .catalog_policy import DEFAULT_CURATION, curation_section, curated_packages
from .logging_util import get_logger
from .loading_page import add_loading_spinner

_log = get_logger('browse_page')


# Well-known popular formulae to feature
POPULAR_FORMULAE = [
    'git', 'wget', 'curl', 'node', 'python@3.12', 'ffmpeg', 'htop',
    'vim', 'neovim', 'tmux', 'ripgrep', 'fzf', 'jq', 'bat', 'eza',
    'imagemagick', 'yt-dlp', 'gh', 'go', 'rust', 'php',
]

# Well-known popular casks to feature
POPULAR_CASKS = [
    'firefox', 'google-chrome', 'visual-studio-code', 'vlc', 'iterm2',
    'slack', 'zoom', 'spotify', 'discord', 'rectangle', 'obsidian',
    'warp', 'tableplus', 'postman', 'docker', 'alfred',
]


@Gtk.Template(resource_path='/org.tunaos.tavern/browse-page.ui')
class TavernBrowsePage(Adw.Bin):
    __gtype_name__ = 'TavernBrowsePage'

    __gsignals__ = {
        'package-activated': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'install-requested': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'remove-requested':  (GObject.SignalFlags.RUN_LAST, None, (object,)),
    }

    browse_stack = Gtk.Template.Child()
    popular_flow = Gtk.Template.Child()
    casks_flow = Gtk.Template.Child()
    recent_flow = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        add_loading_spinner(self.browse_stack.get_child_by_name('loading'))
        self._backend = None
        self._curation = DEFAULT_CURATION
        self._formulae = []
        self._casks = []

    def set_backend(self, backend):
        self._backend = backend
        if hasattr(backend, 'get_curation_async'):
            backend.get_curation_async(self._on_curation_loaded)

    def _on_curation_loaded(self, curation):
        self._curation = curation
        if self._formulae:
            self.populate_formulae(self._formulae)
        if self._casks:
            self.populate_casks(self._casks)

    def set_loading(self):
        self.browse_stack.set_visible_child_name('loading')

    def populate_formulae(self, packages):
        _log.debug('populate_formulae: %d packages', len(packages))
        self._formulae = packages
        section = curation_section(
            self._curation, 'popular-formulae', platform=sys.platform)
        preferred = section['packages'] if section else POPULAR_FORMULAE
        self._fill_flow(self.popular_flow, packages, preferred)
        self._fill_recent(packages)
        self._maybe_show_content()

    def populate_casks(self, packages):
        _log.debug('populate_casks: %d packages', len(packages))
        self._casks = packages
        section = curation_section(
            self._curation, 'popular-casks', platform=sys.platform)
        preferred = section['packages'] if section else POPULAR_CASKS
        self._fill_flow(self.casks_flow, packages, preferred)
        self._maybe_show_content()

    def _load_tile_icon(self, tile, package):
        """Ask the backend to fetch an icon and push it into the tile when ready."""
        if not self._backend:
            return
        def on_icon_fetched(pkg, pixbuf):
            if pixbuf:
                tile.set_icon_pixbuf(pixbuf)
        self._backend.fetch_icon_async(package, on_icon_fetched)

    def _fill_flow(self, flowbox, packages, preferred_names):
        clear_flow(flowbox)

        # Build name->pkg map
        name_map = {p.name: p for p in packages}

        shown = []
        # First add preferred names in order
        for name in preferred_names:
            if name in name_map:
                shown.append(name_map[name])

        # Fill remaining slots by real install analytics when available
        # (backend re-emits formulae-loaded once analytics are patched in);
        # fall back to short names as a lightweight popularity proxy.
        shown_names = {s.name for s in shown}
        remaining = [p for p in packages if p.name not in shown_names]
        if any(p.installs_30d for p in remaining[:200]):
            remaining.sort(key=lambda p: (-(p.installs_30d or 0), len(p.name)))
        else:
            remaining.sort(key=lambda p: len(p.name))
        shown.extend(remaining[: 24 - len(shown)])

        for pkg in shown:
            tile = TavernPackageTile(package=pkg)
            tile.connect('activated', self._on_tile_clicked)
            tile.connect('install-requested', self._on_tile_install_requested)
            tile.connect('remove-requested', self._on_tile_remove_requested)
            self._load_tile_icon(tile, pkg)
            flowbox.append(tile)

    def _fill_recent(self, packages):
        clear_flow(self.recent_flow)
        section = curation_section(
            self._curation, 'tunaos-picks', platform=sys.platform)
        selected = curated_packages(packages, section['packages'], limit=12) if section else []
        if len(selected) < 12:
            selected_names = {package.name for package in selected}
            fallback = [package for package in packages if package.name not in selected_names]
            fallback.sort(key=lambda package: (
                -(package.installs_30d or 0), package.name.casefold()))
            selected.extend(fallback[:12 - len(selected)])
        
        for pkg in selected:
            tile = TavernPackageTile(package=pkg)
            tile.connect('activated', self._on_tile_clicked)
            tile.connect('install-requested', self._on_tile_install_requested)
            tile.connect('remove-requested', self._on_tile_remove_requested)
            self._load_tile_icon(tile, pkg)
            self.recent_flow.append(tile)


    def _maybe_show_content(self):
        # Show content only when at least one section has tiles
        if self.popular_flow.get_first_child() or self.casks_flow.get_first_child():
            self.browse_stack.set_visible_child_name('content')

    def _on_tile_clicked(self, tile):
        pkg = tile.get_package()
        if pkg:
            self.emit('package-activated', pkg)

    def _on_tile_install_requested(self, tile):
        pkg = tile.get_package()
        if pkg:
            self.emit('install-requested', pkg)

    def _on_tile_remove_requested(self, tile):
        pkg = tile.get_package()
        if pkg:
            self.emit('remove-requested', pkg)
