# test_search_page.py
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest
from gi.repository import Adw, Gtk, GLib
from tavern.search_page import TavernSearchPage
from tavern.backend import Package, BrewBackend
from tavern.package_tile import TavernPackageTile


def test_result_filters_button_has_visible_label():
    page = TavernSearchPage()

    content = page._result_filters.get_child()
    assert isinstance(content, Adw.ButtonContent)
    assert content.get_icon_name() == 'view-filter-symbolic'
    assert content.get_label() == 'Filters'
    assert page._result_filters.has_css_class('flat')
    assert page._result_filters.get_tooltip_text() == 'Filter results'


def test_search_box_is_a_labelled_search_entry():
    page = TavernSearchPage()

    assert isinstance(page.search_entry, Gtk.SearchEntry)
    assert page.search_entry.get_accessible_role() == Gtk.AccessibleRole.SEARCH_BOX
    assert Gtk.test_accessible_has_property(
        page.search_entry, Gtk.AccessibleProperty.LABEL)


def test_tap_filter_has_an_accessible_name():
    page = TavernSearchPage()

    assert Gtk.test_accessible_has_property(
        page._tap_filter, Gtk.AccessibleProperty.LABEL)


def test_search_page_workflows(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    backend = BrewBackend()
    
    # Mock backend methods
    pkg_rg = Package({'name': 'ripgrep', 'desc': 'rg'}, 'formula')
    pkg_fox = Package({'token': 'firefox', 'name': ['Firefox']}, 'cask')
    
    def mock_search(query, pkg_type=None):
        if query == 'empty':
            return []
        if pkg_type == 'formula':
            return [pkg_rg]
        if pkg_type == 'cask':
            return [pkg_fox]
        return [pkg_rg, pkg_fox]
        
    monkeypatch.setattr(backend, 'search', mock_search)
    # Deliver async searches synchronously in tests
    monkeypatch.setattr(backend, 'search_async',
                        lambda q, t, cb: cb(q, mock_search(q, t)))
    
    # Simulate a valid mock pixbuf to cover tile.set_icon_pixbuf callback
    mock_pixbuf = object()
    monkeypatch.setattr(backend, 'fetch_icon_async', lambda pkg, cb: cb(pkg, mock_pixbuf))
    
    page = TavernSearchPage()
    
    # Test line 86 early-return without backend in _do_search
    page._do_search('rip')
    
    # Test line 77 early-return without backend in _load_tile_icon
    page._load_tile_icon(TavernPackageTile(pkg_rg), pkg_rg)
    
    page.set_backend(backend)
    
    # Test setting packages runs search if query exists
    page.search_entry.set_text('rip')
    page.set_packages([], [])
    
    # The built-in clear icon empties the entry
    page.search_entry.set_text('')
    assert page.search_stack.get_visible_child_name() == 'empty'
    
    # Test typing query triggers debounce timeout
    page.search_entry.set_text('rip')
    assert page._search_timeout is not None
    
    # Cancel previous timeout to prevent execution of standard source
    if page._search_timeout:
        GLib.source_remove(page._search_timeout)
        page._search_timeout = None
        
    # Trigger callback manually to cover _search_timeout_cb
    assert page._search_timeout_cb('rip') is False
    
    # Verify results
    assert page.search_stack.get_visible_child_name() == 'results'
    tiles = []
    child = page.results_flow.get_first_child()
    while child is not None:
        tiles.append(child)
        child = child.get_next_sibling()
    assert len(tiles) == 2
    
    # Test empty query path in _on_search_changed
    page.search_entry.set_text('')
    assert page.search_stack.get_visible_child_name() == 'empty'
    
    # Test search with no results (entry text must match — late results
    # for changed text are deliberately dropped)
    page.search_entry.set_text('empty')
    if page._search_timeout:
        GLib.source_remove(page._search_timeout)
        page._search_timeout = None
    page._do_search('empty')
    assert page.search_stack.get_visible_child_name() == 'no-results'
    
    # Test filters
    # Set text so filter trigger does search
    page.search_entry.set_text('rip')
    
    # Toggle to Formula
    monkeypatch.setattr(page.filter_formula, 'get_active', lambda: True)
    page._on_filter_changed(page.filter_formula)
    assert page._current_filter == 'formula'
    
    # Toggle to Cask
    monkeypatch.setattr(page.filter_cask, 'get_active', lambda: True)
    page._on_filter_changed(page.filter_cask)
    assert page._current_filter == 'cask'
    
    # Toggle to All
    monkeypatch.setattr(page.filter_all, 'get_active', lambda: True)
    page._on_filter_changed(page.filter_all)
    assert page._current_filter is None
    
    # Inactive button trigger path
    monkeypatch.setattr(page.filter_formula, 'get_active', lambda: False)
    page._on_filter_changed(page.filter_formula) # Should do nothing
    
    # Test tile event signals
    activated_pkgs = []
    install_reqs = []
    remove_reqs = []
    
    page.connect('package-activated', lambda page, pkg: activated_pkgs.append(pkg))
    page.connect('install-requested', lambda page, pkg: install_reqs.append(pkg))
    page.connect('remove-requested',  lambda page, pkg: remove_reqs.append(pkg))
    
    # Populate once more to get fresh tiles
    page._do_search('rip')
    target_tile = page.results_flow.get_first_child().get_child()

    # Enter activates the first useful result for keyboard-only navigation.
    page.search_entry.emit('activate')
    assert len(activated_pkgs) == 1
    
    page._on_tile_clicked(target_tile)
    assert len(activated_pkgs) == 2
    
    page._on_tile_install_requested(target_tile)
    assert len(install_reqs) == 1
    
    page._on_tile_remove_requested(target_tile)
    assert len(remove_reqs) == 1

    page._pinned_only.set_active(True)
    assert page._active_result_filter_count() == 1
    page._on_reset_filters(None)
    assert page._active_result_filter_count() == 0


def test_clearing_the_entry_hides_the_spinner_of_a_search_in_flight():
    page = TavernSearchPage()
    pending = []

    class Backend:
        def search_async(self, query, pkg_type, callback):
            pending.append((query, callback))

        def get_pinned(self):
            return set()

    page.set_backend(Backend())
    page.search_entry.set_text('rip')
    GLib.source_remove(page._search_timeout)
    page._search_timeout_cb('rip')
    assert page.search_spinner.get_visible()

    page.search_entry.set_text('')
    assert not page.search_spinner.get_visible()

    # The late result must not bring back the spinner or the results.
    query, deliver = pending.pop()
    deliver(query, [])
    assert not page.search_spinner.get_visible()
    assert page.search_stack.get_visible_child_name() == 'empty'


def test_search_results_keep_relevance_order(monkeypatch):
    page = TavernSearchPage()
    page.search_entry.set_text('git')
    early = [Package({'name': f'a{i:03}', 'desc': 'git helper'}, 'formula') for i in range(130)]
    exact = Package({'name': 'git', 'desc': 'vcs'}, 'formula')
    page._on_search_results('git', [exact] + early)
    first = page.results_flow.get_first_child().get_child()
    assert first._package.name == 'git'
    n, c = 0, page.results_flow.get_first_child()
    while c:
        n += 1
        c = c.get_next_sibling()
    assert n == 120
