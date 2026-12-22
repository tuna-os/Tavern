# visual_state.py
# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in app-state readback for visual evidence (#315).

When ``TAVERN_VISUAL_STATE_FILE`` names a path, the window writes what it
actually shows to that file, so the acceptance verifier can check app state
rather than window visibility. Unset, this module does nothing. Nothing is
synthesized: a value we cannot read is left out, and the verifier fails on
the missing key.
"""

import json
import os

ENV_VAR = 'TAVERN_VISUAL_STATE_FILE'


def enabled():
    return bool(os.environ.get(ENV_VAR))


def write_visual_state(app_id, brew_available, banner_revealed,
                       banner_title, screen, fixture=None):
    """Write the readback atomically. Returns the path, or None if disabled.

    ``fixture`` is ``visual_fixture.readback()``, in fixture mode only.
    """
    path = os.environ.get(ENV_VAR)
    if not path:
        return None
    state = {
        'readback': True,
        'window_owner': app_id,
        'brew_available': bool(brew_available),
        'brew_missing_banner_revealed': bool(banner_revealed),
        'no_homebrew_message': banner_title if banner_revealed else '',
    }
    if screen:
        state['screen'] = screen
    if fixture:
        state.update(fixture)
    tmp = f'{path}.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump(state, fh, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        return None
    return path
