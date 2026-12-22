"""Run the tap workflow's push step against a local tap (#518).

A cask bump must wait on a tavern-cask-<version> branch, where the tap can
test it, and must never reach the tap's main directly.
"""
import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

from loader import REPO_ROOT, load_module

updater = load_module('tools/update-homebrew-cask.py', 'update_homebrew_cask')
WORKFLOW = (REPO_ROOT / '.github/workflows/update-homebrew-tap.yml').read_text()
SOURCE = (Path(__file__).parent / 'fixtures' / 'tavern.rb').read_text()
CASK = 'Casks/tavern.rb'
BRANCH = 'tavern-cask-0.2.0'


def push_script():
    """Return the `run:` block of the last step, the only one that pushes."""
    step = WORKFLOW.rsplit('\n      - name: ', 1)[1]
    return textwrap.dedent(step.split('        run: |\n', 1)[1])


class Tap:
    def __init__(self, root):
        self.root = root
        self.remote = root / 'remote.git'
        self.seed = root / 'seed'
        self.runs = 0
        self.env = {
            **os.environ,
            'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_AUTHOR_NAME': 'tap', 'GIT_AUTHOR_EMAIL': 'tap@example.invalid',
            'GIT_COMMITTER_NAME': 'tap', 'GIT_COMMITTER_EMAIL': 'tap@example.invalid',
            'RELEASE_TAG': 'v0.2.0',
        }
        self.git(root, 'init', '--quiet', '--bare', '--initial-branch=main', str(self.remote))
        self.git(root, 'clone', '--quiet', str(self.remote), str(self.seed))
        self.git(self.seed, 'checkout', '--quiet', '-B', 'main')
        self.commit_to_main(CASK, SOURCE)

    def git(self, cwd, *args):
        return subprocess.run(['git', *args], cwd=cwd, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def commit_to_main(self, path, text):
        target = self.seed / path
        target.parent.mkdir(exist_ok=True)
        target.write_text(text)
        self.git(self.seed, 'add', path)
        self.git(self.seed, 'commit', '--quiet', '-m', f'Change {path}')
        self.git(self.seed, 'push', '--quiet', 'origin', 'main')

    def publish(self, macos='a' * 64, linux='b' * 64, before_push=lambda: None):
        """Do one workflow run: shallow checkout of main, cask edit, push step."""
        self.runs += 1
        checkout = self.root / f'run-{self.runs}'
        self.git(self.root, 'clone', '--quiet', '--depth=1', '--branch=main',
                 f'file://{self.remote}', str(checkout))
        cask = checkout / CASK
        cask.write_text(updater.update_cask(cask.read_text(), '0.2.0', macos, linux))
        before_push()
        # GitHub runs a step without `shell:` as `bash -e`.
        return subprocess.run(['bash', '-e', '-c', push_script()], cwd=checkout,
                              env=self.env, capture_output=True, text=True)

    def heads(self):
        lines = self.git(self.remote, 'for-each-ref', '--format=%(refname:short) %(objectname)', 'refs/heads')
        return dict(line.split() for line in lines.splitlines())


@pytest.fixture
def tap(tmp_path):
    return Tap(tmp_path)


def assert_only_release_fields_differ(tap, macos, linux):
    assert tap.git(tap.remote, 'diff', '--name-only', 'main', BRANCH) == CASK
    # One commit on top of the current main, so the PR carries nothing else.
    assert tap.git(tap.remote, 'rev-parse', f'{BRANCH}^') == tap.heads()['main']
    published = tap.git(tap.remote, 'show', f'{BRANCH}:{CASK}')
    assert published == updater.update_cask(SOURCE, '0.2.0', macos, linux).strip()


def test_workflow_text_never_pushes_to_main():
    pushes = re.findall(r'git push.*', WORKFLOW)
    assert len(pushes) == 1
    assert 'main' not in pushes[0]
    assert 'branch="tavern-cask-${RELEASE_TAG#v}"' in push_script()


def test_release_pushes_only_the_version_branch(tap):
    main = tap.heads()['main']
    result = tap.publish()
    assert result.returncode == 0, result.stderr
    assert tap.heads().keys() == {'main', BRANCH}
    assert tap.heads()['main'] == main
    assert_only_release_fields_differ(tap, 'a' * 64, 'b' * 64)


def test_identical_rerun_leaves_the_branch_alone(tap):
    assert tap.publish().returncode == 0
    before = tap.heads()
    # A later commit date gives a new commit id if the step commits and pushes again.
    tap.env['GIT_COMMITTER_DATE'] = '2040-01-01T00:00:00Z'
    result = tap.publish()
    assert result.returncode == 0, result.stderr
    assert tap.heads() == before


def test_rerun_updates_the_branch_to_current_main_and_checksums(tap):
    assert tap.publish().returncode == 0
    tap.commit_to_main('Casks/other.rb', 'cask "other"\n')
    main = tap.heads()['main']
    result = tap.publish(macos='c' * 64, linux='d' * 64)
    assert result.returncode == 0, result.stderr
    assert tap.heads().keys() == {'main', BRANCH}
    assert tap.heads()['main'] == main
    assert_only_release_fields_differ(tap, 'c' * 64, 'd' * 64)


def test_rerun_after_the_bump_is_merged_pushes_nothing(tap):
    tap.commit_to_main(CASK, updater.update_cask(SOURCE, '0.2.0', 'a' * 64, 'b' * 64))
    before = tap.heads()
    result = tap.publish()
    assert result.returncode == 0, result.stderr
    assert tap.heads() == before


def test_unreachable_tap_fails_the_step(tap):
    result = tap.publish(before_push=lambda: tap.remote.rename(tap.root / 'gone.git'))
    assert result.returncode != 0
