#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Remove the GTK input-method modules that linuxdeploy-plugin-gtk copies from
# the build host into an AppDir. Usage: prune-appdir.sh APPDIR
#
# The launcher points GTK_PATH at the bundle, but the GTK that loads modules
# from there can be the user's own: the Homebrew cask runs with Homebrew's.
# Ubuntu's libim-ibus.so creates a GtkTextView while it initialises. Under
# Homebrew's GTK 4.24 that text view loads the module again, without end, and
# the app dies with SIGSEGV at launch (#520). GTK's built-in input methods
# need no module.
set -eu

appdir="${1:?usage: prune-appdir.sh APPDIR}"
if [ ! -d "$appdir/usr/lib" ]; then
    echo "prune-appdir: $appdir/usr/lib is not a directory" >&2
    exit 1
fi

rm -rf "$appdir"/usr/lib/gtk-4.0/*/immodules
