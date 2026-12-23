# search_service.py - Lightweight GNOME Shell search-provider process
# SPDX-License-Identifier: GPL-3.0-or-later

import gi
gi.require_version('Gio', '2.0')
from gi.repository import Gio

from .external_links import open_brew_link, search_target
from .search_provider import TavernSearchProvider


class TavernSearchService(Gio.Application):
    """Serve cached search results without importing GTK or the package backend."""

    def __init__(self, desktop_app_id='org.tunaos.tavern'):
        super().__init__(
            application_id=f'{desktop_app_id}.SearchProvider',
            flags=Gio.ApplicationFlags.IS_SERVICE,
        )
        self.desktop_app_id = desktop_app_id
        self._provider = TavernSearchProvider(self, desktop_app_id=desktop_app_id)

    def do_dbus_register(self, connection, object_path):
        self._provider.export(connection)
        return Gio.Application.do_dbus_register(self, connection, object_path)

    def do_dbus_unregister(self, connection, object_path):
        self._provider.unexport()
        Gio.Application.do_dbus_unregister(self, connection, object_path)

    def open_result(self, result_id):
        # A result id is a link target (see TavernSearchProvider).
        open_brew_link(result_id)

    def open_search(self, query):
        open_brew_link(search_target(query))


def main(desktop_app_id='org.tunaos.tavern'):
    return TavernSearchService(desktop_app_id).run(['tavern-search-provider'])
