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
the app alive while checking that the selected window remains Tavern's.
"""

import argparse
import hashlib
import json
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
    'populated-fixture': {
        'screen': 'browse', 'brew_available': True, 'fixture_loaded': True,
    },
}
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
UNKNOWN = 'unknown'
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
    ``source_sha`` and ``bundle_sha256``. All of these are required: an
    expectation that is missing or empty fails the receipt, so an absent
    digest can never match an absent digest.
    """
    out_dir = Path(out_dir)
    bad = []
    required = ['lane', 'scenario', 'run_id', 'run_attempt', 'app_id',
                'runtime', 'runtime_commit']
    if expect.get('lane') == 'candidate-build':
        required += ['source_sha', 'bundle_sha256']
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
    if capture_window.get('application_id') != expect['app_id'] or \
            not capture_window.get('wm_class') or \
            capture_window.get('selection') not in (
                'app-pid', 'app-descendant', 'class-fallback'):
        bad.append('captured window is not the target app')
    if not unverified_published:
        for key, value in want.items():
            if state.get(key) != value:
                bad.append(f'state assertion failed: {key} != {value!r}')
        if receipt.get('scenario') == 'no-homebrew' and \
                state.get('no_homebrew_message') != NO_HOMEBREW_MESSAGE:
            bad.append('expected no-Homebrew message missing or incorrect')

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


def read_state(path):
    """Return (state, failures). Never synthesizes: a gap stays a gap."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}, ['app-state readback file missing or unreadable']
    if not isinstance(data, dict):
        return {}, ['app-state readback is not an object']
    return data, []


def write_receipt(args):
    out_dir = Path(args.out_dir)
    candidate = args.lane == 'candidate-build'
    state, failures = read_state(args.state_file)
    failures += args.failure or []
    capture_window, capture_failures = read_state(args.capture_window_file)
    if capture_failures:
        failures.extend(
            failure.replace('app-state readback', 'capture-window evidence')
            for failure in capture_failures)
    else:
        state['capture_window'] = capture_window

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


def capture_window(args):
    """Run the app and record the unique visible X11 window the action selects."""
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    if not command:
        print('capture-window: no app command supplied', file=sys.stderr)
        return 2
    try:
        app = subprocess.Popen(command)
    except OSError as exc:
        print(f'capture-window: could not start app: {exc}', file=sys.stderr)
        return 1

    def stop_app(signum, _frame):
        if app.poll() is None:
            app.terminate()
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, stop_app)
    signal.signal(signal.SIGINT, stop_app)

    out_file = Path(args.out_file)
    deadline = time.monotonic() + args.timeout
    recorded = None
    try:
        while app.poll() is None:
            selectors = (
                ('app-pid', ['--pid', str(os.getpid())]),
                ('app-descendant', [
                    '--any-pid-descendant', str(os.getpid())]),
                ('class-fallback', ['--class', '.']),
            )
            selected = None
            for selection, selector in selectors:
                try:
                    windows = subprocess.run(
                        ['xdotool', 'search', '--onlyvisible', *selector],
                        capture_output=True, text=True, check=False, timeout=5)
                except (OSError, subprocess.SubprocessError) as exc:
                    print(f'capture-window: xdotool failed: {exc}',
                          file=sys.stderr)
                    return 1
                if windows.returncode == 0:
                    selected = (windows.stdout.split()[-1], selection)
                    break
                if windows.returncode != 1:
                    print('capture-window: xdotool could not inspect windows: '
                          f'{windows.stderr.strip()}', file=sys.stderr)
                    return 1
            if selected:
                window_id, selection = selected
                if re.fullmatch(r'0[xX][0-9a-fA-F]+', window_id):
                    window_id = f'0x{int(window_id, 16):x}'
                elif re.fullmatch(r'[0-9]+', window_id):
                    window_id = f'0x{int(window_id, 10):x}'
                else:
                    print('capture-window: xdotool returned an invalid window '
                          f'ID: {window_id!r}', file=sys.stderr)
                    return 1
                if recorded and recorded['window_id'] != window_id:
                    print('capture-window: selected X11 window changed during '
                          'capture', file=sys.stderr)
                    return 1
                try:
                    properties = subprocess.run(
                        ['xprop', '-id', window_id, '_GTK_APPLICATION_ID',
                         'WM_CLASS'], capture_output=True, text=True,
                        check=True, timeout=5)
                except (OSError, subprocess.SubprocessError) as exc:
                    print(f'capture-window: xprop failed: {exc}',
                          file=sys.stderr)
                    return 1
                app_match = re.search(
                    r'_GTK_APPLICATION_ID\([^)]*\)\s*=\s*"([^"]+)"',
                    properties.stdout)
                class_match = re.search(
                    r'WM_CLASS\([^)]*\)\s*=\s*(.*)', properties.stdout)
                classes = re.findall(
                    r'"([^"]+)"', class_match.group(1)) if class_match else []
                application_id = app_match.group(1) if app_match else None
                if application_id != args.app_id and args.app_id in classes:
                    application_id = args.app_id
                if application_id != args.app_id or not classes:
                    print('capture-window: selected window has the wrong '
                          'application identity', file=sys.stderr)
                    return 1
                recorded = {
                    'window_id': window_id,
                    'application_id': application_id,
                    'wm_class': classes[-1],
                    'selection': selection,
                }
                out_file.parent.mkdir(parents=True, exist_ok=True)
                temp_file = out_file.with_name(out_file.name + '.tmp')
                temp_file.write_text(
                    json.dumps(recorded, sort_keys=True) + '\n',
                    encoding='utf-8')
                temp_file.replace(out_file)
            elif recorded is not None:
                print('capture-window: selected X11 window disappeared during '
                      'capture', file=sys.stderr)
                return 1
            if recorded is None and time.monotonic() >= deadline:
                print('capture-window: target window did not appear before '
                      'the deadline', file=sys.stderr)
                return 1
            time.sleep(0.2)
        return app.returncode
    finally:
        if app.poll() is None:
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
    v.add_argument('--allow-unverified-published', action='store_true',
                   help='report missing published app-state readback as '
                        'unverified, not passed')
    args = parser.parse_args(argv)
    if args.cmd == 'receipt':
        return write_receipt(args)
    if args.cmd == 'capture-window':
        return capture_window(args)
    receipt = json.loads(Path(args.receipt).read_text())
    expect = {
        'lane': args.lane, 'scenario': args.scenario,
        'run_id': args.run_id, 'run_attempt': args.run_attempt,
        'app_id': args.app_id, 'runtime': args.runtime,
        'runtime_commit': args.runtime_commit,
        'source_sha': args.source_sha, 'bundle_sha256': args.bundle_sha256,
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
