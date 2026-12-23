# installed_page.py - Installed packages page
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk, GObject, Pango
from .catalog_policy import CatalogFilters, filter_packages, sort_packages
from .package_tile import TavernPackageTile, clear_flow
from .loading_page import show_spinner
from .logging_util import get_logger

_log = get_logger('installed_page')
_ = gettext.gettext


def _ellipsized_dropdown_factory():
    factory = Gtk.SignalListItemFactory()

    def setup(_factory, list_item):
        list_item.set_child(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END))

    def bind(_factory, list_item):
        label = list_item.get_child()
        label.set_text(list_item.get_item().get_string())

    factory.connect('setup', setup)
    factory.connect('bind', bind)
    return factory


@Gtk.Template(resource_path='/org.tunaos.tavern/installed-page.ui')
class TavernInstalledPage(Adw.Bin):
    __gtype_name__ = 'TavernInstalledPage'

    __gsignals__ = {
        'package-activated': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'install-requested': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'remove-requested':  (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'update-requested':  (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'outdated-count-changed': (GObject.SignalFlags.RUN_LAST, None, (int,)),
    }

    installed_stack = Gtk.Template.Child()
    loading_page = Gtk.Template.Child()
    installed_toolbar = Gtk.Template.Child()
    search_entry = Gtk.Template.Child()
    no_results_label = Gtk.Template.Child()
    empty_status_page = Gtk.Template.Child()
    installed_flow = Gtk.Template.Child()
    updates_section = Gtk.Template.Child()
    updates_flow = Gtk.Template.Child()
    updates_count_label = Gtk.Template.Child()
    update_all_button = Gtk.Template.Child()
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        show_spinner(self.loading_page)
        self._backend = None
        self._task_manager = None
        self._outdated_data = {}
        self._sort_mode = 'name'

        self._type_filter = Gtk.DropDown.new_from_strings([_('All types'), _('Formulae'), _('Casks')])
        self._type_filter.set_tooltip_text(_('Filter by package type'))
        self._type_filter.set_factory(_ellipsized_dropdown_factory())
        self._type_filter.set_hexpand(True)
        self._sort = Gtk.DropDown.new_from_strings(
            [_('Name'), _('Updates first'), _('Type'), _('Tap'), _('Security advisories')])
        self._sort.set_tooltip_text(_('Sort installed packages'))
        self._sort.set_factory(_ellipsized_dropdown_factory())
        self._sort.set_hexpand(True)
        self._filter_button = Gtk.MenuButton(tooltip_text=_('More filters'))
        self._filter_button.set_child(Adw.ButtonContent(
            icon_name='view-filter-symbolic', label=_('Filters'), can_shrink=True))
        self._filter_button.add_css_class('flat')
        self._filter_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Filters')])
        popover = Gtk.Popover()
        filters_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=8,
            margin_top=12, margin_bottom=12, margin_start=12, margin_end=12,
        )
        self._outdated_only = Gtk.CheckButton(label=_('Updates only'))
        self._pinned_only = Gtk.CheckButton(label=_('Pinned only'))
        self._vulnerable_only = Gtk.CheckButton(label=_('Security advisories'))
        for control in (self._outdated_only, self._pinned_only, self._vulnerable_only):
            control.connect('toggled', self._on_catalog_controls_changed)
            filters_box.append(control)
        popover.set_child(filters_box)
        self._filter_button.set_popover(popover)
        controls_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        controls_box.append(self._type_filter)
        controls_box.append(self._sort)
        controls_box.append(self._filter_button)
        self.installed_toolbar.append(controls_box)

        self.update_all_button.connect('clicked', self._on_update_all_clicked)
        self.search_entry.connect('search-changed', self._on_catalog_controls_changed)
        self._type_filter.connect('notify::selected', self._on_catalog_controls_changed)
        self._sort.connect('notify::selected', self._on_catalog_controls_changed)

    def set_backend_and_manager(self, backend, task_manager):
        self._backend = backend
        self._task_manager = task_manager
        backend.connect('formulae-loaded', self._on_packages_loaded)
        backend.connect('casks-loaded', self._on_packages_loaded)
        backend.connect('outdated-changed', self._on_outdated_changed)

    def _on_outdated_changed(self, backend, outdated_data):
        self._outdated_data = dict(outdated_data) if outdated_data else {}
        count = len(outdated_data) if outdated_data else 0
        self.updates_section.set_visible(count > 0)
        if count == 1:
            self.updates_count_label.set_text('1 update available')
        else:
            self.updates_count_label.set_text(f'{count} updates available')
        self.update_all_button.set_sensitive(count > 0)
        self.emit('outdated-count-changed', count)
        self.refresh(backend)

    def _on_packages_loaded(self, backend, packages):
        self.refresh(backend)

    def _load_tile_icon(self, tile, package):
        if not self._backend:
            return
        def on_icon_fetched(pkg, pixbuf):
            if pixbuf:
                tile.set_icon_pixbuf(pixbuf)
        self._backend.fetch_icon_async(package, on_icon_fetched)

    def _is_outdated(self, pkg):
        if not self._outdated_data:
            return False
        return pkg.name in self._outdated_data or pkg.full_name in self._outdated_data

    def _append_tile(self, flow, pkg, outdated=False):
        tile = TavernPackageTile(package=pkg)
        tile.set_outdated(outdated)
        tile.connect('activated', self._on_tile_clicked)
        tile.connect('install-requested', self._on_tile_install_requested)
        tile.connect('remove-requested', self._on_tile_remove_requested)
        tile.connect('update-requested', self._on_tile_update_requested)
        self._load_tile_icon(tile, pkg)
        flow.append(tile)

    def refresh(self, backend=None):
        if backend:
            self._backend = backend
        if not self._backend:
            return

        installed = self._backend.get_installed_packages()
        _log.debug('Refreshing installed page: %d packages', len(installed))

        clear_flow(self.updates_flow)
        clear_flow(self.installed_flow)

        if not installed:
            from .brew_env import is_brew_available
            if hasattr(self, 'empty_status_page') and self.empty_status_page is not None:
                if not is_brew_available():
                    self.empty_status_page.set_title(_("Homebrew Not Found"))
                    self.empty_status_page.set_description(_("Homebrew is required to install and manage packages."))
                else:
                    self.empty_status_page.set_title(_("Nothing Installed"))
                    self.empty_status_page.set_description(_("Packages you install will appear here"))
            self.installed_stack.set_visible_child_name('empty')
            return

        types = (frozenset(), frozenset({'formula'}), frozenset({'cask'}))
        selected_type = min(self._type_filter.get_selected(), len(types) - 1)
        outdated_names = set(self._outdated_data)
        pinned_names = self._backend.get_pinned()
        filters = CatalogFilters(
            query=self.search_entry.get_text(),
            package_types=types[selected_type],
            installed_only=True,
            outdated_only=self._outdated_only.get_active(),
            pinned_only=self._pinned_only.get_active(),
            vulnerable_only=self._vulnerable_only.get_active(),
        )
        installed = filter_packages(
            installed, filters, outdated=outdated_names, pinned=pinned_names)
        sort_modes = ('name', 'updates', 'type', 'tap', 'security')
        sort_mode = sort_modes[min(self._sort.get_selected(), len(sort_modes) - 1)]
        installed = sort_packages(
            installed, sort_mode, outdated=outdated_names, pinned=pinned_names)

        updates = [pkg for pkg in installed if self._is_outdated(pkg)]
        normal = [pkg for pkg in installed if not self._is_outdated(pkg)]

        self.updates_flow.set_max_children_per_line(min(3, max(1, len(updates))))
        self.installed_flow.set_max_children_per_line(min(3, max(1, len(normal))))

        for pkg in updates:
            self._append_tile(self.updates_flow, pkg, outdated=True)
        for pkg in normal:
            self._append_tile(self.installed_flow, pkg, outdated=False)

        self.updates_section.set_visible(bool(updates))
        if len(updates) == 1:
            self.updates_count_label.set_text('1 update available')
        elif updates:
            self.updates_count_label.set_text(f'{len(updates)} updates available')
        else:
            self.updates_count_label.set_text('No updates available')
        self.update_all_button.set_sensitive(bool(updates))

        self.no_results_label.set_visible(not installed)
        self.installed_stack.set_visible_child_name('content')

    def _on_catalog_controls_changed(self, *_args):
        self.refresh()

    def _on_update_all_clicked(self, button):
        if not self._task_manager:
            return

        updates = [pkg for pkg in self._backend.get_installed_packages() if self._is_outdated(pkg)]
        _log.info('Update All clicked: %d packages', len(updates))
        self._task_manager.upgrade_many(updates)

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

    def _on_tile_update_requested(self, tile):
        pkg = tile.get_package()
        if pkg:
            self.emit('update-requested', pkg)
