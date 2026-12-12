#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Launch a built AppImage headless and fail if it crashes before the timeout.
# Usage: appimage-smoke.sh PATH_TO_APPIMAGE [SECONDS]
# A healthy Tavern keeps running, so `timeout` ends it (exit 124). Any other
# non-zero status, such as 139 for SIGSEGV, means the build must not ship.
set -u

appimage="${1:?usage: appimage-smoke.sh APPIMAGE [SECONDS]}"
seconds="${2:-20}"
# timeout(1) searches PATH for a bare name, so give it a path.
case "$appimage" in */*) ;; *) appimage="./$appimage" ;; esac

# Run without FUSE so the check also works on runners that lack it.
APPIMAGE_EXTRACT_AND_RUN=1 GTK_A11Y=none \
    timeout "$seconds" "$appimage"
status=$?

case "$status" in
    124) echo "appimage-smoke: still running after ${seconds}s, launch ok" ;;
    0) echo "appimage-smoke: exited 0 before timeout, launch ok" ;;
    *)
        echo "appimage-smoke: $appimage exited with $status" >&2
        if [ "$status" -ge 128 ] && command -v gdb >/dev/null 2>&1; then
            echo "appimage-smoke: backtrace of a second run:" >&2
            APPIMAGE_EXTRACT_AND_RUN=1 GTK_A11Y=none timeout "$seconds" \
                gdb -batch -ex run -ex bt -ex 'thread apply all bt 12' \
                --args "$appimage" >&2 || true
        fi
        exit 1
        ;;
esac
