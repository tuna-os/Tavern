# SPDX-License-Identifier: GPL-3.0-or-later
"""Oracle tests for tools/visual_evidence.py: one positive control per lane
and a negative fixture for each rejection the acceptance contract names."""
import copy
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

import pytest

from loader import REPO_ROOT, load_module

ve = load_module('tools/visual_evidence.py', 'visual_evidence')

APP = 'org.tunaos.tavern'
SHA = 'a' * 40
BUNDLE = 'b' * 64
SEARCH = 'no-homebrew-search'
POPULATED = 'populated-fixture'
FIXTURE_DIR = REPO_ROOT / 'tools/fixtures/visual-populated'
# Written out, so that a mistake in the verifier's own list cannot hide.
FIXTURE_STATE = {
    'formulae': ['bat', 'fzf', 'gh', 'git', 'htop', 'jq', 'oniguruma',
                 'ripgrep'],
    'casks': ['firefox', 'font-jetbrains-mono', 'obsidian',
              'visual-studio-code'],
    'installed': ['bat', 'firefox', 'jq', 'oniguruma', 'ripgrep'],
    'outdated': ['ripgrep'],
}


def png_bytes(width, height):
    def chunk(name, data):
        body = name + data
        return (struct.pack('!I', len(data)) + body +
                struct.pack('!I', zlib.crc32(body) & 0xffffffff))

    return (ve.PNG_MAGIC + chunk(
        b'IHDR', struct.pack('!2I5B', width, height, 8, 2, 0, 0, 0)) +
        chunk(b'IDAT', zlib.compress(
            (b'\x00' + b'\x00' * (width * 3)) * height)) +
        chunk(b'IEND', b''))


def app_state(screen):
    return {'readback': True, 'window_owner': APP, 'screen': screen,
            'brew_available': False, 'brew_missing_banner_revealed': True,
            'no_homebrew_message': ve.NO_HOMEBREW_MESSAGE}


def interaction_record(**over):
    return {'action': 'key ctrl+f', 'attempts': 1, 'failed_attempts': [],
            'before': app_state('browse'), 'after': app_state('search'),
            'completed_at': time.time() - 5, **over}


def make(tmp_path, lane, scenario='no-homebrew', **over):
    png = tmp_path / 'main-window.png'
    png.write_bytes(png_bytes(3, 2))
    candidate = lane == 'candidate-build'
    state = {
        'readback': True, 'window_owner': APP, 'screen': 'browse',
        'capture_window': {
            'window_id': '0x42', 'application_id': APP,
            'wm_class': 'org.tunaos.tavern', 'selection': 'app-pid',
            'identity': 'gtk-application-id',
        },
        **ve.SCENARIOS[scenario],
    }
    if scenario.startswith('no-homebrew'):
        state['no_homebrew_message'] = ve.NO_HOMEBREW_MESSAGE
    if scenario == SEARCH:
        state['interaction'] = interaction_record()
    if scenario == POPULATED:
        state['fixture'] = copy.deepcopy(FIXTURE_STATE)
        state['fixture_files'] = {
            name: ve.sha256_file(FIXTURE_DIR / name)
            for name in ('brew', 'casks.json', 'formulae.json')}
    receipt = ve.build_receipt(
        lane=lane, scenario=scenario,
        run={'id': '7', 'attempt': '1'},
        artifact={
            'app_id': APP, 'app_commit': 'c0ffee',
            'runtime': 'org.gnome.Platform//50',
            'runtime_commit': 'runtime-c0ffee',
            **({'source': 'bundle', 'bundle_sha256': BUNDLE} if candidate
               else {'source': 'remote', 'remote': 'tuna-os'}),
        },
        source=({'binding': 'bundle-built-from-commit', 'commit': SHA}
                if candidate else {'binding': 'unknown'}),
        environment={'capture_action': '4ad379e'},
        state=state, out_dir=tmp_path, cleanup={'completed': True},
    )
    receipt.update(over)
    expect = {
        'lane': lane, 'scenario': scenario, 'run_id': '7',
        'run_attempt': '1', 'app_id': APP,
        'runtime': 'org.gnome.Platform//50',
        'runtime_commit': 'runtime-c0ffee',
        'source_sha': SHA, 'bundle_sha256': BUNDLE,
    }
    if scenario == POPULATED:
        expect['fixture_dir'] = str(FIXTURE_DIR)
    return receipt, expect


@pytest.mark.parametrize('lane', ve.LANES)
@pytest.mark.parametrize('scenario', sorted(ve.SCENARIOS))
def test_positive_control(tmp_path, lane, scenario):
    receipt, expect = make(tmp_path, lane, scenario)
    assert ve.verify(receipt, tmp_path, expect=expect) == []


def test_candidate_accepts_default_browse_readback(tmp_path):
    receipt, expect = make(tmp_path, 'candidate-build')

    assert ve.verify(receipt, tmp_path, expect=expect) == []


def reject(tmp_path, lane, mutate, needle, scenario='no-homebrew'):
    receipt, expect = make(tmp_path, lane, scenario)
    receipt = copy.deepcopy(receipt)
    mutate(receipt, expect)
    failures = ve.verify(receipt, tmp_path, expect=expect)
    assert any(needle in f for f in failures), failures


def test_published_substituted_for_candidate(tmp_path):
    def m(r, e):
        r['artifact']['source'] = 'remote'
    reject(tmp_path, 'candidate-build', m, 'published package substituted')


def test_published_lane_cannot_claim_source(tmp_path):
    def m(r, e):
        r['source'] = {'binding': 'bundle-built-from-commit', 'commit': SHA}
    reject(tmp_path, 'published-artifact', m, 'unknown')


def test_wrong_app(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['artifact'].update(app_id='org.other.App'),
           'wrong app id')


def test_wrong_runtime(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['artifact'].update(runtime='org.gnome.Platform//49'),
           'wrong runtime')


def test_wrong_runtime_commit(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['artifact'].update(runtime_commit='old-runtime'),
           'runtime commit')


def test_wrong_source_digest(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['source'].update(commit='d' * 40),
           'source digest')


def test_wrong_bundle_digest(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['artifact'].update(bundle_sha256='e' * 64),
           'bundle digest')


@pytest.mark.parametrize('lane,key', [
    ('candidate-build', 'bundle_sha256'), ('candidate-build', 'source_sha'),
    ('candidate-build', 'runtime'), ('published-artifact', 'runtime'),
    ('candidate-build', 'runtime_commit'),
    ('published-artifact', 'runtime_commit'),
])
@pytest.mark.parametrize('value', [None, ''])
def test_missing_expectation_fails(tmp_path, lane, key, value):
    receipt, expect = make(tmp_path, lane)
    expect[key] = value
    if key == 'bundle_sha256':
        receipt['artifact'].pop('bundle_sha256')
    if key == 'source_sha':
        receipt['source'].pop('commit')
    if key == 'runtime':
        receipt['artifact'].pop('runtime')
    if key == 'runtime_commit':
        receipt['artifact'].pop('runtime_commit')
    failures = ve.verify(receipt, tmp_path, expect=expect)
    assert any(f'expectation {key!r} not supplied' in f for f in failures)


def test_stale_png_modified(tmp_path):
    def m(r, e):
        (tmp_path / 'main-window.png').write_bytes(ve.PNG_MAGIC + b'older')
    reject(tmp_path, 'candidate-build', m, 'stale PNG')


def test_stale_committed_png_present(tmp_path):
    def m(r, e):
        (tmp_path / 'committed-baseline.png').write_bytes(ve.PNG_MAGIC)
    reject(tmp_path, 'candidate-build', m, 'stale or foreign')


def test_receipt_from_another_run(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['run'].update(id='6'), 'another workflow run')


def test_unrelated_window(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].update(window_owner='org.gnome.Nautilus'),
           'unrelated window')


def test_capture_window_must_be_the_target_app(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state']['capture_window'].update(
               application_id='org.gnome.Nautilus'),
           'captured window')


@pytest.mark.parametrize('screen', ['loading', 'error'])
def test_frozen_screen(tmp_path, screen):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].update(screen=screen), 'frozen')


def test_missing_expected_screen(tmp_path):
    def remove_screen(receipt, _expect):
        receipt['state'].pop('screen')
    reject(tmp_path, 'candidate-build', remove_screen,
           'state assertion failed: screen')


def test_unexpected_screen(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].update(screen='settings'),
           'state assertion failed: screen')


def test_missing_no_homebrew_message(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].update(no_homebrew_message=''),
           'no-Homebrew message')


def test_wrong_no_homebrew_message(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].update(
               no_homebrew_message='An unrelated non-empty banner'),
           'no-Homebrew message')


def test_visibility_only_without_readback(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].update(readback=False), 'readback')


def test_missing_capture(tmp_path):
    def m(r, e):
        (tmp_path / 'main-window.png').unlink()
        r['frames'] = {}
    reject(tmp_path, 'candidate-build', m, 'no frames')


def test_non_png_frame(tmp_path):
    def m(r, e):
        p = tmp_path / 'main-window.png'
        p.write_bytes(b'not a png')
        r['frames']['main-window.png'] = ve.sha256_file(p)
    reject(tmp_path, 'candidate-build', m, 'not a PNG')


def test_malformed_png_frame(tmp_path):
    def m(r, e):
        p = tmp_path / 'main-window.png'
        p.write_bytes(ve.PNG_MAGIC + b'garbage')
        r['frames']['main-window.png'] = ve.sha256_file(p)
    reject(tmp_path, 'candidate-build', m, 'malformed PNG')


def test_recorded_failure_and_cleanup(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r.update(failures=['retry 1: timeout']),
           'recorded failures')
    reject(tmp_path, 'candidate-build',
           lambda r, e: r.update(cleanup={}), 'cleanup')


def test_non_allowlisted_key(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r.update(env={'TOKEN': 'x'}), 'non-allowlisted')


def test_cli_roundtrip(tmp_path, capsys):
    receipt, expect = make(tmp_path, 'candidate-build')
    path = tmp_path / 'receipt.json'
    path.write_text(json.dumps(receipt))
    args = ['verify', '--receipt', str(path), '--out-dir', str(tmp_path),
            '--lane', 'candidate-build', '--scenario', 'no-homebrew',
            '--run-id', '7', '--run-attempt', '1', '--runtime',
            'org.gnome.Platform//50', '--runtime-commit',
            'runtime-c0ffee', '--source-sha', SHA,
            '--bundle-sha256', BUNDLE]
    assert ve.main(args) == 0
    assert ve.main(args[:-1] + ['f' * 64]) == 1


# --- receipt subcommand: build with the CLI, feed to verify ---------------

def write_status(tmp_path, exit_status=128 + signal.SIGTERM, error=None):
    """What capture-window leaves behind; the default is the normal stop."""
    (tmp_path / 'capture-window-status.json').write_text(
        json.dumps({'exit_status': exit_status, 'error': error}))


def cli_receipt(tmp_path, lane, write_state=True, screen=None, status=()):
    (tmp_path / 'main-window.png').write_bytes(png_bytes(3, 2))
    state = tmp_path / 'state.json'
    if write_state:
        state.write_text(json.dumps({
            'readback': True, 'window_owner': APP, 'screen': 'browse',
            'brew_available': False, 'brew_missing_banner_revealed': True,
            'no_homebrew_message': ve.NO_HOMEBREW_MESSAGE}))
    capture_window = tmp_path / 'capture-window.json'
    capture_window.write_text(json.dumps({
        'window_id': '0x42', 'application_id': APP,
        'wm_class': 'org.tunaos.tavern', 'selection': 'app-pid',
        'identity': 'gtk-application-id'}))
    write_status(tmp_path, *status)
    argv = ['receipt', '--lane', lane, '--scenario', 'no-homebrew',
            '--out-dir', str(tmp_path), '--state-file', str(state),
            '--capture-window-file', str(capture_window),
            '--run-id', '7', '--run-attempt', '1',
            '--ref', 'app/org.tunaos.tavern/x86_64/stable',
            '--commit', 'c0ffee', '--runtime', 'org.gnome.Platform/x86_64/50',
            '--runtime-commit', 'runtime-c0ffee',
            '--cleanup']
    if lane == 'candidate-build':
        argv += ['--source-sha', SHA, '--bundle-sha256', BUNDLE]
    else:
        argv += ['--remote', 'flatpark']
    if screen:
        argv += ['--screen', screen]
    assert ve.main(argv) == 0
    return json.loads((tmp_path / 'receipt.json').read_text())


def cli_expect(lane):
    return {'lane': lane, 'scenario': 'no-homebrew', 'run_id': '7',
            'run_attempt': '1', 'app_id': APP,
            'runtime': 'org.gnome.Platform/x86_64/50',
            'runtime_commit': 'runtime-c0ffee',
            'source_sha': SHA, 'bundle_sha256': BUNDLE}


@pytest.mark.parametrize('lane', ve.LANES)
def test_cli_receipt_positive_control(tmp_path, lane):
    receipt = cli_receipt(tmp_path, lane)
    assert (tmp_path / 'manifest.json').is_file()
    assert receipt['environment']['render']['screen'] == 'unknown'
    assert ve.verify(receipt, tmp_path, expect=cli_expect(lane)) == []


def test_receipt_records_png_frame_size_and_verifies(
        tmp_path, monkeypatch):
    monkeypatch.setenv('DISPLAY', ':77')
    receipt = cli_receipt(
        tmp_path, 'published-artifact', screen='1024x768x24')

    assert receipt['environment']['render'] == {
        'display': ':77',
        'frame_sizes': {'main-window.png': [3, 2]},
        'screen': '1024x768x24',
    }
    assert ve.verify(
        receipt, tmp_path, expect=cli_expect('published-artifact')) == []


@pytest.mark.parametrize('lane', ve.LANES)
def test_cli_receipt_missing_state_file_fails_verify(tmp_path, lane):
    receipt = cli_receipt(tmp_path, lane, write_state=False)
    assert 'readback' not in receipt['state']
    failures = ve.verify(receipt, tmp_path, expect=cli_expect(lane))
    assert any('readback' in f for f in failures), failures


def test_published_missing_state_is_unverified_not_passed(tmp_path):
    receipt = cli_receipt(
        tmp_path, 'published-artifact', write_state=False)
    assert ve.verify(
        receipt, tmp_path, expect=cli_expect('published-artifact'),
        allow_unverified_published=True) == [
            ve.UNVERIFIED_PUBLISHED_READBACK]


def test_cli_reports_missing_published_state_as_unverified(tmp_path, capsys):
    receipt = cli_receipt(
        tmp_path, 'published-artifact', write_state=False)
    path = tmp_path / 'receipt.json'
    path.write_text(json.dumps(receipt))
    result = ve.main([
        'verify', '--receipt', str(path), '--out-dir', str(tmp_path),
        '--lane', 'published-artifact', '--scenario', 'no-homebrew',
        '--run-id', '7', '--run-attempt', '1',
        '--runtime', 'org.gnome.Platform/x86_64/50',
        '--runtime-commit', 'runtime-c0ffee',
        '--allow-unverified-published',
    ])

    assert result == 2
    assert 'UNVERIFIED' in capsys.readouterr().out


def test_published_missing_state_does_not_hide_artifact_failures(tmp_path):
    receipt = cli_receipt(
        tmp_path, 'published-artifact', write_state=False)
    receipt['artifact']['app_commit'] = ve.UNKNOWN
    failures = ve.verify(
        receipt, tmp_path, expect=cli_expect('published-artifact'),
        allow_unverified_published=True)
    assert any('app commit/digest' in failure for failure in failures)
    assert ve.UNVERIFIED_PUBLISHED_READBACK not in failures


def test_candidate_missing_state_cannot_be_unverified(tmp_path):
    receipt = cli_receipt(tmp_path, 'candidate-build', write_state=False)
    failures = ve.verify(
        receipt, tmp_path, expect=cli_expect('candidate-build'),
        allow_unverified_published=True)

    assert any('readback' in failure for failure in failures)
    assert ve.UNVERIFIED_PUBLISHED_READBACK not in failures


def test_published_workflow_verifies_the_installed_runtime():
    workflow = (Path(__file__).resolve().parents[2] /
                '.github/workflows/screenshots.yml').read_text()
    published_verify = workflow.split('name: Verify receipt', 1)[1].split(
        'name: Build receipt', 1)[0]
    assert 'flatpak info --user --show-runtime org.tunaos.tavern' \
        in published_verify
    assert '--runtime "$runtime"' in published_verify
    assert '--runtime-commit "$runtime_commit"' in published_verify
    assert '--allow-unverified-published' in published_verify
    assert 'published-artifact: UNVERIFIED' in published_verify
    candidate_verify = workflow.split(
        'name: Verify receipt', 2)[2].split(
            'name: Build receipt', 1)[0]
    assert '--allow-unverified-published' not in candidate_verify


def test_cli_receipt_failure_flags_fail_verify(tmp_path):
    (tmp_path / 'main-window.png').write_bytes(png_bytes(3, 2))
    (tmp_path / 'state.json').write_text(json.dumps({
        'readback': True, 'window_owner': APP, 'screen': 'browse',
        'brew_available': False, 'brew_missing_banner_revealed': True,
        'no_homebrew_message': ve.NO_HOMEBREW_MESSAGE}))
    (tmp_path / 'capture-window.json').write_text(json.dumps({
        'window_id': '0x42', 'application_id': APP,
        'wm_class': 'org.tunaos.tavern', 'selection': 'app-pid',
        'identity': 'gtk-application-id'}))
    write_status(tmp_path)
    argv = ['receipt', '--lane', 'candidate-build', '--scenario', 'no-homebrew',
           '--out-dir', str(tmp_path), '--state-file',
           str(tmp_path / 'state.json'),
           '--run-id', '7', '--run-attempt', '1',
           '--ref', 'app/org.tunaos.tavern/x86_64/stable',
           '--commit', 'c0ffee', '--runtime', 'org.gnome.Platform/x86_64/50',
           '--runtime-commit', 'runtime-c0ffee',
           '--capture-window-file', str(tmp_path / 'capture-window.json'),
           '--source-sha', SHA, '--bundle-sha256', BUNDLE,
           '--failure', 'capture step failure',
           '--failure', 'retry 1: timeout', '--cleanup']
    assert ve.main(argv) == 0
    receipt = json.loads((tmp_path / 'receipt.json').read_text())
    assert receipt['failures'] == ['capture step failure', 'retry 1: timeout']
    failures = ve.verify(receipt, tmp_path, expect=cli_expect('candidate-build'))
    assert any('recorded failures' in f for f in failures), failures


def test_visual_state_records_the_actual_banner_title(tmp_path, monkeypatch):
    module = load_module('src/visual_state.py', 'visual_state')
    state_file = tmp_path / 'state.json'
    monkeypatch.setenv(module.ENV_VAR, str(state_file))

    module.write_visual_state(
        APP, False, True, ve.NO_HOMEBREW_MESSAGE, 'browse')

    assert json.loads(state_file.read_text())['no_homebrew_message'] == \
        ve.NO_HOMEBREW_MESSAGE


def test_capture_window_command_records_selected_x11_owner(tmp_path, monkeypatch):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    xdotool = bin_dir / 'xdotool'
    xdotool.write_text('#!/bin/sh\nprintf "0x42\\n"\n')
    xprop = bin_dir / 'xprop'
    xprop.write_text(
        '#!/bin/sh\nprintf \'_GTK_APPLICATION_ID(UTF8_STRING) = '
        '"org.tunaos.tavern"\\nWM_CLASS(STRING) = "tavern", '
        '"org.tunaos.tavern"\\n\'\n')
    xdotool.chmod(0o755)
    xprop.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}:{os.environ["PATH"]}')
    output = tmp_path / 'capture-window.json'
    assert ve.main([
        'capture-window', '--app-id', APP, '--out-file', str(output),
        '--timeout', '5', '--', 'python3', '-c', 'import time; time.sleep(1)',
    ]) == 0
    assert json.loads(output.read_text()) == {
        'window_id': '0x42', 'application_id': APP,
        'wm_class': 'org.tunaos.tavern',
        'selection': 'app-pid', 'identity': 'gtk-application-id',
    }


def test_decimal_capture_window_id_normalizes_and_passes_verify(
        tmp_path, monkeypatch):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    xdotool = bin_dir / 'xdotool'
    xdotool.write_text('#!/bin/sh\nprintf "42\\n"\n')
    xprop = bin_dir / 'xprop'
    xprop.write_text(
        '#!/bin/sh\nprintf \'_GTK_APPLICATION_ID(UTF8_STRING) = '
        '"org.tunaos.tavern"\\nWM_CLASS(STRING) = "tavern", '
        '"org.tunaos.tavern"\\n\'\n')
    xdotool.chmod(0o755)
    xprop.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}:{os.environ["PATH"]}')
    output = tmp_path / 'capture-window.json'
    assert ve.main([
        'capture-window', '--app-id', APP, '--out-file', str(output),
        '--timeout', '5', '--', 'python3', '-c', 'import time; time.sleep(1)',
    ]) == 0
    captured = json.loads(output.read_text())
    assert captured['window_id'] == '0x2a'

    receipt, expect = make(tmp_path, 'candidate-build')
    receipt['state']['capture_window'] = captured
    assert ve.verify(receipt, tmp_path, expect=expect) == []


def test_capture_window_command_fails_when_recorded_window_disappears(
        tmp_path, monkeypatch, capsys):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    counter = tmp_path / 'xdotool-count'
    xdotool = bin_dir / 'xdotool'
    xdotool.write_text(
        '#!/bin/sh\n'
        f'count=0\n[ ! -f "{counter}" ] || count=$(cat "{counter}")\n'
        'count=$((count + 1))\n'
        f'echo "$count" > "{counter}"\n'
        'if [ "$count" -eq 1 ]; then printf "0x42\\n"; exit 0; fi\n'
        'exit 1\n')
    xprop = bin_dir / 'xprop'
    xprop.write_text(
        '#!/bin/sh\nprintf \'_GTK_APPLICATION_ID(UTF8_STRING) = '
        '"org.tunaos.tavern"\\nWM_CLASS(STRING) = "tavern", '
        '"org.tunaos.tavern"\\n\'\n')
    xdotool.chmod(0o755)
    xprop.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}:{os.environ["PATH"]}')
    output = tmp_path / 'capture-window.json'
    assert ve.main([
        'capture-window', '--app-id', APP, '--out-file', str(output),
        '--timeout', '5', '--', 'python3', '-c', 'import time; time.sleep(2)',
    ]) == 1
    assert 'window disappeared' in capsys.readouterr().err


def test_capture_window_command_rejects_unrelated_pid_selected_window(
        tmp_path, monkeypatch, capsys):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    xdotool = bin_dir / 'xdotool'
    xdotool.write_text(
        '#!/bin/sh\nprintf "0x43\\n"\n')
    xprop = bin_dir / 'xprop'
    xprop.write_text(
        '#!/bin/sh\nprintf \'_GTK_APPLICATION_ID(UTF8_STRING) = '
        '"org.gnome.Nautilus"\\nWM_CLASS(STRING) = "nautilus", '
        '"org.gnome.Nautilus"\\n\'\n')
    xdotool.chmod(0o755)
    xprop.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}:{os.environ["PATH"]}')
    output = tmp_path / 'capture-window.json'
    assert ve.main([
        'capture-window', '--app-id', APP, '--out-file', str(output),
        '--timeout', '5', '--', 'python3', '-c', 'import time; time.sleep(2)',
    ]) == 1
    assert 'wrong application identity' in capsys.readouterr().err
    assert not output.exists()


# --- capture-window against the properties Tavern really has --------------

# Copied from `xprop` on Tavern under Xvfb. GTK only sets the application ID
# property when the app registered on a session bus.
XPROP_NO_BUS = ('_GTK_APPLICATION_ID:  not found.\n'
                'WM_CLASS(STRING) = "tavern", "tavern"\n')
XPROP_WITH_BUS = ('_GTK_APPLICATION_ID(UTF8_STRING) = "org.tunaos.tavern"\n'
                  'WM_CLASS(STRING) = "tavern", "tavern"\n')


def fake_x11(tmp_path, monkeypatch, xprop_output):
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    (tmp_path / 'xprop.txt').write_text(xprop_output)
    for name, body in (('xdotool', 'echo 2097157'),
                       ('xprop', f'cat "{tmp_path / "xprop.txt"}"')):
        tool = bin_dir / name
        tool.write_text(f'#!/bin/sh\n{body}\n')
        tool.chmod(0o755)
    monkeypatch.setenv('PATH', f'{bin_dir}:{os.environ["PATH"]}')


def run_until_stopped(out_dir):
    """Run capture-window as the shared action does: SIGTERM when done."""
    recorded = out_dir / 'capture-window.json'
    status = out_dir / 'capture-window-status.json'
    wrapper = subprocess.Popen([
        sys.executable, ve.__file__, 'capture-window',
        '--out-file', str(recorded), '--',
        sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        deadline = time.monotonic() + 20
        while not recorded.exists() and wrapper.poll() is None:
            assert time.monotonic() < deadline, 'no window recorded'
            time.sleep(0.05)
        wrapper.terminate()
        code = wrapper.wait(timeout=20)
    finally:
        wrapper.kill()
        wrapper.wait()
    return code, json.loads(status.read_text())


@pytest.mark.parametrize('xprop_output,identity,application_id', [
    (XPROP_NO_BUS, 'wm-class', None),
    (XPROP_WITH_BUS, 'gtk-application-id', APP),
])
def test_capture_window_accepts_real_tavern_properties(
        tmp_path, monkeypatch, xprop_output, identity, application_id):
    fake_x11(tmp_path, monkeypatch, xprop_output)
    out_dir = tmp_path / 'evidence'
    out_dir.mkdir()

    code, status = run_until_stopped(out_dir)

    assert code == 128 + signal.SIGTERM
    assert status == {'exit_status': code, 'error': None}
    captured = json.loads((out_dir / 'capture-window.json').read_text())
    assert captured == {
        'window_id': '0x200005', 'application_id': application_id,
        'wm_class': 'tavern', 'selection': 'app-pid', 'identity': identity}
    receipt, expect = make(out_dir, 'candidate-build')
    receipt['state']['capture_window'] = captured
    assert ve.verify(receipt, out_dir, expect=expect) == []


@pytest.mark.parametrize('xprop_output', [
    # A present application ID always wins over a matching class.
    '_GTK_APPLICATION_ID(UTF8_STRING) = "org.other.App"\n'
    'WM_CLASS(STRING) = "tavern", "tavern"\n',
    '_GTK_APPLICATION_ID:  not found.\nWM_CLASS(STRING) = "zenity", "zenity"\n',
    '_GTK_APPLICATION_ID:  not found.\nWM_CLASS:  not found.\n',
])
def test_capture_window_keeps_its_error_in_the_evidence(
        tmp_path, monkeypatch, xprop_output):
    fake_x11(tmp_path, monkeypatch, xprop_output)
    output = tmp_path / 'capture-window.json'
    assert ve.main([
        'capture-window', '--out-file', str(output),
        '--', sys.executable, '-c', 'import time; time.sleep(30)']) == 1
    assert not output.exists()
    status = json.loads((tmp_path / 'capture-window-status.json').read_text())
    assert status['exit_status'] == 1
    assert 'wrong application identity' in status['error']


def test_capture_window_records_app_that_exits_during_capture(
        tmp_path, monkeypatch):
    fake_x11(tmp_path, monkeypatch, XPROP_NO_BUS)
    assert ve.main([
        'capture-window', '--out-file', str(tmp_path / 'capture-window.json'),
        '--', sys.executable, '-c',
        'import sys, time; time.sleep(1); sys.exit(3)']) == 3
    status = json.loads((tmp_path / 'capture-window-status.json').read_text())
    assert status['exit_status'] == 3
    assert 'app exited' in status['error']


@pytest.mark.parametrize('lane', ve.LANES)
def test_wrapper_error_in_the_receipt_fails_verify(tmp_path, lane):
    """The action can pass although the wrapper failed; the receipt cannot."""
    receipt = cli_receipt(
        tmp_path, lane, status=(1, 'selected X11 window changed'))
    assert receipt['failures'] == [
        'capture-window failed (exit status 1): selected X11 window changed']
    failures = ve.verify(receipt, tmp_path, expect=cli_expect(lane),
                         allow_unverified_published=True)
    assert any('selected X11 window changed' in f for f in failures), failures


def test_missing_wrapper_status_is_a_failure(tmp_path):
    _window, failures = ve.read_capture_window(tmp_path / 'capture-window.json')
    assert failures == ['capture-window evidence file missing or unreadable',
                        'capture-window status file missing or unreadable']


@pytest.mark.parametrize('change', [
    {'identity': 'wm-class', 'application_id': None, 'wm_class': 'zenity'},
    {'identity': 'wm-class', 'application_id': 'org.other.App',
     'wm_class': 'tavern'},
    {'identity': 'gtk-application-id', 'application_id': None},
    {'identity': None},
])
def test_verify_checks_the_recorded_identity_evidence(tmp_path, change):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state']['capture_window'].update(change),
           'captured window')


def test_both_lanes_block_the_runner_homebrew():
    """GitHub's Ubuntu images ship Homebrew, so its absence must be set up."""
    workflow = (Path(__file__).resolve().parents[2] /
                '.github/workflows/screenshots.yml').read_text()
    launches = workflow.split('flatpak run --user')[1:]
    assert len(launches) == 2
    for launch in launches:
        options = launch.split('name: main-window', 1)[0]
        assert '--no-talk-name=org.freedesktop.Flatpak' in options
        assert '--nofilesystem=/home/linuxbrew' in options


# --- the search interaction -----------------------------------------------

def test_search_scenario_rejects_a_wrong_message(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].update(no_homebrew_message='Other banner'),
           'no-Homebrew message', SEARCH)


def test_search_scenario_requires_an_interaction(tmp_path):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].pop('interaction'),
           'interaction evidence missing', SEARCH)


@pytest.mark.parametrize('change,needle', [
    ({'before': app_state('taps')}, "before screen is 'taps'"),
    ({'after': app_state('browse')}, "after screen is 'browse'"),
    ({'before': {'screen': 'browse'}}, 'before snapshot has no app-state'),
    ({'after': {'screen': 'search'}}, 'after snapshot has no app-state'),
    ({'after': None}, 'after snapshot has no app-state'),
    ({'completed_at': None}, 'interaction incomplete'),
    ({'completed_at': True}, 'interaction incomplete'),
    ({'completed_at': float('nan')}, 'interaction incomplete'),
    ({'attempts': 0}, 'interaction incomplete'),
    ({'action': None}, 'interaction action'),
    ({'completed_at': time.time() + 3600}, 'after the frame was captured'),
])
def test_search_scenario_rejects_a_bad_interaction(tmp_path, change, needle):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state']['interaction'].update(change),
           needle, SEARCH)


def fake_app_x11(tmp_path, monkeypatch, on_key):
    """Fake X11 tools; ``on_key`` is the shell code a key press runs."""
    fake_x11(tmp_path, monkeypatch, XPROP_WITH_BUS)
    state = tmp_path / 'state.json'
    state.write_text(json.dumps(app_state('browse')))
    (tmp_path / 'search.json').write_text(json.dumps(app_state('search')))
    show_search = f'cp "{tmp_path}/search.json" "{state}"'
    (tmp_path / 'bin' / 'xdotool').write_text(
        f'#!/bin/sh\necho "$@" >> "{tmp_path}/xdotool.log"\n'
        'case "$1" in\n'
        'search) echo 2097157;;\n'
        f'key) {on_key.format(search=show_search, tmp=tmp_path)};;\n'
        'esac\n')
    return state


def capture_search(tmp_path, state, timeout='5'):
    """Run a capture whose app exits by itself after two seconds."""
    return ve.main([
        'capture-window', '--out-file', str(tmp_path / 'capture-window.json'),
        '--timeout', timeout, '--interaction', 'search',
        '--state-file', str(state), '--',
        sys.executable, '-c', 'import time; time.sleep(2)'])


def read_evidence(tmp_path):
    return tuple(json.loads((tmp_path / name).read_text()) for name in (
        'interaction.json', 'capture-window-status.json'))


def search_receipt(tmp_path):
    """Build a receipt for whatever a capture left in ``tmp_path``."""
    png = tmp_path / 'main-window.png'
    if not png.exists():
        png.write_bytes(png_bytes(3, 2))
    assert ve.main([
        'receipt', '--lane', 'candidate-build', '--scenario', SEARCH,
        '--out-dir', str(tmp_path),
        '--state-file', str(tmp_path / 'state.json'),
        '--capture-window-file', str(tmp_path / 'capture-window.json'),
        '--interaction-file', str(tmp_path / 'interaction.json'),
        '--run-id', '7', '--run-attempt', '1',
        '--ref', 'app/org.tunaos.tavern/x86_64/stable',
        '--commit', 'c0ffee', '--runtime', 'org.gnome.Platform/x86_64/50',
        '--runtime-commit', 'runtime-c0ffee', '--source-sha', SHA,
        '--bundle-sha256', BUNDLE, '--cleanup']) == 0
    receipt = json.loads((tmp_path / 'receipt.json').read_text())
    failures = ve.verify(receipt, tmp_path, expect={
        **cli_expect('candidate-build'), 'scenario': SEARCH})
    return receipt, failures


def stop_after(tmp_path, state, ready):
    """Run a capture and send the action's SIGTERM once ``ready()``."""
    wrapper = subprocess.Popen([
        sys.executable, ve.__file__, 'capture-window',
        '--out-file', str(tmp_path / 'capture-window.json'),
        '--interaction', 'search', '--state-file', str(state), '--',
        sys.executable, '-c', 'import time; time.sleep(30)'])
    try:
        deadline = time.monotonic() + 20
        while not ready() and wrapper.poll() is None:
            assert time.monotonic() < deadline, 'capture never got ready'
            time.sleep(0.05)
        wrapper.terminate()
        return wrapper.wait(timeout=20)
    finally:
        wrapper.kill()
        wrapper.wait()


def test_search_interaction_is_driven_recorded_and_verified(
        tmp_path, monkeypatch):
    state = fake_app_x11(tmp_path, monkeypatch, '{search}')

    def completed():
        path = tmp_path / 'interaction.json'
        return path.exists() and \
            json.loads(path.read_text())['completed_at'] is not None

    code = stop_after(tmp_path, state, completed)

    record, status = read_evidence(tmp_path)
    assert status == {'exit_status': code, 'error': None}
    assert code == 128 + signal.SIGTERM
    assert record.pop('completed_at') <= time.time()
    assert record == {
        'action': 'key ctrl+f', 'attempts': 1, 'failed_attempts': [],
        'before': app_state('browse'), 'after': app_state('search')}
    sent = [line for line in (tmp_path / 'xdotool.log').read_text().split('\n')
            if line and not line.startswith('search')]
    assert sent == ['windowfocus --sync 0x200005',
                    'key --clearmodifiers ctrl+f']
    receipt, failures = search_receipt(tmp_path)
    assert receipt['state']['interaction']['after']['screen'] == 'search'
    assert failures == []


def test_search_interaction_retries_and_keeps_failed_attempts(
        tmp_path, monkeypatch):
    # The first key press fails, the second works.
    state = fake_app_x11(
        tmp_path, monkeypatch,
        'if [ -e "{tmp}/tried" ]; then {search}; '
        'else touch "{tmp}/tried"; exit 1; fi')
    capture_search(tmp_path, state)

    record, _status = read_evidence(tmp_path)
    assert record['attempts'] == 2
    assert [a['attempt'] for a in record['failed_attempts']] == [1]
    assert 'xdotool' in record['failed_attempts'][0]['error']
    assert record['completed_at'] is not None


def test_search_interaction_stuck_on_browse(tmp_path, monkeypatch):
    monkeypatch.setattr(ve, 'INTERACTION_ATTEMPT_SECONDS', 0.2)
    state = fake_app_x11(tmp_path, monkeypatch, ':')

    assert capture_search(tmp_path, state) == 1

    record, status = read_evidence(tmp_path)
    assert record['attempts'] == 3
    assert len(record['failed_attempts']) == 3
    assert record['after'] is None and record['completed_at'] is None
    assert 'after 3 attempts' in status['error']
    _receipt, failures = search_receipt(tmp_path)
    assert any('interaction incomplete' in f for f in failures), failures
    assert any('after 3 attempts' in f for f in failures), failures


def test_search_interaction_times_out_waiting_for_browse(
        tmp_path, monkeypatch):
    state = fake_app_x11(tmp_path, monkeypatch, '{search}')
    state.write_text(json.dumps(app_state('loading')))

    assert capture_search(tmp_path, state, timeout='0.5') == 1

    record, status = read_evidence(tmp_path)
    assert record['attempts'] == 0 and record['completed_at'] is None
    assert "timed out" in status['error'] and "'loading'" in status['error']
    assert '\nkey' not in (tmp_path / 'xdotool.log').read_text()


def test_sigterm_before_the_interaction_completes(tmp_path, monkeypatch):
    state = fake_app_x11(tmp_path, monkeypatch, 'touch "{tmp}/pressed"')

    stop_after(tmp_path, state, (tmp_path / 'pressed').exists)

    record, status = read_evidence(tmp_path)
    assert record['attempts'] == 1 and record['completed_at'] is None
    assert status == {
        'exit_status': 128 + signal.SIGTERM,
        'error': 'stopped before the interaction completed'}
    _receipt, failures = search_receipt(tmp_path)
    assert any('interaction incomplete' in f for f in failures), failures


def test_window_is_still_checked_after_the_key_press(tmp_path, monkeypatch):
    state = fake_app_x11(
        tmp_path, monkeypatch,
        'echo \'WM_CLASS(STRING) = "zenity", "zenity"\' > "{tmp}/xprop.txt"')

    assert capture_search(tmp_path, state) == 1

    record, status = read_evidence(tmp_path)
    assert 'wrong application identity' in status['error']
    assert record['completed_at'] is None


@pytest.mark.parametrize('content', [None, '{', '[]'])
def test_receipt_records_an_unreadable_interaction_file(tmp_path, content):
    cli_receipt(tmp_path, 'candidate-build')
    if content is not None:
        (tmp_path / 'interaction.json').write_text(content)

    receipt, failures = search_receipt(tmp_path)

    assert 'interaction' not in receipt['state']
    assert any('interaction evidence' in f for f in receipt['failures'])
    assert 'interaction evidence missing' in failures


def test_receipt_records_an_interaction_after_the_frame(tmp_path):
    cli_receipt(tmp_path, 'candidate-build')
    (tmp_path / 'state.json').write_text(json.dumps(app_state('search')))
    (tmp_path / 'interaction.json').write_text(
        json.dumps(interaction_record()))
    old = time.time() - 60
    os.utime(tmp_path / 'main-window.png', (old, old))

    receipt, failures = search_receipt(tmp_path)

    late = 'interaction completed after the frame was captured'
    assert receipt['failures'] == [late]
    assert late in failures


def test_interaction_needs_a_state_file(tmp_path):
    with pytest.raises(SystemExit) as error:
        ve.main(['capture-window', '--out-file', str(tmp_path / 'w.json'),
                 '--interaction', 'search', '--', 'true'])
    assert error.value.code == 2


def test_only_the_candidate_search_leg_runs_the_interaction():
    workflow = (Path(__file__).resolve().parents[2] /
                '.github/workflows/screenshots.yml').read_text()
    published, candidate = workflow.split('  candidate-capture:\n')
    assert '--interaction' not in published
    assert 'scenario: [no-homebrew, no-homebrew-search, populated-fixture]' \
        in candidate
    assert 'fail-fast: false' in candidate
    assert "matrix.scenario == 'no-homebrew-search' && " in candidate
    assert 'screenshots-candidate-build-${{ matrix.scenario }}' in candidate
    for script in candidate.split('run: |')[1:]:
        assert '${{ matrix' not in script.split('\n\n', 1)[0]


# --- the populated fixture ------------------------------------------------

def reject_fixture(tmp_path, mutate, needle):
    reject(tmp_path, 'candidate-build', mutate, needle, POPULATED)


@pytest.mark.parametrize('key', sorted(FIXTURE_STATE))
@pytest.mark.parametrize('value', [None, [], ['ripgrep', 'zzz-other']])
def test_fixture_rejects_a_wrong_or_missing_list(tmp_path, key, value):
    def m(r, e):
        if value is None:
            r['state']['fixture'].pop(key)
        else:
            r['state']['fixture'][key] = value
    reject_fixture(tmp_path, m, f'fixture {key} do not match')


@pytest.mark.parametrize('value', [None, [], 'ripgrep'])
def test_fixture_rejects_a_missing_fixture_object(tmp_path, value):
    reject_fixture(tmp_path, lambda r, e: r['state'].update(fixture=value),
                   'fixture state missing')


def test_fixture_rejects_unknown_fixture_state(tmp_path):
    reject_fixture(tmp_path,
                   lambda r, e: r['state']['fixture'].update(taps=['x/y']),
                   "unexpected fixture state: ['taps']")


@pytest.mark.parametrize('change,needle', [
    ({'fixture_loaded': False}, 'fixture_loaded'),
    ({'brew_missing_banner_revealed': True}, 'brew_missing_banner_revealed'),
    ({'brew_available': False}, 'brew_available'),
])
def test_fixture_rejects_a_wrong_app_state(tmp_path, change, needle):
    reject_fixture(tmp_path, lambda r, e: r['state'].update(change),
                   f'state assertion failed: {needle}')


@pytest.mark.parametrize('change', [
    lambda files: files.update({'formulae.json': 'f' * 64}),
    lambda files: files.pop('brew'),
    lambda files: files.update({'extra.json': 'f' * 64}),
])
def test_fixture_rejects_a_changed_file_digest(tmp_path, change):
    reject_fixture(tmp_path, lambda r, e: change(r['state']['fixture_files']),
                   'fixture file digests')


def test_fixture_rejects_a_receipt_without_digests(tmp_path):
    reject_fixture(tmp_path, lambda r, e: r['state'].pop('fixture_files'),
                   'fixture file digests')


@pytest.mark.parametrize('value', [None, ''])
def test_fixture_requires_a_fixture_dir(tmp_path, value):
    reject_fixture(tmp_path, lambda r, e: e.update(fixture_dir=value),
                   "expectation 'fixture_dir' not supplied")


def test_fixture_expectation_comes_from_the_checkout(tmp_path):
    """Another stub or catalog changes what the verifier expects."""
    checkout = tmp_path / 'checkout'
    shutil.copytree(FIXTURE_DIR, checkout)
    stub = checkout / 'brew'
    stub.write_text(stub.read_text().replace('bat jq', 'jq'))
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    reject_fixture(out_dir, lambda r, e: e.update(fixture_dir=str(checkout)),
                   'fixture installed do not match')


@pytest.mark.parametrize('damage', [
    lambda path: (path / 'casks.json').write_text('{'),
    lambda path: (path / 'casks.json').write_text('[{"name": ["No token"]}]'),
    lambda path: (path / 'casks.json').unlink(),
    lambda path: (path / 'brew').chmod(0o644),
    lambda path: (path / 'brew').write_text('#!/bin/sh\nexit 1\n'),
])
def test_fixture_rejects_an_unusable_checkout(tmp_path, damage):
    checkout = tmp_path / 'checkout'
    shutil.copytree(FIXTURE_DIR, checkout)
    damage(checkout)
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    reject_fixture(out_dir, lambda r, e: e.update(fixture_dir=str(checkout)),
                   'cannot read the fixture')


@pytest.mark.parametrize('scenario', ['no-homebrew', SEARCH])
@pytest.mark.parametrize('key,value', [
    ('fixture_loaded', True), ('fixture_loaded', False),
    ('fixture', FIXTURE_STATE), ('fixture', None), ('fixture_files', {})])
def test_no_homebrew_rejects_fixture_state(tmp_path, scenario, key, value):
    reject(tmp_path, 'candidate-build',
           lambda r, e: r['state'].update({key: value}),
           f"fixture state in a {scenario} receipt: ['{key}']", scenario)


def test_fixture_cli_roundtrip(tmp_path, monkeypatch, capsys):
    cli_receipt(tmp_path, 'candidate-build')
    (tmp_path / 'state.json').write_text(json.dumps({
        'readback': True, 'window_owner': APP, 'screen': 'browse',
        'brew_available': True, 'brew_missing_banner_revealed': False,
        'no_homebrew_message': '', 'fixture_loaded': True,
        'fixture': FIXTURE_STATE}))
    # A relative path must not turn the stub into a `brew` from PATH.
    monkeypatch.chdir(FIXTURE_DIR)
    run = ['--lane', 'candidate-build', '--scenario', POPULATED,
           '--out-dir', str(tmp_path), '--run-id', '7', '--run-attempt', '1',
           '--runtime', 'org.gnome.Platform/x86_64/50',
           '--runtime-commit', 'runtime-c0ffee', '--source-sha', SHA,
           '--bundle-sha256', BUNDLE]
    assert ve.main([
        'receipt', *run, '--fixture-dir', '.', '--cleanup',
        '--state-file', str(tmp_path / 'state.json'),
        '--capture-window-file', str(tmp_path / 'capture-window.json'),
        '--ref', 'app/org.tunaos.tavern/x86_64/stable',
        '--commit', 'c0ffee']) == 0
    verify = ['verify', *run, '--receipt', str(tmp_path / 'receipt.json')]

    assert ve.main([*verify, '--fixture-dir', '.']) == 0
    assert ve.main(verify) == 1
    assert "'fixture_dir' not supplied" in capsys.readouterr().err


def test_fixture_receipt_without_a_readable_fixture_is_a_failure(tmp_path):
    cli_receipt(tmp_path, 'candidate-build')
    assert ve.main([
        'receipt', '--lane', 'candidate-build', '--scenario', POPULATED,
        '--out-dir', str(tmp_path), '--fixture-dir', str(tmp_path / 'absent'),
        '--state-file', str(tmp_path / 'state.json'),
        '--capture-window-file', str(tmp_path / 'capture-window.json')]) == 0
    receipt = json.loads((tmp_path / 'receipt.json').read_text())
    assert any('fixture' in failure for failure in receipt['failures'])


def test_fixture_files_match_what_the_tests_expect():
    formulae, casks = (
        json.loads((FIXTURE_DIR / name).read_text())
        for name in ('formulae.json', 'casks.json'))
    assert [item['name'] for item in formulae] == FIXTURE_STATE['formulae']
    assert [item['token'] for item in casks] == FIXTURE_STATE['casks']
    assert all('linux' in item['supported_platforms'] for item in casks)
    assert all(item['desc'].startswith('Fixture: ')
               for item in formulae + casks)


def run_stub(*args):
    return subprocess.run([FIXTURE_DIR / 'brew', *args], capture_output=True,
                          text=True, check=False, timeout=10)


def test_stub_brew_answers_only_read_commands():
    assert os.access(FIXTURE_DIR / 'brew', os.X_OK)
    for args in (['list', '--formula', '-1'], ['list', '--cask', '-1'],
                 ['list', '--pinned'], ['outdated', '--json=v2'],
                 ['trust', '--json=v1'], ['doctor']):
        assert run_stub(*args).returncode == 0, args
    for args in ([], ['install', 'bat'], ['uninstall', 'bat'], ['upgrade'],
                 ['list'], ['list', '--formula', '-1', 'bat'], ['shellenv']):
        result = run_stub(*args)
        assert result.returncode == 1, args
        assert result.stdout == '' and 'Error' in result.stderr


def test_only_the_fixture_leg_gets_the_fixture():
    workflow = (REPO_ROOT / '.github/workflows/screenshots.yml').read_text()
    published, candidate = workflow.split('  candidate-capture:\n')
    assert '"tools/fixtures/**"' in published
    assert 'TAVERN_VISUAL_FIXTURE_DIR' not in published
    assert '--fixture-dir' not in published
    option = next(line for line in candidate.splitlines()
                  if 'TAVERN_VISUAL_FIXTURE_DIR' in line and '${{' in line)
    assert "matrix.scenario == 'populated-fixture' && format(" in option
    assert option.rstrip().endswith("|| '' }}")
    for flag in ('--unshare=network',
                 '--env=TAVERN_VISUAL_FIXTURE_DIR={0}/tools/fixtures/visual-populated',
                 '--filesystem={0}/tools/fixtures/visual-populated:ro'):
        assert flag in option
    guard = 'if [ "$SCENARIO" = populated-fixture ]; then'
    assert candidate.count(guard) == 2
    assert candidate.count('--fixture-dir') == 2
    for part in candidate.split(guard)[1:]:
        assert '--fixture-dir' in part.split('fi\n', 1)[0]
