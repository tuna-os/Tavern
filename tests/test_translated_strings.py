"""Text the user sees goes through gettext in a form that a catalog can match (#441, S16)."""
# SPDX-License-Identifier: GPL-3.0-or-later

import ast
import io
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from tavern import (
    brew_commands, brewfile_document, git_forge, maintenance_page, package_details, package_tile,
    tap_page, task_manager, version_history_dialog, window,
)
from tavern.backend import Package
from tavern.task_manager import Task, TaskOperation, TaskStatus

SRC = Path(__file__).resolve().parent.parent / 'src'


def test_gettext_never_gets_an_f_string():
    """``_(f'…')`` looks up the filled-in text, which no catalog can have."""
    offenders = [
        f'{path.name}:{node.lineno}'
        for path in sorted(SRC.glob('*.py'))
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8')))
        if isinstance(node, ast.Call)
        and getattr(node.func, 'id', getattr(node.func, 'attr', '')) in ('_', 'gettext', 'ngettext')
        and any(isinstance(arg, ast.JoinedStr) for arg in node.args)
    ]
    assert offenders == []


def test_launcher_selects_the_domain_of_the_python_modules():
    """``locale.textdomain`` does not change where ``gettext.gettext`` looks."""
    launcher = (SRC / 'tavern.in').read_text(encoding='utf-8')
    assert "\ngettext.textdomain('tavern')\n" in launcher


def test_python_files_with_gettext_are_extracted():
    potfiles = (SRC.parent / 'po' / 'POTFILES.in').read_text(encoding='utf-8').split()
    missing = [path.name for path in sorted(SRC.glob('*.py'))
               if '_ = gettext.gettext' in path.read_text(encoding='utf-8')
               and f'src/{path.name}' not in potfiles]
    assert missing == []


@pytest.fixture
def translated(monkeypatch):
    """Mark each string that a module passes to gettext."""
    for module in (tap_page, package_details, package_tile):
        monkeypatch.setattr(module, '_', lambda text: f'«{text}»')
    monkeypatch.setattr(tap_page, 'ngettext',
                        lambda one, many, n: f'«{one if n == 1 else many}»', raising=False)


def _tap_page_stand_in(messages):
    """The parts of the page that the tap operations use, without Adw.Spinner."""
    button = SimpleNamespace(set_sensitive=lambda _value: None)
    return SimpleNamespace(
        _selected_tap='user/tap', _backend=None,
        add_tap_button=button, add_tap_empty_button=button, remove_tap_button=button,
        emit=lambda _signal, message: messages.append(message))


def test_tap_toasts_are_translated(translated):
    page_class = tap_page.TavernTapPage
    messages = []
    page = _tap_page_stand_in(messages)

    page._backend = SimpleNamespace(
        update_tap_async=lambda _name, done: (done(True, ''), done(False, 'no net\nmore')),
        untap_async=lambda _name, done: (done(True, ''), done(False, 'in use\nmore')),
        untrust_tap_async=lambda _name, done: (done(True, ''), done(False, '')),
        check_tap_trust_async=lambda _name, _done: None,
        tap_async=lambda _name, _done: None)
    page._run_untap = lambda name: page_class._run_untap(page, name)

    page_class.update_selected_tap(page)
    page_class._on_add_dialog_response(page, None, 'add', lambda: 'bad')
    page_class._run_tap(page, 'user/tap')
    page_class._do_tap(page, 'user/tap')
    page_class._on_tap_done(page, 'user/tap', True, '')
    page_class._on_tap_done(page, 'user/tap', False, 'clone failed\nmore')
    page_class._on_remove_tap_response(page, None, 'untrust', 'user/tap')
    page_class._on_remove_tap_response(page, None, 'remove', 'user/tap')

    assert messages == [
        '«Updating user/tap…»', '«Updated user/tap»', '«Failed to update user/tap: no net»',
        '«Invalid tap name — use user/repo format»',
        '«Checking trust for user/tap…»',
        '«Adding tap user/tap…»', '«Added tap user/tap»', '«Failed to add tap: clone failed»',
        '«Removing trust for user/tap…»', '«Removed trust for user/tap»',
        '«Failed to untrust: «Failed»»',
        '«Removing tap user/tap…»', '«Removed tap user/tap»', '«Failed to remove tap: in use»',
    ]


def test_tap_row_package_counts_are_translated(translated):
    packages = [SimpleNamespace(pkg_type='formula'), SimpleNamespace(pkg_type='cask'),
                SimpleNamespace(pkg_type='cask')]
    page = SimpleNamespace(_backend=None)

    row = tap_page.TavernTapPage._make_tap_row(page, 'user/tap', packages)
    empty = tap_page.TavernTapPage._make_tap_row(page, 'user/tap', [])

    assert row.get_subtitle() == '«1 formula», «2 casks»'
    assert empty.get_subtitle() == '«No packages»'


@pytest.mark.parametrize('pkg_type', ['formula', 'cask'])
def test_package_type_is_translated(translated, pkg_type):
    package = Package({'name': 'tool', 'token': 'tool'}, pkg_type)

    details = package_details.TavernPackageDetails(package=package)

    assert details.detail_type_badge.get_label() == f'«{pkg_type}»'
    assert details.detail_desc.get_label() == '«No description available.»'
    assert f'«{pkg_type}»' in package_tile.TavernPackageTile._accessible_label(package)


@pytest.fixture
def catalog(monkeypatch):
    """Give modules a catalog that puts the names and counts before the verb."""
    def install(module, entries):
        monkeypatch.setattr(module, '_', lambda text: entries.get(text, text), raising=False)
        monkeypatch.setattr(module, 'ngettext', lambda one, many, n: entries.get(
            one if n == 1 else many, one if n == 1 else many), raising=False)
    return install


@pytest.mark.parametrize('operation, template', [
    (TaskOperation.INSTALL, 'Installing {name}'),
    (TaskOperation.REMOVE, 'Removing {name}'),
    (TaskOperation.UPGRADE, 'Upgrading {name}'),
])
def test_task_title_is_one_translatable_phrase(catalog, operation, template):
    catalog(task_manager, {template: '{name} <verb>'})

    assert Task(Package({'name': 'fd'}, 'formula'), operation).title == 'fd <verb>'


@pytest.mark.parametrize('operation, template', [
    (TaskOperation.INSTALL, 'Installing {count} packages'),
    (TaskOperation.REMOVE, 'Removing {count} packages'),
    (TaskOperation.UPGRADE, 'Upgrading {count} packages'),
])
def test_batch_task_title_is_one_translatable_phrase(catalog, operation, template):
    catalog(task_manager, {template: '{count} <verb>'})
    packages = [Package({'name': name}, 'formula') for name in ('fd', 'jq')]

    assert Task(packages[0], operation, packages=packages).title == '2 <verb>'


@pytest.mark.parametrize('operation, template', [
    ('install', 'Installed: {name}'),
    ('uninstall', 'Removed: {name}'),
    ('upgrade', 'Upgraded: {name}'),
])
def test_task_toasts_are_translatable_phrases(catalog, operation, template):
    catalog(window, {template: '{name} <done>', '{task}…': '<begin> {task}',
                     '{task}: {status}': '{status} <- {task}'})
    shown = []
    win = SimpleNamespace(
        toast_overlay=SimpleNamespace(add_toast=lambda toast: shown.append(toast.get_title())),
        installed_page=SimpleNamespace(refresh=lambda _backend: None), backend=None)
    task = SimpleNamespace(
        title='Title', package=Package({'name': 'fd'}, 'formula'), operation=operation,
        status=TaskStatus.COMPLETED, status_text='Done')

    window.TavernWindow._on_task_added(win, None, task)
    window.TavernWindow._on_task_finished(win, None, task)
    task.package = None
    window.TavernWindow._on_task_finished(win, None, task)

    assert shown == ['<begin> Title', 'fd <done>', 'Done <- Title']


@pytest.mark.parametrize('action, template', [
    ('start', 'Start: {name}'), ('stop', 'Stop: {name}'), ('restart', 'Restart: {name}')])
def test_service_task_title_is_one_translatable_phrase(catalog, monkeypatch, action, template):
    catalog(maintenance_page, {template: '{name} <verb>'})
    titles = []
    monkeypatch.setattr(maintenance_page, 'show_command',
                        lambda _root, title, *_args, **_kwargs: titles.append(title))
    page = SimpleNamespace(get_root=lambda: None)

    maintenance_page.MaintenancePage._service_action(page, 'redis', action, 'Label')

    assert titles == ['redis <verb>']


def test_unknown_service_action_keeps_its_label_as_title(monkeypatch):
    titles = []
    monkeypatch.setattr(maintenance_page, 'show_command',
                        lambda _root, title, *_args, **_kwargs: titles.append(title))
    page = SimpleNamespace(get_root=lambda: None)

    maintenance_page.MaintenancePage._service_action(page, 'redis', 'kill', 'Kill')

    assert titles == ['Kill: redis']


def test_version_history_title_is_translated(catalog, monkeypatch):
    catalog(version_history_dialog, {'Version History: {name}': '{name} <history>'})
    dialog_class = version_history_dialog.TavernVersionHistoryDialog
    monkeypatch.setattr(dialog_class, '_load_version_history', lambda _self: None)

    dialog = dialog_class(Package({'name': 'fd'}, 'formula'), None)

    assert dialog.get_title() == 'fd <history>'


@pytest.mark.parametrize('source, template', [
    ('brew "a"\x07', 'Line {line} of this Brewfile has the character {character}. '
     'Tavern cannot show it as Homebrew reads it, so the file is not opened for review.'),
    ('# coding: big5\n', 'Line {line} of this Brewfile declares a text encoding that is not UTF-8 '
     '({declaration}). Tavern cannot show it as Homebrew reads it, '
     'so the file is not opened for review.'),
])
def test_unreviewable_brewfile_notice_is_translated(catalog, source, template):
    catalog(brewfile_document, {template: '<line {line}>'})

    with pytest.raises(brewfile_document.UnreviewableBrewfile, match='^<line 1>$'):
        brewfile_document._check_reviewable(source)


@pytest.mark.parametrize('formula, version, message', [
    ('a b', '1.0', 'Invalid Homebrew package name'),
    ('fd', 'latest', 'Enter a version that starts with a number, such as 14.1.0'),
    ('fd@2', '1.0', 'The formula suffix and requested version must match'),
])
def test_historical_install_input_errors_are_translated(catalog, formula, version, message):
    catalog(brew_commands, {message: '<translated>'})

    with pytest.raises(ValueError, match='^<translated>$'):
        brew_commands.version_install_args(formula, version)


@pytest.mark.parametrize('forge_class', [
    git_forge.GitHubForge, git_forge.GitLabForge, git_forge.CodebergForge])
def test_missing_release_notes_text_is_translated(catalog, monkeypatch, forge_class):
    catalog(git_forge, {'No description': '<none>'})
    monkeypatch.setattr(git_forge, 'urlopen', lambda _req, timeout=None: io.BytesIO(
        json.dumps([{'tag_name': 'v1.0'}]).encode()))

    assert [release['changelog'] for release in forge_class().get_releases('a', 'b')] == ['<none>']


@pytest.mark.parametrize('count, tooltip, toast', [
    (1, '1 task running', '1 package can be updated'),
    (3, '3 tasks running', '3 packages can be updated'),
])
def test_window_counts_use_the_plural_forms_of_the_catalog(monkeypatch, count, tooltip, toast):
    forms = []
    monkeypatch.setattr(window.gettext, 'ngettext',
                        lambda one, many, n: forms.append(n) or (one if n == 1 else many))
    shown = []
    ignore = SimpleNamespace(
        set_visible_child_name=lambda _name: None, set_label=lambda _text: None,
        set_visible=lambda _value: None, set_badge_number=lambda _count: None,
        set_needs_attention=lambda _value: None)
    win = SimpleNamespace(
        task_button=SimpleNamespace(set_tooltip_text=shown.append),
        task_indicator_stack=ignore, task_count_label=ignore, _toasted_outdated_count=0,
        main_stack=SimpleNamespace(get_page=lambda _child: ignore), installed_page=None,
        toast_overlay=SimpleNamespace(add_toast=lambda item: shown.append(item.get_title())))

    window.TavernWindow._on_active_count_changed(win, SimpleNamespace(active_count=count), None)
    window.TavernWindow._on_outdated_count_changed(win, None, count)

    assert shown == [tooltip, toast]
    assert forms == [count, count]
