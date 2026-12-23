"""Text the user sees goes through gettext in a form that a catalog can match (#441, S16)."""
# SPDX-License-Identifier: GPL-3.0-or-later

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from tavern import package_details, package_tile, tap_page
from tavern.backend import Package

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
