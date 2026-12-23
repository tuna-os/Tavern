"""Brewfile source identity and non-evaluating display of extended entries."""
# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import dataclass
import gettext
import hashlib
from pathlib import Path
import re

_ = gettext.gettext

_ENTRY = re.compile(r'^\s*(cargo|uv|npm|vscode(?:_insiders)?|go|mas|krew|winget)\s+[\"\']([^\"\']+)[\"\']')

# Characters the review dialog cannot display faithfully. Tab, line feed and
# a carriage return before a line feed are allowed.
_NOT_SHOWN_AS_WRITTEN = re.compile(
    '[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]|\r(?!\n)')

# Ruby reads a "coding" declaration in a comment on the first line, or on the
# second line after a "#!" line, and then reads the bytes in that encoding.
_DECLARED_ENCODING = re.compile(r'coding\s*[:=]\s*([-\w.]*)', re.IGNORECASE)


class UnreviewableBrewfile(UnicodeError):
    """The review dialog cannot display the text as Homebrew reads it.

    A subclass of ``UnicodeError`` so the Brewfile page reports it like other
    decode errors.
    """


def _check_reviewable(source):
    found = _NOT_SHOWN_AS_WRITTEN.search(source)
    if found:
        line = source.count('\n', 0, found.start()) + 1
        raise UnreviewableBrewfile(
            _('Line {line} of this Brewfile has the character {character}. '
              'Tavern cannot show it as Homebrew reads it, so the file is not opened for review.')
            .format(line=line, character=f'U+{ord(found.group()):04X}'))
    lines = source.split('\n', 2)
    with_declaration = lines[:2] if lines[0].lstrip('\ufeff').startswith('#!') else lines[:1]
    for number, text in enumerate(with_declaration, 1):
        for declared in _DECLARED_ENCODING.finditer(text):
            if declared.group(1).lower() != 'utf-8':
                raise UnreviewableBrewfile(
                    _('Line {line} of this Brewfile declares a text encoding that is not UTF-8 '
                      '({declaration}). Tavern cannot show it as Homebrew reads it, '
                      'so the file is not opened for review.')
                    .format(line=number, declaration=declared.group()))


@dataclass(frozen=True)
class BrewfileDocument:
    path: str
    source: str
    digest: str

    @classmethod
    def read(cls, path):
        path = str(Path(path).absolute())
        raw = Path(path).read_bytes()
        source = raw.decode('utf-8')
        _check_reviewable(source)
        return cls(path, source, hashlib.sha256(raw).hexdigest())

    @property
    def extra_entries(self):
        """Display hints only; Ruby conditionals/interpolation are not evaluated."""
        return tuple(match.groups() for line in self.source.splitlines()
                     if (match := _ENTRY.match(line)))

    def verify(self):
        if hashlib.sha256(Path(self.path).read_bytes()).hexdigest() != self.digest:
            raise ValueError(_('The Brewfile changed after review. Reopen it and review it again.'))

    @property
    def install_args(self):
        # Keep the original path for Ruby __dir__ and relative-file semantics.
        # Never reconstruct source from the decorative package tiles.
        return ('bundle', 'install', '--no-upgrade', '--file', self.path)

    @property
    def deps_args(self):
        return ('deps', '--brewfile=' + self.path)
