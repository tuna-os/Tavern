# session_bus_open_probe.py - Child process of the session bus test in test_application.py
# SPDX-License-Identifier: GPL-3.0-or-later
"""Send brew:// links to a TavernApplication over the session bus.

Usage: session_bus_open_probe.py RESULT_FILE URI...

The result is JSON: ``skip`` holds the reason when there is no session bus,
otherwise ``errors`` and ``received`` hold what the calls and the window saw.

This is a separate process because GTK makes synchronous D-Bus calls while the
application starts. A main loop timer cannot interrupt them, but the test can
always kill this process.
"""

import json
import os
import sys

import conftest  # noqa: F401  sets up the tavern package, GI versions and gresource
from gi.repository import GLib, Gio, Gtk

import tavern.application
from tavern.application import TavernApplication


def connect_client():
    """Open a private connection, separate from the one GApplication uses."""
    address = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, None)
    return Gio.DBusConnection.new_for_address_sync(
        address,
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
        | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        None, None)


def deliver(client, uris):
    """Open each URI in turn and return what the window received."""
    received = []
    errors = []

    class StubWindow(Gtk.ApplicationWindow):
        def __init__(self, application, package_to_open, package_kind):
            super().__init__(application=application)
            received.append(['package', package_kind, package_to_open])

        def open_search(self, query):
            received.append(['search', query])

        def present(self):
            pass

    tavern.application.TavernWindow = StubWindow
    # The refresher would download the real catalog.
    TavernApplication.start_background_refresher = lambda self: None
    app = TavernApplication(application_id=f'org.tunaos.tavern.TestOpen{os.getpid()}')
    remaining = list(uris)

    def open_next():
        if not remaining:
            app.quit()
            return GLib.SOURCE_REMOVE
        client.call(
            app.get_application_id(), app.get_dbus_object_path(),
            'org.freedesktop.Application', 'Open',
            GLib.Variant('(asa{sv})', ([remaining.pop(0)], {})),
            None, Gio.DBusCallFlags.NO_AUTO_START, 5000, None, on_reply)
        return GLib.SOURCE_REMOVE

    def on_reply(connection, result):
        try:
            connection.call_finish(result)
        except GLib.Error as error:
            errors.append(error.message)
            app.quit()
        else:
            open_next()

    # The idle callback runs once the main loop does, after the name is owned.
    GLib.idle_add(open_next)
    # Same argument as the D-Bus service file: register, but do not activate.
    app.run(['tavern', '--gapplication-service'])
    return {'errors': errors, 'received': received}


def main(result_file, *uris):
    try:
        client = connect_client()
    except GLib.Error as error:
        result = {'skip': error.message}
    else:
        result = deliver(client, uris)
    with open(result_file, 'w', encoding='utf-8') as output:
        json.dump(result, output)


if __name__ == '__main__':
    main(*sys.argv[1:])
