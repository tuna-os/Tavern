# package_details.py - Package info + install/remove dialog
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk, Gdk, GLib, GObject

# Optional README renderer for Linux builds with WebKitGTK available.
try:
    gi.require_version('WebKit', '6.0')
    from gi.repository import WebKit
except Exception:
    WebKit = None

from .logging_util import get_logger
from .screenshot_lightbox import TavernScreenshotLightbox
from .asset_loader import AssetLoaderController
from .command_dialog import text_view
from .external_links import open_web_link
from .readme_renderer import ReadmeRenderer, is_external_link_allowed
from .task_binding import PackageTaskBinder

_ = gettext.gettext


_log = get_logger('package_details')


@Gtk.Template(resource_path='/org.tunaos.tavern/package-details.ui')
class TavernPackageDetails(Adw.NavigationPage):
    __gtype_name__ = 'TavernPackageDetails'

    __gsignals__ = {
        'package-changed': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'package-history-requested': (GObject.SignalFlags.RUN_LAST, None, (object,)),
        'package-activated': (GObject.SignalFlags.RUN_LAST, None, (object,)),
    }

    details_stack = Gtk.Template.Child()
    detail_icon = Gtk.Template.Child()
    detail_name = Gtk.Template.Child()
    detail_display_name = Gtk.Template.Child()
    detail_type_badge = Gtk.Template.Child()
    detail_desc = Gtk.Template.Child()
    install_button = Gtk.Template.Child()
    remove_button = Gtk.Template.Child()
    update_button = Gtk.Template.Child()
    version_row = Gtk.Template.Child()
    version_label = Gtk.Template.Child()
    license_row = Gtk.Template.Child()
    license_label = Gtk.Template.Child()
    security_row = Gtk.Template.Child()
    security_label = Gtk.Template.Child()
    info_listbox = Gtk.Template.Child()
    homepage_row = Gtk.Template.Child()
    homepage_label = Gtk.Template.Child()
    installs_row = Gtk.Template.Child()
    installs_stack = Gtk.Template.Child()
    installs_label = Gtk.Template.Child()
    operation_error_banner = Gtk.Template.Child()
    detail_progress_bar = Gtk.Template.Child()
    screenshot_bin = Gtk.Template.Child()
    screenshot_button = Gtk.Template.Child()
    screenshot_picture = Gtk.Template.Child()
    readme_bin = Gtk.Template.Child()
    readme_overlay = Gtk.Template.Child()
    readme_preview_box = Gtk.Template.Child()
    readme_preview_label = Gtk.Template.Child()
    readme_fade_overlay = Gtk.Template.Child()
    show_readme_button = Gtk.Template.Child()
    font_preview_bin = Gtk.Template.Child()
    font_preview_box = Gtk.Template.Child()
    variants_bin = Gtk.Template.Child()
    variants_flow = Gtk.Template.Child()
    related_bin = Gtk.Template.Child()
    related_flow = Gtk.Template.Child()

    def __init__(self, package=None, backend=None, task_manager=None, **kwargs):
        super().__init__(**kwargs)
        self._package = package
        self._backend = backend
        self._task_manager = task_manager
        self._task = None
        self._hover_link = None
        self._readme_text = None
        self._readme_webview = None
        self._asset_loader = AssetLoaderController(self._backend)
        self._readme_renderer = ReadmeRenderer()
        self._task_binder = PackageTaskBinder(
            self._on_task_progress, self._on_task_finished)

        self.install_button.connect('clicked', self._on_install_clicked)
        self.remove_button.connect('clicked', self._on_remove_clicked)
        self.update_button.connect('clicked', self._on_update_clicked)
        # pin_button is added in newer templates only; gracefully fall back to None
        # if the bundled .ui hasn't been rebuilt yet.
        self.pin_button = self.get_template_child(TavernPackageDetails, 'pin_button')
        self._pin_handler_id = None
        if self.pin_button is not None:
            self._pin_handler_id = self.pin_button.connect('toggled', self._on_pin_toggled)
        self._pinned_handler = None
        if self._backend:
            self._pinned_handler = self._backend.connect(
                'pinned-changed', lambda b, _s: self._update_buttons())
        # Tear down backend/package subscriptions when the page is popped,
        # otherwise the backend's signal ref keeps every visited details
        # page (and its tiles) alive for the lifetime of the app.
        self.connect('hidden', self._on_page_hidden)
        self.info_listbox.connect('row-activated', self._on_info_row_activated)
        self.screenshot_button.connect('clicked', self._on_screenshot_clicked)

        # Set cursor for screenshot button
        self.screenshot_button.set_cursor(Gdk.Cursor.new_from_name('pointer', None))

        # Capture back navigation keys (like Alt+Left) before WebView consumes them
        key_controller = Gtk.EventControllerKey.new()
        key_controller.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        key_controller.connect('key-pressed', self._on_key_pressed)
        self.add_controller(key_controller)

        if package:
            _log.debug('Opening details for %s (%s)', package.name, package.pkg_type)
            self._populate(package)

    def _populate(self, package):
        from .logging_util import get_logger
        _log = get_logger('package_details')
        
        self.set_title(package.display_name or package.name)
        self.set_tag(f"details_{package.name}_{id(self)}")
        self.readme_bin.set_visible(False)
        self.readme_overlay.set_visible(True)
        self.readme_preview_label.set_label('')
        self.readme_preview_box.set_visible(True)
        self.readme_fade_overlay.set_visible(True)
        self._readme_text = None
        
        self.detail_name.set_label(package.name)
        self.detail_desc.set_label(package.description or _('No description available.'))
        _log.debug('Setting description: %s', package.description[:50] if package.description else 'None')

        if package.display_name and package.display_name != package.name:
            self.detail_display_name.set_label(package.display_name)
            self.detail_display_name.set_visible(True)

        if getattr(package, 'is_font', False):
            self.detail_type_badge.set_label(_('font'))
            self.detail_type_badge.add_css_class('font-badge')
            self._build_font_preview(package)
        else:
            if package.pkg_type == 'cask':
                self.detail_type_badge.set_label(_('cask'))
                self.detail_type_badge.add_css_class('cask-badge')
            elif package.pkg_type == 'flatpak':
                self.detail_type_badge.set_label(_('flatpak'))
            else:
                self.detail_type_badge.set_label(_('formula'))
            self.font_preview_bin.set_visible(False)

        _log.debug('Setting version_label: %s', package.version or 'Unknown')
        self.version_label.set_label(package.version or _('Unknown'))

        if package.license_:
            _log.debug('Setting license: %s', package.license_)
            self.license_label.set_label(package.license_)
            self.license_row.set_visible(True)
        else:
            _log.debug('No license for %s', package.name)

        self.security_row.set_visible(package.has_known_vulnerability)
        if package.has_known_vulnerability:
            ids = ', '.join(package.advisory_ids[:3])
            detail = package.advisory_summary
            if ids:
                detail = _('{summary} ({ids})').format(summary=detail, ids=ids)
            self.security_label.set_label(detail)

        if package.homepage:
            _log.debug('Setting homepage: %s', package.homepage)
            self.homepage_label.set_label(package.homepage)
            # The homepage is package metadata, so the author of a tap
            # chooses it. The row shows the text but opens only a web link.
            self.homepage_row.set_sensitive(
                is_external_link_allowed(package.homepage))
        else:
            self.homepage_row.set_sensitive(False)
            self.homepage_label.set_label(_('Not available'))
            _log.debug('No homepage for %s', package.name)

        # Show the installs row initially with the spinner active
        if package.pkg_type == 'cask' or package.pkg_type == 'formula':
            self.installs_row.set_visible(True)
            self.installs_stack.set_visible_child_name('spinner')
            self.installs_row.set_sensitive(False)  # Not clickable until loaded
        else:
            self.installs_row.set_visible(False)

        self._update_buttons()
        self.details_stack.set_visible_child_name('content')

        # Re-attach to any already-running task for this package
        if self._task_manager:
            existing = self._task_manager.get_task_for_package(package)
            if existing:
                self._bind_task(existing)

        # Fetch icon, screenshot, and README
        if self._backend:
            self._asset_loader.load(
                package, self._on_icon_fetched, self._on_screenshot_fetched)
            self._backend.fetch_readme_async(package, self._on_readme_fetched)
            self._backend.get_package_info_async(package, self._on_info_loaded)
            GLib.idle_add(self._load_related_packages)

    def _build_font_preview(self, package):
        """Render pangram samples in the cask's font family (issue #39).

        Rendering uses the locally installed font, so an uninstalled cask
        shows an install hint instead of a bogus fallback-font preview.
        """
        while child := self.font_preview_box.get_first_child():
            self.font_preview_box.remove(child)

        family = (package.display_name or
                  package.name.removeprefix('font-').replace('-', ' ').title())

        if package.installed:
            esc_family = GLib.markup_escape_text(family)
            # Translators: Use a pangram suited to the language for this font preview.
            pangram = _('The quick brown fox jumps over the lazy dog.')
            samples = [
                (family, 32),
                ('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 15),
                ('abcdefghijklmnopqrstuvwxyz 0123456789', 15),
                (pangram, 22),
                (pangram, 13),
            ]
            for text, size_pt in samples:
                label = Gtk.Label(xalign=0.0, wrap=True, selectable=True)
                label.set_markup(
                    f'<span font_family="{esc_family}" size="{size_pt * 1024}">'
                    f'{GLib.markup_escape_text(text)}</span>')
                self.font_preview_box.append(label)
        else:
            hint = Gtk.Label(
                xalign=0.0, wrap=True,
                label=_('Install this font to see a live preview.'))
            hint.add_css_class('dim-label')
            self.font_preview_box.append(hint)

        self.font_preview_bin.set_visible(True)

    def _load_related_packages(self):
        if not self._backend or not self._package:
            return

        # Prefer explicit dependency / same-tap relationships from the backend.
        # Fall back to substring search only if both lookups come back empty.
        variants = []
        related = []
        if hasattr(self._backend, 'get_variants') and hasattr(self._backend, 'get_related_packages'):
            variants = self._backend.get_variants(self._package, limit=6)
            related = self._backend.get_related_packages(self._package, limit=6)

        if not variants and not related:
            search_term = self._package.name.split('@')[0]
            for p in self._backend.search(search_term):
                if p.name == self._package.name or p.full_name == self._package.full_name:
                    continue
                if p.name.split('@')[0] == search_term:
                    variants.append(p)
                else:
                    related.append(p)
        
        # Process Variants
        if variants:
            variants = variants[:3]
            from .package_tile import TavernPackageTile, clear_flow
            clear_flow(self.variants_flow)
            for pkg in variants:
                tile = TavernPackageTile(package=pkg)
                tile.connect('activated', self._on_related_clicked)
                tile.connect('install-requested', self._on_related_install_requested)
                self._load_tile_icon(tile, pkg)
                self.variants_flow.append(tile)
            self.variants_bin.set_visible(True)
        else:
            self.variants_bin.set_visible(False)

        # Process Related
        if related:
            related = related[:3]
            from .package_tile import TavernPackageTile, clear_flow
            clear_flow(self.related_flow)
            for pkg in related:
                tile = TavernPackageTile(package=pkg)
                tile.connect('activated', self._on_related_clicked)
                tile.connect('install-requested', self._on_related_install_requested)
                self._load_tile_icon(tile, pkg)
                self.related_flow.append(tile)
            self.related_bin.set_visible(True)
        else:
            self.related_bin.set_visible(False)

    def _load_tile_icon(self, tile, package):
        if not self._backend:
            return
        def on_icon_fetched(pkg, pixbuf):
            if pixbuf:
                tile.set_icon_pixbuf(pixbuf)
        self._backend.fetch_icon_async(package, on_icon_fetched)

    def _on_related_clicked(self, tile):
        pkg = tile.get_package()
        if pkg:
            self.emit('package-activated', pkg)

    def _on_related_install_requested(self, tile):
        pkg = tile.get_package()
        if pkg and self._task_manager:
            self._task_manager.install(pkg)

    def _update_buttons(self):
        pkg = self._package
        busy = self._task is not None and self._task.is_active
        
        is_outdated = False
        if self._backend and hasattr(self._backend, '_outdated_formulae'):
            if pkg.name in getattr(self._backend, '_outdated_formulae', {}) or pkg.name in getattr(self._backend, '_outdated_casks', {}):
                is_outdated = True

        if pkg.installed:
            self.install_button.set_visible(False)
            self.remove_button.set_visible(True)
            self.remove_button.set_sensitive(not busy)
            self.update_button.set_visible(is_outdated)
            self.update_button.set_sensitive(not busy)
        else:
            self.install_button.set_visible(True)
            self.remove_button.set_visible(False)
            self.update_button.set_visible(False)
            self.install_button.set_sensitive(not busy)

        # Pin button: only meaningful for installed packages.
        if self.pin_button is not None:
            show_pin = pkg.installed and pkg.pkg_type in ('formula', 'cask')
            self.pin_button.set_visible(show_pin)
            if show_pin and self._backend is not None:
                is_pinned = self._backend.is_pinned(pkg.name)
                # Avoid re-firing `toggled` while we sync from backend state.
                self.pin_button.handler_block(self._pin_handler_id)
                self.pin_button.set_active(is_pinned)
                self.pin_button.handler_unblock(self._pin_handler_id)
                self.pin_button.set_tooltip_text(
                    _('Unpin (allow upgrades)') if is_pinned
                    else _('Pin this version (prevent upgrades)')
                )
                self.pin_button.set_sensitive(not busy)

    def _on_pin_toggled(self, button):
        if not self._backend or not self._package:
            return
        pkg = self._package
        if pkg.pkg_type not in ('formula', 'cask'):
            return
        currently_pinned = self._backend.is_pinned(pkg.name)
        if button.get_active() and not currently_pinned:
            self._backend.pin_async(pkg)
        elif not button.get_active() and currently_pinned:
            self._backend.unpin_async(pkg)

    def _on_info_loaded(self, package, data):
        if package != self._package:
            return
            
        if data:
            package.update_analytics(data.get('analytics'))
        
        # Now update the UI with the fresh installs data (or hide if failed to load)
        formatted = self._readme_renderer.format_install_count(
            package.installs_90d)
        if formatted:
            self.installs_label.set_label(formatted)
            self.installs_stack.set_visible_child_name('label')
            self.installs_row.set_sensitive(True)
        else:
            self.installs_row.set_visible(False)
            self.installs_row.set_sensitive(False)

    def _on_icon_fetched(self, package, pixbuf):
        if pixbuf and package == self._package:
            try:
                from gi.repository import Gdk
                texture = Gdk.Texture.new_for_pixbuf(pixbuf)
                self.detail_icon.set_from_paintable(texture)
            except Exception:
                pass

    def _on_screenshot_fetched(self, package, pixbuf):
        if pixbuf and package == self._package:
            try:
                from gi.repository import Gdk
                texture = Gdk.Texture.new_for_pixbuf(pixbuf)
                self.screenshot_picture.set_paintable(texture)
                self.screenshot_bin.set_visible(True)
                self._current_screenshot = texture
            except Exception:
                pass

    def _on_screenshot_clicked(self, button):
        if hasattr(self, '_current_screenshot') and self._current_screenshot:
            lightbox = TavernScreenshotLightbox(self._current_screenshot)
            lightbox.present_with_animation(self.get_root())

    def _on_readme_fetched(self, package, text):
        if not text or package != self._package:
            return
        self._readme_text = text

        # Prefer inline README rendering when WebKit is available, so animated
        # GIF/WebM embedded in READMEs can play directly in the details view.
        if self._render_readme_webview(text):
            self.readme_bin.set_visible(True)
            return

        preview_text = self._readme_renderer.preview(text)
        self.readme_preview_label.set_label(preview_text)
        self.readme_preview_box.set_visible(True)
        self.readme_fade_overlay.set_visible(True)
        self.readme_bin.set_visible(True)

    def _readme_base_uri(self):
        """Return a base URI for resolving relative README assets."""
        if not self._package:
            return None
        return self._readme_renderer.base_uri(self._package.source_url)

    def _render_readme_webview(self, text):
        if WebKit is None:
            return False

        try:
            if self._readme_webview is None:
                self._readme_webview = WebKit.WebView()
                self._readme_webview.set_vexpand(True)
                self._readme_webview.set_hexpand(True)
                self._readme_webview.set_size_request(-1, 420)
                self._readme_webview.add_css_class('readme-webview')
                self._readme_webview.connect('decide-policy', self._on_decide_policy)
                try:
                    rgba = Gdk.RGBA()
                    rgba.red = 0.0
                    rgba.green = 0.0
                    rgba.blue = 0.0
                    rgba.alpha = 0.0
                    self._readme_webview.set_background_color(rgba)
                except Exception as e:
                    _log.debug('Failed to set transparent webview background: %s', e)

                settings = self._readme_webview.get_settings()
                if settings is not None:
                    settings.set_enable_javascript(False)

                self.readme_preview_box.remove(self.readme_preview_label)
                self.readme_preview_box.append(self._readme_webview)

            style_manager = Adw.StyleManager.get_default()
            html = self._readme_renderer.html(
                text, is_dark=style_manager.get_dark())
            self._readme_webview.load_html(html, self._readme_base_uri())
            self.readme_fade_overlay.set_visible(False)
            return True
        except Exception as e:
            _log.debug('README webview render failed, using text preview: %s', e)
            return False

    @Gtk.Template.Callback()
    def on_show_readme_clicked(self, *args):
        if self._package and is_external_link_allowed(self._package.homepage):
            _log.debug('Opening homepage externally for README')
            open_web_link(self._package.homepage, self.get_root())


    # Removed Read More and Debug button handlers



    # ── Task binding ─────────────────────────────────────────────
    def _bind_task(self, task):
        """Bind a Task — disable button + show slim progress bar; global bar handles overall feedback."""
        self._task = task
        self._update_buttons()
        self.detail_progress_bar.set_fraction(0.05)
        self.detail_progress_bar.set_visible(True)
        self._task_binder.bind(task)

    def _on_task_progress(self, task, pspec):
        self.detail_progress_bar.set_fraction(task.progress)

    def _on_task_finished(self, task, success):
        self._task_binder.unbind()
        _log.info('Detail task finished: %s  success=%s', task.title, success)
        self._task = None
        self.detail_progress_bar.set_fraction(1.0 if success else 0.0)
        self.detail_progress_bar.set_visible(False)
        self._update_buttons()
        if getattr(self._package, 'is_font', False):
            self._build_font_preview(self._package)
        if not success and task.error_detail:
            self.operation_error_banner.set_title(task.error_detail)
            self.operation_error_banner.set_revealed(True)
        else:
            self.operation_error_banner.set_revealed(False)
        self.emit('package-changed', self._package)

    @Gtk.Template.Callback()
    def on_operation_error_details(self, banner):
        # Banner titles are limited to a few lines. Keep the complete error
        # readable and selectable without letting it expand the page header.
        scroll, _view = text_view(banner.get_title())
        dialog = Adw.AlertDialog(heading=_('Operation Failed'), extra_child=scroll)
        dialog.add_response('close', _('Close'))
        dialog.set_close_response('close')
        dialog.set_default_response('close')
        dialog.present(self)

    def _on_page_hidden(self, page):
        # 'hidden' fires both when covered by a push and when popped;
        # only tear down once the page has left the navigation stack.
        if self.get_parent() is not None:
            return
        if self._backend is not None and self._pinned_handler is not None:
            self._backend.disconnect(self._pinned_handler)
            self._pinned_handler = None
        from .package_tile import clear_flow
        clear_flow(self.variants_flow)
        clear_flow(self.related_flow)

    def _on_key_pressed(self, controller, keyval, keycode, state):
        alt_pressed = (state & Gdk.ModifierType.ALT_MASK) != 0
        if alt_pressed and keyval in (Gdk.KEY_Left, Gdk.KEY_Back):
            nav_view = self.get_ancestor(Adw.NavigationView)
            if nav_view:
                _log.debug('Alt+Left or Back key detected, popping navigation view')
                nav_view.pop()
                return True
        return False

    def _on_decide_policy(self, webview, decision, decision_type):
        if decision_type == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
            action = decision.get_navigation_action()
            uri = action.get_request().get_uri()
            if uri and not uri.startswith('about:') and not uri.startswith('data:'):
                # Only a link that the user clicked may leave Tavern. A README
                # can also navigate by itself (a refresh in its markup), and
                # that must not open anything.
                clicked = (action.get_navigation_type()
                           == WebKit.NavigationType.LINK_CLICKED)
                if clicked and open_web_link(uri, self.get_root()):
                    _log.debug('Opened external link from webview: %s', uri)
                else:
                    _log.debug('Blocked webview navigation: %s', uri)
                decision.ignore()
                return True
        return False

    # ── Button handlers ──────────────────────────────────────────
    def _on_install_clicked(self, button):
        if not self._task_manager:
            return
        _log.info('Install clicked: %s', self._package.name)
        task = self._task_manager.install(self._package)
        self._bind_task(task)

    def _on_update_clicked(self, button):
        if not self._task_manager:
            return
        _log.info('Update clicked: %s', self._package.name)
        task = self._task_manager.upgrade(self._package)
        self._bind_task(task)

    def _on_remove_clicked(self, button):
        if not self._task_manager:
            return
        _log.info('Remove clicked: %s', self._package.name)
        task = self._task_manager.remove(self._package)
        self._bind_task(task)

    def _on_info_row_activated(self, listbox, row):
        if row == self.version_row and self._package:
            self.emit('package-history-requested', self._package)
        elif (row == self.homepage_row and self._package
              and is_external_link_allowed(self._package.homepage)):
            open_web_link(self._package.homepage, self.get_root())
        elif row == self.installs_row and self._package and self._package._raw_analytics:
            try:
                from .stats_dialog import TavernStatsDialog
                dialog = TavernStatsDialog(self._package)
                dialog.present(self.get_root())
            except ImportError:
                _log.error('TavernStatsDialog not found')
            except Exception as e:
                _log.error('Failed to open stats dialog: %s', e)
