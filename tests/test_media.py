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
from tavern import backend_transport

import tavern.media as media_mod
from tavern.media import MediaMixin
from tavern.package import Package
from gi.repository import GObject, GdkPixbuf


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
    monkeypatch.setattr(backend_transport, 'media_urlopen',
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
    GdkPixbuf.PixbufLoader and then calls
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
    # The size of a stand-in payload cannot be read, and media.py then refuses
    # it where GdkPixbuf decodes through glycin.
    monkeypatch.setattr(media_mod, '_PIXBUF_USES_GLYCIN', False)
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
        monkeypatch.setattr(backend_transport, 'media_urlopen', lambda *a, **k: calls.append(1) or _FakeResp(b''))
        pkg = _pkg(homepage='https://example.com/not-github')
        assert host._fetch_readme_images(pkg) == []
        assert calls == []

    def test_readme_fetch_failure_returns_empty(self, host, monkeypatch):
        def boom(*a, **k):
            raise OSError('network down')

        monkeypatch.setattr(backend_transport, 'media_urlopen', boom)
        pkg = _pkg(homepage='https://github.com/user/repo')
        assert host._fetch_readme_images(pkg) == []
        assert pkg._readme_images == []  # marked attempted

    def test_skips_well_known_non_project_paths(self, host, fake_github_readme):
        pkg = _pkg(homepage='https://github.com/releases/tag/1.0')
        assert host._fetch_readme_images(pkg) == []

    def test_markdown_img_without_alt(self, host, monkeypatch):
        readme = '![x](https://example.com/a.png)\n![alt text with spaces](https://example.com/b.png)\n'
        monkeypatch.setattr(backend_transport, 'media_urlopen',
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
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([('example.com', _FakeResp(html))]))
        assert host._find_favicon_url('https://example.com') == 'https://cdn.example.com/apple-180.png'

    def test_png_preferred_over_ico(self, host, monkeypatch):
        html = b'<html><head><link rel="icon" href="/favicon.ico"><link rel="icon" type="image/png" href="/favicon.png"></head></html>'
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([('example.com', _FakeResp(html))]))
        assert host._find_favicon_url('https://example.com') == 'https://example.com/favicon.png'

    def test_relative_href_resolved_against_origin(self, host, monkeypatch):
        html = b'<html><head><link rel="icon" type="image/png" href="/static/icon.png"></head></html>'
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([('example.com', _FakeResp(html))]))
        assert host._find_favicon_url('https://example.com/blog/index.html') == 'https://example.com/static/icon.png'

    def test_data_uri_href_skipped(self, host, monkeypatch):
        html = b'<html><head><link rel="icon" href="data:image/png;base64,AAAA"></head></html>'
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([('example.com', _FakeResp(html))]))
        assert host._find_favicon_url('https://example.com') is None

    def test_fallback_favicon_png(self, host, monkeypatch):
        html = b'<html><head></head></html>'
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([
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

        monkeypatch.setattr(backend_transport, 'media_urlopen', urlopen)
        assert host._find_favicon_url('https://example.com') == 'https://example.com/favicon.ico'

    def test_small_fallback_file_rejected(self, host, monkeypatch):
        html = b'<html><head></head></html>'
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([
            ('example.com/favicon.png', _FakeResp(b'x')),  # content-length 1, below threshold
            ('example.com', _FakeResp(html)),
        ]))
        assert host._find_favicon_url('https://example.com') is None

    def test_network_error_returns_none(self, host, monkeypatch):
        monkeypatch.setattr(backend_transport, 'media_urlopen', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
        assert host._find_favicon_url('https://example.com') is None


# ─── README fetch thread ──────────────────────────────────────────────────────

class TestFetchReadmeThread:
    def test_readme_found(self, host, idle, monkeypatch):
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([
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
        monkeypatch.setattr(backend_transport, 'media_urlopen', lambda *a, **k: calls.append(1) or _FakeResp(b''))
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

        monkeypatch.setattr(backend_transport, 'media_urlopen', urlopen)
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

        monkeypatch.setattr(backend_transport, 'media_urlopen', urlopen)
        pkg = _pkg(homepage=f'https://github.com/o/{repo}')
        host._fetch_readme_thread(pkg, lambda p, t: None)
        assert urls and f'/o/{repo}/' in urls[0]


# ─── icon fetch ───────────────────────────────────────────────────────────────

class TestFetchIcon:
    def _png_bytes(self):
        # Minimal valid-enough payload (>200 bytes) — content matters only for
        # length checks and pixbuf loader, which is stubbed.
        return b'\x89PNG\r\n\x1a\n' + b'0' * 300

    def test_cached_icon_used(self, host, monkeypatch, stub_pixbuf_loader):
        icon_path = os.path.join(host._cache_dir, 'icon_ripgrep.png')
        with open(icon_path, 'wb') as f:
            f.write(b'cached')

        monkeypatch.setattr(backend_transport, 'media_urlopen', lambda *a, **k: (_ for _ in ()).throw(AssertionError('no network')))
        pkg = _pkg(name='ripgrep')
        result = host._fetch_icon(pkg)
        assert result is stub_pixbuf_loader

    def test_explicit_icon_url_used_first(self, host, monkeypatch, stub_pixbuf_loader):
        data = self._png_bytes()
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([
            ('icons.example.com', _FakeResp(data, headers={'Content-Type': 'image/png'})),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/app.png')
        result = host._fetch_icon(pkg)
        assert result is not None
        assert os.path.exists(os.path.join(host._cache_dir, 'icon_app.png'))

    def test_github_avatar_appended_for_github_homepage(self, host, monkeypatch, stub_pixbuf_loader):
        data = self._png_bytes()
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([
            ('github.com', _FakeResp(data, headers={'Content-Type': 'image/png'})),
        ]))
        pkg = _pkg(name='cli', homepage='https://github.com/owner/cli',
                   source_url='https://github.com/owner/cli/archive/1.0.tar.gz')
        result = host._fetch_icon(pkg)
        assert result is not None

    def test_short_payload_filtered(self, host, monkeypatch):
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([
            ('example.com', _FakeResp(b'tiny')),  # < 200 bytes → skipped
            ('s2.google.com', _FakeResp(b'tiny')),
        ]))
        pkg = _pkg(name='app', homepage='https://example.com')
        assert host._fetch_icon(pkg) is None

    def test_no_icon_sources_returns_none(self, host, monkeypatch):
        calls = []
        monkeypatch.setattr(backend_transport, 'media_urlopen', lambda *a, **k: calls.append(1) or _FakeResp(b''))
        pkg = _pkg(name='app')  # no homepage, no icon_url, no source_url
        assert host._fetch_icon(pkg) is None

    def test_ico_conversion_path(self, host, monkeypatch, stub_pixbuf_loader):
        # Build a real ICO containing an embedded PNG so ico_to_png decodes it.
        png = b'\x89PNG\r\n\x1a\n' + b'1' * 300
        ico = struct_pack_ico(png)
        html = b'<html><head><link rel="icon" href="/favicon.ico"></head></html>'
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([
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
            return _FakeResp(b'\x89PNG\r\n\x1a\n' + b'0' * 300)

        monkeypatch.setattr(backend_transport, 'media_urlopen', fake_urlopen)
        pb = host.fetch_avatar_pixbuf('owner', size=36)
        assert pb is not None
        assert (pb.get_width(), pb.get_height()) == (36, 36)
        assert seen == ['https://github.com/owner.png?size=72']

    def test_oversized_avatar_is_rejected(self, host, monkeypatch, stub_pixbuf_loader):
        big = b'x' * (media_mod.MAX_IMAGE_BYTES + 1)
        monkeypatch.setattr(backend_transport, 'media_urlopen', lambda req, timeout=None: _FakeResp(big))
        assert host.fetch_avatar_pixbuf('owner') is None

    def test_fetch_error_returns_none(self, host, monkeypatch):
        def boom(req, timeout=None):
            raise OSError('offline')

        monkeypatch.setattr(backend_transport, 'media_urlopen', boom)
        assert host.fetch_avatar_pixbuf('owner') is None


class TestFetchScreenshot:
    def test_cached_screenshot_used(self, host, idle, monkeypatch, stub_pixbuf_loader):
        shot = os.path.join(host._cache_dir, 'screenshot_app.jpg')
        with open(shot, 'wb') as f:
            f.write(b'cached-jpg')

        pkg = _pkg(name='app')
        results = []
        host._fetch_screenshot_thread(pkg, lambda p, s: results.append((p, s)))
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[0] is pkg
        assert args[1] is stub_pixbuf_loader

    def test_download_saves_and_returns(self, host, idle, monkeypatch, stub_pixbuf_loader):
        data = b'\xff\xd8\xff\xe0' + b'2' * 500  # fake jpeg > 100 bytes
        monkeypatch.setattr(backend_transport, 'media_urlopen', _urlopen([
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
        monkeypatch.setattr(backend_transport, 'media_urlopen', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
        pkg = _pkg(name='app')
        results = []
        host._fetch_screenshot_thread(pkg, lambda p, s: results.append((p, s)))
        fn, args, _ = idle[-1]
        fn(*args)
        assert args[1] is None


# ─── stated-size cap ──────────────────────────────────────────────────────────

def _grey_png(width, height):
    """A valid 1-bit grey PNG. The pixels are all zero, so the file is small."""
    def chunk(kind, body):
        return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))

    row = bytes(1 + (width + 7) // 8)
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 1, 0, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(row * height, 9))
            + chunk(b'IEND', b''))


AT_CAP = (4096, 4096)
OVER_CAP = (4097, 4096)


@pytest.fixture(params=['glycin', 'header', 'size-prepared'])
def size_source(request, monkeypatch):
    """Run a test with each of the three ways to learn the stated size."""
    if request.param == 'glycin':
        if media_mod.Gly is None:
            pytest.skip('no Gly typelib on this system')
        return
    monkeypatch.setattr(media_mod, 'Gly', None)
    if request.param == 'size-prepared':
        if media_mod._PIXBUF_USES_GLYCIN:
            pytest.skip('GdkPixbuf decodes through glycin, which ignores set_size(0, 0)')
        monkeypatch.setattr(media_mod, '_header_size', lambda data: None)


@pytest.fixture
def real_decoder():
    """Skip where GdkPixbuf cannot decode at all.

    Under flatpak-builder --run, glycin cannot start its sandboxed loader
    (see test_bgra_dib_conversion in test_backend.py).
    """
    loader = GdkPixbuf.PixbufLoader()
    try:
        loader.write(_grey_png(8, 8))
        loader.close()
    except media_mod.GLib.GError as e:
        if 'glycin' not in str(e) and 'Loader process exited early' not in str(e):
            raise
        pytest.skip('glycin cannot start its loader here')


@pytest.mark.usefixtures('real_decoder', 'size_source')
class TestStatedSizeCap:
    """Real images through each decode site: at the cap, and one column over."""

    @pytest.fixture
    def serve(self, monkeypatch):
        def _serve(size):
            data = _grey_png(*size)
            monkeypatch.setattr(backend_transport, 'media_urlopen', lambda req, timeout=None: _FakeResp(data))
            return data
        return _serve

    @pytest.fixture
    def offline(self, monkeypatch):
        def refuse(req, timeout=None):
            raise OSError('offline')
        monkeypatch.setattr(backend_transport, 'media_urlopen', refuse)

    @staticmethod
    def _cache(host, name, size):
        path = os.path.join(host._cache_dir, name)
        with open(path, 'wb') as f:
            f.write(_grey_png(*size))

    @staticmethod
    def _screenshot(host, idle):
        host._fetch_screenshot_thread(_pkg(name='app'), None)
        return idle[-1][1][1]

    @pytest.mark.parametrize('size, loads', [(AT_CAP, True), (OVER_CAP, False)])
    def test_avatar(self, host, serve, size, loads):
        serve(size)
        assert (host.fetch_avatar_pixbuf('owner') is not None) is loads

    @pytest.mark.parametrize('size, loads', [(AT_CAP, True), (OVER_CAP, False)])
    def test_downloaded_icon(self, host, serve, size, loads):
        serve(size)
        pixbuf = host._fetch_icon(_pkg(name='app', icon_url='https://example.com/a.png'))
        assert (pixbuf is not None) is loads
        assert os.path.exists(os.path.join(host._cache_dir, 'icon_app.png')) is loads

    @pytest.mark.parametrize('size, loads', [(AT_CAP, True), (OVER_CAP, False)])
    def test_cached_icon(self, host, offline, size, loads):
        self._cache(host, 'icon_app.png', size)
        assert (host._fetch_icon(_pkg(name='app')) is not None) is loads

    @pytest.mark.parametrize('size, loads', [(AT_CAP, True), (OVER_CAP, False)])
    def test_downloaded_screenshot(self, host, idle, serve, size, loads):
        serve(size)
        assert (self._screenshot(host, idle) is not None) is loads
        assert os.path.exists(os.path.join(host._cache_dir, 'screenshot_app.jpg')) is loads

    @pytest.mark.parametrize('size, loads', [(AT_CAP, True), (OVER_CAP, False)])
    def test_cached_screenshot(self, host, idle, offline, size, loads):
        self._cache(host, 'screenshot_app.jpg', size)
        assert (self._screenshot(host, idle) is not None) is loads

    def test_cached_image_keeps_its_aspect_ratio(self, host, idle, offline):
        self._cache(host, 'icon_app.png', (200, 100))
        self._cache(host, 'screenshot_app.jpg', (400, 600))
        icon = host._fetch_icon(_pkg(name='app'))
        shot = self._screenshot(host, idle)
        assert (icon.get_width(), icon.get_height()) == (64, 32)
        assert (shot.get_width(), shot.get_height()) == (400, 600)


def _segment(marker, body):
    return bytes((0xFF, marker)) + struct.pack('>H', len(body) + 2) + body


def _jpeg(*segments):
    return b'\xff\xd8' + b''.join(segments) + _segment(0xDA, b'\0' * 10) + b'\xff\xd9'


def _sof(width, height, marker=0xC0):
    return _segment(marker, struct.pack('>BHHB', 8, height, width, 1) + b'\1\x11\0')


def _webp(kind, body):
    chunk = kind + struct.pack('<I', len(body)) + body
    return b'RIFF' + struct.pack('<I', len(chunk) + 4) + b'WEBP' + chunk


def _headers(width, height):
    """The start of an image in each format that _header_size() reads."""
    return {
        'png': _grey_png(width, height),
        'gif': b'GIF89a' + struct.pack('<HH', width, height) + b'\0' * 3,
        'jpeg': _jpeg(_segment(0xE0, b'JFIF\0'), _sof(width, height)),
        'jpeg-progressive': _jpeg(_segment(0xC4, b'\0' * 17), _sof(width, height, 0xC2)),
        'webp-lossy': _webp(b'VP8 ', b'\0\0\0\x9d\x01\x2a' + struct.pack('<HH', width, height)),
        'webp-lossless': _webp(b'VP8L', b'\x2f' + struct.pack('<I', width - 1 | height - 1 << 14)),
        'webp-extended': _webp(b'VP8X', b'\0' * 4 + (width - 1).to_bytes(3, 'little')
                               + (height - 1).to_bytes(3, 'little')),
    }


UNKNOWN_SIZE = {
    'svg': b'<svg xmlns="http://www.w3.org/2000/svg" width="40000" height="40000"/>',
    'png-without-ihdr': _grey_png(8, 8).replace(b'IHDR', b'IDAT'),
    'png-cut-short': _grey_png(8, 8)[:18],
    'jpeg-without-size': _jpeg(),
    'jpeg-size-after-stray-bytes': _jpeg(_sof(8, 8), b'\0\0', _sof(*OVER_CAP)),
    'jpeg-size-after-bare-marker': _jpeg(_sof(8, 8), b'\xff\x01', _sof(*OVER_CAP)),
    'webp-unknown-chunk': _webp(b'JUNK', b'\0' * 20),
}


class TestHeaderSize:
    """_header_size() reads the size without a decoder."""

    @pytest.mark.parametrize('kind', list(_headers(1, 1)))
    @pytest.mark.parametrize('size', [(1, 1), (300, 200), OVER_CAP])
    def test_reads_the_size(self, kind, size):
        assert media_mod._header_size(_headers(*size)[kind]) == size

    def test_jpeg_with_two_sizes_counts_the_larger(self):
        assert media_mod._header_size(_jpeg(_sof(*OVER_CAP), _sof(8, 8))) == OVER_CAP
        assert media_mod._header_size(_jpeg(_sof(8, 8), _sof(*OVER_CAP))) == OVER_CAP

    @pytest.mark.parametrize('data', UNKNOWN_SIZE.values(), ids=UNKNOWN_SIZE.keys())
    def test_unknown(self, data):
        assert media_mod._header_size(data) is None


class TestRefusedBeforeDecode:
    """The refusal comes before the pixels are decoded, not after."""

    @pytest.fixture
    def no_loader(self, monkeypatch):
        def refuse():
            raise AssertionError('the pixbuf loader must not run')
        monkeypatch.setattr(GdkPixbuf, 'PixbufLoader', refuse)

    @pytest.fixture(params=['no typelib', 'glycin fails'])
    def no_glycin_size(self, request, monkeypatch):
        """GdkPixbuf decodes through glycin, but glycin gives no size."""
        def fail(data):
            raise media_mod.GLib.GError('glycin cannot run')

        gly = None
        if request.param == 'glycin fails':
            gly = SimpleNamespace(Loader=SimpleNamespace(new_for_bytes=fail))
        monkeypatch.setattr(media_mod, 'Gly', gly)
        monkeypatch.setattr(media_mod, '_PIXBUF_USES_GLYCIN', True, raising=False)

    def test_glycin_refuses_before_the_loader_sees_data(self, real_decoder, no_loader):
        if media_mod.Gly is None:
            pytest.skip('no Gly typelib on this system')
        with pytest.raises(media_mod.ImageTooLargeError):
            media_mod._decode_image(_grey_png(*OVER_CAP))

    @pytest.mark.parametrize('kind', list(_headers(1, 1)))
    def test_header_refuses_without_glycin(self, no_glycin_size, no_loader, kind):
        with pytest.raises(media_mod.ImageTooLargeError):
            media_mod._decode_image(_headers(*OVER_CAP)[kind])

    @pytest.mark.parametrize('data', UNKNOWN_SIZE.values(), ids=UNKNOWN_SIZE.keys())
    def test_unknown_size_never_reaches_a_glycin_decode(self, no_glycin_size, no_loader, data):
        with pytest.raises(ValueError, match='size of the image is not known'):
            media_mod._decode_image(data)

    def test_size_prepared_stops_the_loader(self, monkeypatch):
        sizes = []

        class Loader:
            def connect(self, signal, handler):
                assert signal == 'size-prepared'
                self.handler = handler

            def set_size(self, width, height):
                sizes.append((width, height))

            def write(self, data):
                self.handler(self, *OVER_CAP)
                raise media_mod.GLib.GError('zero size')

        monkeypatch.setattr(media_mod, 'Gly', None)
        monkeypatch.setattr(media_mod, '_PIXBUF_USES_GLYCIN', False)
        monkeypatch.setattr(GdkPixbuf, 'PixbufLoader', Loader)
        with pytest.raises(media_mod.ImageTooLargeError):
            media_mod._decode_image(b'data')
        assert sizes == [(0, 0)]

    def test_a_glycin_backed_gdkpixbuf_is_recognised(self):
        """GdkPixbuf's own PNG loader reports the size during write().

        A glycin-backed one does nothing until close(). The image is over 4 KiB,
        because GdkPixbuf holds back that much to find the format.
        """
        row = b'\0' * 65
        png = _grey_png(512, 64)
        start = png.index(b'IDAT') - 4
        body = zlib.compress(row * 64, 0)
        idat = b'IDAT' + body
        png = (png[:start] + struct.pack('>I', len(body)) + idat
               + struct.pack('>I', zlib.crc32(idat)) + _grey_png(8, 8)[-12:])
        assert len(png) > 4096
        prepared = []
        loader = GdkPixbuf.PixbufLoader()
        loader.connect('size-prepared', lambda *a: prepared.append(a))
        loader.write(png)
        reported_in_write = bool(prepared)
        try:
            loader.close()
        except media_mod.GLib.GError:
            pass  # glycin cannot start its loader under flatpak-builder --run
        assert media_mod._PIXBUF_USES_GLYCIN is not reported_in_write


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

        monkeypatch.setattr(backend_transport._MEDIA_OPENER, 'open', fake_open)
        with pytest.raises(ValueError):
            backend_transport.media_urlopen(Request('http://127.0.0.1/secret'))
        assert called == []  # never reached the network

    def test_allows_safe_and_connects(self, monkeypatch):
        called = []

        def fake_open(req, timeout=None):
            called.append(req.full_url)
            return _FakeResp(b'x' * 300)

        monkeypatch.setattr(backend_transport._MEDIA_OPENER, 'open', fake_open)
        backend_transport.media_urlopen(Request('https://raw.githubusercontent.com/o/r/HEAD/x.png'))
        assert called == ['https://raw.githubusercontent.com/o/r/HEAD/x.png']

    def test_pins_resolved_ip_on_request(self, monkeypatch):
        monkeypatch.setattr(us.socket, 'getaddrinfo',
            lambda host, port, proto: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP,
                                         '', ('93.184.216.34', 0))])
        captured_req = []

        def fake_open(req, timeout=None):
            captured_req.append(req)
            return _FakeResp(b'x' * 300)

        monkeypatch.setattr(backend_transport._MEDIA_OPENER, 'open', fake_open)
        backend_transport.media_urlopen('https://public.example/a.png')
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
        """media_urlopen goes through PinnedHTTPSHandler.https_open and the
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
            backend_transport.media_urlopen('https://rebinding.example/icon.png', timeout=5)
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
                backend_transport._MEDIA_OPENER.open(req, timeout=5)
        finally:
            httpd.shutdown()
            t.join(timeout=5)


# ─── Dotted repository names ─────────────────────────────────────────────────

@pytest.mark.parametrize("fetch", [
    lambda host, pkg: host._fetch_readme_thread(pkg, lambda p, t: None),
    lambda host, pkg: host._fetch_readme_images(pkg),
], ids=["readme", "readme_images"])
def test_readme_fetch_keeps_dot_in_repo_name(host, idle, monkeypatch, fetch):
    urls = []

    def opener(req, timeout=None):
        urls.append(req.full_url)
        return _FakeResp(b'# readme')

    monkeypatch.setattr(backend_transport, 'media_urlopen', opener)
    fetch(host, _pkg(source_url='https://github.com/vercel/next.js'))
    assert urls
    assert all('/vercel/next.js/' in url for url in urls)
