# stats_dialog.py - Dialog showing download statistics
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')

from gi.repository import Adw, Gtk
from .logging_util import get_logger

_ = gettext.gettext

_log = get_logger('stats_dialog')


@Gtk.Template(resource_path='/org.tunaos.tavern/stats-dialog.ui')
class TavernStatsDialog(Adw.Dialog):
    __gtype_name__ = 'TavernStatsDialog'

    total_installs_label = Gtk.Template.Child()
    count_30d = Gtk.Template.Child()
    count_90d = Gtk.Template.Child()
    count_365d = Gtk.Template.Child()
    bar_30d = Gtk.Template.Child()
    bar_90d = Gtk.Template.Child()
    bar_365d = Gtk.Template.Child()
    bar_value_30d = Gtk.Template.Child()
    bar_value_90d = Gtk.Template.Child()
    bar_value_365d = Gtk.Template.Child()

    def __init__(self, package, **kwargs):
        super().__init__(**kwargs)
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
        
        # Determine the maximum count to scale the progress bars
        max_installs = max(pkg.installs_30d, pkg.installs_90d, pkg.installs_365d)
        
        # Populate labels
        self.count_30d.set_label(self._format_count(pkg.installs_30d))
        self.count_90d.set_label(self._format_count(pkg.installs_90d))
        self.count_365d.set_label(self._format_count(pkg.installs_365d))

        if total_installs <= 0:
            self.total_installs_label.set_label("---")
        else:
            self.total_installs_label.set_label(gettext.ngettext(
                '{count} Total Install', '{count} Total Installs', total_installs
            ).format(count=self._format_count(total_installs)))

        # Each bar is relative to the largest count, which is normally 365d. The
        # fraction alone says little, so each bar also states its count, as a
        # label and to assistive technology.
        for bar, value_label, period, installs in (
                (self.bar_30d, self.bar_value_30d, _('Last 30 days'), pkg.installs_30d),
                (self.bar_90d, self.bar_value_90d, _('Last 90 days'), pkg.installs_90d),
                (self.bar_365d, self.bar_value_365d, _('Last 365 days'), pkg.installs_365d)):
            count = self._format_count(installs)
            bar.set_fraction(installs / max_installs if max_installs > 0 else 0.0)
            value_label.set_label(count)
            bar.update_property(
                [Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.VALUE_TEXT],
                [period, gettext.ngettext(
                    '{count} install', '{count} installs', installs).format(count=count)])
