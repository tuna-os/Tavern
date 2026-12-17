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


# ─── icon fetch ───────────────────────────────────────────────────────────────

class TestFetchIcon:
    def _png_bytes(self):
        # Minimal valid-enough payload (>200 bytes) — content matters only for
        # length checks and pixbuf loader, which is stubbed.
        return b'\x89PNG\r\n\x1a\n' + b'0' * 300

    def test_cached_icon_used(self, host, monkeypatch):
        icon_path = os.path.join(host._cache_dir, 'icon_ripgrep.png')
        with open(icon_path, 'wb') as f:
            f.write(b'cached')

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
        png = b'\x89PNG\r\n\x1a\n' + b'1' * 300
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
            return _FakeResp(b'\x89PNG\r\n\x1a\n' + b'0' * 300)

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
            f.write(b'cached-jpg')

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
        data = b'\xff\xd8\xff\xe0' + b'2' * 500  # fake jpeg > 100 bytes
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


class TestPixelCap:
    """The byte cap does not bound a decode: a small file can state any size.

    These tests use the real loader. AT_CAP states exactly MAX_IMAGE_PIXELS
    and OVER_CAP states one column more. Each file is under 20 KiB.
    """

    AT_CAP = (4096, 4096)
    OVER_CAP = (4097, 4096)

    def _no_network(self, monkeypatch):
        def refuse(*args, **kwargs):
            raise OSError('no network')

        monkeypatch.setattr(media_mod, 'urlopen', refuse)

    def test_sizes_sit_on_the_cap(self):
        assert self.AT_CAP[0] * self.AT_CAP[1] == media_mod.MAX_IMAGE_PIXELS
        assert self.OVER_CAP[0] * self.OVER_CAP[1] > media_mod.MAX_IMAGE_PIXELS
        assert len(_png(*self.OVER_CAP)) < 20 * 1024

    def test_image_at_the_cap_decodes(self):
        pixbuf = media_mod._decode_capped(_png(*self.AT_CAP))
        assert (pixbuf.get_width(), pixbuf.get_height()) == self.AT_CAP

    def test_image_over_the_cap_is_refused(self):
        with pytest.raises(MemoryError):
            media_mod._decode_capped(_png(*self.OVER_CAP))

    def test_damaged_image_still_raises_the_loader_error(self):
        with pytest.raises(GLib.Error):
            media_mod._decode_capped(_png(8, 8)[:40])

    def test_icon_over_the_cap_is_not_used_and_not_cached(self, host, monkeypatch):
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('icons.example.com', _FakeResp(_png(*self.OVER_CAP))),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/app.png')
        assert host._fetch_icon(pkg) is None
        assert not os.path.exists(os.path.join(host._cache_dir, 'icon_app.png'))

    def test_icon_at_the_cap_is_used_and_cached(self, host, monkeypatch):
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('icons.example.com', _FakeResp(_png(*self.AT_CAP))),
        ]))
        pkg = _pkg(name='app', icon_url='https://icons.example.com/app.png')
        pixbuf = host._fetch_icon(pkg)
        assert (pixbuf.get_width(), pixbuf.get_height()) == (64, 64)
        assert os.path.exists(os.path.join(host._cache_dir, 'icon_app.png'))

    def test_cached_icon_over_the_cap_is_not_decoded(self, host, monkeypatch):
        with open(os.path.join(host._cache_dir, 'icon_app.png'), 'wb') as f:
            f.write(_png(*self.OVER_CAP))
        decoded = []
        real = GdkPixbuf.Pixbuf.new_from_file_at_scale

        def record(path, width, height, keep_aspect):
            decoded.append(path)
            return real(path, width, height, keep_aspect)

        monkeypatch.setattr(GdkPixbuf.Pixbuf, 'new_from_file_at_scale', staticmethod(record))
        self._no_network(monkeypatch)
        assert host._fetch_icon(_pkg(name='app')) is None
        assert decoded == []

    def test_cached_icon_at_the_cap_is_used(self, host, monkeypatch):
        with open(os.path.join(host._cache_dir, 'icon_app.png'), 'wb') as f:
            f.write(_png(*self.AT_CAP))
        self._no_network(monkeypatch)
        pixbuf = host._fetch_icon(_pkg(name='app'))
        assert (pixbuf.get_width(), pixbuf.get_height()) == (64, 64)

    def test_screenshot_over_the_cap_is_not_shown_and_not_cached(self, host, idle, monkeypatch):
        monkeypatch.setattr(media_mod, 'urlopen', _urlopen([
            ('tavern-metadata', _FakeResp(_png(*self.OVER_CAP))),
        ]))
        pkg = _pkg(name='app')
        host._fetch_screenshot_thread(pkg, lambda p, s: None)
        _fn, args, _kw = idle[-1]
        assert args[0] is pkg
        assert args[1] is None
        assert not os.path.exists(os.path.join(host._cache_dir, 'screenshot_app.jpg'))

    def test_cached_screenshot_over_the_cap_is_not_decoded(self, host, idle, monkeypatch):
        with open(os.path.join(host._cache_dir, 'screenshot_app.jpg'), 'wb') as f:
            f.write(_png(*self.OVER_CAP))
        self._no_network(monkeypatch)
        pkg = _pkg(name='app')
        host._fetch_screenshot_thread(pkg, lambda p, s: None)
        _fn, args, _kw = idle[-1]
        assert args[1] is None

    def test_avatar_over_the_cap_is_refused(self, host, monkeypatch):
        monkeypatch.setattr(media_mod, 'urlopen',
                            lambda req, timeout=None: _FakeResp(_png(*self.OVER_CAP)))
        assert host.fetch_avatar_pixbuf('owner') is None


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
