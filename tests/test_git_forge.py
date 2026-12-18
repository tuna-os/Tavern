# test_git_forge.py - Unit tests for git forge integrations
# SPDX-License-Identifier: GPL-3.0-or-later

import json
import urllib.error
from urllib.error import URLError
from io import BytesIO
import pytest

from tavern.git_forge import (
    GitHubForge,
    GitLabForge,
    CodebergForge,
    get_forge_for_url,
)


class TestGitHubForge:
    def test_detect_from_url(self):
        forge = GitHubForge()
        assert forge.detect_from_url("https://github.com/hanthor/tavern") is True
        assert forge.detect_from_url("http://www.github.com/hanthor/tavern") is True
        assert forge.detect_from_url("https://gitlab.com/hanthor/tavern") is False

    def test_get_releases_success(self, monkeypatch):
        mock_response_data = [
            {
                "tag_name": "v1.2.3",
                "published_at": "2026-05-31T10:00:00Z",
                "body": "This is a release changelog.",
            },
            {
                "tag_name": "v1.2.2",
                "published_at": "2026-05-20T10:00:00Z",
                "name": "Fallback Release Title",
            }
        ]
        
        class MockResponse:
            def __init__(self, data):
                self.data = json.dumps(data).encode("utf-8")
            def read(self, size=-1):
                return self.data[:size] if size and size > 0 else self.data
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass

        monkeypatch.setattr("tavern.backend_transport.urlopen", lambda req, timeout=None: MockResponse(mock_response_data))

        forge = GitHubForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert len(releases) == 2
        assert releases[0]["version"] == "1.2.3"
        assert releases[0]["date"] == "2026-05-31"
        assert releases[0]["changelog"] == "This is a release changelog."
        assert releases[1]["version"] == "1.2.2"
        assert releases[1]["changelog"] == "Fallback Release Title"

    def test_get_releases_url_error(self, monkeypatch):
        def mock_urlopen_error(*args, **kwargs):
            raise URLError("Connection timed out")
        
        monkeypatch.setattr("tavern.backend_transport.urlopen", mock_urlopen_error)
        
        forge = GitHubForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert releases == []

    def test_get_releases_generic_error(self, monkeypatch):
        def mock_urlopen_bug(*args, **kwargs):
            raise ValueError("Something unexpected")
        
        monkeypatch.setattr("tavern.backend_transport.urlopen", mock_urlopen_bug)
        
        forge = GitHubForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert releases == []


class TestGitLabForge:
    def test_detect_from_url(self):
        forge = GitLabForge()
        assert forge.detect_from_url("https://gitlab.com/hanthor/tavern") is True
        assert forge.detect_from_url("https://github.com/hanthor/tavern") is False

    def test_get_releases_success(self, monkeypatch):
        mock_response_data = [
            {
                "tag_name": "v2.0.0",
                "released_at": "2026-05-31T10:00:00.000Z",
                "description": "GitLab release description.",
            }
        ]

        class MockResponse:
            def __init__(self, data):
                self.data = json.dumps(data).encode("utf-8")
            def read(self, size=-1):
                return self.data[:size] if size and size > 0 else self.data
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass

        monkeypatch.setattr("tavern.backend_transport.urlopen", lambda req, timeout=None: MockResponse(mock_response_data))

        forge = GitLabForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert len(releases) == 1
        assert releases[0]["version"] == "2.0.0"
        assert releases[0]["date"] == "2026-05-31"
        assert releases[0]["changelog"] == "GitLab release description."

    def test_get_releases_url_error(self, monkeypatch):
        def mock_urlopen_error(*args, **kwargs):
            raise URLError("Connection timed out")
        
        monkeypatch.setattr("tavern.backend_transport.urlopen", mock_urlopen_error)
        
        forge = GitLabForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert releases == []


class TestCodebergForge:
    def test_detect_from_url(self):
        forge = CodebergForge()
        assert forge.detect_from_url("https://codeberg.org/hanthor/tavern") is True
        assert forge.detect_from_url("https://github.com/hanthor/tavern") is False

    def test_get_releases_success(self, monkeypatch):
        mock_response_data = [
            {
                "tag_name": "v3.1.2",
                "published_at": "2026-05-30T10:00:00Z",
                "body": "Codeberg release details.",
            }
        ]

        class MockResponse:
            def __init__(self, data):
                self.data = json.dumps(data).encode("utf-8")
            def read(self, size=-1):
                return self.data[:size] if size and size > 0 else self.data
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass

        monkeypatch.setattr("tavern.backend_transport.urlopen", lambda req, timeout=None: MockResponse(mock_response_data))

        forge = CodebergForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert len(releases) == 1
        assert releases[0]["version"] == "3.1.2"
        assert releases[0]["changelog"] == "Codeberg release details."

    def test_get_releases_url_error(self, monkeypatch):
        def mock_urlopen_error(*args, **kwargs):
            raise URLError("Codeberg offline")
        
        monkeypatch.setattr("tavern.backend_transport.urlopen", mock_urlopen_error)
        
        forge = CodebergForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert releases == []


def test_get_forge_for_url():
    # Valid GitHub
    forge, owner, repo = get_forge_for_url("https://github.com/hanthor/tavern.git")
    assert isinstance(forge, GitHubForge)
    assert owner == "hanthor"
    assert repo == "tavern"

    # Valid GitLab
    forge, owner, repo = get_forge_for_url("https://gitlab.com/hanthor/tavern.git")
    assert isinstance(forge, GitLabForge)
    assert owner == "hanthor"
    assert repo == "tavern"

    # Valid Codeberg
    forge, owner, repo = get_forge_for_url("https://codeberg.org/hanthor/tavern")
    assert isinstance(forge, CodebergForge)
    assert owner == "hanthor"
    assert repo == "tavern"

    # Unknown url type
    forge, owner, repo = get_forge_for_url("https://example.com/user/project")
    assert forge is None
    assert owner is None
    assert repo is None

    # Invalid types
    assert get_forge_for_url(None) == (None, None, None)
    assert get_forge_for_url(123) == (None, None, None)


class _JsonResponse:
    def __init__(self, data):
        self._data = data if isinstance(data, bytes) else json.dumps(data).encode('utf-8')

    def read(self, size=-1):
        return self._data[:size] if size and size > 0 else self._data

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


def test_version_history_fetch_uses_backend_transport_urlopen(monkeypatch):
    """#418: version history must go through backend_transport.urlopen.

    Forge hosts are fixed per forge, so per #418's decision the plain
    transport seam is used, not the SSRF-pinned media_urlopen.
    """
    from types import SimpleNamespace

    from tavern.backend_remote import RemoteMixin

    payload = [{"tag_name": "v1.2.3", "published_at": "2026-05-31T10:00:00Z", "body": "notes"}]
    calls = []

    def fake_urlopen(req, timeout=None):
        calls.append((req.full_url, timeout))
        return _JsonResponse(payload)

    def fail_media_urlopen(req, timeout=None):
        raise AssertionError('forge fetch must not use media_urlopen')

    monkeypatch.setattr('tavern.backend_transport.urlopen', fake_urlopen)
    monkeypatch.setattr('tavern.backend_transport.media_urlopen', fail_media_urlopen)

    backend = RemoteMixin.__new__(RemoteMixin)
    backend._formulae = [SimpleNamespace(name='ripgrep', source_url='https://github.com/BurntSushi/ripgrep')]
    backend._casks = []
    backend._load_cached = lambda key, max_age: (None, True)
    saved = {}
    backend._save_cache = lambda key, data: saved.update({key: data})

    history = backend.get_version_history('ripgrep', 'formula')

    assert calls == [('https://api.github.com/repos/BurntSushi/ripgrep/releases', 10)]
    assert history == [{'version': '1.2.3', 'date': '2026-05-31', 'changelog': 'notes'}]
    assert saved


def test_get_releases_rejects_oversize_response(monkeypatch):
    from tavern.git_forge import MAX_RELEASE_BYTES

    oversize = b'x' * (MAX_RELEASE_BYTES + 1)
    monkeypatch.setattr(
        'tavern.backend_transport.urlopen',
        lambda req, timeout=None: _JsonResponse(oversize),
    )
    assert GitHubForge().get_releases('hanthor', 'tavern') == []
