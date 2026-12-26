# test_narrow_layout.py - Page layouts at the 360px minimum window width (#439)
# SPDX-License-Identifier: GPL-3.0-or-later

import time
from contextlib import contextmanager

import pytest
from gi.repository import Adw, Gdk, GLib, Gtk

from tavern.application import TavernApplication
from tavern.backend import BrewBackend, Package
from tavern.brewfile_page import TavernBrewfilePage
from tavern.installed_page import TavernInstalledPage
from tavern.package_details import TavernPackageDetails
from tavern.package_tile import TavernPackageTile
from tavern.tap_page import TavernTapPage
from tavern.window import TavernWindow

NARROW = 360
WIDE = 1000


def _iterate_until(condition, seconds=3):
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        if context.pending():
            context.iteration(False)
        else:
            time.sleep(0.01)
    return condition()


def _by_id(root, buildable_id):
    """Find a widget of a compiled template by its id."""
    stack = [root]
    while stack:
        widget = stack.pop()
        if Gtk.Buildable.get_buildable_id(widget) == buildable_id:
            return widget
        child = widget.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    raise LookupError(buildable_id)


@pytest.fixture(autouse=True)
def _app_stylesheet():
    """Measure with the stylesheet that the app loads."""
    display = Gdk.Display.get_default()
    provider = Gtk.CssProvider()
    provider.load_from_resource('/org.tunaos.tavern/style.css')
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    yield
    Gtk.StyleContext.remove_provider_for_display(display, provider)


@contextmanager
def _laid_out(page, width):
    """Give ``page`` exactly ``width``, as the window does, and yield its host.

    The host does not grow with its content, so content that needs more room
    is cut off, as in the app. It scrolls because xvfb screens can be narrow.
    """
    host = Adw.BreakpointBin(child=page, halign=Gtk.Align.START)
    host.set_size_request(width, 600)
    window = Gtk.Window(child=Gtk.ScrolledWindow(child=host))
    window.present()
    try:
        assert _iterate_until(lambda: page.get_width() > 0)
        # Breakpoints apply in the frame after the first allocation.
        _iterate_until(lambda: False, seconds=0.3)
        assert host.get_width() == width
        yield host
    finally:
        window.destroy()


def _span(widget, host):
    ok, bounds = widget.compute_bounds(host)
    assert ok
    return bounds.get_x(), bounds.get_x() + bounds.get_width()


def _add_tiles(flow, count=3):
    for i in range(count):
        flow.append(TavernPackageTile(Package(
            {'name': f'a-long-package-name-{i}',
             'desc': 'A description that needs more than one line'}, 'formula')))


def _assert_tiles_fit(flow, host):
    assert flow.get_child_at_index(0) is not None
    child = flow.get_first_child()
    while child is not None:
        left, right = _span(child, host)
        assert child.get_width() > 0
        assert left >= 0
        assert right <= host.get_width()
        child = child.get_next_sibling()


def _details_page():
    page = TavernPackageDetails()
    for flow, section in ((page.variants_flow, page.variants_bin),
                          (page.related_flow, page.related_bin)):
        _add_tiles(flow)
        section.set_visible(True)
    page.detail_name.set_label('a-long-package-name')
    for button in (page.remove_button, page.update_button,
                   _by_id(page, 'pin_button')):
        button.set_visible(True)
    page.install_button.set_visible(False)
    page.details_stack.set_visible_child_name('content')
    return page


def test_hidden_progress_bar_does_not_widen_a_tile():
    tile = TavernPackageTile(Package({'name': 'git'}, 'formula'))
    # Adwaita gives a horizontal progress bar at least 150px.
    assert tile.task_progress_bar.measure(Gtk.Orientation.HORIZONTAL, -1)[0] < 100


def test_details_tiles_and_header_fit_at_360px():
    page = _details_page()
    with _laid_out(page, NARROW) as host:
        _assert_tiles_fit(page.variants_flow, host)
        _assert_tiles_fit(page.related_flow, host)

        header = _by_id(page, 'header_box')
        assert header.get_orientation() == Gtk.Orientation.VERTICAL
        assert _span(header, host)[1] <= NARROW
        assert _span(_by_id(page, 'pin_button'), host)[1] <= NARROW


def test_details_header_is_horizontal_at_default_width():
    page = _details_page()
    with _laid_out(page, WIDE):
        header = _by_id(page, 'header_box')
        assert header.get_orientation() == Gtk.Orientation.HORIZONTAL


def test_brewfile_tiles_fit_in_one_column_at_360px():
    page = TavernBrewfilePage()
    _add_tiles(page.formulae_flow)
    page.formulae_section.set_visible(True)
    page.brewfile_stack.set_visible_child_name('content')
    with _laid_out(page, NARROW) as host:
        _assert_tiles_fit(page.formulae_flow, host)
        tops = [page.formulae_flow.get_child_at_index(i).compute_bounds(host)[1].get_y()
                for i in range(3)]
        assert len(set(tops)) == 3


@pytest.mark.parametrize('width', [NARROW, 1600])
def test_installed_toolbar_lines_up_with_the_list(width):
    page = TavernInstalledPage()
    page.installed_stack.set_visible_child_name('content')
    with _laid_out(page, width) as host:
        assert _span(page.installed_toolbar, host) == _span(page.installed_flow, host)


def _tap_page(taps=('user/first', 'user/second')):
    page = TavernTapPage()
    page._on_taps_loaded(None, {name: [] for name in taps})
    return page


def test_narrow_tap_page_opens_the_tap_list_from_a_button():
    page = _tap_page()
    split = _by_id(page, 'tap_split_view')
    button = _by_id(page, 'show_taps_button')
    with _laid_out(page, NARROW) as host:
        assert split.get_collapsed()
        assert not split.get_show_sidebar()
        assert button.get_mapped()
        assert _span(button, host)[1] <= NARROW

        button.set_active(True)
        assert split.get_show_sidebar()
        assert _iterate_until(page.tap_list.get_mapped)

        # Moving the selection, as the arrow keys do, keeps the list open.
        row = page.tap_list.get_row_at_index(1)
        page.tap_list.select_row(row)
        assert split.get_show_sidebar()

        # A click or Enter on a row chooses it and returns to the packages.
        assert row.get_activatable()
        page.tap_list.emit('row-activated', row)
        assert page._selected_tap == 'user/second'
        assert page.tap_name_label.get_label() == 'user/second'
        assert not split.get_show_sidebar()
        assert not button.get_active()


def test_wide_tap_page_keeps_the_sidebar_beside_the_packages():
    page = _tap_page()
    split = _by_id(page, 'tap_split_view')
    button = _by_id(page, 'show_taps_button')
    with _laid_out(page, WIDE):
        assert not split.get_collapsed()
        assert split.get_show_sidebar()
        assert not button.get_mapped()

        page.tap_list.emit('row-activated', page.tap_list.get_row_at_index(1))
        assert split.get_show_sidebar()


@pytest.mark.skipif(not hasattr(Adw, 'Spinner'),
                    reason='needs libadwaita >= 1.6 for Adw.Spinner')
def test_main_window_header_fits_at_360px(monkeypatch):
    # A real load downloads the catalogs in a thread that outlives this test.
    monkeypatch.setattr(BrewBackend, 'load_all_async', lambda self: None)
    app = TavernApplication(
        version='1.0.0', application_id='org.tunaos.tavern.TestNarrowHeader')
    app.register(None)
    win = TavernWindow(application=app)
    try:
        win.set_default_size(NARROW, 700)
        win.present()
        stack = _by_id(win, 'view_switcher_stack')
        assert _iterate_until(lambda: stack.get_visible_child_name() == 'title')
        # The hidden wide view switcher must not count.
        assert _by_id(win, 'header_bar').measure(Gtk.Orientation.HORIZONTAL, -1)[0] <= NARROW
    finally:
        win.close()
