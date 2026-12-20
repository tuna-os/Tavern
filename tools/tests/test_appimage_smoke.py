# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/appimage-smoke.sh must reject a crashing AppImage and accept a live one."""
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'appimage-smoke.sh'


def run(tmp_path, body):
    fake = tmp_path / 'fake.AppImage'
    fake.write_text('#!/bin/sh\n' + body)
    fake.chmod(0o755)
    return subprocess.run(
        [str(SCRIPT), str(fake), '1'], capture_output=True, text=True
    )


def test_segfault_fails(tmp_path):
    result = run(tmp_path, 'kill -SEGV $$\n')
    assert result.returncode == 1
    assert 'exited with 139' in result.stderr


def test_running_app_passes(tmp_path):
    assert run(tmp_path, 'exec sleep 30\n').returncode == 0


def test_clean_exit_passes(tmp_path):
    assert run(tmp_path, 'exit 0\n').returncode == 0


def test_bare_name_in_cwd_runs(tmp_path):
    # release.yml passes a bare file name; timeout(1) must not look it up on PATH.
    fake = tmp_path / 'fake.AppImage'
    fake.write_text('#!/bin/sh\nexec sleep 30\n')
    fake.chmod(0o755)
    result = subprocess.run(
        [str(SCRIPT), 'fake.AppImage', '1'], capture_output=True, text=True, cwd=tmp_path
    )
    assert result.returncode == 0, result.stderr
