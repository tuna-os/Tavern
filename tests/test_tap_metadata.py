# test_tap_metadata.py - Unit tests for tap .rb header parsing (src/tap_metadata.py)
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from tavern.tap_metadata import parse_cask_file, parse_formula_file


def _write(tmp_path, body):
    path = tmp_path / 'pkg.rb'
    path.write_text(body, encoding='utf-8')
    return str(path)


DESCS = [
    pytest.param('desc "A \\"quoted\\" thing"', 'A "quoted" thing', id='escaped-double-quote'),
    pytest.param('desc "Tool that\'s fast"', "Tool that's fast", id='apostrophe-in-double'),
    pytest.param("desc 'Plain single'", 'Plain single', id='single-quoted'),
    pytest.param("desc 'It\\'s escaped'", "It's escaped", id='escaped-single-quote'),
    pytest.param('desc "Back\\\\slash"', 'Back\\slash', id='escaped-backslash'),
    pytest.param('desc "Say \'hi\'"', "Say 'hi'", id='single-quotes-in-double'),
]


class TestFormula:
    @pytest.mark.parametrize('line, expected', DESCS)
    def test_desc(self, tmp_path, line, expected):
        path = _write(tmp_path, f'class Foo < Formula\n  {line}\nend\n')
        assert parse_formula_file(path, 't/t', 'foo')['desc'] == expected

    def test_bare_keyword_does_not_take_a_later_line(self, tmp_path):
        # A bare `version` is a Ruby method call, not a value on the next line.
        path = _write(tmp_path, 'class X\n  desc "a"\n  version\n  "1.0"\n')
        data = parse_formula_file(path, 't/t', 'x')
        assert data['versions']['stable'] == ''
        assert data['desc'] == 'a'

    def test_single_quoted_fields(self, tmp_path):
        path = _write(
            tmp_path,
            "class Foo < Formula\n"
            "  homepage 'https://example.com'\n"
            "  url 'https://example.com/foo-1.2.tar.gz'\n"
            "  version '1.2'\n"
            "  license 'MIT'\n"
            "end\n",
        )
        data = parse_formula_file(path, 't/t', 'foo')
        assert data['name'] == 'foo'
        assert data['full_name'] == 't/t/foo'
        assert data['homepage'] == 'https://example.com'
        assert data['urls']['stable']['url'] == 'https://example.com/foo-1.2.tar.gz'
        assert data['versions']['stable'] == '1.2'
        assert data['license'] == 'MIT'

    def test_version_falls_back_to_tag(self, tmp_path):
        path = _write(
            tmp_path,
            'class Foo < Formula\n'
            '  url "https://example.com/foo.git", tag: "v3.4.5"\n'
            'end\n',
        )
        assert parse_formula_file(path, 't/t', 'foo')['versions']['stable'] == '3.4.5'

    def test_missing_file_returns_none(self, tmp_path):
        assert parse_formula_file(str(tmp_path / 'nope.rb'), 't/t', 'foo') is None


class TestCask:
    @pytest.mark.parametrize('line, expected', DESCS)
    def test_desc(self, tmp_path, line, expected):
        path = _write(tmp_path, f'cask "foo" do\n  {line}\nend\n')
        data = parse_cask_file(path, 't/t', 'foo')
        assert data['desc'] == expected
        assert data['name'] == [expected]

    def test_fields(self, tmp_path):
        path = _write(
            tmp_path,
            "cask 'foo' do\n"
            "  version '2.0'\n"
            "  name 'Foo App'\n"
            "  homepage 'https://foo.example'\n"
            "  url 'https://foo.example/foo.dmg'\n"
            "end\n",
        )
        data = parse_cask_file(path, 't/t', 'bar')
        assert data['token'] == 'foo'
        assert data['full_token'] == 't/t/foo'
        assert data['name'] == ['Foo App']
        assert data['version'] == '2.0'
        assert data['homepage'] == 'https://foo.example'
        assert data['url'] == 'https://foo.example/foo.dmg'

    def test_bare_keyword_does_not_take_a_later_line(self, tmp_path):
        path = _write(tmp_path, "cask 'foo' do\n  version\n  '2.0'\n  url\n  'u'\nend\n")
        data = parse_cask_file(path, 't/t', 'foo')
        assert data['version'] == ''
        assert data['url'] == ''

    def test_bare_cask_does_not_take_a_token_from_a_later_line(self, tmp_path):
        path = _write(tmp_path, "cask\n  'other'\nend\n")
        data = parse_cask_file(path, 't/t', 'foo')
        assert data['token'] == 'foo'
        assert data['full_token'] == 't/t/foo'

    def test_bare_depends_on_does_not_take_macos_from_a_later_line(self, tmp_path):
        path = _write(tmp_path, "cask 'foo' do\n  depends_on\n  macos: :big_sur\nend\n")
        assert parse_cask_file(path, 't/t', 'foo')['depends_on'] == {}

    def test_depends_on_macos_on_one_line(self, tmp_path):
        path = _write(tmp_path, "cask 'foo' do\n  depends_on macos: :big_sur\nend\n")
        assert parse_cask_file(path, 't/t', 'foo')['depends_on'] == {'macos': True}

    def test_missing_file_returns_none(self, tmp_path):
        assert parse_cask_file(str(tmp_path / 'nope.rb'), 't/t', 'foo') is None
