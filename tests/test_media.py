# test_media.py - Unit tests for icon/screenshot/README fetching (src/media.py)
# SPDX-License-Identifier: GPL-3.0-or-later
#
# MediaMixin previously had no direct tests.  These cover the README image
# extraction (markdown + HTML, relative URL resolution, badge filtering, SVG
# gating), the favicon finder's priority order, the icon source cascade, the
# screenshot cache/download path, and the inflight-coalescing in
# fetch_icon_async — all with mocked network responses and no display server.

import json
import os
import struct
import threading
import zlib
from types import SimpleNamespace
import socket
from urllib.request import Request
import pytest
import tavern.url_security as us

import tavern.media as media_mod
from tavern.media import MediaMixin
from tavern.package import Package
from gi.repository import GLib, GObject, GdkPixbuf


class _FakeResp:
    def __init__(self, data=b'', status=200, headers=None):
        self._data = data
        self.status = status
        self.headers = {'Content-Length': str(len(data)), **(headers or {})}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        if n == -1:
            return self._data
        return self._data[:n]


class _RecorderExecutor:
    def __init__(self):
        self.submitted = []

    def submit(self, fn, *args, **kwargs):
        self.submitted.append((fn, args, kwargs))


class _MediaHost(MediaMixin):
    """Minimal host that mixes in MediaMixin the way BrewBackend does."""

    def __init__(self, cache_dir):
        self._cache_dir = cache_dir
        self._icon_lock = threading.Lock()
        self._icon_inflight = {}
        self._icon_executor = _RecorderExecutor()


@pytest.fixture
def host(tmp_path):
    return _MediaHost(str(tmp_path))


@pytest.fixture
def idle(monkeypatch):
    calls = []
    monkeypatch.setattr(media_mod.GLib, 'idle_add', lambda fn, *a, **k: calls.append((fn, a, k)) or 1)
    return calls


def _pkg(**kw):
    base = {'name': 'ripgrep', 'homepage': '', 'source_url': '', 'icon_url': ''}
    base.update(kw)
    return SimpleNamespace(**base)


def _urlopen(handlers):
    """Return a urlopen replacement dispatching on URL substrings."""
    def urlopen(req, timeout=None):
        url = req.full_url if hasattr(req, 'full_url') else str(req)
        for pattern, resp in handlers:
            if pattern in url:
                return resp
        raise OSError(f'unhandled url: {url}')
    return urlopen


def _png_stand_in(fill=b'0'):
    """A PNG signature and a real IHDR (16 x 16), then filler. Over 200 bytes.

    media.py reads the stated size from the header before it makes a loader,
    so a stand-in payload needs a header that states a size. The filler does
    not decode: use this with a stubbed loader.
    """
    ihdr = struct.pack('>I4sIIBBBBB', 13, b'IHDR', 16, 16, 8, 6, 0, 0, 0)
    return b'\x89PNG\r\n\x1a\n' + ihdr + fill * 300


def _jpeg_header(width, height, before=b''):
    """The start of a JPEG: SOI, optional segments, and one SOF0 frame header."""
    sof = struct.pack('>HBHHB', 17, 8, height, width, 3) + bytes(9)
    return b'\xff\xd8' + before + b'\xff\xc0' + sof


@pytest.fixture
def fake_github_readme(monkeypatch):
    """Serve a README with a couple of markdown + html images."""
    readme = (
        '# ripgrep\n\n'
        '![logo](https://raw.githubusercontent.com/BurntSushi/ripgrep/master/logo.png)\n'
        '![screenshot](./screenshot.png)\n'
        '![relative](/docs/img.png)\n'
        '![badge](https://img.shields.io/badge/build-passing-green.svg)\n'
        '<img src="https://example.com/html-img.png" alt="x">\n'
        '![travis](https://travis-ci.org/BurntSushi/ripgrep.svg?branch=master)\n'
        '![svg](https://raw.githubusercontent.com/BurntSushi/ripgrep/master/icon.svg)\n'
    )
    monkeypatch.setattr(media_mod, 'urlopen',
                        _urlopen([('raw.githubusercontent.com', _FakeResp(readme.encode()))]))
    return readme


# ─── README image extraction ─────────────────────────────────────────────────

@pytest.fixture
def no_svg_loader(monkeypatch):
    """Pin gdk-pixbuf's SVG support OFF.

    _fetch_readme_images consults GdkPixbuf.Pixbuf.get_formats() to decide
    whether to keep .svg URLs, so any assertion about SVG filtering otherwise
    depends on whether librsvg happens to be installed on the machine running
    the tests — green on a bare container, red on most desktops and on GitHub's
    ubuntu runner images, which do ship the SVG loader.
    """
    monkeypatch.setattr(
        GdkPixbuf.Pixbuf, 'get_formats',
        staticmethod(lambda: [SimpleNamespace(get_name=lambda: 'png'),
                              SimpleNamespace(get_name=lambda: 'jpeg')]))


@pytest.fixture
def stub_pixbuf_loader(monkeypatch):
    """Make the download paths decode this module's stand-in payloads.

    After fetching, media.py decodes the bytes with a real
    GdkPixbuf.PixbufLoader (icons at :135, screenshots at :303) and then calls
    scale_simple() on the result. The payloads here are byte-count stand-ins —
    a PNG magic number followed by filler — so the real loader raises, the
    surrounding try/except swallows it, and the fetch returns None before the
    assertion under test is ever reached.

    Yields a genuine 4x4 pixbuf rather than a bare Pixbuf() so that the
    scale_simple()/get_width() calls downstream behave like the real thing.
    """
    real = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 4, 4)

    class _FakeLoader:
        def connect(self, signal, handler):
            return 1

        def write(self, data):
            return True

        def close(self):
            return True

        def get_pixbuf(self):
            return real

    monkeypatch.setattr(GdkPixbuf, 'PixbufLoader', _FakeLoader)
    return real


class TestFetchReadmeImages:
    def test_extracts_and_resolves_images(self, host, fake_github_readme, no_svg_loader):
        pkg = _pkg(homepage='https://github.com/BurntSushi/ripgrep',
                   source_url='https://github.com/BurntSushi/ripgrep/archive/1.0.tar.gz')
        imgs = host._fetch_readme_images(pkg)
        base = 'https://raw.githubusercontent.com/BurntSushi/ripgrep/HEAD/'
        assert imgs == [
            'https://raw.githubusercontent.com/BurntSushi/ripgrep/master/logo.png',
            base + 'screenshot.png',
            base + 'docs/img.png',
            'https://example.com/html-img.png',
        ]

    def test_badges_and_travis_filtered(self, host, fake_github_readme):
        pkg = _pkg(homepage='https://github.com/BurntSushi/ripgrep')
        imgs = host._fetch_readme_images(pkg)
        assert not any('shields.io' in u or 'travis' in u for u in imgs)

    def test_svg_skipped_without_svg_support(self, host, fake_github_readme, no_svg_loader):
        pkg = _pkg(homepage='https://github.com/BurntSushi/ripgrep')
        imgs = host._fetch_readme_images(pkg)
        assert not any(u.endswith('.svg') for u in imgs)

    def test_svg_kept_when_supported(self, host, fake_github_readme, monkeypatch):
        monkeypatch.setattr(GdkPixbuf.Pixbuf, 'get_formats',
                            staticmethod(lambda: [SimpleNamespace(get_name=lambda: 'svg')]))
        pkg = _pkg(homepage='https://github.com/BurntSushi/ripgrep')
        imgs = host._fetch_readme_images(pkg)
        assert any(u.endswith('.svg') for u in imgs)

    def test_cached_on_package_object(self, host, fake_github_readme):
        pkg = _pkg(homepage='https://github.com/BurntSushi/ripgrep')
        first = host._fetch_readme_images(pkg)
        second = host._fetch_readme_images(pkg)
        assert first == second
        assert pkg._readme_images is second  # cached reference, no second fetch

    def test_no_github_url_returns_empty(self, host, monkeypatch):
        calls = []
        monkeypatch.setattr(media_mod, 'urlopen', lambda *a, **k: calls.append(1) or _FakeResp(b''))
        pkg = _pkg(homepage='https://example.com/not-github')
        assert host._fetch_readme_images(pkg) == []
        assert calls == []

    def test_readme_fetch_failure_returns_empty(self, host, monkeypatch):
        def boom(*a, **k):
            raise OSError('network down')

        monkeypatch.setattr(media_mod, 'urlopen', boom)
        pkg = _pkg(homepage='https://github.com/user/repo')
        assert host._fetch_readme_images(pkg) == []
        assert pkg._readme_images == []  # marked attempted

    def test_skips_well_known_non_project_paths(self, host, fake_github_readme):
        pkg = _pkg(homepage='https://github.com/releases/tag/1.0')
        assert host._fetch_readme_images(pkg) == []

    def test_markdown_img_without_alt(self, host, monkeypatch):
        readme = '![x](https://example.com/a.png)\n![alt text with spaces](https://example.com/b.png)\n'
        monkeypatch.setattr(media_mod, 'urlopen',
                            _urlopen([('raw.githubusercontent.com', _FakeResp(readme.encode()))]))
        pkg = _pkg(homepage='https://github.com/o/r')
        imgs = host._fetch_readme_images(pkg)
        assert imgs == ['https://example.com/a.png', 'https://example.com/b.png']


# ─── favicon discovery ────────────────────────────────────────────────────────

class TestFindFaviconUrl:
    def test_apple_touch_icon_highest_priority(self, host, monkeypatch):
        html = b'''<html><head>
        <link rel="icon" href="/favicon.ico">
        <link rel="apple-touch-icon" href="https://cdn.example.com/apple-180.png">
        <link rel="icon" type="image/png" href="/favicon.png">
        </head></html>'''
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([('example.com', _FakeResp(html))]))
        assert host._find_favicon_url('https://example.com') == 'https://cdn.example.com/apple-180.png'

    def test_png_preferred_over_ico(self, host, monkeypatch):
        html = b'<html><head><link rel="icon" href="/favicon.ico"><link rel="icon" type="image/png" href="/favicon.png"></head></html>'
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([('example.com', _FakeResp(html))]))
        assert host._find_favicon_url('https://example.com') == 'https://example.com/favicon.png'

    def test_relative_href_resolved_against_origin(self, host, monkeypatch):
        html = b'<html><head><link rel="icon" type="image/png" href="/static/icon.png"></head></html>'
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([('example.com', _FakeResp(html))]))
        assert host._find_favicon_url('https://example.com/blog/index.html') == 'https://example.com/static/icon.png'

    def test_data_uri_href_skipped(self, host, monkeypatch):
        html = b'<html><head><link rel="icon" href="data:image/png;base64,AAAA"></head></html>'
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([('example.com', _FakeResp(html))]))
        assert host._find_favicon_url('https://example.com') is None

    def test_fallback_favicon_png(self, host, monkeypatch):
        html = b'<html><head></head></html>'
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('example.com/favicon.png', _FakeResp(b'x' * 300)),
            ('example.com', _FakeResp(html)),
        ]))
        assert host._find_favicon_url('https://example.com') == 'https://example.com/favicon.png'

    def test_fallback_prefers_ico_after_png_missing(self, host, monkeypatch):
        html = b'<html><head></head></html>'

        def urlopen(req, timeout=None):
            url = req.full_url if hasattr(req, 'full_url') else str(req)
            if 'favicon.png' in url:
                raise OSError('404')
            if 'favicon.ico' in url:
                return _FakeResp(b'y' * 300)
            return _FakeResp(html)

        monkeypatch.setattr(media_mod, 'urlopen', urlopen)
        assert host._find_favicon_url('https://example.com') == 'https://example.com/favicon.ico'

    def test_small_fallback_file_rejected(self, host, monkeypatch):
        html = b'<html><head></head></html>'
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('example.com/favicon.png', _FakeResp(b'x')),  # content-length 1, below threshold
            ('example.com', _FakeResp(html)),
        ]))
        assert host._find_favicon_url('https://example.com') is None

    def test_network_error_returns_none(self, host, monkeypatch):
        monkeypatch.setattr(media_mod, 'urlopen', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
        assert host._find_favicon_url('https://example.com') is None


# ─── README fetch thread ──────────────────────────────────────────────────────

class TestFetchReadmeThread:
    def test_readme_found(self, host, idle, monkeypatch):
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('README.md', _FakeResp(b'# hello readme')),
        ]))
        pkg = _pkg(homepage='https://github.com/o/r')
        results = []
        host._fetch_readme_thread(pkg, lambda p, t: results.append((p, t)))
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[0] is pkg
        assert args[1] == '# hello readme'

    def test_no_owner_passes_none(self, host, idle, monkeypatch):
        calls = []
        monkeypatch.setattr(media_mod, 'urlopen', lambda *a, **k: calls.append(1) or _FakeResp(b''))
        pkg = _pkg(homepage='https://example.com/plain')
        results = []
        host._fetch_readme_thread(pkg, lambda p, t: results.append((p, t)))
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[1] is None
        assert calls == []

    def test_tries_next_readme_name_on_failure(self, host, idle, monkeypatch):
        def urlopen(req, timeout=None):
            url = req.full_url
            if 'README.md' in url:
                raise OSError('404')
            if 'readme.md' in url:
                return _FakeResp(b'lowercase readme')
            raise OSError(url)

        monkeypatch.setattr(media_mod, 'urlopen', urlopen)
        pkg = _pkg(homepage='https://github.com/o/r')
        results = []
        host._fetch_readme_thread(pkg, lambda p, t: results.append((p, t)))
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[1] == 'lowercase readme'

    @pytest.mark.parametrize('repo', ['git', 'tig', 'lazygit', 'godot'])
    def test_repo_name_not_mangled(self, host, idle, monkeypatch, repo):
        urls = []

        def urlopen(req, timeout=None):
            urls.append(req.full_url)
            return _FakeResp(b'# readme')

        monkeypatch.setattr(media_mod, 'urlopen', urlopen)
        pkg = _pkg(homepage=f'https://github.com/o/{repo}')
        host._fetch_readme_thread(pkg, lambda p, t: None)
        assert urls and f'/o/{repo}/' in urls[0]


# ─── icon fetch ───────────────────────────────────────────────────────────────

class TestFetchIcon:
    def _png_bytes(self):
        # Minimal valid-enough payload (>200 bytes) — content matters only for
        # length checks, the stated-size check, and pixbuf loader, which is
        # stubbed.
        return _png_stand_in()

    def test_cached_icon_used(self, host, monkeypatch):
        icon_path = os.path.join(host._cache_dir, 'icon_ripgrep.png')
        with open(icon_path, 'wb') as f:
            f.write(_png_stand_in())

        pixbuf = GdkPixbuf.Pixbuf()
        monkeypatch.setattr(GdkPixbuf.Pixbuf, 'new_from_file_at_scale',
                            staticmethod(lambda p, w, h, k: pixbuf))
        monkeypatch.setattr(media_mod, 'urlopen', lambda *a, **k: (_ for _ in ()).throw(AssertionError('no network')))
        pkg = _pkg(name='ripgrep')
        result = host._fetch_icon(pkg)
        assert result is pixbuf

    def test_explicit_icon_url_used_first(self, host, monkeypatch, stub_pixbuf_loader):
        data = self._png_bytes()
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('icons.example.com', _FakeResp(data, headers={'Content-Type': 'image/png'})),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/app.png')
        result = host._fetch_icon(pkg)
        assert result is not None
        assert os.path.exists(os.path.join(host._cache_dir, 'icon_app.png'))

    def test_github_avatar_appended_for_github_homepage(self, host, monkeypatch, stub_pixbuf_loader):
        data = self._png_bytes()
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('github.com', _FakeResp(data, headers={'Content-Type': 'image/png'})),
        ]))
        pkg = _pkg(name='cli', homepage='https://github.com/owner/cli',
                   source_url='https://github.com/owner/cli/archive/1.0.tar.gz')
        result = host._fetch_icon(pkg)
        assert result is not None

    def test_short_payload_filtered(self, host, monkeypatch):
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('example.com', _FakeResp(b'tiny')),  # < 200 bytes → skipped
            ('s2.google.com', _FakeResp(b'tiny')),
        ]))
        pkg = _pkg(name='app', homepage='https://example.com')
        assert host._fetch_icon(pkg) is None

    def test_no_icon_sources_returns_none(self, host, monkeypatch):
        calls = []
        monkeypatch.setattr(media_mod, 'urlopen', lambda *a, **k: calls.append(1) or _FakeResp(b''))
        pkg = _pkg(name='app')  # no homepage, no icon_url, no source_url
        assert host._fetch_icon(pkg) is None

    def test_ico_conversion_path(self, host, monkeypatch, stub_pixbuf_loader):
        # Build a real ICO containing an embedded PNG so ico_to_png decodes it.
        png = _png_stand_in(b'1')
        ico = struct_pack_ico(png)
        html = b'<html><head><link rel="icon" href="/favicon.ico"></head></html>'
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('example.com/favicon.ico', _FakeResp(ico, headers={'Content-Type': 'image/x-icon'})),
            ('example.com', _FakeResp(html)),
        ]))
        pkg = _pkg(name='app', homepage='https://example.com')
        result = host._fetch_icon(pkg)
        assert result is not None


def struct_pack_ico(png):
    """Wrap PNG bytes in a minimal ICO container (single embedded-PNG entry)."""
    import struct
    header = struct.pack('<HHH', 0, 1, 1)
    entry = struct.pack('<BBBBHHII', 16, 16, 0, 0, 1, 32, len(png), 22)
    return header + entry + png


# ─── screenshot fetch ─────────────────────────────────────────────────────────

class TestFetchAvatarPixbuf:
    def test_fetches_github_avatar_through_media_transport(self, host, monkeypatch, stub_pixbuf_loader):
        seen = []

        def fake_urlopen(req, timeout=None):
            seen.append(req.full_url)
            return _FakeResp(_png_stand_in())

        monkeypatch.setattr(media_mod, 'urlopen', fake_urlopen)
        pb = host.fetch_avatar_pixbuf('owner', size=36)
        assert pb is not None
        assert (pb.get_width(), pb.get_height()) == (36, 36)
        assert seen == ['https://github.com/owner.png?size=72']

    def test_oversized_avatar_is_rejected(self, host, monkeypatch, stub_pixbuf_loader):
        big = b'x' * (media_mod.MAX_IMAGE_BYTES + 1)
        monkeypatch.setattr(media_mod, 'urlopen', lambda req, timeout=None: _FakeResp(big))
        assert host.fetch_avatar_pixbuf('owner') is None

    def test_fetch_error_returns_none(self, host, monkeypatch):
        def boom(req, timeout=None):
            raise OSError('offline')

        monkeypatch.setattr(media_mod, 'urlopen', boom)
        assert host.fetch_avatar_pixbuf('owner') is None


class TestFetchScreenshot:
    def test_cached_screenshot_used(self, host, idle, monkeypatch):
        shot = os.path.join(host._cache_dir, 'screenshot_app.jpg')
        with open(shot, 'wb') as f:
            f.write(_jpeg_header(800, 600))

        pixbuf = GdkPixbuf.Pixbuf()
        monkeypatch.setattr(GdkPixbuf.Pixbuf, 'new_from_file_at_scale',
                            staticmethod(lambda p, w, h, k: pixbuf))
        pkg = _pkg(name='app')
        results = []
        host._fetch_screenshot_thread(pkg, lambda p, s: results.append((p, s)))
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[0] is pkg
        assert args[1] is pixbuf

    def test_download_saves_and_returns(self, host, idle, monkeypatch, stub_pixbuf_loader):
        data = _jpeg_header(800, 600) + b'2' * 500  # fake jpeg > 100 bytes
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('tavern-metadata', _FakeResp(data, headers={'Content-Type': 'image/jpeg'})),
        ]))
        pkg = _pkg(name='app')
        results = []
        host._fetch_screenshot_thread(pkg, lambda p, s: results.append((p, s)))
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[1] is not None
        saved = os.path.join(host._cache_dir, 'screenshot_app.jpg')
        assert os.path.exists(saved)
        assert open(saved, 'rb').read() == data

    def test_all_sources_fail_passes_none(self, host, idle, monkeypatch):
        monkeypatch.setattr(media_mod, 'urlopen', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
        pkg = _pkg(name='app')
        results = []
        host._fetch_screenshot_thread(pkg, lambda p, s: results.append((p, s)))
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[1] is None


# ─── inflight coalescing ──────────────────────────────────────────────────────

class TestFetchIconAsync:
    def test_second_request_for_same_package_coalesced(self, host):
        pkg = _pkg(name='ripgrep')
        cbs = []
        host.fetch_icon_async(pkg, lambda p, i: cbs.append(1))
        host.fetch_icon_async(pkg, lambda p, i: cbs.append(2))
        assert len(host._icon_executor.submitted) == 1
        assert len(host._icon_inflight['ripgrep']) == 2

    def test_different_packages_submit_separately(self, host):
        host.fetch_icon_async(_pkg(name='a'), lambda *a: None)
        host.fetch_icon_async(_pkg(name='b'), lambda *a: None)
        assert len(host._icon_executor.submitted) == 2

    def test_job_clears_inflight_and_dispatches_callbacks(self, host, idle, monkeypatch):
        pkg = _pkg(name='ripgrep')
        pixbuf = GdkPixbuf.Pixbuf()
        monkeypatch.setattr(host, '_fetch_icon', lambda p: pixbuf)
        results = []
        host.fetch_icon_async(pkg, lambda p, i: results.append((p, i)))
        host._fetch_icon_job(pkg)

        assert 'ripgrep' not in host._icon_inflight
        assert len(idle) == 1
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[0] is pkg and args[1] is pixbuf

    def test_job_handles_fetch_exception(self, host, idle, monkeypatch):
        pkg = _pkg(name='ripgrep')

        def boom(p):
            raise RuntimeError('bad image')

        monkeypatch.setattr(host, '_fetch_icon', boom)
        results = []
        host.fetch_icon_async(pkg, lambda p, i: results.append((p, i)))
        host._fetch_icon_job(pkg)

        fn, args, _ = idle[-1]
        fn(*args)
        assert args[1] is None  # failure yields None, not a crash


class TestCacheSlug:
    """Cache filenames must not let untrusted package names escape the dir."""

    def test_traversal_dots_are_stripped(self):
        assert media_mod._cache_slug('../../etc/passwd') == 'etc_passwd'
        assert media_mod._cache_slug('/etc/passwd') == 'etc_passwd'

    def test_shell_metachars_folded(self):
        assert media_mod._cache_slug('foo;rm -rf /') == 'foo_rm_-rf'
        assert media_mod._cache_slug("evil$(id)") == 'evil_id'

    def test_safe_names_unchanged(self):
        assert media_mod._cache_slug('ripgrep') == 'ripgrep'
        assert media_mod._cache_slug('font-fira-code') == 'font-fira-code'
        assert media_mod._cache_slug('foo.bar_baz-1.2') == 'foo.bar_baz-1.2'

    def test_empty_falls_back(self):
        assert media_mod._cache_slug('') == 'unnamed'
        assert media_mod._cache_slug(None) == 'unnamed'

    def test_slug_is_single_path_component(self):
        import os
        slug = media_mod._cache_slug('a/b/../../c')
        # No separators survive; any ``..`` artifact is collapsed.
        assert '/' not in slug
        assert '..' not in slug


def _png(width, height):
    """A real 1-bit grey PNG that states this size. A few kilobytes at most."""
    def chunk(kind, body):
        return (struct.pack('>I', len(body)) + kind + body
                + struct.pack('>I', zlib.crc32(kind + body)))

    rows = (b'\x00' + bytes((width + 7) // 8)) * height
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 1, 0, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows, 9))
            + chunk(b'IEND', b''))


def _gif_pixels(count):
    """The LZW data of `count` pixels of colour 0, in one data sub-block.

    A clear code (4) comes before each pixel, so each code stays 3 bits wide.
    The last code (5) is the end of the data.
    """
    codes = [4, 0] * count + [5]
    bits = sum(code << (3 * place) for place, code in enumerate(codes))
    data = bits.to_bytes((3 * len(codes) + 7) // 8, 'little')
    assert len(data) <= 255
    return b'\x02' + bytes([len(data)]) + data + b'\x00'


def _gif(screen, frames, colours=False, pixels=False):
    """A GIF with this screen size and one LZW stream for each frame.

    Each stream has one pixel, which is all that a test of the header needs.
    A strict decoder refuses such a frame as truncated when the frame states
    more than one pixel. With `pixels`, each stream has each pixel of its
    frame, so each decoder can decode the file.
    """
    table = bytes(6) if colours else b''
    flags = 0x80 if colours else 0
    out = b'GIF89a' + struct.pack('<HHBBB', *screen, flags, 0, 0) + table
    for width, height in frames:
        out += b'\x21\xf9\x04\x00\x00\x00\x00\x00'  # graphic control extension
        out += b'\x2c' + struct.pack('<HHHHB', 0, 0, width, height, flags) + table
        out += _gif_pixels(width * height if pixels else 1)
    return out + b'\x3b'


def _riff(*chunks):
    body = b'WEBP' + b''.join(chunks)
    return b'RIFF' + struct.pack('<I', len(body)) + body


def _chunk(name, body):
    return name + struct.pack('<I', len(body)) + body + bytes(len(body) & 1)


def _uint24(value):
    return struct.pack('<I', value)[:3]


def _vp8x(width, height):
    return _chunk(b'VP8X', bytes(4) + _uint24(width - 1) + _uint24(height - 1))


def _vp8(width, height):
    return _chunk(b'VP8 ', bytes(3) + b'\x9d\x01\x2a' + struct.pack('<HH', width, height))


def _vp8l(width, height):
    return _chunk(b'VP8L', b'\x2f' + struct.pack('<I', (width - 1) | (height - 1) << 14))


def _anmf(width, height, *chunks):
    return _chunk(b'ANMF', bytes(6) + _uint24(width - 1) + _uint24(height - 1)
                  + bytes(4) + b''.join(chunks))


def _svg(width, height):
    return ('<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" '
            'width="%d" height="%d"><rect width="100%%" height="100%%"/></svg>'
            % (width, height)).encode()


def _skip_if_glycin_cannot_start(error):
    # Modern GdkPixbuf decodes through glycin, which starts its own nested
    # `flatpak-spawn --sandbox`. That cannot start inside the build-time
    # `flatpak-builder --run` sandbox that the pytest-flatpak job uses: a limit
    # of the test harness, not a decode failure (see test_bgra_dib_conversion
    # in test_backend.py). Skip only this known signature.
    if 'glycin' not in str(error) and 'Loader process exited early' not in str(error):
        raise error
    pytest.skip(f'glycin cannot nest its own sandbox inside flatpak-builder --run: {error}')


@pytest.fixture
def real_decoder():
    """Skip a test that needs GdkPixbuf to decode where it cannot decode.

    The tests that need no decode run in each job: a refusal comes from the
    header bytes, before a loader exists.
    """
    loader = GdkPixbuf.PixbufLoader()
    try:
        loader.write(_png(1, 1))
        loader.close()
    except GLib.Error as e:
        _skip_if_glycin_cannot_start(e)


@pytest.fixture
def svg_decoder(real_decoder):
    """Skip a test that needs the SVG loader where GdkPixbuf has none."""
    if not any(f.get_name() == 'svg' for f in GdkPixbuf.Pixbuf.get_formats()):
        pytest.skip('GdkPixbuf has no SVG loader here')


class TestStatedSizes:
    """media.py reads the stated size itself. No test here uses GdkPixbuf."""

    def test_png(self):
        assert media_mod._stated_sizes(_png(640, 480)) == [(640, 480)]

    def test_png_states_up_to_32_bits(self):
        header = _png(1, 1)[:16] + struct.pack('>II', 2 ** 31 - 1, 2 ** 31 - 1)
        assert media_mod._stated_sizes(header) == [(2 ** 31 - 1, 2 ** 31 - 1)]

    @pytest.mark.parametrize('data', [
        b'\x89PNG\r\n\x1a\n',                                      # nothing after the signature
        b'\x89PNG\r\n\x1a\n' + b'0' * 300,                         # no IHDR
        b'\x89PNG\r\n\x1a\n\x00\x00\x00\x04CgBI' + bytes(300),     # a chunk before IHDR
        _png(8, 8)[:23],                                           # IHDR cut in the height
    ])
    def test_png_without_a_readable_ihdr_states_nothing(self, data):
        assert media_mod._stated_sizes(data) == []

    def test_jpeg(self):
        assert media_mod._stated_sizes(_jpeg_header(800, 600)) == [(800, 600)]

    def test_jpeg_frame_header_after_other_segments(self):
        app0 = b'\xff\xe0' + struct.pack('>H', 16) + b'JFIF\x00' + bytes(9)
        exif = b'\xff\xe1' + struct.pack('>H', 65535) + bytes(65533)
        dht = b'\xff\xc4' + struct.pack('>H', 5) + bytes(3)
        data = _jpeg_header(1024, 768, before=app0 + exif + dht)
        assert media_mod._stated_sizes(data) == [(1024, 768)]

    def test_jpeg_fill_bytes_and_stray_bytes_before_a_marker(self):
        # A decoder goes past these, so the reader must also go past them.
        data = b'\xff\xd8' + b'junk' + b'\xff\xff\xff' + _jpeg_header(320, 200)[2:]
        assert media_mod._stated_sizes(data) == [(320, 200)]

    @pytest.mark.parametrize('marker', [0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC9, 0xCA, 0xCF])
    def test_jpeg_each_frame_type(self, marker):
        data = bytearray(_jpeg_header(100, 50))
        data[3] = marker
        assert media_mod._stated_sizes(bytes(data)) == [(100, 50)]

    def test_jpeg_second_frame_header_after_a_scan_is_read(self):
        # The scan data holds a stuffed FF 00 and a restart marker. They are
        # not segments. The frame header after the scan is one.
        scan = b'\xff\xda' + struct.pack('>H', 8) + bytes(6) + b'\x12\xff\x00\x34\xff\xd0\x56'
        data = _jpeg_header(16, 16) + scan + _jpeg_header(30000, 30000)[2:]
        assert media_mod._stated_sizes(data) == [(16, 16), (30000, 30000)]

    def test_jpeg_reading_stops_at_the_end_of_image(self):
        data = _jpeg_header(16, 16) + b'\xff\xd9' + _jpeg_header(30000, 30000)
        assert media_mod._stated_sizes(data) == [(16, 16)]

    @pytest.mark.parametrize('data', [
        b'\xff\xd8',
        b'\xff\xd8\xff\xe0' + b'2' * 500,                # a segment that runs off the end
        b'\xff\xd8\xff\xdb\x00\x00' + bytes(300),        # a segment length under 2
        _jpeg_header(800, 600)[:8],                      # frame header cut in the size
        b'\xff\xd8\xff\xd9' + _jpeg_header(800, 600),    # end of image comes first
    ])
    def test_jpeg_without_a_readable_frame_header_states_nothing(self, data):
        assert media_mod._stated_sizes(data) == []

    def test_gif_screen_and_frames(self):
        assert media_mod._stated_sizes(_gif((3, 2), [(3, 2)])) == [(3, 2), (3, 2)]

    def test_gif_colour_tables_are_stepped_over(self):
        data = _gif((10, 10), [(10, 10), (4, 4)], colours=True)
        assert media_mod._stated_sizes(data) == [(10, 10), (10, 10), (4, 4)]

    def test_gif_frame_larger_than_the_screen_is_read(self):
        data = _gif((1, 1), [(1, 1), (65535, 65535)])
        assert (65535, 65535) in media_mod._stated_sizes(data)

    def test_gif_cut_short_states_what_it_has(self):
        data = _gif((5, 5), [(5, 5), (7, 7)])
        assert media_mod._stated_sizes(data[:-4]) == [(5, 5), (5, 5), (7, 7)]
        assert media_mod._stated_sizes(data[:13]) == [(5, 5)]

    def test_gif_with_an_unknown_block_states_nothing(self):
        # Some decoders go past an unknown block and some stop. A frame can
        # be after it, so the file is not one that Tavern can read.
        data = _gif((5, 5), [(5, 5)])[:-1] + b'\x99' + _gif((1, 1), [(65535, 65535)])[13:]
        assert media_mod._stated_sizes(data) == []

    def test_gif_header_cut_short_states_nothing(self):
        assert media_mod._stated_sizes(b'GIF89a\x01\x00') == []

    def test_webp_lossy(self):
        assert media_mod._stated_sizes(_riff(_vp8(640, 480))) == [(640, 480)]

    def test_webp_lossy_scale_bits_are_not_part_of_the_size(self):
        assert media_mod._stated_sizes(_riff(_vp8(640 | 0xC000, 480 | 0x4000))) == [(640, 480)]

    def test_webp_lossless(self):
        assert media_mod._stated_sizes(_riff(_vp8l(16384, 9))) == [(16384, 9)]

    def test_webp_canvas_and_bitstream_are_both_read(self):
        # The canvas states a small size. The bitstream states the real one.
        data = _riff(_vp8x(1, 1), _chunk(b'ICCP', b'abc'), _vp8l(16384, 16384))
        assert media_mod._stated_sizes(data) == [(1, 1), (16384, 16384)]

    def test_webp_animation_frames_and_their_bitstreams_are_read(self):
        data = _riff(_vp8x(64, 64), _chunk(b'ANIM', bytes(6)),
                     _anmf(64, 64, _vp8l(64, 64)),
                     _anmf(2 ** 24, 2 ** 24, _chunk(b'ALPH', b'a'), _vp8(16383, 16383)))
        assert media_mod._stated_sizes(data) == [
            (64, 64), (64, 64), (64, 64), (2 ** 24, 2 ** 24), (16383, 16383)]

    @pytest.mark.parametrize('data', [
        _riff(),
        _riff(_chunk(b'ICCP', b'abcd')),                             # no bitstream
        _riff(_chunk(b'VP8 ', b'\x01' + bytes(2) + b'\x9d\x01\x2a' + bytes(4))),  # not a key frame
        _riff(_chunk(b'VP8 ', bytes(3) + b'\x00\x00\x00' + bytes(4))),            # no start code
        _riff(_chunk(b'VP8L', b'\x00' + bytes(4))),                  # no signature byte
        _riff(_vp8x(8, 8))[:-3],                                     # canvas cut short
        _riff(_vp8(8, 8))[:-2],                                      # bitstream cut short
    ])
    def test_webp_without_a_readable_size_states_nothing(self, data):
        assert media_mod._stated_sizes(data) == []

    @pytest.mark.parametrize('data', [
        b'',
        b'x' * 300,
        b'II*\x00' + bytes(300),                    # TIFF
        b'MM\x00*' + bytes(300),                    # TIFF
        b'BM' + bytes(300),                         # BMP
        b'\x00\x00\x01\x00' + bytes(300),           # ICO
        bytes(4) + b'ftypavif' + bytes(300),        # AVIF
        b'\xff\x0a' + bytes(300),                   # JPEG XL
        b'RIFF' + bytes(4) + b'AVI ' + bytes(300),  # RIFF, but not WebP
        _svg(16, 16),
    ])
    def test_other_formats_are_not_read(self, data):
        assert media_mod._stated_sizes(data) is None


class TestCheckStatedSize:
    """What gets to a decoder, decided from the bytes only."""

    AT_CAP = (4096, 4096)
    OVER_CAP = (4097, 4096)

    @pytest.mark.parametrize('data', [
        _png(*AT_CAP),
        _jpeg_header(*AT_CAP),
        _gif((4096, 4096), [(4096, 4096)]),
        _riff(_vp8x(*AT_CAP), _vp8l(*AT_CAP)),
    ], ids=['png', 'jpeg', 'gif', 'webp'])
    def test_raster_image_at_the_cap_is_allowed(self, data):
        assert media_mod._check_stated_size(data) is False

    @pytest.mark.parametrize('data', [
        _png(*OVER_CAP),
        _jpeg_header(*OVER_CAP),
        _jpeg_header(65535, 65535),
        _gif((4097, 4096), [(1, 1)]),
        _gif((1, 1), [(4097, 4096)]),
        _riff(_vp8x(*OVER_CAP), _vp8l(1, 1)),
        _riff(_vp8x(1, 1), _vp8l(*OVER_CAP)),
        _riff(_vp8(4097, 4096)),
        _riff(_vp8x(1, 1), _anmf(*OVER_CAP, _vp8l(1, 1))),
    ], ids=['png', 'jpeg', 'jpeg-max', 'gif-screen', 'gif-frame', 'webp-canvas',
            'webp-bitstream', 'webp-lossy', 'webp-frame'])
    def test_raster_image_over_the_cap_is_refused(self, data):
        with pytest.raises(MemoryError):
            media_mod._check_stated_size(data)

    def test_a_small_file_can_state_a_large_size(self):
        data = _png(1, 1)[:16] + struct.pack('>II', 2 ** 31 - 1, 2 ** 31 - 1) + bytes(300)
        with pytest.raises(MemoryError):
            media_mod._check_stated_size(data)

    @pytest.mark.parametrize('data', [
        _png(1, 1)[:16] + struct.pack('>II', 0, 16) + bytes(300),
        _jpeg_header(0, 600),     # a height of 0 means "stated later" in JPEG
        _jpeg_header(800, 0),
        _gif((0, 0), [(4, 4)]),
        _riff(_vp8(0, 16)),
    ], ids=['png', 'jpeg-width', 'jpeg-height', 'gif', 'webp'])
    def test_empty_stated_size_is_refused(self, data):
        with pytest.raises(ValueError):
            media_mod._check_stated_size(data)

    @pytest.mark.parametrize('data', [
        b'\x89PNG\r\n\x1a\n' + b'0' * 300,
        b'\xff\xd8\xff\xe0' + b'2' * 500,
        _riff(_chunk(b'ICCP', b'abcd')),
    ], ids=['png', 'jpeg', 'webp'])
    def test_known_format_that_states_no_size_is_refused(self, data):
        with pytest.raises(ValueError):
            media_mod._check_stated_size(data)

    @pytest.mark.parametrize('data', [
        b'x' * 300,
        b'II*\x00' + bytes(300),
        b'BM' + bytes(300),
        bytes(4) + b'ftypavif' + bytes(300),
        b'\x1f\x8b\x08' + bytes(300),            # gzip: can be a compressed SVG
        b'<html><body>not found</body></html>',
        # TGA has no signature: byte 0 is a free length, here "<".
        b'<\x00\x02' + bytes(9) + struct.pack('<HH', 30000, 30000) + b'\x18\x00' + bytes(300),
        b' \x00\x02' + bytes(9) + struct.pack('<HH', 30000, 30000) + b'\x18\x00' + bytes(300),
    ], ids=['junk', 'tiff', 'bmp', 'avif', 'gzip', 'html', 'tga', 'tga-space'])
    def test_format_that_tavern_does_not_read_is_refused(self, data):
        with pytest.raises(ValueError):
            media_mod._check_stated_size(data)

    @pytest.mark.parametrize('data', [
        _svg(16, 16),
        b'<svg xmlns="http://www.w3.org/2000/svg"/>',
        b'<svg>',
        b'<svg/>',
        b'\xef\xbb\xbf\n  <?xml version="1.0"?><svg/>',
        b'<!-- a comment --><svg/>',
        b'<!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" "x"><svg/>',
    ])
    def test_svg_document_is_passed_as_svg(self, data):
        assert media_mod._check_stated_size(data) is True

    def test_svg_start_must_be_in_the_first_kilobyte(self):
        with pytest.raises(ValueError):
            media_mod._check_stated_size(b' ' * 2000 + b'<svg/>')


class TestPixelCap:
    """The byte cap does not bound a decode: a small file can state any size.

    AT_CAP states exactly MAX_IMAGE_PIXELS and OVER_CAP states one column
    more. Each file is under 20 KiB. A test that needs a real decode takes the
    real_decoder fixture. The tests of a refusal need no decode: they also run
    where GdkPixbuf cannot decode, and the loader in them must not be made.
    """

    AT_CAP = (4096, 4096)
    OVER_CAP = (4097, 4096)

    def _no_network(self, monkeypatch):
        def refuse(*args, **kwargs):
            raise OSError('no network')

        monkeypatch.setattr(media_mod, 'urlopen', refuse)

    def _no_decoder(self, monkeypatch):
        """Record each call into GdkPixbuf's decoders. The list must stay empty.

        The fetch functions catch each exception, so an exception here does
        not fail a test: the test must look at the list.
        """
        reached = []

        def record(name):
            def refuse(*args, **kwargs):
                reached.append(name)
                raise AssertionError('the image got to a decoder')
            return refuse

        monkeypatch.setattr(GdkPixbuf, 'PixbufLoader', record('PixbufLoader'))
        for name in ('new_from_file_at_scale', 'new_from_file', 'get_file_info'):
            monkeypatch.setattr(GdkPixbuf.Pixbuf, name, staticmethod(record(name)))
        return reached

    def test_sizes_sit_on_the_cap(self):
        assert self.AT_CAP[0] * self.AT_CAP[1] == media_mod.MAX_IMAGE_PIXELS
        assert self.OVER_CAP[0] * self.OVER_CAP[1] > media_mod.MAX_IMAGE_PIXELS
        assert len(_png(*self.OVER_CAP)) < 20 * 1024

    def test_image_at_the_cap_decodes(self, real_decoder):
        pixbuf = media_mod._decode_capped(_png(*self.AT_CAP))
        assert (pixbuf.get_width(), pixbuf.get_height()) == self.AT_CAP

    def test_stated_size_is_the_size_that_is_decoded(self, real_decoder):
        for data in (_png(31, 17), _gif((3, 2), [(3, 2)], colours=True, pixels=True)):
            pixbuf = media_mod._decode_capped(data)
            assert (pixbuf.get_width(), pixbuf.get_height()) == media_mod._stated_sizes(data)[0]

    def test_image_over_the_cap_is_refused_before_a_loader_is_made(self, monkeypatch):
        reached = self._no_decoder(monkeypatch)
        with pytest.raises(MemoryError):
            media_mod._decode_capped(_png(*self.OVER_CAP))
        assert reached == []

    def test_unreadable_format_is_refused_before_a_loader_is_made(self, monkeypatch):
        reached = self._no_decoder(monkeypatch)
        with pytest.raises(ValueError):
            media_mod._decode_capped(b'II*\x00' + bytes(300))
        assert reached == []

    def test_damaged_image_still_raises_the_loader_error(self):
        with pytest.raises(GLib.Error):
            media_mod._decode_capped(_png(8, 8)[:40])

    def test_loader_that_states_a_larger_size_is_refused(self, monkeypatch):
        # The second check: the header passes, but the loader reports more.
        class _Loader:
            def connect(self, signal, handler):
                self.handler = handler

            def get_format(self):
                return SimpleNamespace(get_name=lambda: 'png')

            def set_size(self, width, height):
                self.size = (width, height)

            def write(self, data):
                self.handler(self, 4097, 4096)

            def close(self):
                assert self.size == (0, 0)
                raise GLib.Error('stopped')

            def get_pixbuf(self):
                raise AssertionError('a refused image must not be used')

        monkeypatch.setattr(GdkPixbuf, 'PixbufLoader', _Loader)
        with pytest.raises(MemoryError):
            media_mod._decode_capped(_png(8, 8))

    @pytest.mark.parametrize('data, loader_format', [
        (_svg(16, 16), 'tga'),     # passed as SVG, decoded as a raster format
        (_png(8, 8), 'svg'),       # read as PNG, decoded as SVG
    ])
    def test_loader_that_picks_a_different_format_is_refused(self, monkeypatch, data, loader_format):
        class _Loader:
            def connect(self, signal, handler):
                self.handler = handler

            def get_format(self):
                return SimpleNamespace(get_name=lambda: loader_format)

            def set_size(self, width, height):
                self.size = (width, height)

            def write(self, data):
                self.handler(self, 16, 16)

            def close(self):
                assert self.size == (0, 0)

            def get_pixbuf(self):
                raise AssertionError('a refused image must not be used')

        monkeypatch.setattr(GdkPixbuf, 'PixbufLoader', _Loader)
        with pytest.raises(ValueError):
            media_mod._decode_capped(data)

    def test_svg_under_the_cap_decodes(self, svg_decoder):
        pixbuf = media_mod._decode_capped(_svg(32, 16))
        assert (pixbuf.get_width(), pixbuf.get_height()) == (32, 16)

    @pytest.mark.parametrize('size', [(4097, 4096), (100000, 100000)])
    def test_svg_over_the_cap_is_refused(self, svg_decoder, size):
        with pytest.raises(MemoryError):
            media_mod._decode_capped(_svg(*size))

    def test_svg_over_the_cap_is_drawn_as_one_pixel(self, monkeypatch):
        # An SVG loader draws at the size it is given. 0 x 0 does not stop
        # a glycin loader, so the size must be one that is cheap to draw.
        class _Loader:
            def connect(self, signal, handler):
                self.handler = handler

            def get_format(self):
                return SimpleNamespace(get_name=lambda: 'svg')

            def set_size(self, width, height):
                self.size = (width, height)

            def write(self, data):
                self.handler(self, 100000, 100000)

            def close(self):
                assert self.size == (1, 1)

            def get_pixbuf(self):
                raise AssertionError('a refused image must not be used')

        monkeypatch.setattr(GdkPixbuf, 'PixbufLoader', _Loader)
        with pytest.raises(MemoryError):
            media_mod._decode_capped(_svg(100000, 100000))

    def test_icon_over_the_cap_is_not_used_and_not_cached(self, host, monkeypatch):
        reached = self._no_decoder(monkeypatch)
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('icons.example.com', _FakeResp(_png(*self.OVER_CAP))),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/app.png')
        assert host._fetch_icon(pkg) is None
        assert not os.path.exists(os.path.join(host._cache_dir, 'icon_app.png'))
        assert reached == []

    def test_icon_in_an_unreadable_format_is_not_used_and_not_cached(self, host, monkeypatch):
        reached = self._no_decoder(monkeypatch)
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('icons.example.com', _FakeResp(b'II*\x00' + bytes(300))),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/app.tiff')
        assert host._fetch_icon(pkg) is None
        assert not os.path.exists(os.path.join(host._cache_dir, 'icon_app.png'))
        assert reached == []

    def test_icon_at_the_cap_is_used_and_cached(self, host, monkeypatch, real_decoder):
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('icons.example.com', _FakeResp(_png(*self.AT_CAP))),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/app.png')
        pixbuf = host._fetch_icon(pkg)
        assert (pixbuf.get_width(), pixbuf.get_height()) == (64, 64)
        assert os.path.exists(os.path.join(host._cache_dir, 'icon_app.png'))

    def test_ico_is_converted_whatever_the_url_and_the_content_type_say(
            self, host, monkeypatch, stub_pixbuf_loader):
        # An ICO is not a format that Tavern reads a size from. The bytes
        # show that it is an ICO, and the PNG inside it gets the size check.
        ico = struct_pack_ico(_png_stand_in())
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('icons.example.com', _FakeResp(ico, headers={'Content-Type': 'application/octet-stream'})),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/favicon')
        assert host._fetch_icon(pkg) is not None
        with open(os.path.join(host._cache_dir, 'icon_app.png'), 'rb') as f:
            assert f.read() == _png_stand_in()

    def test_ico_that_holds_an_image_over_the_cap_is_refused(self, host, monkeypatch):
        reached = self._no_decoder(monkeypatch)
        ico = struct_pack_ico(_png(*self.OVER_CAP))
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('icons.example.com', _FakeResp(ico, headers={'Content-Type': 'image/x-icon'})),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/favicon.ico')
        assert host._fetch_icon(pkg) is None
        assert not os.path.exists(os.path.join(host._cache_dir, 'icon_app.png'))
        assert reached == []

    def test_cached_icon_over_the_cap_is_not_decoded(self, host, monkeypatch):
        with open(os.path.join(host._cache_dir, 'icon_app.png'), 'wb') as f:
            f.write(_png(*self.OVER_CAP))
        reached = self._no_decoder(monkeypatch)
        self._no_network(monkeypatch)
        assert host._fetch_icon(_pkg(name='app')) is None
        assert reached == []

    def test_cached_icon_in_an_unreadable_format_is_not_decoded(self, host, monkeypatch):
        with open(os.path.join(host._cache_dir, 'icon_app.png'), 'wb') as f:
            f.write(b'BM' + bytes(300))
        reached = self._no_decoder(monkeypatch)
        self._no_network(monkeypatch)
        assert host._fetch_icon(_pkg(name='app')) is None
        assert reached == []

    def test_cached_file_over_the_byte_cap_is_not_decoded(self, tmp_path, monkeypatch):
        monkeypatch.setattr(media_mod, 'MAX_IMAGE_BYTES', 1024)
        path = tmp_path / 'big.png'
        path.write_bytes(_png(8, 8) + bytes(1024))
        reached = self._no_decoder(monkeypatch)
        with pytest.raises(MemoryError):
            media_mod._load_cached_scaled(str(path), 64, 64)
        assert reached == []

    def test_cached_icon_at_the_cap_is_used(self, host, monkeypatch, real_decoder):
        with open(os.path.join(host._cache_dir, 'icon_app.png'), 'wb') as f:
            f.write(_png(*self.AT_CAP))
        self._no_network(monkeypatch)
        pixbuf = host._fetch_icon(_pkg(name='app'))
        assert (pixbuf.get_width(), pixbuf.get_height()) == (64, 64)

    def test_cached_svg_is_drawn_at_the_bounded_size(self, host, monkeypatch, svg_decoder):
        # The cached SVG states 100000 x 100000. It is drawn at 64 x 64.
        with open(os.path.join(host._cache_dir, 'icon_app.png'), 'wb') as f:
            f.write(_svg(100000, 100000))
        self._no_network(monkeypatch)
        pixbuf = host._fetch_icon(_pkg(name='app'))
        assert (pixbuf.get_width(), pixbuf.get_height()) == (64, 64)

    def test_screenshot_over_the_cap_is_not_shown_and_not_cached(self, host, idle, monkeypatch):
        reached = self._no_decoder(monkeypatch)
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('tavern-metadata', _FakeResp(_png(*self.OVER_CAP))),
        ]))
        pkg = _pkg(name='app')
        host._fetch_screenshot_thread(pkg, lambda p, s: None)
        _fn, args, _kw = idle[-1]
        assert args[0] is pkg
        assert args[1] is None
        assert not os.path.exists(os.path.join(host._cache_dir, 'screenshot_app.jpg'))
        assert reached == []

    def test_cached_screenshot_over_the_cap_is_not_decoded(self, host, idle, monkeypatch):
        with open(os.path.join(host._cache_dir, 'screenshot_app.jpg'), 'wb') as f:
            f.write(_png(*self.OVER_CAP))
        reached = self._no_decoder(monkeypatch)
        self._no_network(monkeypatch)
        pkg = _pkg(name='app')
        host._fetch_screenshot_thread(pkg, lambda p, s: None)
        _fn, args, _kw = idle[-1]
        assert args[1] is None
        assert reached == []

    def test_avatar_over_the_cap_is_refused(self, host, monkeypatch):
        reached = self._no_decoder(monkeypatch)
        monkeypatch.setattr(media_mod, 'urlopen',
                            lambda req, timeout=None: _FakeResp(_png(*self.OVER_CAP)))
        assert host.fetch_avatar_pixbuf('owner') is None
        assert reached == []


class TestReadCapped:
    """Downloads are bounded so a hostile README can't OOM the app."""

    def test_small_payload_passes_through(self):
        data = b'x' * 100
        assert media_mod._read_capped(SimpleNamespace(read=lambda n: data)) == data

    def test_oversized_payload_raises(self):
        big = b'x' * (media_mod.MAX_IMAGE_BYTES + 1)
        import pytest
        # The fixture returns the full body regardless of n; anything over
        # the cap must be rejected, not silently truncated.
        with pytest.raises(MemoryError):
            media_mod._read_capped(SimpleNamespace(read=lambda n: big))
        with pytest.raises(MemoryError):
            media_mod._read_capped(SimpleNamespace(read=lambda n: big * 2))

    def test_single_read_contract(self):
        # _read_capped does one bounded read; the fixture's read(n) must
        # respect the size argument (as urllib HTTPResponse does).
        class OneShot:
            def read(self, n):
                return b'abcdef'[:n]

        assert media_mod._read_capped(OneShot()) == b'abcdef'

    def test_empty_response(self):
        assert media_mod._read_capped(SimpleNamespace(read=lambda n: b'')) == b''


# ─── SSRF-safe media URL validator ────────────────────────────────────────────

class TestIsSafeMediaUrl:
    """is_safe_media_url enforces https-only, no userinfo, default port, and
    public-DNS resolution. DNS is monkeypatched so every case runs offline."""

    @pytest.fixture
    def dns(self, monkeypatch):
        """Map hostnames to resolved IPs. Public hosts resolve to real public
        ranges; every private/loopback/link-local/multicast host is blocked by
        the validator via the ipaddress properties."""
        mapping = {
            'public.example': ['93.184.216.34'],            # example.com (public v4)
            'v6public.example': ['2001:4860:4860::8888'],   # public v6
            'loopback.example': ['127.0.0.1'],
            'v6loopback.example': ['::1'],
            'private-a.example': ['10.0.0.1'],
            'private-b.example': ['192.168.1.1'],
            'private-c.example': ['172.16.5.4'],
            'linklocal.example': ['169.254.10.10'],
            'unspecified.example': ['0.0.0.0'],
            'cgnat.example': ['100.64.0.1'],
            'cgnat-high.example': ['100.127.255.254'],
            'multicast.example': ['224.0.0.1'],
            'v6fe80.example': ['fe80::1'],
            'v6unique.example': ['fc00::1'],
            'v6multicast.example': ['ff02::1'],
            'unresolvable.example': [],
        }

        def fake_getaddrinfo(host, port, proto):
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
                     '', (ip, 0)) for ip in mapping.get(host, [])]

        monkeypatch.setattr(us.socket, 'getaddrinfo', fake_getaddrinfo)
        return mapping

    # ── curated hosts bypass DNS entirely ──
    def test_curated_hosts_allowed_without_dns(self):
        for host in ('github.com', 'raw.githubusercontent.com',
                     'avatars.githubusercontent.com', 'www.google.com',
                     'icons.duckduckgo.com', 'flathub.org'):
            assert us.is_safe_media_url(f'https://{host}/x.png')

    def test_shared_address_space_rejected(self, dns):
        assert not us.is_safe_media_url('https://cgnat.example/a.png')
        assert not us.is_safe_media_url('https://cgnat-high.example/a.png')

    # ── scheme / userinfo / port ──
    def test_http_rejected(self):
        assert not us.is_safe_media_url('http://example.com/a.png')

    def test_ftp_rejected(self):
        assert not us.is_safe_media_url('ftp://example.com/a.png')

    def test_userinfo_rejected(self):
        assert not us.is_safe_media_url('https://user@example.com/a.png')
        assert not us.is_safe_media_url('https://u:p@example.com/a.png')

    def test_non_default_port_rejected(self):
        assert not us.is_safe_media_url('https://example.com:8443/a.png')

    def test_default_https_port_allowed(self):
        assert us.is_safe_media_url('https://example.com:443/a.png')

    # ── malformed / empty ──
    def test_empty_rejected(self):
        assert not us.is_safe_media_url('')

    def test_non_url_rejected(self):
        assert not us.is_safe_media_url('not a url')

    def test_no_host_rejected(self):
        assert not us.is_safe_media_url('https://')

    # ── DNS resolution ──
    def test_public_ipv4_allowed(self, dns):
        assert us.is_safe_media_url('https://public.example/a.png')

    def test_public_ipv6_allowed(self, dns):
        assert us.is_safe_media_url('https://v6public.example/a.png')

    def test_unresolvable_blocked(self, dns):
        assert not us.is_safe_media_url('https://unresolvable.example/a.png')

    # ── IPv4 blocked ranges ──
    @pytest.mark.parametrize('host', [
        'loopback.example', 'private-a.example', 'private-b.example',
        'private-c.example', 'linklocal.example', 'unspecified.example',
        'multicast.example',
    ])
    def test_ipv4_blocked_ranges(self, dns, host):
        assert not us.is_safe_media_url(f'https://{host}/a.png')

    # ── IPv6 blocked ranges ──
    @pytest.mark.parametrize('host', [
        'v6loopback.example', 'v6fe80.example', 'v6unique.example', 'v6multicast.example',
    ])
    def test_ipv6_blocked_ranges(self, dns, host):
        assert not us.is_safe_media_url(f'https://{host}/a.png')

    def test_ipv4_broadcast_blocked(self, monkeypatch):
        # 255.255.255.255 is reserved/broadcast → blocked.
        monkeypatch.setattr(us.socket, 'getaddrinfo',
            lambda host, port, proto: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
                         '', ('255.255.255.255', 0))])
        assert not us.is_safe_media_url('https://broadcast.example/a.png')


class TestMediaRedirectHandler:
    """The redirect handler re-validates every 3xx Location before reconnecting,
    closing the "public HTTPS site 3xx-drops to 127.0.0.1" SSRF hop, and binds
    the approved IP address to the redirect request."""

    def _handler(self):
        return us._SSRFRedirectHandler()

    def test_redirect_to_loopback_blocked(self):
        h = self._handler()
        req = Request('https://public.example/a')
        with pytest.raises(ValueError):
            h.redirect_request(req, None, 302, '', {}, 'http://127.0.0.1/secret')

    def test_redirect_to_private_blocked(self):
        h = self._handler()
        req = Request('https://public.example/a')
        with pytest.raises(ValueError):
            h.redirect_request(req, None, 302, '', {}, 'http://10.0.0.5/secret')

    def test_redirect_to_v6_loopback_blocked(self):
        h = self._handler()
        req = Request('https://public.example/a')
        with pytest.raises(ValueError):
            h.redirect_request(req, None, 302, '', {}, 'http://[::1]/secret')

    def test_redirect_to_curated_delegates(self, monkeypatch):
        # A safe (curated) target must be handed to the standard handler, not
        # blocked. Patch the parent to record the delegation.
        from urllib.request import HTTPRedirectHandler
        h = self._handler()
        req = Request('https://public.example/a')
        captured = {}

        def fake_super(self, r, fp, code, msg, headers, newurl):
            captured['newurl'] = newurl
            return Request(newurl)

        monkeypatch.setattr(HTTPRedirectHandler, 'redirect_request', fake_super)
        result = h.redirect_request(req, None, 302, '', {},
                                   'https://raw.githubusercontent.com/o/r/HEAD/x.png')
        assert captured['newurl'] == 'https://raw.githubusercontent.com/o/r/HEAD/x.png'
        assert result is not None
        assert getattr(result, '_pinned_ip', None) is None

    def test_redirect_to_public_pins_ip(self, monkeypatch):
        from urllib.request import HTTPRedirectHandler
        h = self._handler()
        req = Request('https://public.example/a')

        monkeypatch.setattr(us.socket, 'getaddrinfo',
            lambda host, port, proto: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
                                         '', ('93.184.216.34', 0))])
        def fake_super(self, r, fp, code, msg, headers, newurl):
            return Request(newurl)

        monkeypatch.setattr(HTTPRedirectHandler, 'redirect_request', fake_super)
        result = h.redirect_request(req, None, 302, '', {},
                                   'https://otherpublic.example/x.png')
        assert result is not None
        assert getattr(result, '_pinned_ip', None) == '93.184.216.34'


class TestMediaUrlopenValidation:
    """urlopen validates the URL before any connection is made."""

    def test_rejects_unsafe_before_connect(self, monkeypatch):
        called = []

        def fake_open(req, timeout=None):
            called.append(req)
            return _FakeResp(b'x' * 300)

        monkeypatch.setattr(media_mod._MEDIA_OPENER, 'open', fake_open)
        with pytest.raises(ValueError):
            media_mod.urlopen(Request('http://127.0.0.1/secret'))
        assert called == []  # never reached the network

    def test_allows_safe_and_connects(self, monkeypatch):
        called = []

        def fake_open(req, timeout=None):
            called.append(req.full_url)
            return _FakeResp(b'x' * 300)

        monkeypatch.setattr(media_mod._MEDIA_OPENER, 'open', fake_open)
        media_mod.urlopen(Request('https://raw.githubusercontent.com/o/r/HEAD/x.png'))
        assert called == ['https://raw.githubusercontent.com/o/r/HEAD/x.png']

    def test_pins_resolved_ip_on_request(self, monkeypatch):
        monkeypatch.setattr(us.socket, 'getaddrinfo',
            lambda host, port, proto: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
                                         '', ('93.184.216.34', 0))])
        captured_req = []

        def fake_open(req, timeout=None):
            captured_req.append(req)
            return _FakeResp(b'x' * 300)

        monkeypatch.setattr(media_mod._MEDIA_OPENER, 'open', fake_open)
        media_mod.urlopen('https://public.example/a.png')
        assert len(captured_req) == 1
        assert captured_req[0]._pinned_ip == '93.184.216.34'


class TestDnsRebindingDefense:
    """Validate that DNS rebinding between validation and connection cannot reach private IP."""

    def test_dns_rebinding_cannot_reach_private_ip(self, monkeypatch):
        # 1st call (validation): returns public IP '93.184.216.34'
        # 2nd call (rebinding attempt): returns loopback IP '127.0.0.1'
        dns_history = []

        def fluctuating_getaddrinfo(host, port, proto=0, *args, **kwargs):
            dns_history.append(host)
            if len(dns_history) == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
                         '', ('93.184.216.34', 0))]
            return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
                     '', ('127.0.0.1', 0))]

        monkeypatch.setattr(us.socket, 'getaddrinfo', fluctuating_getaddrinfo)

        # Record destination address passed to socket creation
        connected_addrs = []

        def mock_create_connection(address, timeout=None, source_address=None):
            connected_addrs.append(address)
            class FakeSock:
                def setsockopt(self, *a): pass
            return FakeSock()

        wrapped_hosts = []

        class FakeContext:
            def wrap_socket(self, sock, server_hostname):
                wrapped_hosts.append(server_hostname)
                return sock

        # Validate URL and obtain approved IP
        url = 'https://rebinding.example/icon.png'
        pinned_ip = us.assert_safe_media_url(url)
        assert pinned_ip == '93.184.216.34'

        # Now simulate socket connection via PinnedHTTPSConnection
        conn = us.PinnedHTTPSConnection('rebinding.example', 443, pinned_ip=pinned_ip)
        conn._create_connection = mock_create_connection
        conn._context = FakeContext()
        conn.connect()

        # Destination must be the validated public IP, never the rebound loopback
        assert connected_addrs == [('93.184.216.34', 443)]
        assert ('127.0.0.1', 443) not in connected_addrs
        # SNI and Host must be preserved
        assert wrapped_hosts == ['rebinding.example']
        assert conn.host == 'rebinding.example'

    def test_module_opener_connects_to_pinned_ip(self, monkeypatch):
        """media.urlopen goes through PinnedHTTPSHandler.https_open and the
        stdlib do_open path, and the socket targets the validated address."""
        import http.client
        import urllib.error

        answers = iter([
            [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('93.184.216.34', 0))],
        ])
        monkeypatch.setattr(us.socket, 'getaddrinfo',
                            lambda host, port, proto=0, *a, **k: next(answers, [
                                (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('127.0.0.1', 0))]))
        connected_addrs = []

        def refuse(address, *args, **kwargs):
            connected_addrs.append(address)
            raise ConnectionRefusedError('test: no network')

        monkeypatch.setattr(http.client.socket, 'create_connection', refuse)

        with pytest.raises(urllib.error.URLError):
            media_mod.urlopen('https://rebinding.example/icon.png', timeout=5)
        assert connected_addrs == [('93.184.216.34', 443)]

    def test_tunnel_connects_to_proxy_not_pinned_ip(self):
        connected_addrs = []

        def mock_create_connection(address, timeout=None, source_address=None):
            connected_addrs.append(address)
            raise ConnectionRefusedError('test: stop after connect')

        conn = us.PinnedHTTPSConnection('proxy.example', 3128, pinned_ip='93.184.216.34')
        conn.set_tunnel('rebinding.example', 443)
        conn._create_connection = mock_create_connection
        with pytest.raises(ConnectionRefusedError):
            conn.connect()
        assert connected_addrs == [('proxy.example', 3128)]


class TestPinnedProxyTunnel:
    @pytest.mark.parametrize('pinned_ip,authority', [
        ('93.184.216.34', '93.184.216.34:443'),
        ('2606:4700:4700::1111', '[2606:4700:4700::1111]:443'),
        (None, 'rebinding.example:443'),
    ])
    def test_connect_pins_proxy_target_but_preserves_tls_hostname(self, pinned_ip, authority):
        import io

        sent = []
        destinations = []
        tls_hosts = []

        class FakeSocket:
            def setsockopt(self, *args):
                pass

            def sendall(self, data):
                sent.append(data)

            def makefile(self, *args):
                return io.BytesIO(b'HTTP/1.1 200 Connection established\r\n\r\n')

        sock = FakeSocket()

        def create_connection(address, *args):
            destinations.append(address)
            return sock

        class FakeContext:
            def wrap_socket(self, socket, server_hostname):
                tls_hosts.append(server_hostname)
                return socket

        conn = us.PinnedHTTPSConnection('proxy.example', 3128, pinned_ip=pinned_ip)
        conn.set_tunnel('rebinding.example', 443,
                        headers={'Proxy-Authorization': 'Basic test'})
        conn._create_connection = create_connection
        conn._context = FakeContext()
        conn.connect()
        assert destinations == [('proxy.example', 3128)]
        assert b''.join(sent).startswith(f'CONNECT {authority} HTTP/1.1\r\n'.encode())
        assert f'Host: {authority}\r\n'.encode() in b''.join(sent)
        assert b'Proxy-Authorization: Basic test\r\n' in b''.join(sent)
        assert tls_hosts == ['rebinding.example']


class TestMediaUrlopenRedirectEndToEnd:
    """A real local server 302-redirects; the module opener must block the
    redirect to a loopback target before connecting to it."""

    def test_opener_blocks_redirect_to_loopback(self):
        import http.server
        import socketserver
        import threading

        class _H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/go':
                    loc = self.headers['X-Redirect']
                    self.send_response(302)
                    self.send_header('Location', loc)
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'secret')

            def log_message(self, *a):
                pass

        httpd = socketserver.TCPServer(('127.0.0.1', 0), _H)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            req = Request(f'http://127.0.0.1:{port}/go',
                          headers={'X-Redirect': f'http://127.0.0.1:{port}/secret'})
            with pytest.raises(ValueError):
                media_mod._MEDIA_OPENER.open(req, timeout=5)
        finally:
            httpd.shutdown()
            t.join(timeout=5)
