# tap_page.py - Tap browser page with add/remove support and org avatars
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext
import threading

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk, GObject, GLib, Gdk
from .package_tile import TavernPackageTile, clear_flow
from .logging_util import get_logger

_log = get_logger('tap_page')
_ = gettext.gettext
ngettext = gettext.ngettext

# ── Avatar fetch helper ──────────────────────────────────────────────────────

def _fetch_avatar_pixbuf(backend, github_user, size=48):
    """Fetch an avatar through the backend; returns a GdkPixbuf or None.

    The page does no network I/O itself (docs/ARCHITECTURE.md): the backend
    owns the request.
    """
    fetch = getattr(backend, 'fetch_avatar_pixbuf', None)
    if fetch is None:
        return None
    return fetch(github_user, size=size)


# ── "Add Tap" dialog ─────────────────────────────────────────────────────────

def _popular_tap_row(tap_name, desc):
    """Row for one tap from the GitHub search.

    The repository owner writes the name and the description, so the row
    shows them as text and does not read them as Pango markup.
    """
    row = Adw.ActionRow(use_markup=False)
    row.set_title(tap_name)
    row.set_subtitle(desc or tap_name)
    row._tap_name = tap_name
    return row


# ── Page widget ──────────────────────────────────────────────────────────────

@Gtk.Template(resource_path='/org.tunaos.tavern/tap-page.ui')
class TavernTapPage(Adw.Bin):
    __gtype_name__ = 'TavernTapPage'

    __gsignals__ = {
        'package-activated': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'install-requested': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'remove-requested':  (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'tap-operation':     (GObject.SignalFlags.RUN_LAST, None, (str,)),
    }

    tap_page_stack       = Gtk.Template.Child()
    tap_list             = Gtk.Template.Child()
    tap_content_stack    = Gtk.Template.Child()
    tap_name_label       = Gtk.Template.Child()
    tap_count_label      = Gtk.Template.Child()
    packages_flow        = Gtk.Template.Child()
    add_tap_button       = Gtk.Template.Child()
    add_tap_empty_button = Gtk.Template.Child()
    remove_tap_button    = Gtk.Template.Child()

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._backend       = None
        self._tap_data      = {}  # tap_name -> [Package, ...]
        self._selected_tap  = None
        self._avatar_cache  = {}  # gh_user -> Gdk.Texture | None

        self.tap_list.connect('row-selected', self._on_tap_row_selected)
        self.add_tap_button.connect('clicked', self._on_add_tap_clicked)
        self.add_tap_empty_button.connect('clicked', self._on_add_tap_clicked)
        self.remove_tap_button.connect('clicked', self._on_remove_tap_clicked)

    def set_backend(self, backend):
        self._backend = backend
        backend.connect('taps-loaded', self._on_taps_loaded)

    # ── Backend signal ───────────────────────────────────────────────────────

    def _on_taps_loaded(self, backend, tap_packages):
        _log.info('Taps loaded: %d taps with packages', len(tap_packages))
        self._tap_data = dict(tap_packages)
        if self._backend and hasattr(self._backend, 'taps'):
            for tap_info in self._backend.taps:
                name = tap_info.get('name')
                if name and name not in self._tap_data:
                    self._tap_data[name] = []
        self._populate_tap_list()

    # ── Sidebar ──────────────────────────────────────────────────────────────

    def _populate_tap_list(self):
        prev_selected = self._selected_tap
        self._populating = True
        try:
            while child := self.tap_list.get_first_child():
                self.tap_list.remove(child)
        finally:
            self._populating = False

        if not self._tap_data:
            self.tap_page_stack.set_visible_child_name('no-taps')
            self.tap_content_stack.set_visible_child_name('select')
            self._selected_tap = None
            self.remove_tap_button.set_sensitive(False)
            return

        self.tap_page_stack.set_visible_child_name('content')

        for tap_name in sorted(self._tap_data.keys()):
            row = self._make_tap_row(tap_name, self._tap_data[tap_name])
            self.tap_list.append(row)
            self._load_tap_avatar_async(row, tap_name)

        restored = False
        if prev_selected and prev_selected in self._tap_data:
            idx = sorted(self._tap_data.keys()).index(prev_selected)
            row = self.tap_list.get_row_at_index(idx)
            if row:
                self.tap_list.select_row(row)
                self._on_tap_row_selected(self.tap_list, row)
                restored = True

        if not restored:
            first = self.tap_list.get_row_at_index(0)
            if first:
                self.tap_list.select_row(first)
                self._on_tap_row_selected(self.tap_list, first)
    def _make_tap_row(self, tap_name, packages):
        n_formula = sum(1 for p in packages if p.pkg_type == 'formula')
        n_cask    = sum(1 for p in packages if p.pkg_type == 'cask')
        if n_formula:
            formulae = ngettext('{count} formula', '{count} formulae', n_formula).format(count=n_formula)
        if n_cask:
            casks = ngettext('{count} cask', '{count} casks', n_cask).format(count=n_cask)
        if n_formula and n_cask:
            subtitle = _('{formulae}, {casks}').format(formulae=formulae, casks=casks)
        elif n_formula:
            subtitle = formulae
        elif n_cask:
            subtitle = casks
        else:
            subtitle = _('No packages')

        row = Adw.ActionRow()
        row.set_title(tap_name)
        row.set_subtitle(subtitle)
        row.set_activatable(False)
        row._tap_name = tap_name

        avatar = Adw.Avatar(size=36, text=tap_name, show_initials=True)
        avatar.set_valign(Gtk.Align.CENTER)
        row.add_prefix(avatar)
        row._avatar_widget = avatar

        # Tap trust indicator (Homebrew 6.0.0+)
        trust_icon = Gtk.Image(icon_name='changes-prevent-symbolic', pixel_size=14)
        trust_icon.set_valign(Gtk.Align.CENTER)
        trust_icon.set_visible(False)
        trust_icon.set_tooltip_text(_('Loading trust status…'))
        row.add_suffix(trust_icon)
        row._trust_icon = trust_icon

        # Look up trust status from backend if available
        if self._backend:
            for tap_info in self._backend.taps:
                if tap_info.get('name') == tap_name:
                    self._apply_trust_icon(row, tap_info)
                    break

        return row

    def _apply_trust_icon(self, row, tap_info):
        """Update trust icon on a tap sidebar row."""
        trust_icon = getattr(row, '_trust_icon', None)
        if not trust_icon:
            return
        trusted = tap_info.get('trusted')
        if trusted is True:
            trust_icon.set_from_icon_name('security-high-symbolic')
            trust_icon.set_tooltip_text(_('Tap trusted'))
            trust_icon.add_css_class('success')
            trust_icon.remove_css_class('warning')
            trust_icon.set_visible(True)
        elif trusted is False:
            trust_icon.set_from_icon_name('changes-prevent-symbolic')
            trust_icon.set_tooltip_text(_('Tap not trusted — packages may be unavailable'))
            trust_icon.add_css_class('warning')
            trust_icon.remove_css_class('success')
            trust_icon.set_visible(True)
        # If trusted is None (pre-6.0.0 or still loading), stay hidden

    def _load_tap_avatar_async(self, row, tap_name):
        gh_user = tap_name.split('/')[0]
        if gh_user in self._avatar_cache:
            texture = self._avatar_cache[gh_user]
            if texture:
                self._apply_avatar(row, texture)
            return

        def _thread():
            pb = _fetch_avatar_pixbuf(self._backend, gh_user, size=36)
            texture = Gdk.Texture.new_for_pixbuf(pb) if pb else None
            self._avatar_cache[gh_user] = texture
            if texture:
                GLib.idle_add(self._apply_avatar, row, texture)

        threading.Thread(target=_thread, daemon=True).start()

    def _apply_avatar(self, row, texture):
        avatar = getattr(row, '_avatar_widget', None)
        if avatar:
            avatar.set_custom_image(texture)

    # ── Content area ─────────────────────────────────────────────────────────

    def _on_tap_row_selected(self, listbox, row):
        if getattr(self, '_populating', False):
            return
        if not row:
            self._selected_tap = None
            self.remove_tap_button.set_sensitive(False)
            return
        tap_name = getattr(row, '_tap_name', None)
        if tap_name:
            self._selected_tap = tap_name
            self.remove_tap_button.set_sensitive(True)
            self._show_tap_packages(tap_name)

    def _show_tap_packages(self, tap_name):
        packages = self._tap_data.get(tap_name, [])
        _log.debug('Showing %d packages for tap: %s', len(packages), tap_name)

        self.tap_name_label.set_label(tap_name)
        n = len(packages)
        count_text = ngettext('{count} package', '{count} packages', n).format(count=n)
        if self._backend:
            meta = self._backend.get_tap_metadata(tap_name) or {}
            rev = meta.get('head_rev')
            date = meta.get('last_commit_date')
            if rev and date:
                count_text = _('{count} • {revision} ({date})').format(count=count_text, revision=rev, date=date[:10])
            elif rev:
                count_text = _('{count} • {revision}').format(count=count_text, revision=rev)
        self.tap_count_label.set_label(count_text)

        clear_flow(self.packages_flow)

        for pkg in packages:
            tile = TavernPackageTile(package=pkg)
            tile.connect('activated', self._on_tile_clicked)
            tile.connect('install-requested', self._on_tile_install_requested)
            tile.connect('remove-requested', self._on_tile_remove_requested)
            self._load_tile_icon(tile, pkg)
            self.packages_flow.append(tile)

        self.tap_content_stack.set_visible_child_name('packages')

    def select_tap(self, tap_name):
        """Programmatically select a tap in the list by name."""
        _log.info('Programmatically selecting tap: %s', tap_name)
        row = self.tap_list.get_first_child()
        while row is not None:
            if getattr(row, '_tap_name', None) == tap_name:
                self.tap_list.select_row(row)
                return True
            row = row.get_next_sibling()
        return False

    def update_selected_tap(self):
        """Run `git pull` on the currently selected tap, surfacing a toast."""
        if not self._backend or not self._selected_tap:
            return
        tap_name = self._selected_tap

        def _on_done(success, msg):
            if success:
                label = _('Updated {tap}').format(tap=tap_name)
            elif msg:
                label = _('Failed to update {tap}: {error}').format(tap=tap_name, error=msg.split('\n', 1)[0])
            else:
                label = _('Failed to update {tap}').format(tap=tap_name)
            self.emit('tap-operation', label)

        self.emit('tap-operation', _('Updating {tap}…').format(tap=tap_name))
        self._backend.update_tap_async(tap_name, _on_done)

    # ── Add tap ──────────────────────────────────────────────────────────────

    def _on_add_tap_clicked(self, button):
        already = set(self._tap_data.keys())

        # ── Build dialog ──────────────────────────────────────────────────────
        dialog = Adw.AlertDialog()
        dialog.set_heading(_('Add Homebrew Tap'))
        dialog.set_body(_('Select a popular tap or enter one manually.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('add', _('Add'))
        dialog.set_response_appearance('add', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('add')
        dialog.set_close_response('cancel')

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_size_request(360, -1)

        pop_label = Gtk.Label(label=_('Popular Taps'), xalign=0)
        pop_label.add_css_class('heading')
        root.append(pop_label)

        scroll = Gtk.ScrolledWindow()
        scroll.props.hscrollbar_policy = Gtk.PolicyType.NEVER
        scroll.set_min_content_height(200)
        scroll.set_max_content_height(260)
        scroll.set_propagate_natural_height(True)

        # Content stack: loading → list
        content_stack = Gtk.Stack()
        content_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        content_stack.set_transition_duration(200)

        loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        loading_box.set_valign(Gtk.Align.CENTER)
        loading_box.set_halign(Gtk.Align.CENTER)
        loading_box.set_margin_top(24)
        loading_box.set_margin_bottom(24)
        spinner = Adw.Spinner()
        spinner.set_size_request(28, 28)
        loading_box.append(spinner)
        lbl = Gtk.Label(label=_('Fetching popular taps…'))
        lbl.add_css_class('dim-label')
        lbl.add_css_class('caption')
        loading_box.append(lbl)
        content_stack.add_named(loading_box, 'loading')

        tap_listbox = Gtk.ListBox()
        tap_listbox.add_css_class('boxed-list')
        tap_listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        content_stack.add_named(tap_listbox, 'list')

        scroll.set_child(content_stack)
        root.append(scroll)

        sep = Gtk.Separator()
        sep.set_margin_top(4)
        root.append(sep)

        manual_label = Gtk.Label(label=_('Or enter a tap manually (user/repo):'), xalign=0)
        manual_label.add_css_class('caption')
        manual_label.add_css_class('dim-label')
        root.append(manual_label)

        entry = Gtk.Entry()
        entry.set_placeholder_text('user/repo')
        entry.set_activates_default(True)
        root.append(entry)

        dialog.set_extra_child(root)

        # ── Populate list when taps arrive ────────────────────────────────────
        def on_taps_fetched(taps):
            if not taps:
                no_row = Adw.ActionRow()
                no_row.set_title(_('No results — enter a tap manually below'))
                no_row.set_sensitive(False)
                tap_listbox.append(no_row)
            else:
                _iter = iter(taps)

                def _append_next():
                    try:
                        info = next(_iter)
                    except StopIteration:
                        return False
                    tap_name = info['name']
                    gh_user  = info['gh_user']
                    desc     = info.get('desc', '')

                    row = _popular_tap_row(tap_name, desc)

                    avatar = Adw.Avatar(size=36, text=gh_user, show_initials=True)
                    avatar.set_valign(Gtk.Align.CENTER)
                    row.add_prefix(avatar)

                    if tap_name in already:
                        check = Gtk.Image(icon_name='object-select-symbolic', pixel_size=16)
                        check.add_css_class('success')
                        check.set_valign(Gtk.Align.CENTER)
                        row.add_suffix(check)
                        row.set_sensitive(False)

                    tap_listbox.append(row)

                    def _fetch_av(user=gh_user, av=avatar):
                        pb = _fetch_avatar_pixbuf(self._backend, user, size=36)
                        if pb:
                            texture = Gdk.Texture.new_for_pixbuf(pb)
                            GLib.idle_add(av.set_custom_image, texture)
                    threading.Thread(target=_fetch_av, daemon=True).start()
                    return True

                GLib.idle_add(_append_next)

            content_stack.set_visible_child_name('list')

        if self._backend:
            self._backend.fetch_popular_taps_async(on_taps_fetched)
        else:
            on_taps_fetched([])

        # ── Row selection fills entry ─────────────────────────────────────────
        def on_row_selected(lb, row):
            if row and hasattr(row, '_tap_name'):
                entry.set_text(row._tap_name)

        tap_listbox.connect('row-selected', on_row_selected)

        def on_entry_changed(e):
            text = e.get_text().strip()
            sel = tap_listbox.get_selected_row()
            if sel and getattr(sel, '_tap_name', None) != text:
                tap_listbox.unselect_all()

        entry.connect('changed', on_entry_changed)

        dialog.connect('response', self._on_add_dialog_response,
                       lambda: entry.get_text().strip())
        dialog.present(self.get_root())

    def _on_add_dialog_response(self, dialog, response, get_name_fn):
        if response != 'add':
            return
        tap_name = get_name_fn()
        if not tap_name or '/' not in tap_name:
            self.emit('tap-operation', _('Invalid tap name — use user/repo format'))
            return
        self._run_tap(tap_name)

    def _run_tap(self, tap_name):
        self.add_tap_button.set_sensitive(False)
        self.add_tap_empty_button.set_sensitive(False)
        self.emit('tap-operation', _('Checking trust for {tap}…').format(tap=tap_name))

        def trust_check_done(trusted):
            if trusted is None:
                # Pre-6.0.0 or trust command unavailable — proceed directly
                self._do_tap(tap_name)
            elif trusted:
                # Already trusted — proceed
                self._do_tap(tap_name)
            else:
                # Untrusted — show confirmation dialog
                self._show_trust_dialog(tap_name)

        self._backend.check_tap_trust_async(tap_name, trust_check_done)

    def _show_trust_dialog(self, tap_name):
        """Show confirmation dialog before trusting and adding a tap."""
        dialog = Adw.AlertDialog()
        dialog.set_heading(_('Trust This Tap?'))
        dialog.set_body(
            _('Homebrew requires explicit trust for third-party tap "{tap}" '
              'before its code can run.\n\n'
              'Only trust taps from sources you know and trust.').format(tap=tap_name)
        )
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('trust', _('Trust and Add'))
        dialog.set_response_appearance('trust', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')

        def on_response(d, response):
            if response == 'trust':
                self.emit('tap-operation', _('Trusting and adding {tap}…').format(tap=tap_name))
                def after_trust(success, msg):
                    if success:
                        self._do_tap(tap_name)
                    else:
                        self._on_tap_done(tap_name, False, msg)
                self._backend.trust_tap_async(tap_name, after_trust)
            else:
                self._on_tap_done(tap_name, False, _('Tap not trusted — cancelled'))

        dialog.connect('response', on_response)
        dialog.present(self.get_root())

    def _do_tap(self, tap_name):
        """Execute the actual brew tap command."""
        self.emit('tap-operation', _('Adding tap {tap}…').format(tap=tap_name))

        def on_done(success, msg):
            self._on_tap_done(tap_name, success, msg)

        self._backend.tap_async(tap_name, on_done)

    def _on_tap_done(self, tap_name, success, msg):
        self.add_tap_button.set_sensitive(True)
        self.add_tap_empty_button.set_sensitive(True)
        if success:
            self.emit('tap-operation', _('Added tap {tap}').format(tap=tap_name))
        elif msg:
            self.emit('tap-operation', _('Failed to add tap: {error}').format(error=msg.split('\n', 1)[0]))
        else:
            self.emit('tap-operation', _('Failed to add tap'))

    # ── Remove tap ───────────────────────────────────────────────────────────

    def _on_remove_tap_clicked(self, button):
        if not self._selected_tap:
            return
        tap_name = self._selected_tap

        # Check trust status for dialog options
        tap_trusted = None
        if self._backend:
            for tap_info in self._backend.taps:
                if tap_info.get('name') == tap_name:
                    tap_trusted = tap_info.get('trusted')
                    break

        dialog = Adw.AlertDialog()
        dialog.set_heading(_('Remove Tap'))
        dialog.set_body(
            _('Remove tap "{tap}"?\n\n'
              'Packages from this tap will no longer be available to install.').format(tap=tap_name)
        )
        dialog.add_response('cancel', _('Cancel'))

        if tap_trusted is True:
            dialog.add_response('untrust', _('Remove Trust Only'))

        dialog.add_response('remove', _('Remove'))
        dialog.set_response_appearance('remove', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response('cancel')
        dialog.set_close_response('cancel')
        dialog.connect('response', self._on_remove_tap_response, tap_name)
        dialog.present(self.get_root())

    def _on_remove_tap_response(self, dialog, response, tap_name):
        if response == 'untrust':
            self.remove_tap_button.set_sensitive(False)
            self.emit('tap-operation', _('Removing trust for {tap}…').format(tap=tap_name))
            def on_done(success, msg):
                if success:
                    self.emit('tap-operation', _('Removed trust for {tap}').format(tap=tap_name))
                elif msg:
                    self.emit('tap-operation', _('Failed to untrust: {error}').format(error=msg.split('\n', 1)[0]))
                else:
                    self.emit('tap-operation', _('Failed to untrust'))
                self.remove_tap_button.set_sensitive(bool(self._selected_tap))
            self._backend.untrust_tap_async(tap_name, on_done)
        elif response != 'remove':
            return
        else:
            self._run_untap(tap_name)

    def _run_untap(self, tap_name):
        self.remove_tap_button.set_sensitive(False)
        self.emit('tap-operation', _('Removing tap {tap}…').format(tap=tap_name))

        def on_done(success, msg):
            if success:
                self.emit('tap-operation', _('Removed tap {tap}').format(tap=tap_name))
            else:
                if msg:
                    self.emit('tap-operation', _('Failed to remove tap: {error}').format(error=msg.split('\n', 1)[0]))
                else:
                    self.emit('tap-operation', _('Failed to remove tap'))
                self.remove_tap_button.set_sensitive(bool(self._selected_tap))

        self._backend.untap_async(tap_name, on_done)

    # ── Tile helpers ─────────────────────────────────────────────────────────

    def _load_tile_icon(self, tile, package):
        if not self._backend:
            return

        def on_icon_fetched(pkg, pixbuf):
            if pixbuf:
                tile.set_icon_pixbuf(pixbuf)

        self._backend.fetch_icon_async(package, on_icon_fetched)

    def _on_tile_clicked(self, tile):
        pkg = tile.get_package()
        if pkg:
            self.emit('package-activated', pkg)

    def _on_tile_install_requested(self, tile):
        pkg = tile.get_package()
        if pkg:
            self.emit('install-requested', pkg)

    def _on_tile_remove_requested(self, tile):
        pkg = tile.get_package()
        if pkg:
            self.emit('remove-requested', pkg)
