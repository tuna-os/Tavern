# media.py - Icon, screenshot, and README fetching (mixin for BrewBackend)
# SPDX-License-Identifier: GPL-3.0-or-later

import os
import re
import struct
import threading
from urllib.request import Request

import gi
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import GLib, GdkPixbuf

from .backend_icons import ico_to_png as _ico_to_png
from .cache_policy import cache_manager_for
from .url_security import assert_safe_media_url, build_safe_opener
from .logging_util import get_logger

_log = get_logger('media')

# Media payloads are attacker-influenced (they come from URLs listed in
# READMEs of arbitrary third-party taps/packages). Cap the download so a
# malicious README pointing at a multi-GB image is a failed fetch, not an
# OOM / decompression-bomb on the caller's machine.
MAX_IMAGE_BYTES = 8 * 1024 * 1024  # 8 MiB — plenty for any real icon/screenshot

# The byte cap does not bound what a decode costs: a PNG of a few kilobytes
# can state any width and height, and a decoder allocates every pixel before
# Tavern scales the image down. Refuse an image that states more pixels than
# this before a decoder gets its bytes. 16 megapixels is above a 5K screenshot
# (5120 x 2880) and is at most 64 MiB decoded.
MAX_IMAGE_PIXELS = 16 * 1024 * 1024

# Package names flow into cache filenames. They can come from a malicious
# tap's formula/cask .rb (``cask "../../../../foo"``) or a crafted Brewfile,
# so restrict to a safe charset instead of interpolating verbatim.
_CACHE_SAFE = re.compile(r'[^A-Za-z0-9._-]+')


def _cache_slug(name):
    """Fold an untrusted package name into a safe single path component."""
    slug = _CACHE_SAFE.sub('_', name or '').strip('._')
    # Consecutive dots would read as ``..`` to path parsers; collapse them so
    # no traversal component survives (single dots stay — legitimate in names).
    slug = re.sub(r'\.{2,}', '_', slug).strip('._')
    return slug or 'unnamed'


# The three functions below read text that a stranger wrote: a README, or the
# home page of a package. Each reads the text once. A pattern such as
# ``![.*?](...)`` or ``<img [^>]*src=`` searches the rest of the text again
# from each start that does not complete, and the time grows with the square
# or the cube of the size. tests/test_parse_cost.py holds the time budget,
# and compares the two image functions with the patterns that they replace.
_IMG_OPEN = re.compile(r'<img\s', re.IGNORECASE)
_SRC_NAME = re.compile(r'src=', re.IGNORECASE)
_QUOTED_VALUE = re.compile(r"""["']([^"']+)["']""")
_LINK_OPEN = re.compile(r'<link\s', re.IGNORECASE)
_LINK_ATTR = re.compile(r"""(rel|href)=["']([^"']*)["']""", re.IGNORECASE)


def _markdown_image_targets(text):
    """Return the target of each Markdown image, ``![alt](target)``.

    The alt text stays on one line. The target is not empty and ends at the
    first ``)``.
    """
    targets = []
    size = len(text)
    line_end = -1
    pos = 0
    while True:
        start = text.find('![', pos)
        if start < 0:
            break
        if start > line_end:
            line_end = text.find('\n', start)
            if line_end < 0:
                line_end = size
        close = -1
        separator = text.find('](', start + 2, line_end)
        while separator >= 0:
            close = text.find(')', separator + 2)
            if close < 0:
                # No ")" is left, so no later image can end.
                return targets
            if close > separator + 2:
                break
            # An empty target does not count; the alt text reaches on.
            close = -1
            separator = text.find('](', separator + 2, line_end)
        if close < 0:
            # A later "![" on this line has the same separators or fewer.
            pos = line_end
            continue
        targets.append(text[separator + 2:close])
        pos = close + 1
    return targets


def _html_image_sources(text):
    """Return the ``src`` value of each HTML ``<img>`` tag.

    A tag ends at the first ``>``. The last ``src=`` in the tag that has a
    quoted value counts.
    """
    sources = []
    size = len(text)
    pos = 0
    while True:
        tag = _IMG_OPEN.search(text, pos)
        if tag is None:
            break
        tag_end = text.find('>', tag.end())
        if tag_end < 0:
            tag_end = size
        value = None
        for name in _SRC_NAME.finditer(text, tag.end(), tag_end):
            value = _QUOTED_VALUE.match(text, name.end()) or value
        if value is None:
            # A later "<img" before this ">" has the same names or fewer.
            pos = tag_end
            continue
        sources.append(value.group(1))
        pos = value.end()
    return sources


def _icon_links(html):
    """Return ``(rel, href)`` for each ``<link>`` tag that has both, quoted.

    A tag ends at the first ``>``. When a name occurs twice, the last one counts.
    """
    links = []
    size = len(html)
    pos = 0
    while True:
        tag = _LINK_OPEN.search(html, pos)
        if tag is None:
            break
        tag_end = html.find('>', tag.end())
        if tag_end < 0:
            tag_end = size
        values = {}
        for attribute in _LINK_ATTR.finditer(html, tag.end(), tag_end):
            values[attribute.group(1).lower()] = attribute.group(2)
        if 'rel' in values and values.get('href'):
            links.append((values['rel'], values['href']))
        pos = tag_end
    return links


def _read_capped(resp):
    """Read a response body up to MAX_IMAGE_BYTES; longer reads are discarded.

    A single bounded read keeps this correct for any file-like response:
    real urllib HTTPResponse.read(n) returns at most n bytes and honours the
    cap, and test doublets that return ``data[:n]`` terminate instead of
    looping.
    """
    data = resp.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise MemoryError('image exceeds size cap')
    return bytes(data)


# Tavern reads the size that an image states from the header bytes and does
# not ask GdkPixbuf for it, because GdkPixbuf cannot always stop a decode. The
# GNOME runtime of the Flatpak has a GdkPixbuf that decodes through glycin
# (gdk-pixbuf 2.44, io-glycin-utils.c). There, a loader that gets the size
# 0 x 0 from its size-prepared signal decodes the full image, and
# Pixbuf.get_file_info() does a full decode to find the size. Thus only the
# formats below get to a decoder. Other formats (TIFF, BMP, AVIF and so on)
# are refused: Tavern cannot read their size, and each of them can state a
# large size in a small file.
_PNG_MAGIC = b'\x89PNG\r\n\x1a\n'

# SOF0 to SOF15 hold the frame size. DHT (C4), JPG (C8) and DAC (CC) share
# the range and are not frame headers.
_JPEG_SOF = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}

# In the compressed data of a JPEG scan, FF is followed by 00 or by a restart
# marker (D0 to D7). FF followed by a different byte starts the next segment.
# A decoder also uses this rule to go past bytes that are not in a segment.
_JPEG_NEXT_SEGMENT = re.compile(rb'\xff[^\x00\xd0-\xd7\xff]')

# SVG has no fixed header. These are the ways an SVG document can start,
# after an optional byte order mark and white space.
_SVG_START = re.compile(rb'(?:\xef\xbb\xbf)?\s*<(?:\?xml\s|svg[\s/>]|!--|!DOCTYPE\s)')


def _png_sizes(data):
    # The signature, then the IHDR chunk: length, name, width, height.
    if len(data) < 24 or data[12:16] != b'IHDR':
        return []
    return [struct.unpack_from('>II', data, 16)]


def _jpeg_sizes(data):
    # A JPEG is a list of segments. Read every frame header up to the end
    # of the image, not only the first one.
    sizes = []
    pos, end = 2, len(data)
    while True:
        # This also goes past the compressed data that follows a start of
        # scan (DA) segment, and past fill bytes.
        found = _JPEG_NEXT_SEGMENT.search(data, pos)
        if found is None or found.start() + 4 > end:
            break
        pos = found.start()
        marker = data[pos + 1]
        if marker == 0xD9:  # End of image.
            break
        if marker in (0x01, 0xD8):  # No length.
            pos += 2
            continue
        length = struct.unpack_from('>H', data, pos + 2)[0]
        if length < 2:
            return []
        if marker in _JPEG_SOF:
            if length < 7 or pos + 9 > end:
                return []
            height, width = struct.unpack_from('>HH', data, pos + 5)
            sizes.append((width, height))
        pos += 2 + length
    return sizes


def _gif_sizes(data):
    # The screen size, then the size of each frame. A frame states its own
    # size, and that size can be larger than the screen.
    end = len(data)
    if end < 13:
        return []
    sizes = [struct.unpack_from('<HH', data, 6)]

    def colour_table(flags):
        return 3 << ((flags & 7) + 1) if flags & 0x80 else 0

    pos = 13 + colour_table(data[10])
    while pos < end:
        block = data[pos]
        if block == 0x3B:  # Trailer.
            break
        if block == 0x21:  # Extension: a label, then sub-blocks.
            pos += 2
        elif block == 0x2C:  # Frame: a descriptor, then sub-blocks.
            if pos + 10 > end:
                break
            sizes.append(struct.unpack_from('<HH', data, pos + 5))
            pos += 10 + colour_table(data[pos + 9]) + 1
        else:
            return []
        while pos < end and data[pos]:
            pos += 1 + data[pos]
        pos += 1
    return sizes


def _webp_sizes(data):
    # A WebP is a list of chunks. VP8X states the canvas, ANMF states an
    # animation frame, and each VP8 or VP8L bitstream states its own size.
    sizes = []
    pos, end = 12, len(data)

    def uint24(at):
        return data[at] | data[at + 1] << 8 | data[at + 2] << 16

    while pos + 8 <= end:
        name = data[pos:pos + 4]
        length = struct.unpack_from('<I', data, pos + 4)[0]
        body = pos + 8
        pos = body + length + (length & 1)
        if name == b'VP8X':
            if body + 10 > end:
                return []
            sizes.append((uint24(body + 4) + 1, uint24(body + 7) + 1))
        elif name == b'ANMF':
            if body + 16 > end:
                return []
            sizes.append((uint24(body + 6) + 1, uint24(body + 9) + 1))
            pos = body + 16  # The frame's own chunks come next. Read them too.
        elif name == b'VP8 ':
            # A key frame: 3 bytes of frame tag, the start code, then the size.
            if body + 10 > end or data[body] & 1 or data[body + 3:body + 6] != b'\x9d\x01\x2a':
                return []
            width, height = struct.unpack_from('<HH', data, body + 6)
            sizes.append((width & 0x3FFF, height & 0x3FFF))
        elif name == b'VP8L':
            if body + 5 > end or data[body] != 0x2F:
                return []
            bits = struct.unpack_from('<I', data, body + 1)[0]
            sizes.append(((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1))
    return sizes


def _stated_sizes(data):
    """Return each (width, height) that the image header states.

    Return None for a format that Tavern does not read. Return an empty list
    for a known format with a header that does not state a size.
    """
    if data.startswith(_PNG_MAGIC):
        return _png_sizes(data)
    if data.startswith(b'\xff\xd8'):
        return _jpeg_sizes(data)
    if data.startswith((b'GIF87a', b'GIF89a')):
        return _gif_sizes(data)
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return _webp_sizes(data)
    return None


def _check_stated_size(data):
    """Refuse image bytes that must not get to a decoder.

    Raise MemoryError if the header states more than MAX_IMAGE_PIXELS. Raise
    ValueError if Tavern cannot read a size from the bytes. Return True for
    an SVG document and False for a raster image. An SVG states its size in
    text that Tavern does not parse: the caller must bound the size that the
    decoder draws.
    """
    sizes = _stated_sizes(data)
    if sizes is None:
        if _SVG_START.match(data, 0, 1024):
            return True
        raise ValueError('not an image format with a size that Tavern can read')
    if not sizes:
        raise ValueError('image header does not state a size')
    for width, height in sizes:
        if width < 1 or height < 1:
            raise ValueError('image header states an empty size')
        if width * height > MAX_IMAGE_PIXELS:
            raise MemoryError('image exceeds pixel cap')
    return False


def _decode_capped(data):
    """Decode image bytes into a pixbuf; refuse more than MAX_IMAGE_PIXELS.

    _check_stated_size() refuses a raster image before a loader exists. The
    size-prepared signal is the check for an SVG, and a second check for a
    raster image. Each SVG loader draws at the size it is given, so an SVG
    over the cap is drawn as one pixel and then refused. For a raster image,
    0 x 0 makes a classic loader stop with an error. A glycin loader does not
    stop, but the image is refused after the load.
    """
    is_svg = _check_stated_size(data)
    too_large = []
    wrong_format = []

    def on_size_prepared(loader, width, height):
        fmt = loader.get_format()
        loads_svg = fmt is not None and fmt.get_name() == 'svg'
        if loads_svg != is_svg:
            # The loader does not agree with Tavern about the format. The
            # size that Tavern read is thus not the size that is decoded.
            wrong_format.append(fmt.get_name() if fmt is not None else None)
            loader.set_size(0, 0)
        elif width * height > MAX_IMAGE_PIXELS:
            too_large.append((width, height))
            if is_svg:
                loader.set_size(1, 1)
            else:
                loader.set_size(0, 0)

    loader = GdkPixbuf.PixbufLoader()
    loader.connect('size-prepared', on_size_prepared)
    try:
        loader.write(data)
        loader.close()
    except GLib.Error:
        if not too_large and not wrong_format:
            raise
    if too_large:
        raise MemoryError('image exceeds pixel cap')
    if wrong_format:
        raise ValueError('image decoder does not agree about the format')
    return loader.get_pixbuf()


def _load_cached_scaled(path, width, height):
    """Load a cached image at a bounded size; refuse more than MAX_IMAGE_PIXELS.

    A cache file can be older than the pixel cap, so it gets the same check.
    An SVG is drawn at the bounded size, not at the size it states.
    """
    with open(path, 'rb') as f:
        data = f.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise MemoryError('cached image exceeds byte cap')
    _check_stated_size(data)
    return GdkPixbuf.Pixbuf.new_from_file_at_scale(path, width, height, True)


# Media fetches go through this redirect-aware opener (see
# url_security.build_safe_opener): it re-validates every 3xx target, so a
# public HTTPS site cannot hand the client off to http://127.0.0.1 or an
# RFC1918 range. Built once at import — urllib openers are thread-safe.
_MEDIA_OPENER = build_safe_opener()


def urlopen(req, timeout=None):
    """Validate the request URL against the SSRF policy, then fetch it.

    The URL is rejected before any connection when it is not https, carries
    userinfo, uses a non-default port, or resolves to a loopback / private /
    link-local / multicast / reserved address. The approved resolved IP is
    bound to the socket connection, and redirects are re-validated by
    _MEDIA_OPENER, so a public HTTPS site cannot rebind DNS or 3xx-drop to a
    local address.
    Fetch callers wrap this in try/except and skip the failed source, so an
    unsafe metadata URL is simply never fetched.
    """
    url = req.full_url if hasattr(req, 'full_url') else str(req)
    pinned_ip = assert_safe_media_url(url)
    if isinstance(req, str):
        req = Request(req)
    if hasattr(req, '_pinned_ip') or isinstance(req, Request):
        req._pinned_ip = pinned_ip
    return _MEDIA_OPENER.open(req, timeout=timeout)

class MediaMixin:
    """Network media fetching mixed into BrewBackend."""

    def fetch_avatar_pixbuf(self, github_user, size=48):
        """Fetch a GitHub user or org avatar as a square GdkPixbuf, or None.

        The tap page calls this from a worker thread. The request uses the
        media transport, so it gets the same URL policy and size cap as the
        other media fetches.
        """
        url = f'https://github.com/{github_user}.png?size={size * 2}'
        try:
            req = Request(url, headers={'User-Agent': 'Tavern/0.1'})
            with urlopen(req, timeout=8) as resp:
                data = _read_capped(resp)
            pb = _decode_capped(data)
            if pb:
                return pb.scale_simple(size, size, GdkPixbuf.InterpType.BILINEAR)
        except Exception as e:
            _log.debug('Avatar fetch failed for %s: %s', github_user, e)
        return None

    def fetch_icon_async(self, package, callback):
        """Fetch an icon for the package on a bounded worker pool.

        Concurrent requests for the same package are coalesced: only one
        network fetch runs, and every registered callback receives the result.
        """
        with self._icon_lock:
            waiters = self._icon_inflight.get(package.name)
            if waiters is not None:
                waiters.append((package, callback))
                return
            self._icon_inflight[package.name] = [(package, callback)]
        self._icon_executor.submit(self._fetch_icon_job, package)

    def _fetch_icon_job(self, package):
        try:
            pixbuf = self._fetch_icon(package)
        except Exception as e:
            _log.debug('Icon fetch failed for %s: %s', package.name, e)
            pixbuf = None
        with self._icon_lock:
            waiters = self._icon_inflight.pop(package.name, [])
        for pkg, cb in waiters:
            GLib.idle_add(cb, pkg, pixbuf)

    def _fetch_icon(self, package):
        """Try multiple icon sources for a package. Returns a pixbuf or None."""
        _log.debug('Fetching icon for %s', package.name)
        icon_path = os.path.join(self._cache_dir, f'icon_{_cache_slug(package.name)}.png')

        if os.path.exists(icon_path):
            try:
                pixbuf = _load_cached_scaled(icon_path, 64, 64)
                _log.debug('Loaded cached icon for %s: %dx%d', package.name, pixbuf.get_width(), pixbuf.get_height())
                return pixbuf
            except Exception as e:
                _log.debug('Failed to load cached icon for %s: %s', package.name, e)

        icon_urls = []

        # 0. Explicit icon URL (used by flatpak appstream metadata)
        if getattr(package, 'icon_url', None):
            icon_urls.append(package.icon_url)

        is_github_repo = False
        github_owner = None
        
        # Check if homepage implies a GitHub repo
        if package.homepage and 'github.com' in package.homepage:
            import re
            m = re.search(r'github\.com/([^/\s"\']+)/([^/\s"\'#?.]+)', package.homepage)
            if m:
                is_github_repo = True
                github_owner = m.group(1)

        # 1. First image from source repo README (good for projects with logo images)
        # Prioritize images containing keywords like 'logo' or 'brand'
        readme_images = self._fetch_readme_images(package)
        if readme_images:
            logo_images = [img for img in readme_images if any(kw in img.lower() for kw in ('logo', 'brand'))]
            if logo_images:
                icon_urls.extend(logo_images)
            # Add at most one non-logo image as a fallback to avoid excessive slow network requests
            non_logo_images = [img for img in readme_images if img not in logo_images]
            if non_logo_images:
                icon_urls.append(non_logo_images[0])
            
        # 2. GitHub org/user avatar (if it's a GitHub repo)
        if is_github_repo and github_owner:
            icon_urls.append(f'https://github.com/{github_owner}.png?size=128')

        # 3. Scrape the homepage HTML for the best available favicon
        if package.homepage and not is_github_repo:
            domain = package.homepage.replace('https://', '').replace('http://', '').split('/')[0]
            if not domain.endswith('gitlab.com'):
                favicon_url = self._find_favicon_url(package.homepage)
                if favicon_url:
                    icon_urls.append(favicon_url)

        # 4. Google S2 favicon service
        if package.homepage and not is_github_repo:
            domain = package.homepage.replace('https://', '').replace('http://', '').split('/')[0]
            icon_urls.append(f'https://www.google.com/s2/favicons?domain={domain}&sz=128')

        # 5. DuckDuckGo favicon service
        if package.homepage and not is_github_repo:
            domain = package.homepage.replace('https://', '').replace('http://', '').split('/')[0]
            icon_urls.append(f'https://icons.duckduckgo.com/ip3/{domain}.ico')

        for url in icon_urls:
            try:
                req = Request(url, headers={'User-Agent': 'Mozilla/5.0 Tavern/0.1'})
                with urlopen(req, timeout=10) as resp:
                    data = _read_capped(resp)
                    if len(data) < 200:  # Filter out 1x1 pixel / blank responses
                        continue

                    # ICO files need conversion — GdkPixbuf may not support them
                    if (data.startswith(b'\x00\x00\x01\x00')
                            or url.lower().endswith('.ico')
                            or resp.headers.get('Content-Type', '').startswith('image/x-icon')
                            or resp.headers.get('Content-Type', '').startswith('image/vnd.microsoft.icon')):
                        converted = _ico_to_png(data)
                        if converted:
                            data = converted
                        else:
                            continue  # Unusable ICO — skip to next source

                    pixbuf = _decode_capped(data)
                    if pixbuf:
                        pixbuf = pixbuf.scale_simple(64, 64, GdkPixbuf.InterpType.BILINEAR)
                        cache_manager_for(self).atomic_write_bytes(icon_path, data)
                        _log.debug('Downloaded and loaded icon for %s from %s: %dx%d', package.name, url, pixbuf.get_width(), pixbuf.get_height())
                        return pixbuf
            except Exception as e:
                _log.debug('Icon source %s failed for %s: %s', url, package.name, e)
                continue

        _log.debug('No icon found for %s', package.name)
        return None

    def _find_favicon_url(self, homepage):
        """
        Fetch the homepage HTML and return the best favicon URL found, or None.

        Priority order:
          1. apple-touch-icon (usually 180×180 PNG — best quality)
          2. icon with PNG/ICO type
          3. shortcut icon
          4. /favicon.png directly
          5. /favicon.ico directly
        """
        try:
            req = Request(homepage, headers={'User-Agent': 'Mozilla/5.0 Tavern/0.1'})
            with urlopen(req, timeout=8) as resp:
                # Only read the <head> — stop after 32 KB to avoid downloading full pages
                chunk = resp.read(32768).decode('utf-8', errors='replace')
        except Exception:
            return None

        # Parse origin from the URL for resolving relative paths
        from urllib.parse import urljoin

        # Collect all <link> icon tags
        candidates = []
        for rel, href in _icon_links(chunk):
            rel = rel.lower()
            if not href or href.startswith('data:'):
                continue
            url = urljoin(homepage, href)
            if 'apple-touch-icon' in rel:
                candidates.append((0, url))  # Highest priority
            elif 'icon' in rel and href.lower().endswith('.png'):
                candidates.append((1, url))
            elif 'icon' in rel and href.lower().endswith('.ico'):
                candidates.append((2, url))
            elif 'icon' in rel:
                candidates.append((3, url))

        if candidates:
            candidates.sort(key=lambda x: x[0])
            return candidates[0][1]

        # Fall back to root-relative well-known paths
        from urllib.parse import urlparse
        parsed = urlparse(homepage)
        base = f'{parsed.scheme}://{parsed.netloc}'
        for path in ('/favicon.png', '/favicon.ico'):
            url = base + path
            try:
                req = Request(url, headers={'User-Agent': 'Tavern/0.1'})
                with urlopen(req, timeout=5) as resp:
                    if resp.status == 200 and int(resp.headers.get('Content-Length', '9999')) > 200:
                        return url
            except Exception:
                continue

        return None



    def fetch_screenshot_async(self, package, callback):
        """Try to fetch a screenshot for the package."""
        thread = threading.Thread(
            target=self._fetch_screenshot_thread,
            args=(package, callback),
            daemon=True,
        )
        thread.start()

    def fetch_readme_async(self, package, callback):
        """Fetch the README text for a package from its GitHub source repo."""
        thread = threading.Thread(
            target=self._fetch_readme_thread,
            args=(package, callback),
            daemon=True,
        )
        thread.start()

    def _fetch_readme_thread(self, package, callback):
        import re
        GH_RE = re.compile(r'github\.com/([^/\s"\']+)/([^/\s"\'#?.]+)')

        owner, repo = None, None
        for candidate in (getattr(package, 'source_url', ''), package.homepage or ''):
            if not candidate:
                continue
            m = GH_RE.search(candidate)
            if m:
                o, r = m.group(1), m.group(2).removesuffix('.git')
                if o.lower() not in ('releases', 'downloads', 'mirrors', 'raw', 'orgs', 'users'):
                    owner, repo = o, r
                    break

        if not owner:
            GLib.idle_add(callback, package, None)
            return

        text = None
        for readme_name in ('README.md', 'readme.md', 'Readme.md', 'README.rst', 'README'):
            raw_url = f'https://raw.githubusercontent.com/{owner}/{repo}/HEAD/{readme_name}'
            try:
                req = Request(raw_url, headers={'User-Agent': 'Tavern/0.1'})
                with urlopen(req, timeout=15) as resp:
                    # Cap README size — a malicious repo can serve a
                    # multi-GB README to burn memory while parsing.
                    text = _read_capped(resp).decode('utf-8', errors='replace')
                break
            except Exception:
                continue

        GLib.idle_add(callback, package, text)



    def _fetch_screenshot_thread(self, package, callback):
        """Try to fetch a screenshot image for a package."""
        screenshot_path = os.path.join(self._cache_dir, f'screenshot_{_cache_slug(package.name)}.jpg')

        if os.path.exists(screenshot_path):
            try:
                pixbuf = _load_cached_scaled(screenshot_path, 800, 600)
                GLib.idle_add(callback, package, pixbuf)
                return
            except Exception:
                pass

        screenshot_urls = []

        # 1. tavern-metadata repo (curated)
        screenshot_urls.append(f'https://raw.githubusercontent.com/hanthor/tavern-metadata/main/screenshots/{package.name}.jpg')

        # 2. README images from source repo (skip the first one — that's the icon)
        readme_images = self._fetch_readme_images(package)
        if readme_images and len(readme_images) > 1:
            # Second image onwards are typically screenshots
            screenshot_urls.extend(readme_images[1:4])

        for url in screenshot_urls:
            try:
                req = Request(url, headers={'User-Agent': 'Tavern/0.1'})
                with urlopen(req, timeout=10) as resp:
                    data = _read_capped(resp)
                    if len(data) > 100:
                        pixbuf = _decode_capped(data)
                        if pixbuf:
                            cache_manager_for(self).atomic_write_bytes(screenshot_path, data)
                            pixbuf = pixbuf.scale_simple(800, 600, GdkPixbuf.InterpType.BILINEAR)
                            GLib.idle_add(callback, package, pixbuf)
                            return
            except Exception:
                continue

        GLib.idle_add(callback, package, None)

    def _fetch_readme_images(self, package):
        """
        Extract absolute image URLs from the project's GitHub README.

        Returns a list of image URLs (may be empty). Results are cached
        on the Package object to avoid duplicate network hits when both
        the icon and screenshot threads run.
        """
        import re

        # Cache on the package object so icon + screenshot threads share the result
        cached = getattr(package, '_readme_images', None)
        if cached is not None:
            return cached

        package._readme_images = []  # mark as attempted

        GH_RE = re.compile(r'github\.com/([^/\s"\']+)/([^/\s"\'#?.]+)')

        owner, repo = None, None
        # source_url (stable tarball) is the most reliable source — check it first.
        # It's a direct GitHub archive/releases URL for the vast majority of formulae.
        for candidate in (getattr(package, 'source_url', ''), package.homepage or ''):
            if not candidate:
                continue
            m = GH_RE.search(candidate)
            if m:
                o = m.group(1)
                r = m.group(2).removesuffix('.git')
                # Skip well-known non-project paths
                if o.lower() in ('releases', 'downloads', 'mirrors', 'raw', 'orgs', 'users'):
                    continue
                owner, repo = o, r
                break

        if not owner:
            return []

        # Try common README filenames in order
        text = None
        for readme_name in ('README.md', 'readme.md', 'Readme.md', 'README.rst'):
            raw_url = f'https://raw.githubusercontent.com/{owner}/{repo}/HEAD/{readme_name}'
            try:
                req = Request(raw_url, headers={'User-Agent': 'Tavern/0.1'})
                with urlopen(req, timeout=10) as resp:
                    text = _read_capped(resp).decode('utf-8', errors='replace')
                break
            except Exception:
                continue

        if not text:
            return []

        # Extract markdown image syntax:  ![alt](url)
        # and HTML <img src="url"> tags
        all_images = _markdown_image_targets(text) + _html_image_sources(text)

        # Resolve relative URLs to absolute GitHub raw URLs
        base_raw = f'https://raw.githubusercontent.com/{owner}/{repo}/HEAD/'

        absolute = []
        for img in all_images:
            img = img.strip()
            if not img:
                continue
            if img.startswith('http://') or img.startswith('https://'):
                url = img
            elif img.startswith('./'):
                url = base_raw + img[2:]
            elif img.startswith('/'):
                url = base_raw + img[1:]
            else:
                url = base_raw + img

            # Skip badge/shield images — not useful as icons or screenshots
            low = url.lower()
            if any(skip in low for skip in ('shields.io', 'badge', 'travis-ci', 'codecov',
                                             'appveyor', 'circleci', 'github/workflow',
                                             'actions/workflows', 'buymeacoffee',
                                             'ko-fi', 'opencollective', 'appimage',
                                             'flathub', 'snapcraft')):
                continue
            # Keep SVG if GdkPixbuf has SVG support; skip otherwise
            if low.endswith('.svg'):
                svg_ok = any(f.get_name() == 'svg' for f in GdkPixbuf.Pixbuf.get_formats())
                if not svg_ok:
                    continue

            absolute.append(url)

        package._readme_images = absolute
        return absolute
