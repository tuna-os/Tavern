"""Loading screens share one status page pattern with a spinner that moves."""
# SPDX-License-Identifier: GPL-3.0-or-later

from types import SimpleNamespace

import pytest
from gi.repository import Adw, Gtk

from tavern.browse_page import TavernBrowsePage
from tavern.brewfile_page import TavernBrewfilePage
from tavern.installed_page import TavernInstalledPage
from tavern.package_details import TavernPackageDetails


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def assert_loading_screen(status_page):
    assert isinstance(status_page, Adw.StatusPage)
    assert status_page.get_title()
    if hasattr(Adw, 'SpinnerPaintable'):
        assert isinstance(status_page.get_paintable(), Adw.SpinnerPaintable)
    else:
        assert any(isinstance(widget, Gtk.Spinner) and widget.get_spinning()
                   for widget in _walk(status_page))


@pytest.mark.parametrize('page_class, stack_name', [
    (TavernBrowsePage, 'browse_stack'),
    (TavernInstalledPage, 'installed_stack'),
    (TavernBrewfilePage, 'brewfile_stack'),
    (TavernPackageDetails, 'details_stack'),
])
def test_page_loading_screen_is_a_status_page_with_spinner(page_class, stack_name):
    stack = getattr(page_class(), stack_name)
    assert_loading_screen(stack.get_child_by_name('loading'))


@pytest.mark.parametrize('has_child', [False, True])
def test_old_libadwaita_gets_a_running_gtk_spinner(monkeypatch, has_child):
    from tavern import loading_page
    # libadwaita 1.5 has no AdwSpinnerPaintable.
    monkeypatch.setattr(loading_page, 'Adw', SimpleNamespace())
    child = Gtk.ProgressBar() if has_child else None
    status_page = Adw.StatusPage(title='Loading', child=child)

    loading_page.show_spinner(status_page)

    widgets = list(_walk(status_page))
    assert any(isinstance(widget, Gtk.Spinner) and widget.get_spinning()
               for widget in widgets)
    assert (child in widgets) is has_child
