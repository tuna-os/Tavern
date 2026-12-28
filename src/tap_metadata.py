"""Pure metadata extraction for locally installed Homebrew taps."""

import re


def _read_header(path):
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as source:
            return source.read(8192)
    except Exception:
        return None


# A Ruby string literal in either quote style. Each alternative allows
# backslash escapes and the other quote character inside.
_QUOTED = r'(?:"((?:[^"\\]|\\.)*)"|\'((?:[^\'\\]|\\.)*)\')'


def _unescape(value, quote):
    # Ruby single-quoted strings only treat \\ and \' as escapes.
    if quote == "'":
        return re.sub(r"\\([\\'])", r'\1', value)
    return re.sub(r'\\(.)', r'\1', value, flags=re.DOTALL)


def _extract(source, prefix, default=''):
    """Return the string literal that follows the regex ``prefix``."""
    match = re.search(prefix + _QUOTED, source, re.MULTILINE)
    if not match:
        return default
    if match.group(1) is not None:
        return _unescape(match.group(1), '"').strip()
    return _unescape(match.group(2), "'").strip()


def parse_formula_file(path, tap_name, package_name):
    """Return formula API-shaped metadata from a Ruby formula header."""
    source = _read_header(path)
    if source is None:
        return None

    version = _extract(source, r'^\s*version[ \t]+')
    if not version:
        version = _extract(source, r'tag:[ \t]+')
        if version.startswith('v'):
            version = version[1:]
    return {
        'name': package_name,
        'full_name': f'{tap_name}/{package_name}',
        'desc': _extract(source, r'^\s*desc[ \t]+'),
        'homepage': _extract(source, r'^\s*homepage[ \t]+'),
        'versions': {'stable': version},
        'license': _extract(source, r'^\s*license[ \t]+'),
        'urls': {
            'stable': {
                'url': _extract(source, r'^\s*url[ \t]+')
            }
        },
    }


def parse_cask_file(path, tap_name, package_name):
    """Return cask API-shaped metadata from a Ruby cask header."""
    source = _read_header(path)
    if source is None:
        return None

    name = _extract(source, r'^\s*name[ \t]+')
    description = _extract(source, r'^\s*desc[ \t]+')
    token_match = re.search(r'cask[ \t]+["\']([^"\'\r\n]+)["\']', source)
    token = token_match.group(1) if token_match else package_name
    depends_on = {}
    if 'macos' in source.lower() and re.search(r'depends_on[ \t]+macos:', source):
        depends_on['macos'] = True

    return {
        'token': token,
        'full_token': f'{tap_name}/{token}',
        'name': [name] if name else ([description] if description else [token]),
        'desc': description,
        'homepage': _extract(source, r'^\s*homepage[ \t]+'),
        'version': _extract(source, r'^\s*version[ \t]+'),
        'url': _extract(source, r'^\s*url[ \t]+'),
        'depends_on': depends_on,
    }
