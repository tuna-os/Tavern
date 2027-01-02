# test_fuzz_parsers.py - Property-based tests for untrusted-input parsers
# SPDX-License-Identifier: GPL-3.0-or-later

"""Hypothesis tests for the parsers that read text or bytes a stranger wrote.

Each test asserts that the parser never raises anything but its documented
error, and one safety property. Runs are bounded (max_examples, deadline) so
the file stays fast inside the normal pytest run.
"""

import re
import socket
import struct
from unittest import mock

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

import tavern.media as media
import tavern.url_security as us
from tavern.backend_icons import ico_to_png
from tavern.brewfile_document import UnreviewableBrewfile, _check_reviewable
from tavern.doctor import DoctorError, parse_json_report, parse_report
from tavern.external_links import parse_link
from tavern.readme_renderer import strip_unsafe_html
from tavern.tap_metadata import parse_cask_file, parse_formula_file

FUZZ = settings(
    max_examples=100,
    deadline=2000,
    suppress_health_check=[HealthCheck.too_slow],
)

_FRAGMENTS = st.sampled_from([
    '<', '>', '</', '/', ' ', '\n', '"', "'", '=', 'script', 'iframe', 'meta',
    'base', 'object', 'embed', 'form', 'style', 'svg', 'link', 'img', 'src=',
    'href=', 'rel=', '![', '](', ')', 'a', 'http://x/y.png',
])
_MARKUP = st.lists(_FRAGMENTS, max_size=60).map(''.join) | st.text(max_size=300)


@FUZZ
@given(st.binary(max_size=512))
def test_ico_to_png_never_raises_on_random_bytes(data):
    result = ico_to_png(data)
    assert result is None or result.startswith(b'\x89PNG')


@FUZZ
@given(
    count=st.integers(0, 4),
    entries=st.binary(max_size=128),
    body=st.binary(max_size=256),
    ico_type=st.sampled_from([1, 2, 0, 3]),
)
def test_ico_to_png_with_plausible_header(count, entries, body, ico_type):
    data = struct.pack('<HHH', 0, ico_type, count) + entries + body
    result = ico_to_png(data)
    assert result is None or result.startswith(b'\x89PNG')


@FUZZ
@given(st.text(max_size=400), st.integers(-3, 5))
def test_parse_report_only_raises_doctor_error(text, code):
    try:
        report = parse_report(text, code)
    except DoctorError:
        return
    assert report is not None


@FUZZ
@given(st.text(max_size=400) | _MARKUP, st.integers(-3, 5))
def test_parse_json_report_only_raises_doctor_error(text, code):
    try:
        parse_json_report(text, code)
    except DoctorError:
        pass


@FUZZ
@given(st.text(max_size=300))
def test_check_reviewable_raises_only_unreviewable(source):
    try:
        _check_reviewable(source)
    except UnreviewableBrewfile:
        pass


_BLOCKED_AFTER = re.compile(
    r'<\s*/?\s*(script|iframe|meta|base)\b', re.IGNORECASE)


@FUZZ
@given(_MARKUP)
def test_strip_unsafe_html_leaves_no_blocked_tags(html):
    assert not _BLOCKED_AFTER.search(strip_unsafe_html(html))


@FUZZ
@given(st.text(max_size=200))
def test_validate_media_url_non_https_rejected(rest):
    for scheme in ('http', 'ftp', 'file', 'javascript'):
        with mock.patch.object(socket, 'getaddrinfo', side_effect=AssertionError):
            assert us.validate_media_url_and_ip(f'{scheme}://{rest}') == (False, None)


@FUZZ
@given(st.text(max_size=200))
def test_validate_media_url_never_raises(url):
    with mock.patch.object(socket, 'getaddrinfo', return_value=[]):
        safe, ip = us.validate_media_url_and_ip(url)
    assert isinstance(safe, bool)
    assert ip is None or safe


@FUZZ
@given(st.one_of(
    st.ip_addresses(network='10.0.0.0/8'),
    st.ip_addresses(network='127.0.0.0/8'),
    st.ip_addresses(network='192.168.0.0/16'),
    st.ip_addresses(network='169.254.0.0/16'),
    st.ip_addresses(network='::1/128'),
    st.ip_addresses(network='fc00::/7'),
))
def test_validate_media_url_rejects_private_ips(ip):
    infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (str(ip), 443))]
    with mock.patch.object(socket, 'getaddrinfo', return_value=infos):
        assert us.validate_media_url_and_ip('https://fuzz-private.example/') == (False, None)


@FUZZ
@given(st.text(max_size=200))
def test_cache_slug_is_a_safe_path_component(name):
    slug = media._cache_slug(name)
    assert slug
    assert '/' not in slug and '\\' not in slug and '\0' not in slug
    assert '..' not in slug
    assert slug not in ('.', '..')


@FUZZ
@given(_MARKUP)
def test_media_extractors_never_raise(text):
    assert all(isinstance(t, str) for t in media._markdown_image_targets(text))
    assert all(isinstance(s, str) for s in media._html_image_sources(text))
    for rel, href in media._icon_links(text):
        assert isinstance(rel, str) and href


_RUBY_FRAGMENTS = st.sampled_from([
    'class X', 'cask ', 'do', 'end', 'desc', 'version', 'url', 'homepage',
    'license', 'name', 'tag:', 'depends_on macos:', ' ', '\t', '\n', '\r\n',
    '"', "'", '\\', '\\"', "\\'", '1.0', 'a', '#',
])
_RUBY_TEXT = (
    st.lists(_RUBY_FRAGMENTS, max_size=60).map(''.join) | st.text(max_size=300)
)

_KEYWORDS = ['desc', 'version', 'url', 'homepage', 'license', 'name']
_LITERAL_BODY = st.lists(
    st.sampled_from(list('abc XYZ.:/-_01') + ['\\\\']), max_size=10
).map(''.join)
_LITERAL = st.one_of(
    _LITERAL_BODY.map(lambda b: f'"{b}"'),
    _LITERAL_BODY.map(lambda b: f"'{b}'"),
)
# One source line: a keyword with a literal, a bare keyword, or filler. No
# literal here spans lines, so no extracted value may contain a newline.
_RUBY_LINE = st.one_of(
    st.tuples(
        st.sampled_from(['', ' ', '  ', '\t']),
        st.sampled_from(_KEYWORDS + ['tag:', 'cask', 'depends_on', 'macos:']),
        st.sampled_from([' ', '  ', '\t', '']),
        _LITERAL | st.just(''),
    ).map(''.join),
    _LITERAL.map(lambda lit: f'  {lit}'),
    st.sampled_from([
        'class X', "cask 'x' do", 'end', '', '  # note',
        '  depends_on macos: :big_sur', '  macos: :big_sur', 'cask', '  depends_on',
    ]),
)
_RUBY_LINES = st.lists(_RUBY_LINE, max_size=15).map('\n'.join)


def _string_fields(data):
    """Yield every string a parsed formula or cask dict carries."""
    for value in data.values():
        if isinstance(value, dict):
            yield from _string_fields(value)
        elif isinstance(value, list):
            yield from value
        elif isinstance(value, str):
            yield value
        else:
            assert isinstance(value, bool)


def _parse_ruby(parser, tmp_path_factory, text):
    path = tmp_path_factory.mktemp('rb') / 'pkg.rb'
    path.write_bytes(text.encode('utf-8', errors='replace'))
    return parser(str(path), 't/t', 'pkg')


@FUZZ
@given(_RUBY_TEXT)
def test_tap_parsers_return_str_fields_on_arbitrary_text(tmp_path_factory, text):
    for parser in (parse_formula_file, parse_cask_file):
        data = _parse_ruby(parser, tmp_path_factory, text)
        assert isinstance(data, dict)
        for field in _string_fields(data):
            assert isinstance(field, str)
            # A newline can only come from a quoted literal that spans lines.
            assert '\n' not in field or '\n' in text or '\r' in text


def _keyword_has_literal_on_its_line(text, keyword):
    pattern = re.compile(rf'[ \t]*{keyword}[ \t]+["\']')
    return any(pattern.match(line) for line in text.split('\n'))


@FUZZ
@given(_RUBY_LINES)
def test_tap_parsers_take_values_from_the_keyword_line(tmp_path_factory, text):
    formula = _parse_ruby(parse_formula_file, tmp_path_factory, text)
    cask = _parse_ruby(parse_cask_file, tmp_path_factory, text)
    scalars = [
        (formula['desc'], 'desc'),
        (formula['homepage'], 'homepage'),
        (formula['license'], 'license'),
        (formula['urls']['stable']['url'], 'url'),
        (cask['desc'], 'desc'),
        (cask['homepage'], 'homepage'),
        (cask['version'], 'version'),
        (cask['url'], 'url'),
    ]
    for value, keyword in scalars:
        assert '\n' not in value and '\r' not in value
        if value:
            assert _keyword_has_literal_on_its_line(text, keyword)
    # The token and the macOS dependency also come from a single line.
    assert '\n' not in cask['token'] and '\r' not in cask['token']
    assert cask['full_token'] == f"t/t/{cask['token']}"
    if cask['token'] != 'pkg':
        assert re.search(r'cask[ \t]+["\'][^"\'\r\n]+["\']', text)
    if cask['depends_on'].get('macos'):
        assert re.search(r'depends_on[ \t]+macos:', text)
    # Formula versions also fall back to a `tag:` literal.
    if formula['versions']['stable'] and not _keyword_has_literal_on_its_line(
        text, 'version'
    ):
        assert re.search(r'tag:[ \t]+["\']', text)


_LINK_FRAGMENTS = st.sampled_from([
    'brew://', 'BREW://', 'https://formulae.brew.sh/', 'formula', 'formulae',
    'cask', 'casks', 'tap', 'search', 'Search', '/', '%', '%00', '%0A', '%7F',
    '%ED%A0%80', 'a', ' ', '\n', '\0',
])
# A scheme first, so that most examples get past the prefix check. st.characters()
# also gives surrogates, which the default alphabet of st.text() leaves out.
_LINKS = st.tuples(
    st.sampled_from(['', 'brew://', 'brew://search/', 'https://formulae.brew.sh/']),
    st.lists(_LINK_FRAGMENTS | st.characters(), max_size=40).map(''.join),
).map(''.join)


@FUZZ
@given(_LINKS)
def test_parse_link_returns_a_known_kind_and_a_clean_search(uri):
    kind, value = parse_link(uri)
    assert kind in (None, 'formula', 'cask', 'tap', 'search', 'package')
    if kind == 'search':
        assert not re.search('[\x00-\x1f\x7f\ud800-\udfff]', value)
    if kind in ('formula', 'cask', 'package'):
        assert '?' not in value and '#' not in value and not value.endswith('/')
