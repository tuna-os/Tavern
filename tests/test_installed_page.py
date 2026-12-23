# test_installed_page.py
# SPDX-License-Identifier: GPL-3.0-or-later

import time

import pytest
from gi.repository import Adw, Gtk, GLib
from tavern.brewfile_page import TavernBrewfilePage
from tavern.installed_page import TavernInstalledPage
from tavern.backend import Package, BrewBackend
from tavern.task_manager import TaskManager
from tavern.package_tile import TavernPackageTile


def test_filter_button_has_visible_label():
    page = TavernInstalledPage()

    content = page._filter_button.get_child()
    assert isinstance(content, Adw.ButtonContent)
    assert content.get_icon_name() == 'view-filter-symbolic'
    assert content.get_label() == 'Filters'
    assert page._filter_button.has_css_class('flat')
    assert page._filter_button.get_tooltip_text() == 'More filters'


def test_installed_search_has_an_accessible_name():
    page = TavernInstalledPage()

    assert Gtk.test_accessible_has_property(
        page.search_entry, Gtk.AccessibleProperty.LABEL)


def test_installed_toolbar_stacks_controls_at_narrow_width():
    page = TavernInstalledPage()
    window = Gtk.Window()
    window.set_default_size(360, 500)
    window.set_child(page)

    try:
        window.present()
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 2
        while page.get_width() == 0 and time.monotonic() < deadline:
            if context.pending():
                context.iteration(False)
            else:
                time.sleep(0.01)

        assert window.get_width() == 360
        assert page.installed_toolbar.get_orientation() == Gtk.Orientation.VERTICAL

        assert page.installed_toolbar.get_first_child() is page.search_entry

        controls_row = page.search_entry.get_next_sibling()
        assert isinstance(controls_row, Gtk.Box)
        assert controls_row.get_orientation() == Gtk.Orientation.HORIZONTAL

        minimum_width = controls_row.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        assert minimum_width <= 344
    finally:
        window.destroy()


def _page_with_installed_packages(tmp_path, monkeypatch, count):
    """Return an Installed page with ``count`` updates and ``count`` current packages."""
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    backend = BrewBackend()
    monkeypatch.setattr(backend, 'fetch_icon_async', lambda package, callback: None)

    page = TavernInstalledPage()
    page.set_backend_and_manager(backend, TaskManager(backend))

    names = [f'{kind}-{i}' for kind in ('current', 'outdated') for i in range(count)]
    backend._formulae = [
        Package({'name': name}, 'formula', installed_set=set(names))
        for name in names]
    page._on_outdated_changed(backend, {
        name: {'pkg_type': 'formula', 'installed': '1.0', 'latest': '2.0'}
        for name in names if name.startswith('outdated')})
    page.refresh(backend)
    return page


def _first_row_widths(page, flow, width):
    """Lay out ``page`` at ``width`` and return the tile widths in the first row of ``flow``."""
    # GTK limits a window to the screen, and xvfb screens can be 640px wide.
    # Scrolling lets the page keep its full width on any screen.
    page.set_size_request(width, 500)
    window = Gtk.Window()
    window.set_child(Gtk.ScrolledWindow(child=page))

    try:
        window.present()
        context = GLib.MainContext.default()
        deadline = time.monotonic() + 2
        while (flow.get_child_at_index(0).get_width() == 0
               and time.monotonic() < deadline):
            if context.pending():
                context.iteration(False)
            else:
                time.sleep(0.01)

        assert page.get_width() == width

        widths = []
        first_y = None
        child = flow.get_first_child()
        while child is not None:
            ok, bounds = child.compute_bounds(flow)
            assert ok
            if first_y is None:
                first_y = bounds.get_y()
            if bounds.get_y() == first_y:
                widths.append(child.get_width())
            child = child.get_next_sibling()
        return widths
    finally:
        window.destroy()


@pytest.mark.parametrize('count, columns', [(1, 1), (2, 2), (4, 3)])
def test_installed_columns_follow_package_count_up_to_three(
        tmp_path, monkeypatch, count, columns):
    page = _page_with_installed_packages(tmp_path, monkeypatch, count)

    for flow in (page.updates_flow, page.installed_flow):
        assert flow.get_child_at_index(count - 1) is not None
        assert flow.get_child_at_index(count) is None
        assert flow.get_max_children_per_line() == columns


@pytest.mark.parametrize('flow_name', ['updates_flow', 'installed_flow'])
@pytest.mark.parametrize('width, columns', [(800, 2), (1200, 3)])
def test_installed_tiles_are_laid_out_like_brewfile_tiles(
        tmp_path, monkeypatch, width, columns, flow_name):
    brewfile = TavernBrewfilePage()
    for i in range(4):
        brewfile.formulae_flow.append(
            TavernPackageTile(Package({'name': f'formula-{i}'}, 'formula')))
    brewfile.formulae_section.set_visible(True)
    brewfile.brewfile_stack.set_visible_child_name('content')

    installed = _page_with_installed_packages(tmp_path, monkeypatch, 4)

    # The page clamps decide how many tiles fit, not only the flow's maximum.
    installed_row = _first_row_widths(installed, getattr(installed, flow_name), width)
    assert len(installed_row) == columns
    assert installed_row == _first_row_widths(brewfile, brewfile.formulae_flow, width)


def test_installed_page_refresh_and_actions(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    backend = BrewBackend()
    task_manager = TaskManager(backend)
    queued_updates = []
    monkeypatch.setattr(task_manager, 'upgrade_many', lambda pkgs: queued_updates.extend(pkgs))
    
    # Mock fetch_icon_async
    mock_pixbuf = object()
    monkeypatch.setattr(backend, 'fetch_icon_async', lambda package, callback: callback(package, mock_pixbuf))
    
    page = TavernInstalledPage()
    
    # Test refresh with no backend
    page.refresh(None)
    
    # Cover line 62: _load_tile_icon without backend
    pkg_rg = Package({'name': 'ripgrep', 'desc': 'rg'}, 'formula', installed_set={'ripgrep'})
    tile_test = TavernPackageTile(pkg_rg)
    page._load_tile_icon(tile_test, pkg_rg)
    
    page.set_backend_and_manager(backend, task_manager)
    
    # Test _on_outdated_changed
    page.connect('outdated-count-changed', lambda page, count: setattr(page, '_outdated_count', count))
    
    # Test refresh with no installed packages
    page.refresh(backend)
    assert page.installed_stack.get_visible_child_name() == 'empty'
    
    # Pre-populate installed packages in backend
    pkg_fox = Package({'token': 'firefox', 'name': ['Firefox']}, 'cask', installed_set={'firefox'})
    backend._formulae = [pkg_rg]
    backend._casks = [pkg_fox]

    # Mark one package as outdated
    page._on_outdated_changed(backend, {'ripgrep': {'pkg_type': 'formula', 'installed': '13.0.0', 'latest': '14.1.1'}})
    assert getattr(page, '_outdated_count', None) == 1
    if page.updates_section:
        assert page.updates_section.get_visible() is True
    if page.updates_count_label:
        assert page.updates_count_label.get_text() == '1 update available'
    
    # Test refresh with installed packages
    page.refresh(backend)
    assert page.installed_stack.get_visible_child_name() == 'content'
    
    # Verify installed flow has at least one package
    installed_rows = []
    child = page.installed_flow.get_first_child()
    while child is not None:
        installed_rows.append(child)
        child = child.get_next_sibling()
    assert len(installed_rows) >= 1

    if page.updates_flow:
        # New template path: outdated package appears in updates sub-list.
        updates_rows = []
        child = page.updates_flow.get_first_child()
        while child is not None:
            updates_rows.append(child)
            child = child.get_next_sibling()
        assert len(updates_rows) == 1
        assert len(installed_rows) == 1
    
    # Test double refresh to trigger clearing flow
    page.refresh(backend)
    
    # Test tile event signals
    activated_pkgs = []
    install_reqs = []
    remove_reqs = []
    
    page.connect('package-activated', lambda page, pkg: activated_pkgs.append(pkg))
    page.connect('install-requested', lambda page, pkg: install_reqs.append(pkg))
    page.connect('remove-requested',  lambda page, pkg: remove_reqs.append(pkg))
    
    if page.updates_flow and page.updates_flow.get_first_child():
        target_tile = page.updates_flow.get_first_child().get_child()
    else:
        target_tile = page.installed_flow.get_first_child().get_child()
    assert isinstance(target_tile, TavernPackageTile)
    
    # Trigger clicked/activated
    page._on_tile_clicked(target_tile)
    assert len(activated_pkgs) == 1
    assert activated_pkgs[0] == pkg_rg
    
    # Trigger install requested
    page._on_tile_install_requested(target_tile)
    assert len(install_reqs) == 1
    assert install_reqs[0] == pkg_rg
    
    # Trigger remove requested
    page._on_tile_remove_requested(target_tile)
    assert len(remove_reqs) == 1
    assert remove_reqs[0] == pkg_rg
    
    # Test Update All uses outdated installed packages only
    page._on_update_all_clicked(None)
    assert len(queued_updates) == 1
    assert queued_updates[0] == pkg_rg
    
    # Test _on_packages_loaded callback
    backend.emit('formulae-loaded', [])
