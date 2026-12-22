# visual_fixture.py
# SPDX-License-Identifier: GPL-3.0-or-later
"""Opt-in fixture mode for visual evidence (#315).

When ``TAVERN_VISUAL_FIXTURE_DIR`` names a directory, Tavern runs its normal
loading code against the ``formulae.json``, ``casks.json`` and stub ``brew``
in it, with a temporary cache. It never looks for a real Homebrew. This is
fixture state and does not stand in for a host with Homebrew. Unset, nothing
here is used.
"""

import json
import os

from .catalog_policy import DEFAULT_CURATION

ENV_VAR = 'TAVERN_VISUAL_FIXTURE_DIR'


def fixture_dir():
    """Absolute path of the fixture directory, or None outside fixture mode."""
    path = os.environ.get(ENV_VAR)
    return os.path.abspath(path) if path else None


def stub_brew():
    """Path the stub brew must have, or None outside fixture mode."""
    path = fixture_dir()
    return os.path.join(path, 'brew') if path else None


def _load_catalog(name):
    path = os.path.join(fixture_dir(), f'{name}.json')
    with open(path, encoding='utf-8') as handle:
        return json.load(handle)


def seed_cache(backend):
    """Fill the backend's cache, so that its normal load finds a fresh one.

    An unreadable catalog raises: with an empty cache the backend would
    download the real one.
    """
    catalogs = {name: _load_catalog(name) for name in ('formulae', 'casks')}
    for name, data in {**catalogs, 'curation': DEFAULT_CURATION}.items():
        backend._save_cache(name, data)


def readback(backend, browse_child):
    """What the live backend holds, and whether it is the whole fixture.

    ``browse_child`` is the child that the browse page's stack shows.
    """
    fixture = {
        'formulae': sorted(package.name for package in backend.formulae),
        'casks': sorted(package.name for package in backend.casks),
        'installed': sorted(
            package.name for package in backend.get_installed_packages()),
        'outdated': sorted(backend.outdated_names()),
    }
    loaded = (
        browse_child == 'content'
        and fixture['formulae'] == sorted(
            item['name'] for item in _load_catalog('formulae'))
        and fixture['casks'] == sorted(
            item['token'] for item in _load_catalog('casks')))
    return {'fixture_loaded': loaded, 'fixture': fixture}
