# readme_renderer.py - Pure README presentation helpers
# SPDX-License-Identifier: GPL-3.0-or-later

"""Transform package README data into details-page presentation values."""

import re
from urllib.parse import urlparse

from gi.repository import GLib

# README text is untrusted. The document may not load anything except https
# images, and may not submit forms or change its base URI.
README_CSP = (
    "default-src 'none'; img-src https: data:; style-src 'unsafe-inline'; "
    "form-action 'none'; base-uri 'none'; frame-src 'none'; object-src 'none'"
)

# Raw HTML elements that load subresources, navigate, or restyle the page.
_BLOCKED_ELEMENTS = 'script|iframe|object|embed|form|style|noscript|svg|math|template'
# A blocked element is the text from an opening tag to the first closing tag
# of the same name. The two ends are found apart. One pattern for the whole
# element reads the rest of the text again from each opening tag that has no
# closing tag, and that time grows with the square of the size.
_BLOCKED_OPEN = re.compile(r'<\s*(' + _BLOCKED_ELEMENTS + r')\b', re.IGNORECASE)
_BLOCKED_CLOSE = re.compile(r'<\s*/\s*(' + _BLOCKED_ELEMENTS + r')\s*>', re.IGNORECASE)
# The optional slash has one place. With white space on both sides of an
# optional slash, a long run of spaces after "<" can split in every way.
_BLOCKED_SINGLE = re.compile(
    r'<\s*(?:/\s*)?(' + _BLOCKED_ELEMENTS + r'|'
    r'meta|link|base|frame|frameset|applet|input|button|textarea|select)\b[^>]*>?',
    re.IGNORECASE,
)
# Text can hide one element in the name of another, so removal can make a new
# element. Normal HTML needs one pass. The limit keeps the time linear for
# text with thousands of layers; the single-tag pass removes what is left.
_ELEMENT_PASSES = 4

_EXTERNAL_SCHEMES = frozenset({'http', 'https', 'mailto'})


def _same_name(name):
    """Fold a tag name the way the patterns compare it: one letter at a time."""
    return ''.join(letter.lower()[:1] for letter in name)


def _strip_blocked_elements(html):
    """Remove each blocked element. Read the text once."""
    closings = {}
    for match in _BLOCKED_CLOSE.finditer(html):
        closings.setdefault(_same_name(match.group(1)), []).append(match.span())
    if not closings:
        return html

    next_closing = dict.fromkeys(closings, 0)
    kept = []
    kept_from = 0
    pos = 0
    while True:
        opening = _BLOCKED_OPEN.search(html, pos)
        if opening is None:
            break
        pos = opening.end()
        name = _same_name(opening.group(1))
        spans = closings.get(name)
        if spans is None:
            continue
        # The search position only moves forward, so each list is read once.
        index = next_closing[name]
        while index < len(spans) and spans[index][0] < pos:
            index += 1
        next_closing[name] = index
        if index == len(spans):
            continue
        kept.append(html[kept_from:opening.start()])
        kept_from = pos = spans[index][1]
    if not kept:
        return html
    kept.append(html[kept_from:])
    return ''.join(kept)


def strip_unsafe_html(html):
    """Remove raw HTML elements that could load content or navigate."""
    for _pass in range(_ELEMENT_PASSES):
        stripped = _strip_blocked_elements(html)
        if stripped is html:
            break
        html = stripped
    # A space takes the place of each tag. With nothing in its place, the text
    # on the two sides joins: ``<me<meta>ta ...>`` becomes a new ``<meta>``.
    return _BLOCKED_SINGLE.sub(' ', html)


def is_external_link_allowed(uri):
    """True only for http(s)/mailto links that may be handed to the launcher."""
    try:
        return urlparse(uri or '').scheme.lower() in _EXTERNAL_SCHEMES
    except ValueError:
        return False


class ReadmeRenderer:
    """Render README text without owning any GTK widgets or page state."""

    def preview(self, text):
        """Return a short plain-text preview suitable for a GTK label."""
        preview_lines = []
        for line in text.splitlines():
            stripped = line.strip()
            # Skip markdown headings, blank lines, images, badges, and rules.
            if (
                not stripped
                or stripped.startswith('#')
                or stripped.startswith('!')
                or stripped.startswith('---')
                or stripped.startswith('===')
            ):
                continue
            clean = stripped.lstrip('*_>`-').strip()
            if clean:
                preview_lines.append(clean)
            if len(preview_lines) >= 6:
                break
        return '\n'.join(preview_lines) if preview_lines else text[:300]

    def base_uri(self, source_url):
        """Return the raw GitHub directory used for relative README assets."""
        if not source_url:
            return None

        src = source_url.rstrip('/')
        if not src.startswith('https://github.com/'):
            return None

        parts = src.split('/')
        if len(parts) < 5:
            return None
        owner, repo = parts[3], parts[4]
        return f'https://raw.githubusercontent.com/{owner}/{repo}/HEAD/'

    def html(self, text, is_dark=False):
        """Convert README markdown into the self-contained WebView document."""
        try:
            import markdown as md

            html_body = md.markdown(
                text,
                extensions=['fenced_code', 'tables', 'nl2br'],
                output_format='html5',
            )
            html_body = strip_unsafe_html(html_body)
        except Exception:
            # Keep the existing safe fallback when python-markdown is absent.
            escaped = GLib.markup_escape_text(text)
            html_body = f'<pre>{escaped}</pre>'

        default_color = '#e4e4e4' if is_dark else '#1c1c1c'
        default_link = '#78aeed' if is_dark else '#1a5fb4'
        return f"""
<!doctype html>
<html>
  <head>
    <meta http-equiv="Content-Security-Policy" content="{README_CSP}" />
    <meta charset="utf-8" />
    <style>
      html, body {{
        font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
        margin: 0;
        padding: 0;
        color: {default_color};
        background: transparent !important;
        background-color: transparent !important;
      }}
      a {{ color: {default_link}; }}
      img, video {{ max-width: 100%; height: auto; border-radius: 8px; }}
      pre, code {{ white-space: pre-wrap; word-break: break-word; }}

      @media (prefers-color-scheme: dark) {{
        body {{ color: #e4e4e4; }}
        a {{ color: #78aeed; }}
      }}
      @media (prefers-color-scheme: light) {{
        body {{ color: #1c1c1c; }}
        a {{ color: #1a5fb4; }}
      }}
    </style>
  </head>
  <body>{html_body}</body>
</html>
"""

    def format_install_count(self, count):
        """Format a Homebrew install count, or return an empty value for zero."""
        if count <= 0:
            return ''
        if count >= 1_000_000:
            return f'{count / 1_000_000:.2f}M'
        if count >= 1000:
            return f'{count / 1000:.2f}K'
        return f'{count:,}'
