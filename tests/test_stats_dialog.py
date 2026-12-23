# test_stats_dialog.py
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest
from gi.repository import Gtk, Adw
from tavern.stats_dialog import TavernStatsDialog
from tavern.backend import Package

def test_stats_dialog_formatting_and_population():
    pkg = Package({
        'name': 'ripgrep',
        'desc': 'Fast search',
        'analytics': {
            'install': {
                '30d': {'ripgrep': 1500000},
                '90d': {'ripgrep': 2500},
                '365d': {'ripgrep': 500}
            }
        }
    }, 'formula')
    
    dialog = TavernStatsDialog(pkg)
    assert dialog is not None
    
    # Assert values formatted correctly
    assert dialog._format_count(1500000) == "1.50M"
    assert dialog._format_count(2500) == "2.50K"
    assert dialog._format_count(500) == "500"
    assert dialog._format_count(0) == "0"
    
    # Assert labels loaded correct values
    assert dialog.count_30d.get_label() == "1.50M"
    assert dialog.count_90d.get_label() == "2.50K"
    assert dialog.count_365d.get_label() == "500"

def test_stats_dialog_zero_values():
    # Empty package has 0 installs
    pkg = Package({'name': 'empty'}, 'formula')
    dialog = TavernStatsDialog(pkg)
    
    assert dialog.total_installs_label.get_label() == "---"
    assert dialog.bar_30d.get_fraction() == 0.0
    assert dialog.bar_90d.get_fraction() == 0.0
    assert dialog.bar_365d.get_fraction() == 0.0

def test_stats_dialog_none_package():
    # Test initialization with None package
    dialog = TavernStatsDialog(None)
    assert dialog is not None


def _walk(widget):
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from _walk(child)
        child = child.get_next_sibling()


def _package_with_installs():
    return Package({
        'name': 'ripgrep',
        'analytics': {'install': {
            '30d': {'ripgrep': 500},
            '90d': {'ripgrep': 2500},
            '365d': {'ripgrep': 1500000},
        }},
    }, 'formula')


def test_stats_dialog_content_scrolls():
    """In a short window the comparison must stay reachable (#441, G3)."""
    dialog = TavernStatsDialog(_package_with_installs())

    scroller = dialog.bar_365d.get_ancestor(Gtk.ScrolledWindow)

    assert scroller is not None
    assert dialog.total_installs_label.is_ancestor(scroller)
    assert scroller.get_policy()[0] == Gtk.PolicyType.NEVER


def test_stats_bars_have_a_visible_value_and_a_text_alternative(monkeypatch):
    spoken = {}
    monkeypatch.setattr(
        Gtk.ProgressBar, 'update_property',
        lambda bar, properties, values: spoken.update({bar: dict(zip(properties, values))}))

    dialog = TavernStatsDialog(_package_with_installs())

    for bar, period, count in (
            (dialog.bar_30d, 'Last 30 days', '500'),
            (dialog.bar_90d, 'Last 90 days', '2.50K'),
            (dialog.bar_365d, 'Last 365 days', '1.50M')):
        assert spoken[bar] == {
            Gtk.AccessibleProperty.LABEL: period,
            Gtk.AccessibleProperty.VALUE_TEXT: f'{count} installs',
        }
        row = bar.get_parent().get_parent()
        assert count in [w.get_label() for w in _walk(row) if isinstance(w, Gtk.Label)]


def test_stats_dialog_uses_the_singular_for_one_install(monkeypatch):
    spoken = {}
    monkeypatch.setattr(
        Gtk.ProgressBar, 'update_property',
        lambda bar, properties, values: spoken.update({bar: dict(zip(properties, values))}))

    dialog = TavernStatsDialog(Package({
        'name': 'rare',
        'analytics': {'install': {'90d': {'rare': 1}, '365d': {'rare': 1}}},
    }, 'formula'))

    assert [spoken[bar][Gtk.AccessibleProperty.VALUE_TEXT]
            for bar in (dialog.bar_30d, dialog.bar_90d, dialog.bar_365d)
            ] == ['0 installs', '1 install', '1 install']
    assert dialog.total_installs_label.get_label() == '1 Total Install'


def test_stats_dialog_keeps_the_plural_total():
    dialog = TavernStatsDialog(_package_with_installs())

    assert dialog.total_installs_label.get_label() == '1.50M Total Installs'
