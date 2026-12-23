"""GTK presentation and queued fixes for Homebrew diagnostics."""
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext
import threading

from gi.repository import Adw, Gio, GLib, Gtk

from .doctor import (
    DoctorService, export_text, reported_errors, run_doctor, select_after_reload, severity_groups,
    without_progress,
)
from .external_links import web_link_button

_ = gettext.gettext

EXPORT_FILE_NAME = 'tavern-doctor-report.txt'


@Gtk.Template(resource_path='/org.tunaos.tavern/doctor-page.ui')
class TavernDoctorPage(Adw.Bin):
    __gtype_name__ = 'TavernDoctorPage'

    run_button = Gtk.Template.Child()
    copy_button = Gtk.Template.Child()
    export_button = Gtk.Template.Child()
    spinner = Gtk.Template.Child()
    status_label = Gtk.Template.Child()
    error_label = Gtk.Template.Child()
    findings_list = Gtk.Template.Child()
    detail_placeholder = Gtk.Template.Child()
    detail_content = Gtk.Template.Child()
    detail_title = Gtk.Template.Child()
    detail_severity = Gtk.Template.Child()
    detail_body = Gtk.Template.Child()
    detail_blocks = Gtk.Template.Child()
    raw_expander = Gtk.Template.Child()
    raw_view = Gtk.Template.Child()
    config_button = Gtk.Template.Child()
    sidebar_box = Gtk.Template.Child()
    sidebar_separator = Gtk.Template.Child()
    fix_all_banner = Gtk.Template.Child()

    def __init__(self, service=None, task_manager=None, runner=None, **kwargs):
        super().__init__(**kwargs)
        # PageFactory.wire_pages supplies the brew read runner; UI modules do
        # not run brew themselves (tests/test_dependency_boundaries.py).
        self._runner = runner
        self._service = service if service is not None else DoctorService(
            lambda: run_doctor(self._runner))
        self._report = None
        self._busy = False
        self._rows = {}
        self._task_manager = task_manager
        self._fix_tasks = {}
        self._fix_widgets = {}
        self._refresh_pending = False
        self.run_button.connect('clicked', lambda _button: self.refresh(force=True))
        self.copy_button.connect('clicked', self._copy_output)
        self.export_button.connect('clicked', self._export_report)
        self.config_button.connect('clicked', self._show_config)
        self.connect('map', lambda _page: self.refresh())
        self.findings_list.connect('row-selected', self._on_row_selected)
        if hasattr(self, 'fix_all_banner') and self.fix_all_banner is not None:
            self.fix_all_banner.connect('button-clicked', self._on_fix_all_clicked)
        self._render_detail(None)

    def set_runner(self, runner):
        self._runner = runner

    def set_state_db(self, state_db):
        if hasattr(self._service, 'set_state_db'):
            self._service.set_state_db(state_db)

    def prewarm(self):
        """Run or load the doctor report in the background on app startup."""
        if self._busy or self._report is not None:
            return
        self.refresh(force=False)

    def set_task_manager(self, task_manager):
        self._task_manager = task_manager
        for key in self._fix_widgets:
            self._update_fix(key)

    def refresh(self, force=False):
        if self._busy:
            return
        self._busy = True
        self.run_button.set_sensitive(False)
        self.spinner.start()
        self.error_label.set_visible(False)
        self.status_label.set_label(_('Re-checking…') if self._report else _('Running brew doctor…'))
        if self._report is None:
            self.sidebar_box.set_visible(False)
            self.sidebar_separator.set_visible(False)
            self.detail_placeholder.set_title(_('Running brew doctor…'))

        def worker():
            try:
                report = self._service.load(force=force)
            except Exception as error:
                GLib.idle_add(self._complete, None, str(error))
            else:
                GLib.idle_add(self._complete, report, None)

        threading.Thread(target=worker, daemon=True, name='tavern-doctor').start()

    def _complete(self, report, error):
        self._busy = False
        if self._refresh_pending:
            self._refresh_pending = False
            self.refresh(force=True)
            return False
        self.spinner.stop()
        self.run_button.set_sensitive(True)
        self.run_button.set_label(_('Run Again'))
        if error is not None:
            self.status_label.set_label(
                _('Check failed — previous report shown') if self._report else _('The check could not be completed')
            )
            if self._report is None:
                self.sidebar_box.set_visible(False)
                self.sidebar_separator.set_visible(False)
                self.detail_placeholder.set_title(_('Ready to check'))
            self._show_error(without_progress(error))
            return False

        self._report = report
        # The check completed, so its stderr is mostly progress text. All of it
        # stays in the raw output.
        self._show_error(reported_errors(report.warnings))
        self.status_label.set_label(_('Warnings found') if report.issues else _('No problems found'))
        if report.tier is not None:
            self.status_label.set_label(self.status_label.get_label() + ' — ' +
                                        _('Support tier: {tier}').format(tier=report.tier))
        self.raw_view.get_buffer().set_text(report.raw_output)
        self.raw_expander.set_visible(True)
        self.copy_button.set_sensitive(bool(report.raw_output))
        self.export_button.set_sensitive(bool(report.raw_output))
        self._update_fix_all_banner(report)
        self._build_list(report)
        return False

    def _show_error(self, text):
        self.error_label.set_label(text)
        self.error_label.set_visible(bool(text))

    def _build_list(self, report):
        """Rebuild the grouped list and revalidate the selection.

        The list is grouped by severity in display order. The previous selection is
        captured from the live list before it is rebuilt, then kept when its issue is
        still present (it may have moved), dropped when it resolved, and defaults to
        the first issue otherwise. The list grabs focus so up/down navigates findings.
        """
        previous = self._rows.get(self.findings_list.get_selected_row())
        previous_content_id = previous.content_id if previous is not None else None

        while child := self.findings_list.get_first_child():
            self.findings_list.remove(child)
        self._rows.clear()

        severities = {'warning': _('Warning'), 'error': _('Error'),
                      'unsupported': _('Unsupported configuration')}
        prefix_icons = {
            'warning': 'dialog-warning-symbolic',
            'error': 'dialog-error-symbolic',
            'unsupported': 'dialog-error-symbolic',
        }
        for _key, group in severity_groups(report.issues):
            for issue in group:
                row = Adw.ActionRow(title=issue.title,
                                    subtitle=severities.get(issue.severity, issue.severity),
                                    use_markup=False)
                icon = Gtk.Image.new_from_icon_name(prefix_icons.get(issue.severity, 'dialog-warning-symbolic'))
                if issue.severity in ('error', 'unsupported'):
                    icon.add_css_class('error')
                else:
                    icon.add_css_class('warning')
                row.add_prefix(icon)
                self.findings_list.append(row)
                self._rows[row] = issue

        has_issues = bool(report.issues)
        self.findings_list.set_visible(has_issues)
        self.sidebar_box.set_visible(has_issues)
        self.sidebar_separator.set_visible(has_issues)

        desired = select_after_reload(previous_content_id, report.issues)
        selected_row = None
        if desired is not None:
            for row, issue in self._rows.items():
                if issue.content_id == desired.content_id:
                    selected_row = row
                    break
        self.findings_list.unselect_all()
        if selected_row is not None:
            self.findings_list.select_row(selected_row)
            self._render_detail(self._rows.get(selected_row))
        if report.issues:
            self.findings_list.grab_focus()
        else:
            self._render_detail(None)

    def _on_row_selected(self, _list_box, row):
        self._render_detail(self._rows.get(row) if row is not None else None)

    def _clear_detail_blocks(self):
        self._fix_widgets.clear()
        while child := self.detail_blocks.get_first_child():
            self.detail_blocks.remove(child)

    def _copy_text(self, text):
        clipboard = self.get_clipboard()
        if clipboard is not None:
            clipboard.set(text)

    def _render_blocks(self, blocks):
        for block in blocks:
            if block.caption:
                caption_lbl = Gtk.Label(label=block.caption, xalign=0.0, wrap=True)
                caption_lbl.add_css_class('heading')
                caption_lbl.set_margin_top(6)
                self.detail_blocks.append(caption_lbl)

            if block.type == 'prose':
                text = '\n'.join(block.value)
                if text.strip():
                    lbl = Gtk.Label(label=text, xalign=0.0, wrap=True, selectable=True)
                    lbl.add_css_class('body')
                    self.detail_blocks.append(lbl)

            elif block.type == 'command':
                for step in block.value:
                    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                    card.add_css_class('card')
                    card.set_margin_top(4)
                    card.set_margin_bottom(4)

                    inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
                    inner.set_margin_start(14)
                    inner.set_margin_end(10)
                    inner.set_margin_top(10)
                    inner.set_margin_bottom(10)

                    term_icon = Gtk.Image.new_from_icon_name('utilities-terminal-symbolic')
                    term_icon.set_valign(Gtk.Align.CENTER)
                    term_icon.add_css_class('dim-label')
                    inner.append(term_icon)

                    cmd_lbl = Gtk.Label(label=step.display_command, xalign=0.0, wrap=True, selectable=True)
                    cmd_lbl.set_hexpand(True)
                    cmd_lbl.add_css_class('monospace')
                    inner.append(cmd_lbl)

                    copy_btn = Gtk.Button.new_from_icon_name('edit-copy-symbolic')
                    copy_btn.set_valign(Gtk.Align.CENTER)
                    copy_label = _('Copy Command')
                    copy_btn.set_tooltip_text(copy_label)
                    copy_btn.update_property([Gtk.AccessibleProperty.LABEL], [copy_label])
                    copy_btn.add_css_class('flat')
                    copy_btn.connect('clicked', lambda _btn, cmd=step.display_command: self._copy_text(cmd))
                    inner.append(copy_btn)

                    card.append(inner)

                    if block.is_runnable:
                        self._add_fix_controls(inner, card, block)
                        auto_note = Gtk.Label(
                            label=_('Tavern can run this safe Homebrew fix for you automatically.'),
                            xalign=0.0, wrap=True,
                        )
                        auto_note.add_css_class('caption')
                        auto_note.add_css_class('dim-label')
                        auto_note.set_margin_start(14)
                        auto_note.set_margin_end(14)
                        auto_note.set_margin_bottom(8)
                        card.append(auto_note)
                    else:
                        note = (_('Requires administrator privileges — copy and run in Terminal')
                                if step.needs_admin else _('Run in Terminal — copy this command'))
                        label = Gtk.Label(label=note, xalign=0.0, wrap=True)
                        label.add_css_class('caption')
                        label.set_margin_start(14)
                        label.set_margin_end(14)
                        label.set_margin_bottom(8)
                        card.append(label)

                    self.detail_blocks.append(card)

            elif block.type == 'data':
                if block.value:
                    data_list = Gtk.ListBox()
                    data_list.add_css_class('boxed-list')
                    data_list.set_selection_mode(Gtk.SelectionMode.NONE)

                    for item in block.value:
                        row = Adw.ActionRow(title=item, selectable=True, use_markup=False)
                        copy_btn = Gtk.Button.new_from_icon_name('edit-copy-symbolic')
                        copy_btn.set_valign(Gtk.Align.CENTER)
                        copy_label = _('Copy Item')
                        copy_btn.set_tooltip_text(copy_label)
                        copy_btn.update_property([Gtk.AccessibleProperty.LABEL], [copy_label])
                        copy_btn.add_css_class('flat')
                        copy_btn.connect('clicked', lambda _btn, text=item: self._copy_text(text))
                        row.add_suffix(copy_btn)
                        data_list.append(row)

                    self.detail_blocks.append(data_list)

            elif block.type == 'link':
                if block.value:
                    link_list = Gtk.ListBox()
                    link_list.add_css_class('boxed-list')
                    link_list.set_selection_mode(Gtk.SelectionMode.NONE)

                    for link in block.value:
                        row = Adw.ActionRow(
                            title=link.url,
                            subtitle=_('Action required') if link.role == 'action' else _('Reference documentation'),
                            use_markup=False,
                        )
                        link_btn = web_link_button(link.url, _('Open'))
                        link_btn.set_valign(Gtk.Align.CENTER)
                        row.add_suffix(link_btn)
                        link_list.append(row)

                    self.detail_blocks.append(link_list)

    def _add_fix_controls(self, inner, card, block):
        key = block.runnable_step.display_command
        button = Gtk.Button(label=_('Fix'), valign=Gtk.Align.CENTER)
        button.add_css_class('suggested-action')
        button.add_css_class('pill')
        button.connect('clicked', lambda _button: self._submit_fix(block))
        inner.append(button)
        spinner = Gtk.Spinner()
        inner.append(spinner)
        status = Gtk.Label(xalign=0.0, wrap=True, selectable=True)
        status.set_margin_start(14)
        status.set_margin_end(14)
        status.set_margin_bottom(8)
        card.append(status)
        progress = Gtk.ProgressBar()
        card.append(progress)
        self._fix_widgets.setdefault(key, []).append((button, spinner, status, progress))
        self._update_fix(key)

    def _update_fix(self, key):
        task = self._fix_tasks.get(key)
        active = task is not None and task.is_active
        for button, spinner, status, progress in self._fix_widgets.get(key, ()):
            button.set_sensitive(self._task_manager is not None and not active)
            spinner.set_spinning(active)
            spinner.set_visible(active)
            progress.set_visible(active)
            progress.set_fraction(task.progress if task is not None else 0.0)
            text = (task.error_detail or task.status_text) if task is not None else ''
            status.set_label(text)
            status.set_visible(bool(text))
            if task is not None and task.error_detail:
                status.add_css_class('error')
            else:
                status.remove_css_class('error')

    def _update_fix_all_banner(self, report):
        if not hasattr(self, 'fix_all_banner') or self.fix_all_banner is None:
            return
        runnable_count = sum(1 for issue in report.issues if issue.is_runnable) if report else 0
        if runnable_count:
            self.fix_all_banner.set_title(gettext.ngettext(
                '{count} issue can be fixed automatically',
                '{count} issues can be fixed automatically', runnable_count).format(count=runnable_count))
        self.fix_all_banner.set_revealed(runnable_count > 0 and self._task_manager is not None)

    def _on_fix_all_clicked(self, _banner):
        if self._report is None or self._task_manager is None:
            return
        for issue in self._report.issues:
            for block in issue.blocks:
                if block.is_runnable:
                    self._submit_fix(block)

    def _submit_fix(self, block):
        # Recheck the parser's rule at the action boundary, including multi-step blocks.
        if not block.is_runnable or self._task_manager is None:
            return
        step = block.runnable_step
        key = step.display_command
        previous = self._fix_tasks.get(key)
        if previous is not None and previous.is_active:
            return
        task = self._task_manager.submit_command(step.arguments, title=key)
        task.operation = key
        self._fix_tasks[key] = task
        changed = task.connect('notify', lambda *_args: self._update_fix(key))

        def finished(task, success):
            task.disconnect(changed)
            task.disconnect(done)
            self._update_fix(key)
            if success:
                if self._busy:
                    self._refresh_pending = True
                else:
                    self.refresh(force=True)

        done = task.connect('finished', finished)
        self._update_fix(key)

    def _render_detail(self, issue):
        if issue is None:
            self.detail_placeholder.set_description('')
            if self._report and not self._report.issues:
                self.detail_placeholder.set_title(_('No problems found'))
                self.detail_placeholder.set_description(_('Your system is ready to brew.'))
            elif self._report and self._report.issues:
                self.detail_placeholder.set_title(_('Select an issue to see its details'))
            else:
                self.detail_placeholder.set_title(_('Ready to check'))
            self.detail_placeholder.set_visible(True)
            self.detail_content.set_visible(False)
            self._clear_detail_blocks()
            return

        self.detail_placeholder.set_visible(False)
        self.detail_content.set_visible(True)
        self.detail_title.set_label(issue.title)
        severities = {
            'warning': _('Warning'),
            'error': _('Error'),
            'unsupported': _('Unsupported configuration'),
        }
        self.detail_severity.set_label(severities.get(issue.severity, issue.severity))
        self.detail_severity.remove_css_class('font-badge')
        self.detail_severity.remove_css_class('error')
        self.detail_severity.remove_css_class('warning')
        self.detail_severity.remove_css_class('doctor-badge-warning')
        self.detail_severity.remove_css_class('doctor-badge-error')
        if issue.severity == 'warning':
            self.detail_severity.add_css_class('doctor-badge-warning')
        else:
            self.detail_severity.add_css_class('doctor-badge-error')

        self.detail_body.set_label(issue.body)
        self._clear_detail_blocks()
        if issue.blocks:
            self.detail_body.set_visible(False)
            self._render_blocks(issue.blocks)
        else:
            self.detail_body.set_visible(True)

    def _copy_output(self, _button):
        if self._report is not None:
            self._copy_text(self._report.raw_output)

    def _export_report(self, _button):
        """Tell the user what the file will contain, then ask where to save it."""
        if self._report is None:
            return
        # Taken now, so a check that completes meanwhile does not change the file.
        text = export_text(self._report)
        dialog = Adw.AlertDialog(
            heading=_('Export Doctor Report?'),
            body=_('The file contains the findings and the complete raw output. Nothing is removed, '
                   'so it can include local paths, your user name and private tap names. '
                   'Review the file before sharing.'))
        dialog.add_response('cancel', _('Cancel'))
        dialog.add_response('save', _('Save…'))
        dialog.set_response_appearance('save', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('save')
        dialog.set_close_response('cancel')

        def on_response(_dialog, response):
            if response == 'save':
                self._choose_export_file(text)

        dialog.connect('response', on_response)
        dialog.present(self.get_root())

    def _choose_export_file(self, text):
        def written(file, result):
            try:
                file.replace_contents_finish(result)
            except GLib.Error as error:
                self._show_export_error(error)

        def chosen(dialog, result):
            try:
                file = dialog.save_finish(result)
            except GLib.Error as error:
                if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    self._show_export_error(error)
                return
            file.replace_contents_bytes_async(
                GLib.Bytes.new(text.encode('utf-8', 'replace')), None, False,
                Gio.FileCreateFlags.NONE, None, written)

        dialog = Gtk.FileDialog(title=_('Export Doctor Report'), initial_name=EXPORT_FILE_NAME)
        dialog.save(self.get_root(), None, chosen)

    def _show_export_error(self, error):
        dialog = Adw.AlertDialog(heading=_('Could Not Save Report'), body=error.message)
        dialog.add_response('close', _('Close'))
        dialog.present(self.get_root())

    def _show_config(self, _button):
        from .command_dialog import show_command
        show_command(self.get_root(), _('Homebrew Configuration'),
                     _('Includes platform and sandbox diagnostics, including Landlock when available. '
                       'Review local paths and account details before sharing.'), args=('config',),
                     runner=self._runner)
