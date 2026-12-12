# test_parse_cost.py - Time budget for the parsers of outside text
# SPDX-License-Identifier: GPL-3.0-or-later

"""Time budget for each function that parses text a stranger wrote.

A README can be 8 MiB and a home page 32 KiB, and their authors are not known.
A pattern that is fast on normal text can search the rest of the text again
from each start that does not complete. Then the time grows with the square or
the cube of the size, and the window stops, because a match in ``re`` holds
the interpreter lock.

Each row runs one function on one repeated text. The linear function needs
some milliseconds. The pattern it replaced needs from 5 to 25 seconds at the
same size on a 2026 laptop, so a return of that pattern fails the row.

A new parser of outside text needs a row here.
"""

import random
import re
import time

import pytest

import tavern.media as media
from tavern.readme_renderer import strip_unsafe_html

KIB = 1024
# CPU seconds for one row. The linear functions use less than a tenth of this
# on a slow runner.
BUDGET_SECONDS = 1.0


def _layered_elements(size):
    """An element hidden in the name of the next, as often as the size allows."""
    layers = size // 18
    return '<scr' * layers + '<script></script>' + 'ipt></script>' * layers


COST_ROWS = [
    # README and release notes -> HTML for the WebView.
    ('strip: opening tags, no closing tag', strip_unsafe_html, 256 * KIB, lambda n: '<script ' * (n // 8)),
    ('strip: closing tags, then opening tags', strip_unsafe_html, 256 * KIB,
     lambda n: '</svg>' * (n // 11) + '<svg>' * (n // 11)),
    ('strip: elements in layers', strip_unsafe_html, 256 * KIB, _layered_elements),
    ('strip: spaces after "<"', strip_unsafe_html, 16 * KIB, lambda n: '<' + ' ' * n + 'x'),
    # README -> image addresses.
    ('markdown image: openings on one line', media._markdown_image_targets, 128 * KIB, lambda n: '![' * (n // 2)),
    ('markdown image: no ")"', media._markdown_image_targets, 8 * KIB, lambda n: '![a](' * (n // 5)),
    ('markdown image: no ")", one opening on each line', media._markdown_image_targets, 2048 * KIB,
     lambda n: '![a](\n' * (n // 6)),
    ('markdown image: empty targets', media._markdown_image_targets, 128 * KIB, lambda n: '![a]()' * (n // 6)),
    ('markdown image: images on one line', media._markdown_image_targets, 2048 * KIB, lambda n: '![a](b)' * (n // 7)),
    ('html image: no ">"', media._html_image_sources, 128 * KIB, lambda n: '<img ' * (n // 5)),
    ('html image: src with no quote', media._html_image_sources, 256 * KIB, lambda n: '<img src= ' * (n // 10)),
    # Home page -> icon links.
    ('icon link: no ">"', media._icon_links, 128 * KIB, lambda n: '<link ' * (n // 6)),
    ('icon link: rel, no href', media._icon_links, 16 * KIB, lambda n: '<link rel="a" ' * (n // 14)),
    ('icon link: href, no rel', media._icon_links, 16 * KIB, lambda n: '<link href="a" ' * (n // 15)),
]


@pytest.mark.parametrize('label, parse, size, build', COST_ROWS, ids=[row[0] for row in COST_ROWS])
def test_parser_stays_in_budget(label, parse, size, build):
    text = build(size)

    start = time.process_time()
    parse(text)
    used = time.process_time() - start

    assert used < BUDGET_SECONDS, f'{label}: {used:.1f} s of CPU for {len(text)} characters'


# The patterns that the two image functions replaced. They are the reference
# for the result, on texts small enough that their cost does not matter.
def _pattern_markdown_images(text):
    return re.findall(r'!\[.*?\]\(([^)]+)\)', text)


def _pattern_html_images(text):
    return re.findall(r"""<img\s[^>]*src=["']([^"']+)["']""", text, re.IGNORECASE)


MARKDOWN_PARTS = ['![', '](', ')', '(', ']', '[', '!', 'a', 'b.png', ' ', '\n', '\r',
                  '![a](b)', '![a]()', '](x', '\n\n', '))']
HTML_PARTS = ['<img', '<IMG', '<Img ', ' ', '\n', '\t', 'src=', 'SRC=', '"', "'", '>', 'a.png', 'x', '=', '<',
              '<img src="a">', "<img src='b'", 'alt="c"', 'data-src="d"', 'src=""', '<img\n']


@pytest.mark.parametrize('parse, pattern, parts', [
    (media._markdown_image_targets, _pattern_markdown_images, MARKDOWN_PARTS),
    (media._html_image_sources, _pattern_html_images, HTML_PARTS),
], ids=['markdown image', 'html image'])
def test_image_function_gives_the_result_of_its_pattern(parse, pattern, parts):
    rng = random.Random(2026)
    for _case in range(20000):
        text = ''.join(rng.choice(parts) for _part in range(rng.randint(0, 24)))
        assert parse(text) == pattern(text), repr(text)


@pytest.mark.parametrize('text, expected', [
    ('![logo](logo.png) and ![shot](docs/shot.png)', ['logo.png', 'docs/shot.png']),
    ('![two\nlines](a.png)', []),
    ('![a]()![b](c.png)', ['c.png']),
    ('![a](multi\nline.png)', ['multi\nline.png']),
    ('![a](no end', []),
])
def test_markdown_image_targets(text, expected):
    assert media._markdown_image_targets(text) == expected


@pytest.mark.parametrize('text, expected', [
    ('<img src="a.png"><IMG alt="x" SRC=\'b.png\'>', ['a.png', 'b.png']),
    ('<img data-src="lazy.png" src="real.png">', ['real.png']),
    ('<img alt="x"> src="not-in-a-tag.png"', []),
    ('<img src=unquoted.png>', []),
    ('<imgsrc="a.png">', []),
])
def test_html_image_sources(text, expected):
    assert media._html_image_sources(text) == expected


@pytest.mark.parametrize('html, expected', [
    ('<link rel="icon" href="/favicon.png">', [('icon', '/favicon.png')]),
    ("<LINK HREF='/a.ico' type=\"image/x-icon\" REL='shortcut icon' />", [('shortcut icon', '/a.ico')]),
    ('<link rel="alternate" hreflang="en" href="/en">', [('alternate', '/en')]),
    ('<link rel="" href="/x.png">', [('', '/x.png')]),
    ('<link rel="icon" href="">', []),
    ('<link rel="icon">', []),
    ('<link href="/only.png">', []),
    ('<link rel=icon href=/unquoted.png>', []),
    ('<link rel="icon"> href="/not-in-the-tag.png"', []),
    ('<link rel="stylesheet" href="a.css"><p>text</p><link rel="icon" href="b.png">',
     [('stylesheet', 'a.css'), ('icon', 'b.png')]),
])
def test_icon_links(html, expected):
    assert media._icon_links(html) == expected


def test_strip_unsafe_html_removes_an_element_and_its_content():
    html = '<p>before</p><SCRIPT type="x">alert(1)</script ><style>p { color: red }</style><p>after</p>'

    assert strip_unsafe_html(html) == '<p>before</p><p>after</p>'


def test_strip_unsafe_html_removes_a_tag_that_has_no_partner():
    stripped = strip_unsafe_html('a<script>b</style>c<iframe src="x">d')

    assert stripped.split() == ['a', 'b', 'c', 'd']


def test_strip_unsafe_html_leaves_no_blocked_tag_in_layered_text():
    # More layers than the pass limit. The content of the inner layers can
    # stay as text; a blocked tag cannot.
    stripped = strip_unsafe_html(_layered_elements(4 * KIB) + '<p>Safe text.</p>')

    for needle in ('<script', '</script'):
        assert needle not in stripped
    assert '<p>Safe text.</p>' in stripped
