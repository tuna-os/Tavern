# test_brewfile_document.py
# SPDX-License-Identifier: GPL-3.0-or-later

import hashlib

import pytest

from tavern.brewfile_document import BrewfileDocument


def _write(tmp_path, text='brew "git"\n', name='Brewfile'):
    path = tmp_path / name
    path.write_bytes(text.encode('utf-8'))
    return path


def test_read_records_absolute_path_source_and_digest(tmp_path):
    path = _write(tmp_path, 'brew "git"\n')
    doc = BrewfileDocument.read(path)
    assert doc.path == str(path.absolute())
    assert doc.source == 'brew "git"\n'
    assert doc.digest == hashlib.sha256(b'brew "git"\n').hexdigest()


def test_read_makes_relative_path_absolute(tmp_path, monkeypatch):
    _write(tmp_path)
    monkeypatch.chdir(tmp_path)
    doc = BrewfileDocument.read('Brewfile')
    assert doc.path == str(tmp_path / 'Brewfile')


def test_read_rejects_non_utf8(tmp_path):
    path = tmp_path / 'Brewfile'
    path.write_bytes(b'brew "\xff\xfe"\n')
    with pytest.raises(UnicodeDecodeError):
        BrewfileDocument.read(path)


# Each row has a character the review dialog cannot display faithfully.
@pytest.mark.parametrize('text, code_point, line', [
    ('brew "git"\n# tools \x00\nsystem "true"\n', 'U+0000', 2),
    ('brew "git"\nx = "a\x00b"\nsystem "true"\n', 'U+0000', 2),
    ('brew "git"\nnotes \r=begin\nsystem "true"\nend #\r=end\n', 'U+000D', 2),
    ('notes \u2028=begin\nsystem "true"\nend #\u2028=end\n', 'U+2028', 1),
    ('notes \u2029=begin\nsystem "true"\nend #\u2029=end\n', 'U+2029', 1),
    ('brew "git"\n\n\u2067\u2066=system "true" ;\u2069 \u2066# off\u2069\u2069\n', 'U+2067', 3),
    ('x = 1 \u202e# off\n', 'U+202E', 1),
    ('brew "git"\x0b\n', 'U+000B', 1),
    ('brew "git"\x0c\n', 'U+000C', 1),
    ('brew "git"\x1b[2K\n', 'U+001B', 1),
    ('brew "git"\x7f\n', 'U+007F', 1),
    ('brew "git"\x85\n', 'U+0085', 1),
    ('brew "git"\n\r', 'U+000D', 2),
])
def test_read_refuses_text_that_the_review_does_not_show_as_written(tmp_path, text, code_point, line):
    with pytest.raises(UnicodeError) as refusal:
        BrewfileDocument.read(_write(tmp_path, text))
    assert f'Line {line} of this Brewfile has the character {code_point}.' in str(refusal.value)


# Each row declares an encoding other than UTF-8; the file is refused.
@pytest.mark.parametrize('text, line', [
    ('# encoding: Shift_JIS\ntap "\u3042\\"; system %q(true) #"\n', 1),
    ('# -*- coding: gbk -*-\nbrew "git"\n', 1),
    ('#coding=cp932\nbrew "git"\n', 1),
    ('# ENCODING : SJIS\nbrew "git"\n', 1),
    ('# Brewfile for the team (coding: sjis)\nbrew "git"\n', 1),
    ('# -*- coding: "sjis" -*-\nbrew "git"\n', 1),
    ('# coding: utf-8 coding: sjis\nbrew "git"\n', 1),
    ('# encoding: UTF-8-MAC\nbrew "git"\n', 1),
    ('\ufeff# encoding: Shift_JIS\nbrew "git"\n', 1),
    ('#!/usr/bin/env ruby\n# encoding: Shift_JIS\nbrew "git"\n', 2),
    ('\ufeff#!/usr/bin/env ruby\n# encoding: Shift_JIS\nbrew "git"\n', 2),
])
def test_read_refuses_text_that_declares_another_encoding(tmp_path, text, line):
    with pytest.raises(UnicodeError) as refusal:
        BrewfileDocument.read(_write(tmp_path, text))
    assert f'Line {line} of this Brewfile declares a text encoding that is not UTF-8' in str(refusal.value)


@pytest.mark.parametrize('text', [
    'brew "git"\n\tbrew "jq"\n',                       # tab
    'brew "git"\r\nbrew "jq"\r\n',                     # Windows line ends
    '\ufeffbrew "git"\n',                               # byte order mark
    '# \u0623\u062f\u0648\u0627\u062a \u05db\u05dc\u05d9\u05dd\nbrew "git"\n',  # Arabic and Hebrew words
    '# \U0001f468\u200d\U0001f4bb tools\nbrew "git"\n',  # emoji with a zero-width joiner
    '# encoding: utf-8\nbrew "git"\n',                 # the encoding Tavern shows
    '#!/usr/bin/env ruby\n# -*- coding: UTF-8 -*-\nbrew "git"\n',
    '# My Brewfile\n# Coding: editors\nbrew "neovim"\n',  # Ruby reads no declaration on this line
    'brew "git" # see the encoding notes\n',
])
def test_read_keeps_text_that_the_review_shows_as_written(tmp_path, text):
    assert BrewfileDocument.read(_write(tmp_path, text)).source == text


def test_read_missing_file_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        BrewfileDocument.read(tmp_path / 'absent')


def test_verify_passes_when_file_unchanged(tmp_path):
    doc = BrewfileDocument.read(_write(tmp_path))
    doc.verify()


def test_verify_rejects_file_changed_after_review(tmp_path):
    path = _write(tmp_path, 'brew "git"\n')
    doc = BrewfileDocument.read(path)
    path.write_text('brew "git"\nbrew "evil"\n')
    with pytest.raises(ValueError, match='changed after review'):
        doc.verify()


def test_verify_rejects_deleted_file(tmp_path):
    path = _write(tmp_path)
    doc = BrewfileDocument.read(path)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        doc.verify()


def test_extra_entries_lists_supported_kinds_in_order(tmp_path):
    source = (
        'brew "git"\n'
        'cargo "ripgrep"\n'
        "  uv 'ruff'\n"
        'npm "typescript"\n'
        'vscode "ms-python.python"\n'
        'vscode_insiders "foo.bar"\n'
        'go "golang.org/x/tools"\n'
        'mas "Xcode", id: 497799835\n'
        'krew "ctx"\n'
        'winget "Git.Git"\n'
    )
    doc = BrewfileDocument.read(_write(tmp_path, source))
    assert doc.extra_entries == (
        ('cargo', 'ripgrep'),
        ('uv', 'ruff'),
        ('npm', 'typescript'),
        ('vscode', 'ms-python.python'),
        ('vscode_insiders', 'foo.bar'),
        ('go', 'golang.org/x/tools'),
        ('mas', 'Xcode'),
        ('krew', 'ctx'),
        ('winget', 'Git.Git'),
    )


def test_extra_entries_ignores_core_comments_and_unquoted(tmp_path):
    source = (
        'brew "git"\n'
        'cask "firefox"\n'
        'tap "homebrew/core"\n'
        '# cargo "commented"\n'
        'cargo ripgrep\n'
        'cargoextra "x"\n'
    )
    doc = BrewfileDocument.read(_write(tmp_path, source))
    assert doc.extra_entries == ()


def test_extra_entries_does_not_evaluate_ruby(tmp_path):
    source = 'cargo "#{name}" if OS.mac?\n'
    doc = BrewfileDocument.read(_write(tmp_path, source))
    assert doc.extra_entries == (('cargo', '#{name}'),)


def test_install_and_deps_args_keep_original_path(tmp_path):
    path = _write(tmp_path)
    doc = BrewfileDocument.read(path)
    assert doc.install_args == (
        'bundle', 'install', '--no-upgrade', '--file', str(path.absolute()))
    assert doc.deps_args == ('deps', '--brewfile=' + str(path.absolute()))


def test_document_is_immutable(tmp_path):
    doc = BrewfileDocument.read(_write(tmp_path))
    with pytest.raises(AttributeError):
        doc.source = 'changed'
