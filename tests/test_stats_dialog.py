# test_stats_dialog.py
# SPDX-License-Identifier: GPL-3.0-or-later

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

    assert dialog.total_installs_label.get_label() == "500 Total Installs"
    for row, chart_label, expected in (
        (dialog.row_30d, dialog.chart_count_30d, "1,500,000"),
        (dialog.row_90d, dialog.chart_count_90d, "2,500"),
        (dialog.row_365d, dialog.chart_count_365d, "500"),
    ):
        assert row.get_subtitle() == chart_label.get_label() == expected
    assert dialog.bar_30d.get_fraction() == 1.0
    assert dialog.bar_90d.get_fraction() == 2500 / 1500000
    assert dialog.bar_365d.get_fraction() == 500 / 1500000

def test_stats_dialog_zero_values():
    # Empty package has 0 installs
    pkg = Package({'name': 'empty'}, 'formula')
    dialog = TavernStatsDialog(pkg)
    
    assert dialog.total_installs_label.get_label() == "---"
    assert dialog.row_30d.get_subtitle() == dialog.chart_count_30d.get_label() == "0"
    assert dialog.bar_30d.get_fraction() == 0.0
    assert dialog.bar_90d.get_fraction() == 0.0
    assert dialog.bar_365d.get_fraction() == 0.0

def test_stats_dialog_none_package():
    # Test initialization with None package
    dialog = TavernStatsDialog(None)
    assert dialog is not None
