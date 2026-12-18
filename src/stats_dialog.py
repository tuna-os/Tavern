# stats_dialog.py - Dialog showing download statistics
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk

_ = gettext.gettext


@Gtk.Template(resource_path='/org.tunaos.tavern/stats-dialog.ui')
class TavernStatsDialog(Adw.Dialog):
    __gtype_name__ = 'TavernStatsDialog'

    total_installs_label = Gtk.Template.Child()
    row_30d = Gtk.Template.Child()
    row_90d = Gtk.Template.Child()
    row_365d = Gtk.Template.Child()
    comparison = Gtk.Template.Child()
    chart_count_30d = Gtk.Template.Child()
    chart_count_90d = Gtk.Template.Child()
    chart_count_365d = Gtk.Template.Child()
    bar_30d = Gtk.Template.Child()
    bar_90d = Gtk.Template.Child()
    bar_365d = Gtk.Template.Child()

    def __init__(self, package, **kwargs):
        super().__init__(**kwargs)
        # The rows expose the same counts as the decorative comparison chart.
        self.comparison.update_state([Gtk.AccessibleState.HIDDEN], [True])
        self._package = package
        self._populate()

    def _format_count(self, count):
        if count >= 1_000_000:
            return f"{count / 1_000_000:.2f}M"
        elif count >= 1000:
            return f"{count / 1000:.2f}K"
        return f"{count:,}"

    def _populate(self):
        pkg = self._package
        if not pkg:
            return

        total_installs = pkg.installs_365d
        max_installs = max(pkg.installs_30d, pkg.installs_90d, total_installs)

        for count, row, label, bar in (
            (pkg.installs_30d, self.row_30d, self.chart_count_30d, self.bar_30d),
            (pkg.installs_90d, self.row_90d, self.chart_count_90d, self.bar_90d),
            (total_installs, self.row_365d, self.chart_count_365d, self.bar_365d),
        ):
            exact_count = f"{count:,}"
            row.set_subtitle(exact_count)
            label.set_label(exact_count)
            bar.set_fraction(count / max_installs if max_installs > 0 else 0.0)

        if total_installs <= 0:
            self.total_installs_label.set_label("---")
        else:
            self.total_installs_label.set_label(_("{count} Total Installs").format(count=self._format_count(total_installs)))
