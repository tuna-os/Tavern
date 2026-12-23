# test_window.py
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest
import os
import sys
import time
from gi.repository import Gtk, GLib, Gio, Adw
from tavern.application import TavernApplication
from tavern.window import TavernWindow
from tavern.backend import Package, BrewBackend
from tavern.task_manager import TaskManager, TaskStatus
from tavern.page_factory import PageFactory

# ─── Mock Gio.Settings ────────────────────────────────────────────────────────

class MockSettings:
    def __init__(self, schema_id):
        self._store = {
            'window-width': 1024,
            'window-height': 768,
            'window-maximized': False,
        }
    def get_int(self, name):
        return self._store[name]
    def get_boolean(self, name):
        return self._store[name]
    def set_int(self, name, value):
        self._store[name] = value
    def set_boolean(self, name, value):
        self._store[name] = value

Gio.Settings = type('Settings', (), {'new': MockSettings})

# ─── Tests ────────────────────────────────────────────────────────────────────

def _walk_widgets(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


def _wait_for_visible_child(stack, child_name):
    context = GLib.MainContext.default()
    # Only a failing test waits this long. On a busy runner, software rendering
    # can take several seconds to lay the window out again after a resize.
    deadline = time.monotonic() + 30
    while (stack.get_visible_child_name() != child_name
           and time.monotonic() < deadline):
        if context.pending():
            context.iteration(False)
        else:
            time.sleep(0.01)


def test_task_button_uses_standard_button_shape():
    app = TavernApplication(
        version="1.0.0",
        application_id="org.tunaos.tavern.TestTaskButtonStyle",
    )
    app.register(None)

    win = TavernWindow(application=app)
    try:
        assert not win.task_button.has_css_class("task-header-button")
    finally:
        win.close()


def test_window_loading_screen_shows_backend_status():
    app = TavernApplication(
        version="1.0.0",
        application_id="org.tunaos.tavern.TestWindowLoading",
    )
    app.register(None)

    win = TavernWindow(application=app)
    try:
        page = win.content_stack.get_child_by_name("loading")
        assert isinstance(page, Adw.StatusPage)
        win.backend.loading_status = "Loading <casks> & more"
        assert page.get_title() == "Loading <casks> & more"
        assert win.loading_progress_bar.is_ancestor(page)
    finally:
        win.close()


def test_window_header_title_switches_at_narrow_width():
    app = TavernApplication(
        version="1.0.0",
        application_id="org.tunaos.tavern.TestWindowBreakpoint",
    )
    app.register(None)

    win = TavernWindow(application=app)
    try:
        switcher_stack = next(
            widget for widget in _walk_widgets(win)
            if isinstance(widget, Gtk.Stack)
            and isinstance(widget.get_child_by_name("title"), Adw.WindowTitle)
            and isinstance(widget.get_child_by_name("switcher"), Adw.ViewSwitcher)
        )

        win.set_default_size(500, 750)
        win.present()
        _wait_for_visible_child(switcher_stack, "title")

        assert win.get_width() <= 600
        assert switcher_stack.get_visible_child_name() == "title"
        assert switcher_stack.get_visible_child().get_title() == "Tavern"

        win.set_default_size(1000, 750)
        _wait_for_visible_child(switcher_stack, "switcher")

        assert win.get_width() > 600
        assert switcher_stack.get_visible_child_name() == "switcher"
        assert isinstance(switcher_stack.get_visible_child(), Adw.ViewSwitcher)
    finally:
        win.close()


# src/task_panel.py constructs Adw.Spinner, which arrived in libadwaita 1.6.
# Ubuntu 24.04 (GitHub's current ubuntu-latest) ships 1.5, where that raises
# "AttributeError: 'gi.repository.Adw' object has no attribute 'Spinner'"
# before the test asserts anything. Skipping rather than failing means these
# run automatically wherever libadwaita is new enough — including the GNOME
# runtime the Flatpak ships against — with nobody needing to re-enable them.
requires_adw_spinner = pytest.mark.skipif(
    not hasattr(Adw, 'Spinner'),
    reason='needs libadwaita >= 1.6 for Adw.Spinner (used by src/task_panel.py)',
)

@requires_adw_spinner
def test_window_workflows(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, 'get_user_cache_dir', lambda: str(tmp_path))
    
    # 1. Mock Gtk/Adw dialogs and transitions to avoid headless display errors
    monkeypatch.setattr(Adw.AlertDialog, 'present', lambda self, parent=None: None)
    monkeypatch.setattr(Adw.NavigationView, 'push', lambda self, child: None)
    
    # Mock TavernTaskPanel, TavernPackageDetails, TavernVersionHistoryDialog
    import tavern.task_panel as tp_mod
    import tavern.package_details as pd_mod
    import tavern.version_history_dialog as vh_mod
    monkeypatch.setattr(tp_mod.TavernTaskPanel, 'present', lambda self, parent=None: None)
    monkeypatch.setattr(pd_mod.TavernPackageDetails, 'connect', lambda *args: 0)
    monkeypatch.setattr(vh_mod.TavernVersionHistoryDialog, 'connect', lambda *args: 0)
    
    # Mock Gtk.FileDialog
    def mock_file_dialog_open(self, parent, cancellable, callback):
        callback(self, object()) # callback immediately
    def mock_file_dialog_open_finish(self, result):
        class MockFile:
            def get_path(self):
                return str(tmp_path / 'imported.Brewfile')
        return MockFile()
    monkeypatch.setattr(Gtk.FileDialog, 'open', mock_file_dialog_open)
    monkeypatch.setattr(Gtk.FileDialog, 'open_finish', mock_file_dialog_open_finish)
    
    # 2. Setup Application and Window
    app = TavernApplication(version="1.0.0", application_id="org.tunaos.tavern.TestWindow")
    app.register(None)
    
    win = TavernWindow(application=app)
    assert win is not None
    assert isinstance(win.page_factory, PageFactory)
    assert win.page_factory.backend is win.backend
    assert win.page_factory.task_manager is win.task_manager
    backend_reload_calls = []
    monkeypatch.setattr(win.backend, 'refresh_installed_async', lambda: backend_reload_calls.append(True))
    
    # Pre-populate backend with mock packages
    pkg_rg = Package({'name': 'ripgrep', 'desc': 'rg'}, 'formula')
    pkg_fox = Package({'token': 'firefox', 'name': ['Firefox']}, 'cask')
    win.backend._formulae = [pkg_rg]
    win.backend._casks = [pkg_fox]
    
    # 3. Test package lookup and opening methods
    assert win._find_package_by_name('ripgrep') == pkg_rg
    assert win._find_package_by_name('firefox') == pkg_fox
    assert win._find_package_by_name('nonexistent') is None
    
    # Test open_package_by_name
    assert win.open_package_by_name('ripgrep') is True
    assert win.open_package_by_name('nonexistent', show_not_found=True) is False
    
    # A search link leaves the package page and fills in the query
    win.navigation_view.replace([
        win.navigation_view.find_page('main'), Adw.NavigationPage(tag='details', title='Details')])
    assert win.navigation_view.get_visible_page().get_tag() == 'details'
    win.open_search('video editor')
    assert win.navigation_view.get_visible_page().get_tag() == 'main'
    assert win.main_stack.get_visible_child_name() == 'search'
    assert win.search_page.search_entry.get_text() == 'video editor'

    # 4. Test Task signals
    class MockTask:
        def __init__(self, package, operation='install', status=TaskStatus.COMPLETED):
            self.package = package
            self.operation = operation
            self.status = status
            self.title = 'Mock Task Title'
            self.ambiguous_taps = []
            self.conflict_info = None
            
    # Trigger task-added
    task1 = MockTask(pkg_rg, 'install', TaskStatus.RUNNING)
    win._on_task_added(win.task_manager, task1)
    
    # Trigger task-finished success (install)
    win.task_manager.emit('task-finished', MockTask(pkg_rg, 'install', TaskStatus.COMPLETED))
    assert backend_reload_calls == [True]
    # Trigger task-finished success (uninstall)
    win.task_manager.active_count = 1
    win.task_manager.emit('task-finished', MockTask(pkg_rg, 'uninstall', TaskStatus.COMPLETED))
    assert backend_reload_calls == [True]
    # Trigger task-finished success (upgrade)
    win.task_manager.active_count = 0
    win.task_manager.emit('task-finished', MockTask(pkg_rg, 'upgrade', TaskStatus.COMPLETED))
    assert backend_reload_calls == [True, True]
    # Trigger task-finished failed
    win._on_task_finished(win.task_manager, MockTask(pkg_rg, 'install', TaskStatus.FAILED))
    
    # Trigger task-finished ambiguous tap failed
    task_ambig = MockTask(pkg_rg, 'install', TaskStatus.FAILED)
    task_ambig.ambiguous_taps = ['user/tap/ripgrep']
    win._on_task_finished(win.task_manager, task_ambig)
    
    # Trigger task-finished conflict failed
    task_conflict = MockTask(pkg_rg, 'install', TaskStatus.FAILED)
    task_conflict.conflict_info = {'installed_tap': 'user/tap', 'target_tap': 'homebrew/core'}
    win._on_task_finished(win.task_manager, task_conflict)
    
    dialog_mock = Adw.AlertDialog()

    # Trigger conflict resolution responses
    win._on_conflict_resolution(dialog_mock, 'switch', task_conflict)
    win._on_conflict_resolution(dialog_mock, 'cancel', task_conflict)
    
    # Trigger conflict uninstall finished
    task_uninstall = MockTask(pkg_rg, 'uninstall', TaskStatus.COMPLETED)
    win._on_conflict_uninstall_finished(win.task_manager, task_uninstall)
    
    # 5. Test active count changes
    class MockPspec:
        pass
    win.task_manager.active_count = 3
    win._on_active_count_changed(win.task_manager, MockPspec())
    assert win.task_count_label.get_label() == '3'
    
    win.task_manager.active_count = 0
    win._on_active_count_changed(win.task_manager, MockPspec())
    assert win.task_count_label.get_visible() is False
    
    # Trigger task_progress / task_button_clicked
    win._on_task_progress_changed(win.task_manager, task1)
    win._on_task_button_clicked(None)
    
    # 6. Test Data Loaded signals
    win._on_formulae_loaded(win.backend, [pkg_rg])
    win._on_casks_loaded(win.backend, [pkg_fox])
    win._on_installed_loaded(win.backend, None)
    
    # Test outdated count changed
    win._on_outdated_count_changed(None, 0)
    win._on_outdated_count_changed(None, 2)
    
    # Test backend loading changed
    win.backend.loading = False
    win.deeplink_router.package_to_open = 'ripgrep'
    win._on_backend_loading_changed(win.backend, None)
    
    # Test _check_deeplink
    win.deeplink_router.package_to_open = 'firefox'
    win.deeplink_router.tap_to_open = 'hanthor/tap'
    win._check_deeplink()
    
    # Test open_tap_by_name (should return False in test context since mock list is empty)
    assert win.open_tap_by_name('hanthor/tap') is False
    
    # 7. Test page-level request signals
    win._on_tap_operation(None, 'Tap completed')
    win._on_install_requested(None, pkg_rg)
    win._on_remove_requested(None, pkg_rg)
    win._on_package_history_requested(None, pkg_rg)
    win._on_pin_version_requested(None, '1.0.0')
    win._on_package_changed(None, pkg_rg)
    
    # 8. Test actions
    win._on_refresh(None, None)
    
    # Test open brewfile
    win._on_open_brewfile(None, None)
    
    # Test open_brewfile tab creation & loading
    dummy_brewfile = tmp_path / 'my.Brewfile'
    dummy_brewfile.write_text('brew "ripgrep"\n')
    
    win.open_brewfile(str(dummy_brewfile))
    assert 'brewfile_1' in win._open_brewfiles
    
    # Test opening same brewfile again (should focus existing tab)
    win.open_brewfile(str(dummy_brewfile))
    
    # Test close request (saves sizes)
    win._on_close()


def test_toasts_show_names_and_command_output_as_text():
    from types import SimpleNamespace

    shown = []
    win = SimpleNamespace(
        toast_overlay=SimpleNamespace(add_toast=shown.append),
        installed_page=SimpleNamespace(refresh=lambda backend: None),
        backend=None,
    )
    link = '<a href="file:///etc/passwd">Update</a>'
    cask = Package({'token': 'tap-cask', 'name': [f'AT&T {link}']}, 'cask')
    task = SimpleNamespace(
        title=f'Installing {cask.display_name}', package=cask, operation='install',
        status=TaskStatus.COMPLETED, status_text='Done',
        ambiguous_taps=None, conflict_info=None)

    # A brew:// link supplies the name in the "not found" message.
    TavernWindow._show_deeplink_message(win, f'Package "{link}" not found')
    # The tap page forwards the first line of brew or git output.
    TavernWindow._on_tap_operation(win, None, 'Failed to add tap: a & b')
    # A cask in a third-party tap supplies its display name.
    TavernWindow._on_task_added(win, None, task)
    TavernWindow._on_task_finished(win, None, task)

    assert [toast.get_title() for toast in shown] == [
        f'Package "{link}" not found',
        'Failed to add tap: a & b',
        f'Installing AT&T {link}…',
        f'Installed: AT&T {link}',
    ]
    assert all(toast.get_use_markup() is False for toast in shown)


def test_page_change_rewrites_visual_state(monkeypatch, tmp_path):
    import json

    from tavern import brew_env

    state_file = tmp_path / "state.json"
    monkeypatch.setenv("TAVERN_VISUAL_STATE_FILE", str(state_file))
    monkeypatch.setattr(brew_env, "BREW_BIN", "brew")

    app = TavernApplication(
        version="1.0.0",
        application_id="org.tunaos.tavern.TestVisualStatePageChange",
    )
    app.register(None)

    win = TavernWindow(application=app)
    try:
        win.content_stack.set_visible_child_name("main")
        win._update_brew_missing_banner()
        before = json.loads(state_file.read_text())
        assert before["screen"] == "browse"

        def no_probe():
            raise AssertionError("a page change must not probe for brew")

        monkeypatch.setattr(brew_env, "_find_brew", no_probe)
        win.activate_action("win.search", None)

        assert json.loads(state_file.read_text()) == {
            **before, "screen": "search"}
        assert "fixture_loaded" not in before

        state_file.unlink()
        monkeypatch.delenv("TAVERN_VISUAL_STATE_FILE")
        win.main_stack.set_visible_child_name("taps")
        assert not state_file.exists()
    finally:
        win.close()
