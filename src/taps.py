# taps.py - Tap scanning, trust, and tap operations (mixin for BrewBackend)
# SPDX-License-Identifier: GPL-3.0-or-later

import gettext
import json
import os
import subprocess
import sys
import threading
from urllib.request import Request

from gi.repository import GLib

from . import backend_transport
from .cache_policy import POPULAR_TAPS_TTL
from .logging_util import get_logger
from .package import Package
from .tap_metadata import parse_cask_file, parse_formula_file
from .visual_fixture import fixture_dir
from .brew_commands import tap_args, tap_info_args, trust_args

_log = get_logger('taps')
_ = gettext.gettext

GITHUB_TAP_SEARCH_URL = (
    'https://api.github.com/search/repositories'
    '?q=homebrew-+in:name&sort=stars&order=desc&per_page=80'
)

# Core taps served by the public API — never need to appear in the "Add" list
_CORE_TAPS = frozenset({'homebrew/core', 'homebrew/cask'})


def git_tap_args(path, *args):
    """``git -C <path> ...`` for a tap checkout. The path is made absolute, so a
    leading '-' or '@' in it cannot be read as an option."""
    return ['git', '-C', os.path.abspath(str(path)), *args]


def _read_trusted_taps(timeout):
    """Return the authoritative set of trusted taps, or None if unavailable."""
    try:
        result = subprocess.run(
            backend_transport._brew_cmd(['trust', '--json=v1']),
            capture_output=True, text=True, timeout=timeout,
        )
        if result.returncode == 0:
            data = json.loads(result.stdout)
            if isinstance(data, dict):
                taps = data.get('taps')
                if isinstance(taps, list) and all(isinstance(tap, str) for tap in taps):
                    return set(taps)
    except Exception as e:
        _log.debug('brew trust --json=v1 unavailable or invalid: %s', e)
    return None


def _tap_formula_dir(tap_path):
    """Homebrew's formula_dir: the first of Formula/, HomebrewFormula/ and the
    tap root that exists. Returns (dir, recursive); the root is read flat."""
    for name in ('Formula', 'HomebrewFormula'):
        d = os.path.join(tap_path, name)
        if os.path.isdir(d):
            return d, True
    return tap_path, False


def _tap_rb_files(directory, recursive):
    """Sorted paths of the .rb files in directory (recursively if asked),
    skipping hidden files and directories."""
    out = []
    if not os.path.isdir(directory):
        return out
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return out
    for name in names:
        if name.startswith('.'):
            continue
        path = os.path.join(directory, name)
        if os.path.isdir(path):
            if recursive:
                out.extend(_tap_rb_files(path, True))
        elif name.endswith('.rb'):
            out.append(path)
    return out


class TapsMixin:
    """Tap-related behavior mixed into BrewBackend."""

    def _load_tap_packages(self):
        """
        Enumerate all installed taps directly from the filesystem (instantaneous)
        instead of running `brew tap-info` which takes 10+ seconds.
        Then load formulae and casks from the local tap directories.
        """
        if fixture_dir():
            _log.debug('Visual fixture mode: not scanning the host taps')
            return

        brew_repo_candidates = [
            '/home/linuxbrew/.linuxbrew/Homebrew',
            '/var/home/linuxbrew/.linuxbrew/Homebrew',
            os.path.expanduser('~/.linuxbrew/Homebrew'),
            '/opt/homebrew',
            '/usr/local/Homebrew'
        ]
        taps_dir = None
        for cand in brew_repo_candidates:
            d = os.path.join(cand, 'Library', 'Taps')
            if os.path.isdir(d):
                taps_dir = d
                break

        if not taps_dir:
            _log.debug('No taps directory found')
            return

        _log.debug('Scanning taps directory: %s', taps_dir)
        tap_list = []
        try:
            for user in os.listdir(taps_dir):
                user_dir = os.path.join(taps_dir, user)
                if not os.path.isdir(user_dir):
                    continue
                for repo in os.listdir(user_dir):
                    if not repo.startswith('homebrew-'):
                        continue
                    repo_dir = os.path.join(user_dir, repo)
                    tap_name = f'{user}/{repo[9:]}'
                    tap_list.append({'name': tap_name, 'path': repo_dir})
        except Exception as e:
            _log.error('Failed to list taps directory: %s', e)
            return

        is_linux = sys.platform.startswith('linux')

        # Core tap is already handled by the API — skip it
        CORE_TAPS = {'homebrew/core', 'homebrew/cask'}

        prev_tap_pkgs = {
            id(p) for pkgs in getattr(self, '_tap_packages', {}).values() for p in pkgs
        }

        def _is_custom_tap_pkg(p):
            if id(p) in prev_tap_pkgs:
                return True
            tap = getattr(p, 'tap', '') or ''
            if tap and tap not in CORE_TAPS:
                return True
            fn = getattr(p, 'full_name', '') or ''
            if fn.startswith(('homebrew/core/', 'homebrew/cask/')):
                return False
            return '/' in fn

        base_formulae = [p for p in self._formulae if not _is_custom_tap_pkg(p)]
        base_casks = [p for p in self._casks if not _is_custom_tap_pkg(p)]

        new_formulae = list(base_formulae)
        new_casks = list(base_casks)
        existing_formula_names = {p.name for p in base_formulae}
        existing_cask_names = {p.name for p in base_casks}
        tap_packages = {}  # tap_name -> [Package]
        non_core_taps = []

        for tap in tap_list:
            tap_name = tap['name']
            if tap_name in CORE_TAPS:
                continue

            tap_path = tap['path']
            if not tap_path or not os.path.isdir(tap_path):
                continue

            non_core_taps.append(tap)
            tap_pkgs = []

            # ── Formulae ─────────────────────────────────────────────────────
            formula_dir, recursive = _tap_formula_dir(tap_path)
            for rb_path in _tap_rb_files(formula_dir, recursive):
                pkg_name = os.path.basename(rb_path)[:-3]  # strip .rb
                if pkg_name in existing_formula_names:
                    continue
                data = self._minimal_formula_data_from_rb(
                    rb_path, tap_name, pkg_name
                )
                if data:
                    data.setdefault('tap', tap_name)
                    pkg = Package(data, 'formula', self._installed_formulae)
                    new_formulae.append(pkg)
                    existing_formula_names.add(pkg_name)
                    tap_pkgs.append(pkg)

            # ── Casks ─────────────────────────────────────────────────────────
            for cask_dir_name in ('Casks', 'cask'):
                cask_dir = os.path.join(tap_path, cask_dir_name)
                for rb_path in _tap_rb_files(cask_dir, True):
                    pkg_name = os.path.basename(rb_path)[:-3]
                    if pkg_name in existing_cask_names:
                        continue
                    data = self._minimal_cask_data_from_rb(
                        rb_path, tap_name, pkg_name
                    )
                    if data:
                        if is_linux and 'macos' in data.get('depends_on', {}):
                            continue
                        data.setdefault('tap', tap_name)
                        pkg = Package(data, 'cask', self._installed_casks)
                        new_casks.append(pkg)
                        existing_cask_names.add(pkg_name)
                        tap_pkgs.append(pkg)

            if tap_pkgs:
                tap_packages[tap_name] = tap_pkgs

        formulae_changed = (new_formulae != list(self._formulae))
        casks_changed = (new_casks != list(self._casks))

        GLib.idle_add(
            self._apply_tap_scan_results,
            tap_packages,
            non_core_taps,
            new_formulae,
            new_casks,
            formulae_changed,
            casks_changed
        )
    def _apply_tap_scan_results(self, tap_packages, non_core_taps, new_formulae, new_casks, formulae_changed, casks_changed):
        self._tap_packages = tap_packages
        self._tap_list = non_core_taps
        _log.info('Tap scan complete: %d custom taps with packages', len(tap_packages))
        self.emit('taps-loaded', tap_packages)

        # Defer trust status loading so the UI populates immediately
        self._load_tap_trust_status()

        if formulae_changed:
            self._formulae = new_formulae
            _log.info('Tap scan added formulae, total now %d', len(new_formulae))
            self.emit('formulae-loaded', self._formulae)

        if casks_changed:
            self._casks = new_casks
            _log.info('Tap scan added casks, total now %d', len(new_casks))
            self.emit('casks-loaded', self._casks)

    def _minimal_formula_data_from_rb(self, rb_path, tap_name, pkg_name):
        """
        Extract minimal metadata from a .rb formula file using simple regex,
        fast enough to run for tens/hundreds of formulae without noticeable delay.
        Returns a dict compatible with Package._from_api or None on failure.
        """
        return parse_formula_file(rb_path, tap_name, pkg_name)

    def _minimal_cask_data_from_rb(self, rb_path, tap_name, pkg_name):
        """Same as _minimal_formula_data_from_rb but for cask .rb files."""
        return parse_cask_file(rb_path, tap_name, pkg_name)




    def fetch_popular_taps_async(self, callback):
        """Fetch popular Homebrew taps from GitHub search, cached 24 h.
        callback([{name, gh_user, desc}, ...])"""
        thread = threading.Thread(
            target=self._fetch_popular_taps_thread,
            args=(callback,),
            daemon=True,
        )
        thread.start()

    def _fetch_popular_taps_thread(self, callback):
        cache_key = 'popular_taps'
        cached, is_stale = self._load_cached(cache_key, max_age=POPULAR_TAPS_TTL)
        if cached and not is_stale:
            _log.debug('Popular taps: cache hit (%d taps)', len(cached))
            GLib.idle_add(callback, cached)
            return

        taps = []
        try:
            req = Request(GITHUB_TAP_SEARCH_URL, headers={
                'User-Agent': 'Tavern/0.1',
                'Accept': 'application/vnd.github.v3+json',
            })
            with backend_transport.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode('utf-8'))

            for item in data.get('items', []):
                full_name = item.get('full_name', '')
                parts = full_name.split('/', 1)
                if len(parts) != 2:
                    continue
                owner, repo = parts
                if not repo.startswith('homebrew-'):
                    continue
                tap_name = f'{owner}/{repo[9:]}'  # strip "homebrew-" prefix
                if tap_name in _CORE_TAPS:
                    continue
                desc = (item.get('description') or '').strip()
                taps.append({'name': tap_name, 'gh_user': owner, 'desc': desc})

            _log.info('Fetched %d popular taps from GitHub', len(taps))
            if taps:
                self._save_cache(cache_key, taps)
        except Exception as e:
            _log.error('Failed to fetch popular taps from GitHub: %s', e)

        # Fall back to stale cache if the network request failed
        if not taps and cached:
            _log.info('Using stale popular taps cache (%d taps)', len(cached))
            taps = cached

        GLib.idle_add(callback, taps)

    # ── Tap trust (Homebrew 6.0.0+) ──────────────────────────────────────────

    def check_tap_trust_async(self, tap_name, callback):
        """Check if a tap is trusted. callback(trusted: bool|None).

        Returns None if the trust command is unavailable or its output is invalid.
        """
        thread = threading.Thread(
            target=self._check_tap_trust_thread,
            args=(tap_name, callback),
            daemon=True,
        )
        thread.start()

    def _check_tap_trust_thread(self, tap_name, callback):
        """Check trust by parsing `brew trust --json=v1` output."""
        trusted_taps = _read_trusted_taps(timeout=15)
        trusted = tap_name in trusted_taps if trusted_taps is not None else None
        _log.debug('check_tap_trust %s: %s', tap_name, trusted)
        GLib.idle_add(callback, trusted)

    def trust_tap_async(self, tap_name, callback=None):
        """Trust a tap by its remote URL. callback(success, message)."""
        thread = threading.Thread(
            target=self._trust_tap_thread,
            args=(tap_name, callback),
            daemon=True,
        )
        thread.start()

    def _trust_tap_thread(self, tap_name, callback):
        try:
            result = subprocess.run(
                backend_transport._brew_cmd(trust_args('trust', tap_name)),
                capture_output=True, text=True, timeout=30,
            )
            success = result.returncode == 0
            msg = (result.stdout + result.stderr).strip()
            _log.info('brew trust --tap %s rc=%d', tap_name, result.returncode)
            if callback:
                GLib.idle_add(callback, success, msg)
        except Exception as e:
            _log.error('trust_tap_async %s failed: %s', tap_name, e)
            if callback:
                GLib.idle_add(callback, False, str(e))

    def untrust_tap_async(self, tap_name, callback=None):
        """Untrust a tap. callback(success, message)."""
        thread = threading.Thread(
            target=self._untrust_tap_thread,
            args=(tap_name, callback),
            daemon=True,
        )
        thread.start()

    def _untrust_tap_thread(self, tap_name, callback):
        try:
            result = subprocess.run(
                backend_transport._brew_cmd(trust_args('untrust', tap_name)),
                capture_output=True, text=True, timeout=30,
            )
            success = result.returncode == 0
            msg = (result.stdout + result.stderr).strip()
            _log.info('brew untrust --tap %s rc=%d', tap_name, result.returncode)
            if callback:
                GLib.idle_add(callback, success, msg)
        except Exception as e:
            _log.error('untrust_tap_async %s failed: %s', tap_name, e)
            if callback:
                GLib.idle_add(callback, False, str(e))

    def _load_tap_trust_status(self):
        """Fetch trust status for all installed taps and update _tap_list."""
        thread = threading.Thread(target=self._load_tap_trust_status_thread, daemon=True)
        thread.start()

    def _load_tap_trust_status_thread(self):
        _log.debug('Loading tap trust status for %d taps', len(self._tap_list))
        # None means unavailable; an empty set is an authoritative result.
        trusted_taps = _read_trusted_taps(timeout=10)

        for tap in self._tap_list:
            tap_name = tap.get('name', '')
            if not tap_name:
                continue
            # Prefer brew tap-info for installed taps (gives per-tap detail)
            try:
                result = subprocess.run(
                    backend_transport._brew_cmd(tap_info_args(tap_name)),
                    capture_output=True, text=True, timeout=10,
                )
                if result.returncode == 0:
                    data = json.loads(result.stdout)
                    if (isinstance(data, list) and data and isinstance(data[0], dict)
                            and isinstance(data[0].get('trusted'), bool)):
                        tap['trusted'] = data[0]['trusted']
                        continue
            except Exception:
                pass
            # Fallback: check against the trusted set
            tap['trusted'] = tap_name in trusted_taps if trusted_taps is not None else None
            _log.debug('tap trust %s: %s', tap_name, tap.get('trusted'))

        # Emit taps-loaded again so UI can update trust icons
        GLib.idle_add(self.emit, 'taps-loaded', self._tap_packages)

    def tap_async(self, tap_name, callback=None):
        """Add a Homebrew tap asynchronously. callback(success, message)."""
        thread = threading.Thread(
            target=self._run_tap_operation,
            args=('tap', tap_name, callback),
            daemon=True,
        )
        thread.start()

    def untap_async(self, tap_name, callback=None):
        """Remove a Homebrew tap asynchronously. callback(success, message)."""
        thread = threading.Thread(
            target=self._run_tap_operation,
            args=('untap', tap_name, callback),
            daemon=True,
        )
        thread.start()

    def _run_tap_operation(self, operation, tap_name, callback=None):
        _log.info('_run_tap_operation: %s %s', operation, tap_name)
        try:
            cmd = backend_transport._brew_cmd(tap_args(operation, tap_name))
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
            success = result.returncode == 0
            msg = (result.stdout + result.stderr).strip()
            _log.info('brew %s %s  rc=%d', operation, tap_name, result.returncode)
            if success:
                # Reload tap packages so UI stays in sync
                tap_thread = threading.Thread(target=self._load_tap_packages, daemon=True)
                tap_thread.start()
            if callback:
                GLib.idle_add(callback, success, msg)
        except Exception as e:
            _log.error('_run_tap_operation exception: %s %s: %s', operation, tap_name, e)
            if callback:
                GLib.idle_add(callback, False, str(e))


    def get_tap_metadata(self, tap_name):
        """Return {remote_url, head_rev, last_commit_date} for an installed tap.

        Reads straight from the tap's git working tree, so this is fast and
        works without network access. Returns empty dict if the tap isn't
        installed or git inspection fails.
        """
        path = None
        for tap in self._tap_list:
            if tap.get('name') == tap_name:
                path = tap.get('path')
                break
        if not path or not os.path.isdir(os.path.join(path, '.git')):
            return {}
        meta = {}
        try:
            r = subprocess.run(
                git_tap_args(path, 'config', '--get', 'remote.origin.url'),
                capture_output=True, text=True, timeout=5,
            )
            if r.returncode == 0:
                meta['remote_url'] = r.stdout.strip()
            r = subprocess.run(
                git_tap_args(path, 'rev-parse', '--short', 'HEAD'),
                capture_output=True, text=True, timeout=5,
            )
            if r.returncode == 0:
                meta['head_rev'] = r.stdout.strip()
            r = subprocess.run(
                git_tap_args(path, 'log', '-1', '--format=%cI', 'HEAD'),
                capture_output=True, text=True, timeout=5,
            )
            if r.returncode == 0:
                meta['last_commit_date'] = r.stdout.strip()
        except Exception as e:
            _log.debug('get_tap_metadata(%s) failed: %s', tap_name, e)
        return meta

    def update_tap_async(self, tap_name, callback=None):
        """Refresh a single tap by `git pull`-ing its working tree."""
        thread = threading.Thread(
            target=self._run_tap_update,
            args=(tap_name, callback),
            daemon=True,
        )
        thread.start()

    def _run_tap_update(self, tap_name, callback=None):
        path = None
        for tap in self._tap_list:
            if tap.get('name') == tap_name:
                path = tap.get('path')
                break
        if not path:
            if callback:
                GLib.idle_add(callback, False, _('Tap {tap} not installed').format(tap=tap_name))
            return
        try:
            r = subprocess.run(
                git_tap_args(path, 'pull', '--ff-only'),
                capture_output=True, text=True, timeout=120,
            )
            success = r.returncode == 0
            msg = (r.stdout + r.stderr).strip()
            _log.info('git pull in %s rc=%d', tap_name, r.returncode)
            if success:
                threading.Thread(target=self._load_tap_packages, daemon=True).start()
            if callback:
                GLib.idle_add(callback, success, msg)
        except Exception as e:
            _log.error('update_tap %s failed: %s', tap_name, e)
            if callback:
                GLib.idle_add(callback, False, str(e))
