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
from tavern.readme_renderer import strip_unsafe_html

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
