"""The Doctor page renders reports and retries without real Homebrew calls."""
import time
from types import SimpleNamespace

import pytest
from gi.repository import Adw, Gio, GLib, Gtk

from tavern import doctor, doctor_page
from tavern.doctor import (
    parse_report, DoctorReport, DoctorIssue, DoctorBlock, DoctorFixStep, DoctorLink
)


def test_brew_doctor_heading_uses_title_2_style():
    page = doctor_page.TavernDoctorPage()
    heading = next(
        widget for widget in _walk(page)
        if isinstance(widget, Gtk.Label) and widget.get_label() == 'Brew Doctor'
    )

    assert heading.has_css_class('title-2')
    assert not heading.has_css_class('title-1')


def test_findings_list_is_a_navigation_sidebar():
    page = doctor_page.TavernDoctorPage()

    assert page.findings_list.has_css_class('navigation-sidebar')
    assert not page.findings_list.has_css_class('boxed-list')


def test_detail_placeholder_is_a_status_page_for_each_state():
    page = doctor_page.TavernDoctorPage()
    placeholder = page.detail_placeholder

    assert isinstance(placeholder, Adw.StatusPage)
    # Without a minimum height the page clips itself under the findings at 360px.
    assert placeholder.measure(Gtk.Orientation.VERTICAL, 312)[0] >= 260
    assert placeholder.get_title() == 'Ready to check'
    page._complete(parse_report('Warning: example\n', 1), None)
    page.findings_list.unselect_all()
    assert placeholder.get_title() == 'Select an issue to see its details'
    page._complete(parse_report('Ready to brew', 0), None)
    assert placeholder.get_visible()
    assert placeholder.get_title() == 'No problems found'
    assert placeholder.get_description() == 'Your system is ready to brew.'


def test_report_error_and_recovery(monkeypatch):
    page = doctor_page.TavernDoctorPage()
    report = parse_report('Warning: <unsafe markup>\n  brew cleanup\n', 1)
    page._complete(report, None)
    assert page.status_label.get_label() == 'Warnings found'
    row = page.findings_list.get_first_child()
    assert row.get_title() == '<unsafe markup>'
    assert not row.get_use_markup()
    assert page.copy_button.get_sensitive()
    copied = []
    monkeypatch.setattr(page, 'get_clipboard', lambda: SimpleNamespace(set=copied.append))
    page._copy_output(None)
    assert copied == [report.raw_output]
    page._complete(None, 'Timed out')
    assert page.error_label.get_visible()
    assert page._report is report
    assert 'previous report shown' in page.status_label.get_label()
    page._complete(parse_report('Ready to brew', 0), None)
    assert page.status_label.get_label() == 'No problems found'
    assert not page.findings_list.get_visible()


def test_progress_text_of_a_good_check_is_not_an_error():
    """brew writes download progress to stderr even when the check works (#441, D3)."""
    progress = '==> Downloading https://formulae.brew.sh/api/cask.jws.json\n######## 100.0%\n'
    page = doctor_page.TavernDoctorPage()

    page._complete(DoctorReport((), '{}\n\n' + progress, 1, progress), None)

    assert not page.error_label.get_visible()
    buffer = page.raw_view.get_buffer()
    assert progress in buffer.get_text(*buffer.get_bounds(), False)

    stderr = progress + '\x1b[31mError:\x1b[0m Failed to read the tap\n'
    page._complete(DoctorReport((), stderr, 1, stderr), None)

    assert page.error_label.get_visible()
    assert page.error_label.get_label() == 'Error: Failed to read the tap'


def test_failed_check_shows_the_failure_without_progress_text():
    page = doctor_page.TavernDoctorPage()

    page._complete(None, 'Invalid Homebrew diagnostic JSON\n==> Downloading https://example.org\n'
                         '#=#=#\n######## 100.0%\ncurl: (6) Could not resolve host')

    assert page.error_label.get_visible()
    assert page.error_label.get_label() == (
        'Invalid Homebrew diagnostic JSON\ncurl: (6) Could not resolve host')


@pytest.mark.parametrize('line', [
    '==> Downloading https://formulae.brew.sh/api/formula.jws.json',
    '==> Downloading from https://ghcr.io/v2/homebrew/core/portable-ruby/blobs/sha256:0',
    '==> Fetching downloads for: portable-ruby',
    '==> Pouring portable-ruby-3.4.5.x86_64_linux.bottle.tar.gz',
    '==> Auto-updating Homebrew...',
    '==> Auto-updated Homebrew!',
    '==> Updating Homebrew...',
    '==> Updated Homebrew from 4.6.0 (abc) to 4.6.1 (def).',
    '==> Tapping homebrew/core',
    '\x1b[34m==>\x1b[0m \x1b[1mDownloading https://example.org\x1b[0m',
    '\u2714\ufe0e JSON API cask.jws.json',
    '######## 100.0%',
])
def test_known_progress_lines_are_not_failure_text(line):
    assert doctor.without_progress(line + '\ncurl: (6) no host') == 'curl: (6) no host'


@pytest.mark.parametrize('line', [
    '==> Error: Failed to read the tap',
    '==> Permission denied @ rb_sysopen',
    '==> Downloading failed: connection reset',
    '==> Downloading https://example.org failed',
    '==> Tapping homebrew/core failed',
    '\u2718 JSON API cask.jws.json',
])
def test_other_marked_lines_stay_in_the_failure_text(line):
    """``==>`` alone does not make a line progress: it can be the only detail."""
    page = doctor_page.TavernDoctorPage()

    page._complete(None, '==> Downloading https://example.org\n' + line)

    assert page.error_label.get_visible()
    assert page.error_label.get_label() == line


def test_marked_error_of_a_good_check_is_shown():
    assert doctor.reported_errors(
        '==> Downloading https://example.org\n==> Error: Failed to read the tap\n'
    ) == '==> Error: Failed to read the tap'


def test_failure_with_only_progress_text_states_the_exit_status():
    with pytest.raises(doctor.DoctorError, match='^brew doctor exited with status 1$'):
        parse_report('==> Downloading https://example.org\n######## 100.0%\n', 1)


@pytest.mark.parametrize('count, title', [
    (1, '1 issue can be fixed automatically'),
    (2, '2 issues can be fixed automatically'),
])
def test_fix_all_banner_uses_the_plural_forms_of_the_catalog(monkeypatch, count, title):
    forms = []
    monkeypatch.setattr(doctor_page.gettext, 'ngettext',
                        lambda one, many, n: forms.append(n) or (one if n == 1 else many))
    page = doctor_page.TavernDoctorPage()

    page._update_fix_all_banner(SimpleNamespace(issues=[SimpleNamespace(is_runnable=True)] * count))

    assert page.fix_all_banner.get_title() == title
    assert forms == [count]


def test_refresh_suppresses_duplicate_runs_and_delivers_on_main_loop(monkeypatch):
    callbacks = []
    workers = []
    calls = []
    report = parse_report('Ready to brew', 0)
    service = SimpleNamespace(load=lambda **kwargs: calls.append(kwargs) or report)
    page = doctor_page.TavernDoctorPage(service=service)
    monkeypatch.setattr(doctor_page.threading, 'Thread', lambda **kwargs: SimpleNamespace(start=lambda: workers.append(kwargs['target'])))
    monkeypatch.setattr(doctor_page.GLib, 'idle_add', lambda *args: callbacks.append(args))
    page.refresh(force=True)
    page.refresh(force=True)
    assert len(workers) == 1
    assert not page.run_button.get_sensitive()
    workers[0]()
    assert calls == [{'force': True}]
    assert page._report is None
    callback, *args = callbacks[0]
    assert callback(*args) is False
    assert page._report is report
    assert page.run_button.get_sensitive()


def test_runner_requests_structured_output_and_preserves_warnings(monkeypatch):
    calls = []
    monkeypatch.setattr('tavern.brew_env.is_brew_available', lambda: True)
    result = SimpleNamespace(stdout='{"findings": [], "tier": 1}', stderr='Extra warning', returncode=0)
    def runner(*args, **kwargs):
        return calls.append((args, kwargs)) or result
    assert doctor.run_doctor(runner) is result
    assert calls == [((('doctor', '--json'),), {'timeout': 60})]


def test_runner_falls_back_only_for_unsupported_json(monkeypatch):
    calls = []
    monkeypatch.setattr('tavern.brew_env.is_brew_available', lambda: True)
    def run(args, **kwargs):
        calls.append(args)
        if '--json' in args:
            return SimpleNamespace(stdout='', stderr='Error: invalid option: --json', returncode=1)
        return SimpleNamespace(stdout='', stderr='Warning: Unlinked kegs', returncode=1)
    result = doctor.run_doctor(run)
    assert calls == [('doctor', '--json'), ('doctor',)]
    assert result.stdout == 'Warning: Unlinked kegs'
    assert result.stderr == ''


def _report(*issues):
    return DoctorReport(issues=tuple(issues), raw_output='raw')


def _titles(page):
    titles = []
    child = page.findings_list.get_first_child()
    while child is not None:
        titles.append(child.get_title())
        child = child.get_next_sibling()
    return titles


def _by_title(page, title):
    child = page.findings_list.get_first_child()
    while child is not None:
        if child.get_title() == title:
            return child
        child = child.get_next_sibling()
    return None


def test_list_grouped_by_severity_in_display_order():
    page = doctor_page.TavernDoctorPage()
    page._complete(_report(
        DoctorIssue('warn', 'body', 'warning'),
        DoctorIssue('unsupported', 'body', 'unsupported'),
        DoctorIssue('error', 'body', 'error'),
    ), None)
    # Display order is unsupported, then error, then warning.
    assert _titles(page) == ['unsupported', 'error', 'warn']


def test_selection_follows_issue_when_reordered():
    page = doctor_page.TavernDoctorPage()
    page._complete(_report(
        DoctorIssue('first', 'b1', 'warning'),
        DoctorIssue('second', 'b2', 'error'),
    ), None)
    second = _by_title(page, 'second')
    page.findings_list.select_row(second)

    # Reload with the issues in a different order; selection follows it.
    page._complete(_report(
        DoctorIssue('second', 'b2', 'error'),
        DoctorIssue('first', 'b1', 'warning'),
    ), None)
    selected = page.findings_list.get_selected_row()
    assert selected is not None
    assert selected.get_title() == 'second'


def test_selection_dropped_and_defaults_to_first_when_resolved():
    page = doctor_page.TavernDoctorPage()
    page._complete(_report(
        DoctorIssue('keep', 'b1', 'warning'),
        DoctorIssue('gone', 'b2', 'error'),
    ), None)
    gone = _by_title(page, 'gone')
    page.findings_list.select_row(gone)

    # 'gone' resolved on reload: selection falls back to the first issue.
    page._complete(_report(DoctorIssue('keep', 'b1', 'warning')), None)
    selected = page.findings_list.get_selected_row()
    assert selected is not None
    assert selected.get_title() == 'keep'


def test_detail_panels_selected_issue():
    page = doctor_page.TavernDoctorPage()
    page._complete(_report(DoctorIssue('Broken tap', 'Repair it now', 'error')), None)
    assert page.detail_placeholder.get_visible() is False
    assert page.detail_content.get_visible() is True
    assert page.detail_title.get_label() == 'Broken tap'
    assert page.detail_severity.get_label() == 'Error'
    assert page.detail_body.get_label() == 'Repair it now'


def test_detail_shows_placeholder_without_issues():
    page = doctor_page.TavernDoctorPage()
    page._complete(_report(), None)
    assert page.detail_placeholder.get_visible() is True
    assert page.detail_content.get_visible() is False


def test_issue_title_is_not_parsed_as_markup():
    # Regression: an issue title containing markup must render literally.
    page = doctor_page.TavernDoctorPage()
    page._complete(_report(DoctorIssue('<markup>', 'body', 'warning')), None)
    row = page.findings_list.get_first_child()
    assert row.get_title() == '<markup>'
    assert row.get_use_markup() is False


def test_detail_renders_structured_blocks(monkeypatch):
    page = doctor_page.TavernDoctorPage()
    copied = []
    monkeypatch.setattr(page, 'get_clipboard', lambda: SimpleNamespace(set=copied.append))

    blocks = (
        DoctorBlock(type='prose', value=('Some explanation',), caption='Caption:'),
        DoctorBlock(type='command', value=(DoctorFixStep('brew cleanup', ('cleanup',), needs_admin=False),)),
        DoctorBlock(type='command', value=(DoctorFixStep('sudo chown -R me /opt', None, needs_admin=True),)),
        DoctorBlock(type='data', value=('/path/one', '/path/two')),
        DoctorBlock(type='link', value=(DoctorLink('https://example.com', 'action'),)),
    )
    issue = DoctorIssue('Issue with blocks', 'raw body', 'warning', blocks=blocks)
    page._complete(_report(issue), None)

    assert page.detail_content.get_visible() is True
    assert page.detail_body.get_visible() is False
    assert page.detail_body.get_label() == 'raw body'
    assert page.detail_blocks.get_first_child() is not None

    page._copy_text('test-copy')
    assert copied == ['test-copy']


def test_copy_buttons_have_accessible_labels(monkeypatch):
    from gi.repository import Gtk

    labels = []
    monkeypatch.setattr(
        Gtk.Button, 'update_property',
        lambda button, properties, values: labels.append(
            (button.get_tooltip_text(), properties, values)),
    )
    page = doctor_page.TavernDoctorPage()
    page._render_blocks((
        DoctorBlock(type='command', value=(
            DoctorFixStep('brew cleanup', ('cleanup',), needs_admin=False),
        )),
        DoctorBlock(type='data', value=('/path/to/item',)),
    ))

    assert labels == [
        ('Copy Command', [Gtk.AccessibleProperty.LABEL], ['Copy Command']),
        ('Copy Item', [Gtk.AccessibleProperty.LABEL], ['Copy Item']),
    ]


def test_link_block_opens_only_web_links(monkeypatch):
    from gi.repository import Gtk
    launched = []
    monkeypatch.setattr(Gtk.UriLauncher, 'launch',
                        lambda self, parent, *args: launched.append(self.get_uri()))
    page = doctor_page.TavernDoctorPage()
    links = (DoctorLink('https://example.com/fix', 'action'),
             DoctorLink('file:///etc/passwd', 'reference'))
    issue = DoctorIssue('Issue with links', 'raw body', 'warning',
                        blocks=(DoctorBlock(type='link', value=links),))
    page._complete(_report(issue), None)

    web, other = [widget for widget in _walk(page.detail_blocks)
                  if isinstance(widget, Gtk.LinkButton)]
    assert web.get_sensitive()
    assert not other.get_sensitive()
    for button in (web, other):
        # True means the default handler, which opens any scheme, did not run.
        assert button.emit('activate-link') is True
    assert launched == ['https://example.com/fix']


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def _fix_buttons(page):
    from gi.repository import Gtk
    return [widget for widget in _walk(page.detail_blocks)
            if isinstance(widget, Gtk.Button) and widget.get_label() == 'Fix']


def _fix_page():
    from tavern.task_manager import Task
    tasks = []

    def submit(args, title):
        task = Task(None, args[0], packages=[], command=args, title=title)
        tasks.append(task)
        return task

    page = doctor_page.TavernDoctorPage(task_manager=SimpleNamespace(submit_command=submit))
    report = parse_report('Warning: Cleanup\n  brew cleanup\n\nWarning: Links\n  brew link foo\n', 1)
    page._complete(report, None)
    return page, tasks, report


def test_fix_queues_argv_once_and_tracks_progress_across_selection():
    page, tasks, report = _fix_page()
    button, = _fix_buttons(page)
    button.emit('clicked')
    # Even a stale/programmatic duplicate click must be suppressed.
    button.emit('clicked')
    assert len(tasks) == 1
    task = tasks[0]
    assert task.command == ('cleanup',)
    assert task.title == task.operation == 'brew cleanup'
    assert not button.get_sensitive()
    task._set_running()
    task._update_phase('Removing…', 0.5)
    page.findings_list.select_row(_by_title(page, 'Links'))
    assert _fix_buttons(page)[0].get_sensitive()
    page.findings_list.select_row(_by_title(page, 'Cleanup'))
    button, = _fix_buttons(page)
    assert not button.get_sensitive()
    _, spinner, status, progress = page._fix_widgets['brew cleanup'][0]
    assert spinner.get_spinning()
    assert status.get_label() == 'Removing…'
    assert progress.get_fraction() == 0.5
    # A reload reconstructs controls but preserves the same command state.
    page._complete(report, None)
    assert not _fix_buttons(page)[0].get_sensitive()


def test_failed_fix_stays_inline_and_can_be_retried(monkeypatch):
    page, tasks, _ = _fix_page()
    refreshes = []
    monkeypatch.setattr(page, 'refresh', lambda **kwargs: refreshes.append(kwargs))
    _fix_buttons(page)[0].emit('clicked')
    tasks[0]._set_failed('<literal error>')
    button, spinner, status, progress = page._fix_widgets['brew cleanup'][0]
    assert button.get_sensitive()
    assert status.get_label() == '<literal error>'
    assert status.has_css_class('error')
    assert not spinner.get_visible()
    assert not progress.get_visible()
    assert not refreshes
    button.emit('clicked')
    assert len(tasks) == 2
    assert page._fix_tasks['brew cleanup'] is tasks[1]
    assert not status.has_css_class('error')
    tasks[1]._set_completed()
    assert refreshes == [{'force': True}]


def test_cancelled_fix_can_retry_without_refresh(monkeypatch):
    page, tasks, _ = _fix_page()
    refreshes = []
    monkeypatch.setattr(page, 'refresh', lambda **kwargs: refreshes.append(kwargs))
    _fix_buttons(page)[0].emit('clicked')
    tasks[0]._set_cancelled()
    assert _fix_buttons(page)[0].get_sensitive()
    assert not refreshes


def test_non_runnable_blocks_are_copy_only(monkeypatch):
    page, tasks, _ = _fix_page()
    copied = []
    monkeypatch.setattr(page, '_copy_text', copied.append)
    for body in ('  sudo brew cleanup', '  brew cleanup\n  brew autoremove',
                 '  brew cleanup && brew autoremove', '  rm /tmp/example'):
        report = parse_report('Warning: Manual fix\n' + body, 1)
        page._complete(report, None)
        assert not _fix_buttons(page)
        block = report.issues[0].blocks[0]
        page._submit_fix(block)
        assert not tasks
        from gi.repository import Gtk
        notes = [w.get_label() for w in _walk(page.detail_blocks) if isinstance(w, Gtk.Label)]
        assert any('Terminal' in note for note in notes)
        copies = [w for w in _walk(page.detail_blocks)
                  if isinstance(w, Gtk.Button) and w.get_tooltip_text() == 'Copy Command']
        copies[0].emit('clicked')
        assert copied[-1] == block.value[0].display_command


def test_success_during_check_forces_another_report(monkeypatch):
    page, tasks, report = _fix_page()
    workers = []
    monkeypatch.setattr(doctor_page.threading, 'Thread',
                        lambda **kwargs: SimpleNamespace(start=lambda: workers.append(kwargs['target'])))
    _fix_buttons(page)[0].emit('clicked')
    page.refresh()
    tasks[0]._set_completed()
    assert page._refresh_pending
    assert len(workers) == 1
    page._complete(report, None)
    assert len(workers) == 2
    assert page._busy
    assert not page._refresh_pending


def test_identical_commands_share_inflight_state():
    page, tasks, _ = _fix_page()
    report = parse_report('Warning: First\n  brew cleanup\n\nWarning: Second\n  brew cleanup', 1)
    page._complete(report, None)
    _fix_buttons(page)[0].emit('clicked')
    page.findings_list.select_row(_by_title(page, 'Second'))
    _fix_buttons(page)[0].emit('clicked')
    assert len(tasks) == 1
    assert not _fix_buttons(page)[0].get_sensitive()


def test_fix_requires_shared_task_manager():
    page = doctor_page.TavernDoctorPage()
    report = parse_report('Warning: Cleanup\n  brew cleanup', 1)
    page._complete(report, None)
    button, = _fix_buttons(page)
    assert not button.get_sensitive()
    block = report.issues[0].blocks[0]
    page._submit_fix(block)
    assert not page._fix_tasks
    page.set_task_manager(SimpleNamespace())
    assert button.get_sensitive()


def _export(monkeypatch, page, target, *, save_error=None):
    """Click Export and record the dialogs; ``target`` is the file the user picks."""
    alerts, saves = [], []
    monkeypatch.setattr(Adw.AlertDialog, 'present', lambda self, *_args: alerts.append(self))

    def save(dialog, _parent, _cancellable, callback):
        saves.append(dialog.get_initial_name())
        callback(dialog, None)

    def save_finish(_dialog, _result):
        if save_error is not None:
            raise save_error
        return Gio.File.new_for_path(str(target))

    monkeypatch.setattr(Gtk.FileDialog, 'save', save)
    monkeypatch.setattr(Gtk.FileDialog, 'save_finish', save_finish)
    page.export_button.emit('clicked')
    return alerts, saves


def _iterate_until(condition):
    deadline = time.monotonic() + 5
    while not condition() and time.monotonic() < deadline:
        GLib.MainContext.default().iteration(False)
    assert condition()


def test_export_saves_the_report_after_the_user_accepts_the_notice(monkeypatch, tmp_path):
    page = doctor_page.TavernDoctorPage(runner=lambda *_args, **_kwargs: pytest.fail('ran brew'))
    assert not page.export_button.get_sensitive()
    report = parse_report('Warning: Stray dylibs\n  /home/me/lib/a.dylib\n', 1)
    page._complete(report, None)
    assert page.export_button.get_sensitive()
    target = tmp_path / 'report.txt'

    alerts, saves = _export(monkeypatch, page, target)

    assert len(alerts) == 1
    assert 'local paths' in alerts[0].get_body()
    assert saves == []
    # A check that completes while the notice is open does not change the export.
    page._complete(parse_report('Ready to brew', 0), None)
    alerts[0].emit('response', 'save')
    assert saves == ['tavern-doctor-report.txt']
    expected = doctor.export_text(report).encode()
    _iterate_until(lambda: target.exists() and target.read_bytes() == expected)
    assert len(alerts) == 1


def test_export_is_available_for_a_report_with_empty_raw_output(monkeypatch, tmp_path):
    """`brew doctor` can succeed and print nothing; that is still a report."""
    page = doctor_page.TavernDoctorPage()
    report = parse_report('', 0)
    page._complete(report, None)

    assert page.export_button.get_sensitive()
    assert not page.copy_button.get_sensitive()  # there is no text to copy

    target = tmp_path / 'report.txt'
    alerts, _saves = _export(monkeypatch, page, target)
    alerts[0].emit('response', 'save')
    expected = doctor.export_text(report).encode()
    _iterate_until(lambda: target.exists() and target.read_bytes() == expected)


def test_export_availability_follows_the_report_when_a_check_fails():
    page = doctor_page.TavernDoctorPage()
    page._complete(None, 'Timed out')
    assert not page.export_button.get_sensitive()

    page._complete(parse_report('', 0), None)
    page._complete(None, 'Timed out')
    assert page.export_button.get_sensitive()  # the previous report is still shown


def test_export_cancelled_at_the_notice_opens_no_file_dialog(monkeypatch, tmp_path):
    page = doctor_page.TavernDoctorPage()
    page._complete(parse_report('Ready to brew', 0), None)
    alerts, saves = _export(monkeypatch, page, tmp_path / 'report.txt')

    alerts[0].emit('response', 'cancel')

    assert saves == []


def test_export_dismissed_file_dialog_is_not_an_error(monkeypatch, tmp_path):
    page = doctor_page.TavernDoctorPage()
    page._complete(parse_report('Ready to brew', 0), None)
    dismissed = GLib.Error.new_literal(
        Gtk.DialogError.quark(), 'Dismissed by user', Gtk.DialogError.DISMISSED)
    alerts, saves = _export(monkeypatch, page, tmp_path / 'report.txt', save_error=dismissed)

    alerts[0].emit('response', 'save')

    assert len(saves) == 1
    assert len(alerts) == 1


def test_export_shows_a_failed_write(monkeypatch, tmp_path):
    page = doctor_page.TavernDoctorPage()
    page._complete(parse_report('Ready to brew', 0), None)
    alerts, _saves = _export(monkeypatch, page, tmp_path / 'missing' / 'report.txt')

    alerts[0].emit('response', 'save')

    _iterate_until(lambda: len(alerts) == 2)
    assert alerts[1].get_heading() == 'Could Not Save Report'
    assert alerts[1].get_body()
