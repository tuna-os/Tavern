# application.py - GtkApplication subclass
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext
import os
import threading
import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gio, GLib, Gtk
from .brew_links import PACKAGE_KINDS, parse_argument_uri
from .cache_policy import CATALOG_BACKGROUND_REFRESH_AGE
from .logging_util import get_logger
from .window import TavernWindow

_ = gettext.gettext

_log = get_logger('application')


class TavernApplication(Adw.Application):
    """The main application singleton class."""

    def __init__(self, version='0.1.0', **kwargs):
        app_id = kwargs.pop('application_id', 'org.tunaos.tavern')
        super().__init__(
            application_id=app_id,
            flags=Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.HANDLES_COMMAND_LINE,
            **kwargs,
        )
        self.version = version
        self._package_to_open = None
        self._tap_to_open = None
        self._search_to_open = None
        self._brewfile_to_open = None
        self._backend = None

        self.create_action('quit', lambda *_: self.quit(), ['<primary>q'])
        self.create_action('about', self._on_about_action)
        self.create_action('preferences', self._on_preferences_action, ['<primary>comma'])
        self.create_action('shortcuts', self._on_shortcuts_action, ['<primary>question'])
        self._css_loaded = False

        # Retain the name-only action for existing desktop callers.
        show_pkg = Gio.SimpleAction.new('show-package', GLib.VariantType.new('s'))
        show_pkg.connect('activate', self._on_show_package)
        self.add_action(show_pkg)

        _log.debug('TavernApplication created  version=%s', version)

    def get_backend(self):
        """Return the shared BrewBackend instance, creating it if needed."""
        if self._backend is None:
            from .backend import BrewBackend
            self._backend = BrewBackend()
        return self._backend

    # ── Startup & Background Cache Refresher Worker ─────────────────
    def do_startup(self):
        """Initialize the background service worker once on startup."""
        Adw.Application.do_startup(self)
        self.start_background_refresher()

    def do_shutdown(self):
        """Clean up application-owned backend resources on shutdown."""
        _log.info('TavernApplication shutting down')
        if self._backend is not None:
            self._backend.shutdown()
            self._backend = None
        Adw.Application.do_shutdown(self)

    def start_background_refresher(self):
        """Start a periodic background worker to keep the package cache fresh."""
        _log.info('Starting periodic background cache refresher worker')
        
        def check_and_refresh():
            # Run in a background thread to avoid blocking the main D-Bus loop
            thread = threading.Thread(target=self._refresh_cache_thread, daemon=True)
            thread.start()
            return True # Keep the GLib timer active
        
        # Check every 2 hours (7200 seconds)
        GLib.timeout_add_seconds(7200, check_and_refresh)
        # Also run once shortly after startup (e.g. after 10 seconds) to ensure fresh cache
        GLib.timeout_add_seconds(10, lambda: threading.Thread(target=self._refresh_cache_thread, daemon=True).start() or False)

    def _refresh_cache_thread(self):
        _log.debug('Background cache refresh check started')
        cache_dir = os.path.join(GLib.get_user_cache_dir(), 'tavern')
        cache_path = os.path.join(cache_dir, 'formulae.json')
        
        # Skip the refresh while the catalog is newer than the background age.
        # refresh_cache_files() checks the same age again under its lock.
        needs_refresh = True
        if os.path.exists(cache_path):
            try:
                age = GLib.get_real_time() / 1e6 - os.path.getmtime(cache_path)
                if age < CATALOG_BACKGROUND_REFRESH_AGE:
                     needs_refresh = False
                     _log.debug('Cache is fresh (age=%.0fs), skipping background refresh', age)
            except Exception as e:
                _log.warning('Failed to check cache age: %s', e)
        
        if needs_refresh:
            _log.info('Cache is stale, performing background refresh of Homebrew metadata...')
            try:
                backend = self.get_backend()
                backend.refresh_cache_files()
                _log.info('Background cache refresh completed successfully!')
            except Exception as e:
                _log.error('Background cache refresh failed: %s', e)

    # ── Launch targets ──────────────────────────────────────────
    def _on_show_package(self, action, param):
        """Open an untyped package name from the application action."""
        pkg_name = param.get_string()
        _log.info('show-package action: %s', pkg_name)
        self._package_to_open = (pkg_name, None) if pkg_name else None
        self.activate()

    def _queue_argument_uri(self, arg):
        kind, target = parse_argument_uri(arg)
        if kind == 'search':
            self._search_to_open = target
        elif kind == 'tap' and target:
            self._tap_to_open = target
        elif (kind == 'package' or kind in PACKAGE_KINDS) and target:
            self._package_to_open = (target, kind if kind != 'package' else None)
        return kind is not None

    def do_command_line(self, command_line):
        """Handle command-line arguments."""
        import sys
        _log.info('do_command_line called with args')
        
        args = sys.argv[1:]
        if command_line:
            args = command_line.get_arguments()[1:]
            
        _log.info('Parsed args for command line: %s', args)
        
        for i, arg in enumerate(args):
            if self._queue_argument_uri(arg):
                continue
            if arg in ('--package', '-p') and i + 1 < len(args):
                name = args[i + 1]
                self._package_to_open = (name, None) if name else None
            elif arg.startswith('--package='):
                name = arg.split('=', 1)[1]
                self._package_to_open = (name, None) if name else None
            elif arg in ('--brewfile', '-b') and i + 1 < len(args):
                self._brewfile_to_open = args[i + 1]
            elif arg.startswith('--brewfile='):
                self._brewfile_to_open = arg.split('=', 1)[1]

        self.activate()
        return 0


    def do_activate(self):
        import time
        activate_start = time.perf_counter()
        
        _log.info('do_activate: called')
        _log.info('do_activate: _package_to_open=%s, _tap_to_open=%s, _brewfile_to_open=%s', 
                  self._package_to_open, self._tap_to_open, self._brewfile_to_open)
        
        win = self.props.active_window
        if not win:
            window_start = time.perf_counter()
            _log.debug('Creating new TavernWindow')
            win = TavernWindow(
                application=self,
                package_to_open=self._package_to_open
            )
            # Apply devel styling (striped titlebar) when running as the
            # development build — mirrors the GNOME convention used by
            # Builder, Nautilus nightly, Bazaar nightly, etc.
            if self.get_application_id().endswith('.Devel'):
                win.add_css_class('devel')
            window_time = (time.perf_counter() - window_start) * 1000
            _log.info('TavernWindow created: %.1f ms', window_time)
            self._package_to_open = None
        else:
            if self._package_to_open:
                name, kind = self._package_to_open
                win.open_package_by_name(name, kind=kind)
                self._package_to_open = None
            if self._tap_to_open:
                win.open_tap_by_name(self._tap_to_open)
                self._tap_to_open = None
            if self._brewfile_to_open:
                win.open_brewfile(self._brewfile_to_open)
                self._brewfile_to_open = None

        self._ensure_css(win.get_display())

        win.present()
        present_time = (time.perf_counter() - activate_start) * 1000
        _log.info('Window presented: %.1f ms', present_time)

        # Open brewfile if requested
        if self._brewfile_to_open:
            _log.info('do_activate: Opening brewfile: %s', self._brewfile_to_open)
            self._open_brewfile_dialog(win, self._brewfile_to_open)
            self._brewfile_to_open = None

        # Open tap if requested
        if self._tap_to_open:
            if hasattr(win, 'open_tap_by_name'):
                _log.info('do_activate: Opening tap: %s', self._tap_to_open)
                win.open_tap_by_name(self._tap_to_open)
            self._tap_to_open = None

        if self._search_to_open is not None:
            win.open_search(self._search_to_open)
            self._search_to_open = None
        
        total_activate_time = (time.perf_counter() - activate_start) * 1000
        _log.info('do_activate: completed in %.1f ms', total_activate_time)

    def do_open(self, files, n_files, hint):
        _log.info('do_open called  n_files=%d  hint=%r', n_files, hint)
        for gfile in files:
            self._queue_argument_uri(gfile.get_uri())
        self.do_activate()
        win = self.props.active_window
        for gfile in files:
            path = gfile.get_path()
            if path and path.endswith('.Brewfile'):
                _log.info('Opening Brewfile: %s', path)
                win.open_brewfile(path)

    def _open_brewfile_dialog(self, window, path):
        """Open a Brewfile."""
        window.open_brewfile(path)

    def _ensure_css(self, display):
        """Load the app stylesheet once for the display."""
        if self._css_loaded or display is None:
            return
        css_provider = Gtk.CssProvider()
        css_provider.load_from_resource('/org.tunaos.tavern/style.css')
        Gtk.StyleContext.add_provider_for_display(
            display,
            css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self._css_loaded = True

    def _on_preferences_action(self, *args):
        settings = Gio.Settings.new(self.get_application_id())

        page = Adw.PreferencesPage(title=_('General'), icon_name='emblem-system-symbolic')
        group = Adw.PreferencesGroup(title=_('Updates'))

        check_row = Adw.SwitchRow(
            title=_('Check for Outdated Packages'),
            subtitle=_('Check for outdated packages at startup and periodically'),
        )
        settings.bind('outdated-check-enabled', check_row, 'active',
                      Gio.SettingsBindFlags.DEFAULT)
        group.add(check_row)

        interval_row = Adw.SpinRow.new_with_range(1, 168, 1)
        interval_row.set_title(_('Check Interval'))
        interval_row.set_subtitle(_('Hours between background update checks'))
        settings.bind('outdated-check-interval-hours', interval_row, 'value',
                      Gio.SettingsBindFlags.DEFAULT)
        settings.bind('outdated-check-enabled', interval_row, 'sensitive',
                      Gio.SettingsBindFlags.GET)
        group.add(interval_row)

        page.add(group)

        storage_group = Adw.PreferencesGroup(title=_('Storage'))
        window = self.props.active_window
        backend = getattr(window, 'backend', None)
        cache_size = backend.cache_size_bytes() if backend else 0
        cache_row = Adw.ActionRow(
            title=_('Downloaded Metadata and Media'),
            subtitle=_('{size:.1f} MB currently used').format(
                size=cache_size / (1024 * 1024)),
        )
        clear_button = Gtk.Button(label=_('Clear Cache'), valign=Gtk.Align.CENTER)
        clear_button.add_css_class('destructive-action')
        clear_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_('Clear Tavern cache')])

        def _clear_cache(_button):
            if not backend:
                return
            backend.clear_cache()
            cache_row.set_subtitle(_('0.0 MB currently used'))

        clear_button.connect('clicked', _clear_cache)
        cache_row.add_suffix(clear_button)
        storage_group.add(cache_row)
        page.add(storage_group)
        dialog = Adw.PreferencesDialog(title=_('Preferences'), search_enabled=True,
                                       content_width=600)
        dialog.add(page)
        dialog._settings = settings  # keep settings alive while the dialog is open
        dialog.present(self.props.active_window)

    def _on_shortcuts_action(self, *args):
        if not hasattr(Adw, 'ShortcutsDialog'):
            _log.debug('Adw.ShortcutsDialog unavailable (libadwaita < 1.8)')
            return
        dialog = Adw.ShortcutsDialog()
        section = Adw.ShortcutsSection(title=_('General'))
        for title, accel in (
            (_('Search Packages'), '<Ctrl>F'),
            (_('Open Brewfile'), '<Ctrl>O'),
            (_('Refresh Package Lists'), '<Ctrl>R'),
            (_('Preferences'), '<Ctrl>comma'),
            (_('Keyboard Shortcuts'), '<Ctrl>question'),
            (_('Quit'), '<Ctrl>Q'),
        ):
            section.add(Adw.ShortcutsItem.new(title, accel))
        dialog.add(section)
        dialog.present(self.props.active_window)

    def _on_about_action(self, *args):
        about = Adw.AboutDialog(
            application_name='Tavern',
            application_icon='org.tunaos.tavern',
            developer_name='James',
            version=self.version,
            developers=['James'],
            copyright=_('© 2026 James'),
            license_type=Gtk.License.GPL_3_0,
            website='https://github.com/tuna-os/Tavern',
            issue_url='https://github.com/tuna-os/Tavern/issues',
            comments=_('A Homebrew App Store for GNOME'),
        )
        about.present(self.props.active_window)

    def create_action(self, name, callback, shortcuts=None):
        action = Gio.SimpleAction.new(name, None)
        action.connect('activate', callback)
        self.add_action(action)
        if shortcuts:
            self.set_accels_for_action(f'app.{name}', shortcuts)
