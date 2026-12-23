# loading_page.py - Shared spinner for status pages that show a loading state
# SPDX-License-Identifier: GPL-3.0-or-later

from gi.repository import Adw, Gtk


def show_spinner(status_page):
    """Show a running spinner in ``status_page``, above its title or its child."""
    if hasattr(Adw, 'SpinnerPaintable'):
        status_page.set_paintable(Adw.SpinnerPaintable(widget=status_page))
        return

    # libadwaita < 1.6 has no spinner paintable, and Blueprint cannot select a
    # widget by version, so add a GtkSpinner to the child of the page.
    child = status_page.get_child()
    status_page.set_child(None)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
    box.append(Gtk.Spinner(spinning=True, width_request=64, height_request=64))
    if child is not None:
        box.append(child)
    status_page.set_child(box)
