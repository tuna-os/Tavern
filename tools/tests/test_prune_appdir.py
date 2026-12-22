# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/prune-appdir.sh must drop the bundled GTK input-method modules, which
crash a GTK other than the one they were built for (#520)."""
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / 'prune-appdir.sh'


def prune(*args):
    return subprocess.run(
        ['sh', str(SCRIPT), *map(str, args)], capture_output=True, text=True
    )


def test_removes_only_input_method_modules(tmp_path):
    gtk = tmp_path / 'usr' / 'lib' / 'gtk-4.0' / '4.0.0'
    module = gtk / 'immodules' / 'libim-ibus.so'
    media = gtk / 'media' / 'libmedia-gstreamer.so'
    library = tmp_path / 'usr' / 'lib' / 'libgtk-4.so.1'
    for path in (module, media, library):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('elf')

    result = prune(tmp_path)

    assert result.returncode == 0, result.stderr
    assert not module.parent.exists()
    assert media.exists()
    assert library.exists()


def test_appdir_without_modules_is_fine(tmp_path):
    (tmp_path / 'usr' / 'lib').mkdir(parents=True)
    assert prune(tmp_path).returncode == 0


def test_rejects_a_path_that_is_not_an_appdir(tmp_path):
    assert prune(tmp_path / 'missing').returncode != 0
