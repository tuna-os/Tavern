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
            def read(self):
                return self.data
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass

        monkeypatch.setattr("tavern.git_forge.urlopen", lambda req, timeout=None: MockResponse(mock_response_data))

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
        
        monkeypatch.setattr("tavern.git_forge.urlopen", mock_urlopen_error)
        
        forge = GitHubForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert releases == []

    def test_get_releases_generic_error(self, monkeypatch):
        def mock_urlopen_bug(*args, **kwargs):
            raise ValueError("Something unexpected")
        
        monkeypatch.setattr("tavern.git_forge.urlopen", mock_urlopen_bug)
        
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
            def read(self):
                return self.data
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass

        monkeypatch.setattr("tavern.git_forge.urlopen", lambda req, timeout=None: MockResponse(mock_response_data))

        forge = GitLabForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert len(releases) == 1
        assert releases[0]["version"] == "2.0.0"
        assert releases[0]["date"] == "2026-05-31"
        assert releases[0]["changelog"] == "GitLab release description."

    def test_get_releases_url_error(self, monkeypatch):
        def mock_urlopen_error(*args, **kwargs):
            raise URLError("Connection timed out")
        
        monkeypatch.setattr("tavern.git_forge.urlopen", mock_urlopen_error)
        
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
            def read(self):
                return self.data
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc_val, exc_tb):
                pass

        monkeypatch.setattr("tavern.git_forge.urlopen", lambda req, timeout=None: MockResponse(mock_response_data))

        forge = CodebergForge()
        releases = forge.get_releases("hanthor", "tavern")
        assert len(releases) == 1
        assert releases[0]["version"] == "3.1.2"
        assert releases[0]["changelog"] == "Codeberg release details."

    def test_get_releases_url_error(self, monkeypatch):
        def mock_urlopen_error(*args, **kwargs):
            raise URLError("Codeberg offline")
        
        monkeypatch.setattr("tavern.git_forge.urlopen", mock_urlopen_error)
        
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


@pytest.mark.parametrize("name", ["git", "tig", "lazygit", "godot"])
@pytest.mark.parametrize("suffix", ["", ".git"])
def test_get_forge_for_url_keeps_names_ending_in_git_chars(name, suffix):
    forge, owner, repo = get_forge_for_url(f"https://gitlab.com/group/{name}{suffix}")
    assert isinstance(forge, GitLabForge)
    assert owner == "group"
    assert repo == name


@pytest.mark.parametrize("url, expected", [
    ("https://github.com/vercel/next.js", ("vercel", "next.js")),
    ("https://github.com/vercel/next.js.git", ("vercel", "next.js")),
    ("https://github.com/vercel/next.js?tab=readme", ("vercel", "next.js")),
    ("https://github.com/vercel/next.js#readme", ("vercel", "next.js")),
    ("https://github.com/vercel/next.js/archive/refs/tags/v1.tar.gz", ("vercel", "next.js")),
    ("https://github.com/hanthor/tavern.git", ("hanthor", "tavern")),
    ("https://codeberg.org/a/b.c", ("a", "b.c")),
    ("https://codeberg.org/a/b.c.git", ("a", "b.c")),
])
def test_get_forge_for_url_dotted_repo_names(url, expected):
    _forge, owner, repo = get_forge_for_url(url)
    assert (owner, repo) == expected


@pytest.mark.parametrize(
    "url, expected_owner, expected_repo",
    [
        (
            "https://gitlab.com/graphviz/graphviz/-/archive/12.0/graphviz-12.0.tar.bz2",
            "graphviz",
            "graphviz",
        ),
        ("https://gitlab.com/group/sub/proj", "group/sub", "proj"),
        (
            "https://gitlab.com/group/sub/proj/-/archive/v1/proj-v1.tar.gz",
            "group/sub",
            "proj",
        ),
        ("https://gitlab.com/a/b/", "a", "b"),
        ("https://gitlab.com/a/b.git/", "a", "b"),
        ("https://gitlab.com/a/b?ref_type=heads#readme", "a", "b"),
    ],
)
def test_get_forge_for_url_gitlab_paths(url, expected_owner, expected_repo):
    forge, owner, repo = get_forge_for_url(url)
    assert isinstance(forge, GitLabForge)
    assert (owner, repo) == (expected_owner, expected_repo)


def test_gitlab_nested_group_requests_full_project_path(monkeypatch):
    requested = []

    def mock_urlopen(req, timeout=None):
        requested.append(req.full_url)
        return BytesIO(b"[]")

    monkeypatch.setattr("tavern.git_forge.urlopen", mock_urlopen)

    forge, owner, repo = get_forge_for_url(
        "https://gitlab.com/group/sub/proj/-/archive/v1/proj-v1.tar.gz"
    )
    forge.get_releases(owner, repo)

    assert requested == ["https://gitlab.com/api/v4/projects/group%2Fsub%2Fproj/releases"]
