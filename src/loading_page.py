# SPDX-License-Identifier: GPL-3.0-or-later

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk


def add_loading_spinner(page):
    """Use the status-page spinner, keeping the page usable on libadwaita 1.5."""
    if hasattr(Adw, 'SpinnerPaintable'):
        page.set_paintable(Adw.SpinnerPaintable.new(page))
        return

    spinner = Gtk.Spinner(
        spinning=True, halign=Gtk.Align.CENTER, width_request=32, height_request=32)
    content = page.get_child()
    if content is None:
        page.set_child(spinner)
    else:
        page.set_child(None)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(spinner)
        box.append(content)
        page.set_child(box)
