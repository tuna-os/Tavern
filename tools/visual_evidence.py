#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build and verify artifact-bound visual evidence receipts (#315).

Two lanes produce screenshots and they must never be confused:

``published-artifact``
    Today's published ``org.tunaos.tavern`` Flatpak. Its source binding is
    always ``unknown``: the checked-out PR is not what was installed.
``candidate-build``
    A bundle built from the checked-out source. Its bundle digest is bound
    to the source commit and the workflow run.

A receipt is allowlisted JSON (no environment dump, no paths outside the
output directory). ``verify`` is the acceptance oracle: it returns a list of
failures, and an empty list is the only passing outcome.

``capture-window`` mirrors the shared action's X11 selection order and keeps
the app alive while checking that the selected window remains Tavern's. The
action discards the wrapper's output and exit code, so the wrapper leaves both
in ``capture-window-status.json`` for the receipt. With ``--interaction`` it
also drives the app once and records what it did in ``interaction.json``.
"""

import argparse
import hashlib
import json
import math
import os
import re
import signal
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

SCHEMA_VERSION = 1
LANES = ('published-artifact', 'candidate-build')
SCENARIOS = {
    # scenario -> state assertions the app readback must contain
    'no-homebrew': {
        'screen': 'browse', 'brew_available': False,
        'brew_missing_banner_revealed': True,
    },
    'no-homebrew-search': {
        'screen': 'search', 'brew_available': False,
        'brew_missing_banner_revealed': True,
    },
    'populated-fixture': {
        'screen': 'browse', 'brew_available': True, 'fixture_loaded': True,
        'brew_missing_banner_revealed': False,
    },
}
# The scenario that needs --fixture-dir, and the state keys only it may have.
FIXTURE_SCENARIO = 'populated-fixture'
FIXTURE_KEYS = ('fixture_loaded', 'fixture', 'fixture_files')
# scenario -> (screen before, screen after) of the interaction it must record
INTERACTION_SCREENS = {'no-homebrew-search': ('browse', 'search')}
INTERACTION_ACTION = 'key ctrl+f'
INTERACTION_FILE = 'interaction.json'
INTERACTION_ATTEMPTS = 3
INTERACTION_ATTEMPT_SECONDS = 5
LATE_INTERACTION = 'interaction completed after the frame was captured'
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
UNKNOWN = 'unknown'
# GTK sets _GTK_APPLICATION_ID only when the app registered on a session bus.
# Without one the WM_CLASS is all there is, and Tavern's is its program name.
PROGRAM_NAME = 'tavern'
CAPTURE_STATUS_FILE = 'capture-window-status.json'
NO_HOMEBREW_MESSAGE = (
    'Homebrew is not installed. Tavern requires Homebrew to install and '
    'manage packages.')
UNVERIFIED_PUBLISHED_READBACK = (
    'UNVERIFIED: published artifact has no app-state readback')
ALLOWED_KEYS = {
    'schema_version', 'lane', 'scenario', 'run', 'artifact', 'source',
    'environment', 'state', 'frames', 'failures', 'cleanup',
}


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b''):
            digest.update(chunk)
    return digest.hexdigest()


def png_dimensions(path):
    """Validate a PNG frame and return its width and height."""
    with open(path, 'rb') as handle:
        if handle.read(len(PNG_MAGIC)) != PNG_MAGIC:
            raise ValueError(f'{path} has an invalid PNG signature')
        width = height = bit_depth = color_type = interlace = None
        palette = False
        saw_idat = False
        ended_idat = False
        image_data = []
        while True:
            chunk_header = handle.read(8)
            if len(chunk_header) != 8:
                raise ValueError(f'{path} has a truncated PNG chunk')
            length, chunk_type = struct.unpack('!I4s', chunk_header)
            if length > 0x7fffffff:
                raise ValueError(f'{path} has an oversized PNG chunk')
            chunk_data = handle.read(length)
            crc_bytes = handle.read(4)
            if len(chunk_data) != length or len(crc_bytes) != 4:
                raise ValueError(f'{path} has a truncated PNG chunk')
            expected_crc, = struct.unpack('!I', crc_bytes)
            if zlib.crc32(chunk_type + chunk_data) & 0xffffffff != expected_crc:
                raise ValueError(f'{path} has a PNG chunk with an invalid CRC')

            if width is None:
                if chunk_type != b'IHDR' or length != 13:
                    raise ValueError(f'{path} has no valid PNG IHDR chunk')
                (width, height, bit_depth, color_type, compression,
                 filtering, interlace) = struct.unpack('!2I5B', chunk_data)
                valid_depths = {
                    0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8),
                    4: (8, 16), 6: (8, 16),
                }
                if (not 0 < width <= 0x7fffffff or
                        not 0 < height <= 0x7fffffff):
                    raise ValueError(f'{path} has invalid PNG dimensions')
                if (color_type not in valid_depths or
                        bit_depth not in valid_depths[color_type] or
                        compression != 0 or filtering != 0 or
                        interlace not in (0, 1)):
                    raise ValueError(f'{path} has invalid PNG IHDR data')
            elif chunk_type == b'IHDR':
                raise ValueError(f'{path} has a duplicate PNG IHDR chunk')

            if chunk_type == b'PLTE':
                if (saw_idat or palette or length == 0 or length > 768 or
                        length % 3 or color_type in (0, 4)):
                    raise ValueError(f'{path} has an invalid PNG palette')
                palette = True
            elif chunk_type == b'IDAT':
                if ended_idat:
                    raise ValueError(
                        f'{path} has non-consecutive PNG IDAT chunks')
                saw_idat = True
                image_data.append(chunk_data)
            else:
                if saw_idat:
                    ended_idat = True
                if chunk_type == b'IEND':
                    if length != 0 or not saw_idat:
                        raise ValueError(f'{path} has an invalid PNG IEND chunk')
                    if handle.read(1):
                        raise ValueError(f'{path} has data after PNG IEND')
                    break
                if chunk_type not in (b'IHDR', b'PLTE') and \
                        not (chunk_type[0] & 0x20):
                    raise ValueError(f'{path} has an unknown critical PNG chunk')

        if color_type == 3 and not palette:
            raise ValueError(f'{path} has no PNG palette')

    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color_type]
    passes = (((0, 0, 1, 1),) if not interlace else (
        (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
        (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)))
    row_lengths = []
    for x_start, y_start, x_step, y_step in passes:
        pass_width = max(0, (width - x_start + x_step - 1) // x_step)
        pass_height = max(0, (height - y_start + y_step - 1) // y_step)
        if pass_width and pass_height:
            row_length = 1 + (pass_width * channels * bit_depth + 7) // 8
            row_lengths.extend([row_length] * pass_height)
    expected_size = sum(row_lengths)
    try:
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(b''.join(image_data))
        decoded += decoder.flush()
    except zlib.error as exc:
        raise ValueError(f'{path} has invalid PNG image data') from exc
    if not decoder.eof or decoder.unused_data or len(decoded) != expected_size:
        raise ValueError(f'{path} has invalid PNG image data length')
    offset = 0
    for row_length in row_lengths:
        if decoded[offset] > 4:
            raise ValueError(f'{path} has an invalid PNG row filter')
        offset += row_length
    return [width, height]


def window_identity(application_id, wm_class, app_id):
    """Which X11 property shows the window is ``app_id``'s, or None.

    A present application ID decides alone; the class is only a fallback.
    """
    if application_id is not None:
        return 'gtk-application-id' if application_id == app_id else None
    return 'wm-class' if wm_class in (app_id, PROGRAM_NAME) else None


def interaction_completed_at(record):
    """When the interaction finished (epoch seconds), or None."""
    value = record.get('completed_at')
    if isinstance(value, bool) or not isinstance(value, (int, float)) or \
            not math.isfinite(value):
        return None
    return value


def interaction_is_late(record, out_dir):
    """True if a frame was written before the interaction finished."""
    completed_at = interaction_completed_at(record)
    return completed_at is not None and any(
        png.stat().st_mtime < completed_at
        for png in Path(out_dir).glob('*.png'))


def check_interaction(record, screens, out_dir):
    """Return failures of a recorded interaction; empty means it is good."""
    if not isinstance(record, dict):
        return ['interaction evidence missing']
    bad = []
    if record.get('action') != INTERACTION_ACTION:
        bad.append(f'interaction action is not {INTERACTION_ACTION!r}')
    if interaction_completed_at(record) is None or not record.get('attempts'):
        bad.append('interaction incomplete')
    if interaction_is_late(record, out_dir):
        bad.append(LATE_INTERACTION)
    for when, screen in zip(('before', 'after'), screens):
        snapshot = record.get(when)
        if not isinstance(snapshot, dict) or not snapshot.get('readback'):
            bad.append(f'interaction {when} snapshot has no app-state readback')
        elif snapshot.get('screen') != screen:
            bad.append(f'interaction {when} screen is '
                       f'{snapshot.get("screen")!r}, not {screen!r}')
    return bad


def fixture_files(fixture_dir):
    """SHA-256 of each file in the fixture directory."""
    return {path.name: sha256_file(path)
            for path in sorted(Path(fixture_dir).iterdir()) if path.is_file()}


def fixture_expectation(fixture_dir):
    """The package names the app must report for this fixture.

    ``fixture_dir`` is the checked-out fixture. Its stub brew is run, so the
    expected names do not come from anything the app wrote.
    """
    # Absolute, or '.' would run a `brew` from PATH and not the stub.
    fixture_dir = Path(fixture_dir).resolve()

    def catalog(name, key):
        data = json.loads(
            (fixture_dir / f'{name}.json').read_text(encoding='utf-8'))
        return sorted(item[key] for item in data)

    def brew(*args):
        return subprocess.run(
            [str(fixture_dir / 'brew'), *args], capture_output=True,
            text=True, check=True, timeout=30).stdout

    outdated = json.loads(brew('outdated', '--json=v2'))
    return {
        'formulae': catalog('formulae', 'name'),
        'casks': catalog('casks', 'token'),
        'installed': sorted([*brew('list', '--formula', '-1').split(),
                             *brew('list', '--cask', '-1').split()]),
        'outdated': sorted(item['name'] for item in
                           [*outdated['formulae'], *outdated['casks']]),
    }


def check_fixture(state, fixture_dir):
    """Return failures of the reported fixture; empty means it matches."""
    try:
        files = fixture_files(fixture_dir)
        expected = fixture_expectation(fixture_dir)
    except (OSError, ValueError, KeyError, TypeError,
            subprocess.SubprocessError) as exc:
        return [f'cannot read the fixture in the checkout: {exc!r}']
    bad = []
    if state.get('fixture_files') != files:
        bad.append('fixture file digests do not match the checkout')
    fixture = state.get('fixture')
    if not isinstance(fixture, dict):
        return [*bad, 'fixture state missing']
    for key, names in expected.items():
        if fixture.get(key) != names:
            bad.append(f'fixture {key} do not match the checkout: '
                       f'{fixture.get(key)!r}, not {names!r}')
    extra = sorted(set(fixture) - set(expected))
    if extra:
        bad.append(f'unexpected fixture state: {extra}')
    return bad


def build_receipt(*, lane, scenario, run, artifact, source, environment,
                  state, out_dir, failures=(), cleanup=None):
    """Hash every PNG in ``out_dir`` into a receipt dict."""
    out_dir = Path(out_dir)
    pngs = sorted(out_dir.glob('*.png'))
    frames = {p.name: sha256_file(p) for p in pngs}
    frame_sizes = {}
    for png in pngs:
        try:
            frame_sizes[png.name] = png_dimensions(png)
        except (OSError, ValueError):
            # Preserve a receipt for failed captures; verify still rejects
            # malformed frames, while valid PNG dimensions remain available.
            continue
    environment = dict(environment)
    environment['render'] = {
        'display': os.environ.get('DISPLAY') or UNKNOWN,
        'frame_sizes': frame_sizes,
        'screen': environment.pop('screen', UNKNOWN) or UNKNOWN,
    }
    return {
        'schema_version': SCHEMA_VERSION,
        'lane': lane,
        'scenario': scenario,
        'run': dict(run),
        'artifact': dict(artifact),
        'source': dict(source),
        'environment': dict(environment),
        'state': dict(state),
        'frames': frames,
        'failures': list(failures),
        'cleanup': dict(cleanup or {}),
    }


def verify(receipt, out_dir, *, expect, allow_unverified_published=False):
    """Return failure strings; empty means the receipt is acceptable.

    ``expect`` carries what this run must have produced: ``lane``,
    ``scenario``, ``run_id``, ``run_attempt``, ``app_id``, ``runtime``
    (expected runtime ref/commit), and for the candidate lane
    ``source_sha`` and ``bundle_sha256``. The populated fixture also needs
    ``fixture_dir``, the checked-out fixture. All of these are required: an
    expectation that is missing or empty fails the receipt, so an absent
    digest can never match an absent digest.
    """
    out_dir = Path(out_dir)
    bad = []
    required = ['lane', 'scenario', 'run_id', 'run_attempt', 'app_id',
                'runtime', 'runtime_commit']
    if expect.get('lane') == 'candidate-build':
        required += ['source_sha', 'bundle_sha256']
    if expect.get('scenario') == FIXTURE_SCENARIO:
        required.append('fixture_dir')
    for key in required:
        if not expect.get(key):
            bad.append(f'expectation {key!r} not supplied')
    if bad:
        return bad
    if not isinstance(receipt, dict):
        return ['receipt is not an object']
    extra = set(receipt) - ALLOWED_KEYS
    if extra:
        bad.append(f'non-allowlisted receipt keys: {sorted(extra)}')
    if receipt.get('schema_version') != SCHEMA_VERSION:
        bad.append('unsupported schema_version')

    lane = receipt.get('lane')
    if lane not in LANES:
        bad.append(f'unknown lane {lane!r}')
    if lane != expect['lane']:
        bad.append(f'lane {lane!r} is not the expected {expect["lane"]!r}')
    if receipt.get('scenario') != expect['scenario']:
        bad.append('scenario does not match the one under review')
    if receipt.get('scenario') not in SCENARIOS:
        bad.append('unknown scenario')

    run = receipt.get('run') or {}
    if str(run.get('id')) != str(expect['run_id']) or \
            str(run.get('attempt')) != str(expect['run_attempt']):
        bad.append('receipt is from another workflow run (stale)')

    artifact = receipt.get('artifact') or {}
    source = receipt.get('source') or {}
    if artifact.get('app_id') != expect['app_id']:
        bad.append('wrong app id')
    if artifact.get('runtime') != expect['runtime']:
        bad.append('wrong runtime')
    if not artifact.get('app_commit') or artifact.get('app_commit') == UNKNOWN:
        bad.append('app commit/digest not recorded')
    if not artifact.get('runtime_commit') or \
            artifact.get('runtime_commit') == UNKNOWN:
        bad.append('runtime commit/digest not recorded')
    elif artifact.get('runtime_commit') != expect['runtime_commit']:
        bad.append('runtime commit does not match the installed runtime')

    if expect['lane'] == 'published-artifact':
        # Never infer source from the checked-out PR.
        if source.get('binding') != UNKNOWN:
            bad.append('published lane must record source binding as unknown')
    else:
        if artifact.get('source') != 'bundle':
            bad.append('candidate lane did not install the built bundle '
                       '(published package substituted?)')
        if artifact.get('bundle_sha256') != expect['bundle_sha256']:
            bad.append('bundle digest does not match the built candidate')
        if source.get('commit') != expect['source_sha']:
            bad.append('source digest does not match the candidate commit')
        if source.get('binding') != 'bundle-built-from-commit':
            bad.append('candidate source binding missing')

    state = receipt.get('state') or {}
    recorded_failures = receipt.get('failures') or []
    unverified_published = (
        allow_unverified_published and
        expect['lane'] == 'published-artifact' and
        not state.get('readback') and
        'app-state readback file missing or unreadable' in recorded_failures)
    want = SCENARIOS.get(receipt.get('scenario'), {})
    if not unverified_published:
        if not state.get('readback'):
            bad.append('no app-state readback (window visibility is not enough)')
        if state.get('screen') in ('loading', 'error'):
            bad.append(f'app frozen on {state["screen"]} screen')
        if state.get('window_owner') != expect['app_id']:
            bad.append('window owner is not the target app (unrelated window)')
    capture_window = state.get('capture_window') or {}
    window_id = capture_window.get('window_id')
    if not isinstance(window_id, str) or \
            not re.fullmatch(r'0x[0-9a-fA-F]+', window_id):
        bad.append('captured X11 window identity missing or invalid')
    identity = window_identity(
        capture_window.get('application_id'), capture_window.get('wm_class'),
        expect['app_id'])
    if not identity or capture_window.get('identity') != identity or \
            not capture_window.get('wm_class') or \
            capture_window.get('selection') not in (
                'app-pid', 'app-descendant', 'class-fallback'):
        bad.append('captured window is not the target app')
    if not unverified_published:
        for key, value in want.items():
            if state.get(key) != value:
                bad.append(f'state assertion failed: {key} != {value!r}')
        if receipt.get('scenario') in ('no-homebrew', 'no-homebrew-search') \
                and state.get('no_homebrew_message') != NO_HOMEBREW_MESSAGE:
            bad.append('expected no-Homebrew message missing or incorrect')
    if expect['scenario'] == FIXTURE_SCENARIO:
        bad += check_fixture(state, expect['fixture_dir'])
    else:
        fixture_state = [key for key in FIXTURE_KEYS if key in state]
        if fixture_state:
            bad.append(f'fixture state in a {expect["scenario"]} receipt: '
                       f'{fixture_state}')
    if receipt.get('scenario') in INTERACTION_SCREENS:
        bad += check_interaction(
            state.get('interaction'), INTERACTION_SCREENS[receipt['scenario']],
            out_dir)

    frames = receipt.get('frames') or {}
    if not frames:
        bad.append('missing capture: no frames')
    on_disk = {p.name for p in out_dir.glob('*.png')}
    if on_disk != set(frames):
        bad.append('frames on disk differ from the receipt manifest '
                   f'(stale or foreign images: {sorted(on_disk ^ set(frames))})')
    render = (receipt.get('environment') or {}).get('render') or {}
    frame_sizes = render.get('frame_sizes') or {}
    for name, digest in frames.items():
        path = out_dir / name
        if not path.is_file():
            continue
        with open(path, 'rb') as handle:
            if handle.read(8) != PNG_MAGIC:
                bad.append(f'{name} is not a PNG')
        try:
            dimensions = png_dimensions(path)
        except (OSError, ValueError) as exc:
            bad.append(f'{name} is a malformed PNG: {exc}')
        else:
            if frame_sizes.get(name) != dimensions:
                bad.append(f'{name} frame dimensions do not match receipt')
        if sha256_file(path) != digest:
            bad.append(f'{name} hash differs from receipt (stale PNG)')

    if unverified_published:
        recorded_failures = [
            failure for failure in recorded_failures
            if failure != 'app-state readback file missing or unreadable']
    if recorded_failures:
        bad.append(f'recorded failures: {recorded_failures}')
    if not (receipt.get('cleanup') or {}).get('completed'):
        bad.append('owned-cleanup result missing or incomplete')
    if unverified_published and not bad:
        return [UNVERIFIED_PUBLISHED_READBACK]
    return bad


def flatpak_info(app_id, option):
    """One ``flatpak info --user --show-*`` value, or UNKNOWN."""
    try:
        out = subprocess.run(
            ['flatpak', 'info', '--user', option, app_id],
            capture_output=True, text=True, check=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return UNKNOWN
    return out.stdout.strip() or UNKNOWN


def read_state(path, label='app-state readback'):
    """Return (state, failures). Never synthesizes: a gap stays a gap."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}, [f'{label} file missing or unreadable']
    if not isinstance(data, dict):
        return {}, [f'{label} is not an object']
    return data, []


def read_capture_window(path):
    """Return (window, failures), including what the wrapper reported."""
    window, failures = read_state(path, 'capture-window evidence')
    status, status_failures = read_state(
        Path(path).with_name(CAPTURE_STATUS_FILE), 'capture-window status')
    failures += status_failures
    if not status_failures and status.get('error') is not None:
        failures.append(f'capture-window failed (exit status '
                        f'{status.get("exit_status")}): {status["error"]}')
    return window, failures


def write_receipt(args):
    out_dir = Path(args.out_dir)
    candidate = args.lane == 'candidate-build'
    state, failures = read_state(args.state_file)
    failures += args.failure or []
    capture_window, capture_failures = read_capture_window(
        args.capture_window_file)
    failures += capture_failures
    if capture_window:
        state['capture_window'] = capture_window
    if args.interaction_file:
        interaction, interaction_failures = read_state(
            args.interaction_file, 'interaction evidence')
        failures += interaction_failures
        if interaction:
            state['interaction'] = interaction
            if interaction_is_late(interaction, out_dir):
                failures.append(LATE_INTERACTION)
    if args.fixture_dir:
        try:
            state['fixture_files'] = fixture_files(args.fixture_dir)
        except OSError as exc:
            failures.append(f'fixture directory unreadable: {exc}')

    def info(value, option):
        return value or flatpak_info(args.app_id, option)

    runtime_ref = info(args.runtime, '--show-runtime')
    artifact = {
        'app_id': args.app_id,
        'ref': info(args.ref, '--show-ref'),
        'app_commit': info(args.commit, '--show-commit'),
        'runtime': runtime_ref,
        'runtime_commit': (args.runtime_commit or
                           flatpak_info(runtime_ref, '--show-commit')),
        'architecture': args.arch or UNKNOWN,
        'source': 'bundle' if candidate else 'remote',
    }
    if candidate:
        artifact['bundle_sha256'] = args.bundle_sha256 or UNKNOWN
        source = {'binding': 'bundle-built-from-commit',
                  'commit': args.source_sha or UNKNOWN}
    else:
        artifact['remote'] = args.remote or UNKNOWN
        source = {'binding': UNKNOWN}
    receipt = build_receipt(
        lane=args.lane, scenario=args.scenario,
        run={'id': args.run_id, 'attempt': args.run_attempt},
        artifact=artifact, source=source,
        environment={'capture_action': args.capture_action_rev or UNKNOWN,
                     'runner': args.runner or UNKNOWN,
                     'screen': args.screen or UNKNOWN},
        state=state, out_dir=out_dir, failures=failures,
        cleanup={'completed': bool(args.cleanup)},
    )
    (out_dir / 'receipt.json').write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + '\n')
    manifest = {name: sha256_file(out_dir / name)
                for name in sorted(p.name for p in out_dir.iterdir()
                                   if p.is_file() and p.name != 'manifest.json')}
    (out_dir / 'manifest.json').write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + '\n')
    print(f'wrote {out_dir / "receipt.json"}')
    return 0


class CaptureError(Exception):
    """The wrapper cannot vouch for the captured window."""

    def __init__(self, message, status=1):
        super().__init__(message)
        self.status = status


def write_json(path, data):
    """Replace ``path`` in one step, so no reader sees a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_file = path.with_name(path.name + '.tmp')
    temp_file.write_text(json.dumps(data, sort_keys=True) + '\n',
                         encoding='utf-8')
    temp_file.replace(path)


def select_window():
    """Return (window id, selection) as the shared action picks it, or None."""
    selectors = (
        ('app-pid', ['--pid', str(os.getpid())]),
        ('app-descendant', ['--any-pid-descendant', str(os.getpid())]),
        ('class-fallback', ['--class', '.']),
    )
    for selection, selector in selectors:
        try:
            windows = subprocess.run(
                ['xdotool', 'search', '--onlyvisible', *selector],
                capture_output=True, text=True, check=False, timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            raise CaptureError(f'xdotool failed: {exc}') from exc
        if windows.returncode == 0:
            window_id = windows.stdout.split()[-1]
            if re.fullmatch(r'0[xX][0-9a-fA-F]+', window_id):
                return f'0x{int(window_id, 16):x}', selection
            if re.fullmatch(r'[0-9]+', window_id):
                return f'0x{int(window_id, 10):x}', selection
            raise CaptureError(
                f'xdotool returned an invalid window ID: {window_id!r}')
        if windows.returncode != 1:
            raise CaptureError('xdotool could not inspect windows: '
                               f'{windows.stderr.strip()}')
    return None


def inspect_window(window_id, selection, app_id):
    """Return the capture-window record, or raise if it is not the app's."""
    try:
        properties = subprocess.run(
            ['xprop', '-id', window_id, '_GTK_APPLICATION_ID', 'WM_CLASS'],
            capture_output=True, text=True, check=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise CaptureError(f'xprop failed: {exc}') from exc
    app_match = re.search(
        r'_GTK_APPLICATION_ID\([^)]*\)\s*=\s*"([^"]+)"', properties)
    class_match = re.search(r'WM_CLASS\([^)]*\)\s*=\s*(.*)', properties)
    classes = re.findall(
        r'"([^"]+)"', class_match.group(1)) if class_match else []
    application_id = app_match.group(1) if app_match else None
    wm_class = classes[-1] if classes else None
    identity = window_identity(application_id, wm_class, app_id)
    if not identity or not wm_class:
        raise CaptureError(
            'selected window has the wrong application identity '
            f'(_GTK_APPLICATION_ID {application_id!r}, WM_CLASS {classes!r})')
    return {
        'window_id': window_id,
        'application_id': application_id,
        'wm_class': wm_class,
        'selection': selection,
        'identity': identity,
    }


class SearchInteraction:
    """Press Ctrl+F on the browse page and read the search page back.

    ``watch_window`` calls ``step`` on every pass, so the window checks go on
    during the interaction. The record is saved incomplete from the start:
    whatever stops the capture early leaves it that way.
    """

    def __init__(self, args):
        self.state_file = args.state_file
        self.path = Path(args.out_file).with_name(INTERACTION_FILE)
        self.timeout = args.timeout
        self.deadline = None
        self.record = {
            'action': INTERACTION_ACTION, 'attempts': 0,
            'failed_attempts': [], 'before': None, 'after': None,
            'completed_at': None,
        }
        self.save()

    @property
    def completed(self):
        return self.record['completed_at'] is not None

    def save(self):
        write_json(self.path, self.record)

    def step(self, window_id):
        if self.completed:
            return
        state, _failures = read_state(self.state_file)
        screen = state.get('screen')
        now = time.monotonic()
        if self.record['before'] is None:
            if self.deadline is None:
                self.deadline = now + self.timeout
            if screen == 'browse':
                self.record['before'] = state
                self.press(window_id)
            elif now >= self.deadline:
                raise CaptureError('interaction timed out waiting for the '
                                   f'browse screen (last screen {screen!r})')
        elif screen == 'search':
            self.record['after'] = state
            self.record['completed_at'] = time.time()
            self.save()
        elif now >= self.deadline:
            self.fail_attempt(f'screen is still {screen!r}')
            self.press(window_id)

    def press(self, window_id):
        """Send the key with XTEST; GTK ignores ``xdotool key --window``."""
        self.record['attempts'] += 1
        self.save()
        try:
            # No window manager runs here, so focus instead of activating.
            for command in (['windowfocus', '--sync', window_id],
                            ['key', '--clearmodifiers', 'ctrl+f']):
                subprocess.run(['xdotool', *command], capture_output=True,
                               text=True, check=True, timeout=5)
        except (OSError, subprocess.SubprocessError) as exc:
            self.fail_attempt(f'xdotool failed: {exc}')
            self.press(window_id)
            return
        self.deadline = time.monotonic() + INTERACTION_ATTEMPT_SECONDS

    def fail_attempt(self, error):
        attempt = self.record['attempts']
        self.record['failed_attempts'].append(
            {'attempt': attempt, 'error': error})
        self.save()
        if attempt >= INTERACTION_ATTEMPTS:
            raise CaptureError('interaction did not reach the search screen '
                               f'after {attempt} attempts: {error}')


def watch_window(app, args, interaction=None):
    """Record the app's window and check it until the action stops us."""
    deadline = time.monotonic() + args.timeout
    recorded = None
    while app.poll() is None:
        selected = select_window()
        if selected:
            if recorded and recorded['window_id'] != selected[0]:
                raise CaptureError('selected X11 window changed during capture')
            recorded = inspect_window(*selected, args.app_id)
            write_json(Path(args.out_file), recorded)
            if interaction:
                interaction.step(recorded['window_id'])
        elif recorded:
            raise CaptureError('selected X11 window disappeared during capture')
        elif time.monotonic() >= deadline:
            raise CaptureError(
                'target window did not appear before the deadline')
        time.sleep(0.2)
    raise CaptureError(
        f'app exited with status {app.returncode} before the capture ended',
        app.returncode)


def capture_window(args):
    """Run the app and record the unique visible X11 window the action selects.

    The shared action ends a capture with SIGTERM, so that is the one clean
    way out; every other exit leaves an error in the status file.
    """
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    app = None
    interaction = None

    def stop(signum, _frame):
        raise SystemExit(128 + signum)

    def report(status, error=None):
        write_json(Path(args.out_file).with_name(CAPTURE_STATUS_FILE),
                   {'exit_status': status, 'error': error})

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        if not command:
            raise CaptureError('no app command supplied', 2)
        if args.interaction:
            interaction = SearchInteraction(args)
        try:
            app = subprocess.Popen(command)
        except OSError as exc:
            raise CaptureError(f'could not start app: {exc}') from exc
        watch_window(app, args, interaction)
    except CaptureError as exc:
        print(f'capture-window: {exc}', file=sys.stderr)
        report(exc.status, str(exc))
        return exc.status
    except SystemExit as exc:
        unfinished = args.interaction and not (
            interaction and interaction.completed)
        report(exc.code, 'stopped before the interaction completed'
               if unfinished else None)
        raise
    finally:
        if app and app.poll() is None:
            app.terminate()
            try:
                app.wait(timeout=5)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('receipt', help='write receipt.json and manifest.json')
    r.add_argument('--lane', required=True, choices=LANES)
    r.add_argument('--scenario', required=True, choices=sorted(SCENARIOS))
    r.add_argument('--out-dir', required=True)
    r.add_argument('--state-file', required=True)
    r.add_argument('--capture-window-file', required=True)
    r.add_argument('--interaction-file',
                   help='interaction.json that capture-window wrote')
    r.add_argument('--fixture-dir',
                   help='fixture directory the app ran against; its file '
                        'digests go in the receipt')
    r.add_argument('--app-id', default='org.tunaos.tavern')
    r.add_argument('--run-id', default=os.environ.get('GITHUB_RUN_ID', ''))
    r.add_argument('--run-attempt',
                   default=os.environ.get('GITHUB_RUN_ATTEMPT', ''))
    r.add_argument('--ref', help='default: flatpak info --show-ref')
    r.add_argument('--commit', help='default: flatpak info --show-commit')
    r.add_argument('--runtime', help='default: flatpak info --show-runtime')
    r.add_argument('--runtime-commit')
    r.add_argument('--arch')
    r.add_argument('--remote')
    r.add_argument('--capture-action-rev')
    r.add_argument('--runner')
    r.add_argument('--screen', help='display dimensions reported by xdpyinfo')
    r.add_argument('--source-sha')
    r.add_argument('--bundle-sha256')
    r.add_argument('--failure', action='append')
    r.add_argument('--cleanup', action='store_true',
                   help='owned cleanup completed')
    c = sub.add_parser('capture-window',
                       help='run the app and record its selected X11 window')
    c.add_argument('--app-id', default='org.tunaos.tavern')
    c.add_argument('--out-file', required=True)
    c.add_argument('--timeout', type=float, default=60)
    c.add_argument('--interaction', choices=('search',),
                   help='open the search page with Ctrl+F and record it; '
                        'needs --state-file')
    c.add_argument('--state-file', help='app-state readback file to poll')
    c.add_argument('command', nargs=argparse.REMAINDER)
    v = sub.add_parser('verify', help='verify a receipt against expectations')
    v.add_argument('--receipt', required=True)
    v.add_argument('--out-dir', required=True)
    v.add_argument('--lane', required=True, choices=LANES)
    v.add_argument('--scenario', required=True, choices=sorted(SCENARIOS))
    v.add_argument('--run-id', required=True)
    v.add_argument('--run-attempt', required=True)
    v.add_argument('--app-id', default='org.tunaos.tavern')
    v.add_argument('--runtime', required=True)
    v.add_argument('--runtime-commit', required=True)
    v.add_argument('--source-sha')
    v.add_argument('--bundle-sha256')
    v.add_argument('--fixture-dir',
                   help='checked-out fixture directory; required for the '
                        f'{FIXTURE_SCENARIO} scenario')
    v.add_argument('--allow-unverified-published', action='store_true',
                   help='report missing published app-state readback as '
                        'unverified, not passed')
    args = parser.parse_args(argv)
    if args.cmd == 'receipt':
        return write_receipt(args)
    if args.cmd == 'capture-window':
        if args.interaction and not args.state_file:
            c.error('--interaction needs --state-file')
        return capture_window(args)
    receipt = json.loads(Path(args.receipt).read_text())
    expect = {
        'lane': args.lane, 'scenario': args.scenario,
        'run_id': args.run_id, 'run_attempt': args.run_attempt,
        'app_id': args.app_id, 'runtime': args.runtime,
        'runtime_commit': args.runtime_commit,
        'source_sha': args.source_sha, 'bundle_sha256': args.bundle_sha256,
        'fixture_dir': args.fixture_dir,
    }
    failures = verify(
        receipt, args.out_dir, expect=expect,
        allow_unverified_published=args.allow_unverified_published)
    if failures == [UNVERIFIED_PUBLISHED_READBACK]:
        print(UNVERIFIED_PUBLISHED_READBACK)
        return 2
    for line in failures:
        print(f'FAIL: {line}', file=sys.stderr)
    if failures:
        return 1
    print(f'ok: {args.lane}/{args.scenario} receipt accepted')
    return 0


if __name__ == '__main__':
    sys.exit(main())
