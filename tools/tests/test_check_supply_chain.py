# SPDX-License-Identifier: GPL-3.0-or-later
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from loader import load_module

check_supply_chain = load_module('tools/check-supply-chain.py', 'check_supply_chain')


def setup(tmp_path, monkeypatch, release_text='', manifest_text='{}'):
    release = tmp_path / 'release.yml'
    manifest = tmp_path / 'org.tunaos.tavern.json'
    release.write_text(release_text)
    manifest.write_text(manifest_text)
    monkeypatch.setattr(check_supply_chain, 'ROOT', tmp_path)
    monkeypatch.setattr(check_supply_chain, 'TARGETS', [release, manifest])
    return release, manifest


def test_passes_on_clean_inputs(tmp_path, monkeypatch, capsys):
    setup(tmp_path, monkeypatch, 'steps: []', '{}')
    assert check_supply_chain.main() == 0
    assert 'passed' in capsys.readouterr().out


def test_flags_continuous_release_download(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, 'curl https://example.com/continuous/app.flatpak')
    assert check_supply_chain.main() == 1


def test_flags_mutable_raw_branch_download(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, 'curl https://raw.githubusercontent.com/org/repo/main/install.sh')
    assert check_supply_chain.main() == 1


def test_allows_pinned_raw_branch_download(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, 'curl https://raw.githubusercontent.com/org/repo/abc123/install.sh')
    assert check_supply_chain.main() == 0


def test_flags_unversioned_pip_install(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, 'run: pip install requests')
    assert check_supply_chain.main() == 1


def test_allows_pinned_pip_install(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, 'run: pip install requests==2.31.0')
    assert check_supply_chain.main() == 0


def test_allows_no_index_pip_install(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, 'run: pip install --no-index ./vendor/pkg.whl')
    assert check_supply_chain.main() == 0


def test_flags_tagged_source_without_commit(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, '', '{"tag": "v0.22.2"}')
    assert check_supply_chain.main() == 1


def test_allows_tagged_source_with_commit(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, '', '{"tag": "v0.22.2", "commit": "abc123"}')
    assert check_supply_chain.main() == 0


def test_allows_untagged_source(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch, '', '{"branch": "main"}')
    assert check_supply_chain.main() == 0


LOCK = """\
version: 'v0.0.3'
workflows:
    '.github/workflows/ci.yml':
        - 'actions/cache@v6.1.0'
dependencies:
    'actions/cache@v6.1.0':
        ref: 'v6.1.0'
"""


def write_workflow(tmp_path, text):
    workflows = tmp_path / '.github' / 'workflows'
    workflows.mkdir(parents=True)
    (workflows / 'actions.lock').write_text(LOCK)
    (workflows / 'ci.yml').write_text(text)


def test_allows_tag_pinned_in_lockfile(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    sha = '0' * 40
    write_workflow(tmp_path, (
        '      - uses: actions/cache/restore@v6.1.0\n'
        f'      - uses: actions/checkout@{sha} # v7\n'
        '      - uses: $/.github/actions/setup\n'))
    assert check_supply_chain.main() == 0


def test_flags_tag_missing_from_lockfile(tmp_path, monkeypatch, capsys):
    setup(tmp_path, monkeypatch)
    write_workflow(tmp_path, '      - uses: actions/checkout@v7.0.1\n')
    assert check_supply_chain.main() == 1
    assert 'ci.yml:1: unpinned uses ref "@v7.0.1"' in capsys.readouterr().out


def test_flags_reusable_workflow_tag(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    write_workflow(tmp_path, '    uses: tuna-os/.github/.github/workflows/reusable.yml@main\n')
    assert check_supply_chain.main() == 1


def test_actions_lock_keeps_legacy_refs_used_by_other_workflows():
    lockfile = check_supply_chain.ROOT / '.github' / 'workflows' / 'actions.lock'
    text = lockfile.read_text()
    assert "'flatpak/flatpak-github-actions@v6.8':" in text
    assert "'tuna-os/.github@main':" in text
    assert ("'flatpak/flatpak-github-actions@"
            "79327416609af08178ad73b352877e51450790b3':") in text
    assert ("'tuna-os/.github@"
            "6c76230bdd69e19634d9c74d5e3edbd8eacadd9f':") in text
