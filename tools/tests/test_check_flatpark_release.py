# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/check-flatpark-release.py — does FlatPark carry the newest release.

The decision is the check: it compares the release that the FlatPark package
names with the newest GitHub Release. ``newest_release`` and
``flatpark_commit`` only gather live state, so tests patch them and exercise
the decision and the CLI without touching the network.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from loader import load_module

check = load_module("tools/check-flatpark-release.py", "check_flatpark_release")

TOOLS = b"https://github.com/flatpark/prebuilt/releases/download/appimage-tools-v3/appimage-tools-x86_64.tar.xz"


def commit_naming(*versions):
    """Bytes shaped like a FlatPark package commit: binary framing around its extra-data URLs."""
    urls = [
        f"https://github.com/tuna-os/Tavern/releases/download/v{version}/Tavern-Linux.AppImage".encode()
        for version in versions
    ]
    return b"\x00xa.extra-data-sources\x00" + TOOLS + b"\x00" + b"\x00\x12".join(urls) + b"\x00a(ayttays)\x00"


def test_served_version_reads_the_release_asset_url():
    assert check.served_version(commit_naming("0.1.69")) == "0.1.69"


def test_served_version_takes_the_newest_by_number_not_by_text():
    assert check.served_version(commit_naming("0.1.9", "0.1.10")) == "0.1.10"


def test_served_version_is_empty_when_no_tavern_release_is_named():
    assert check.served_version(commit_naming()) == check.NO_RELEASE


@pytest.mark.parametrize(
    "url",
    [
        b"https://github.com/tuna-os/Tavern/releases/download/v0.1.70/Tavern-macOS.zip",
        b"https://github.com/other/Tavern/releases/download/v0.1.70/Tavern-Linux.AppImage",
        b"https://github.com/tuna-os/Tavern/releases/download/latest/Tavern-Linux.AppImage",
    ],
)
def test_served_version_ignores_other_urls(url):
    assert check.served_version(b"\x00" + url + b"\x00") == check.NO_RELEASE


@pytest.mark.parametrize(
    "newest,age_hours,served,expected",
    [
        ("0.1.70", 1.0, "0.1.70", check.CURRENT),
        ("0.1.70", 500.0, "0.1.70", check.CURRENT),
        # FlatPark ahead of the newest GitHub Release is not a late package.
        ("0.1.70", 500.0, "0.1.71", check.CURRENT),
        ("0.1.70", 10.0, "0.1.69", check.WAITING),
        ("0.1.70", 23.9, "0.1.69", check.WAITING),
        ("0.1.70", 24.0, "0.1.69", check.BEHIND),
        ("0.1.70", 240.0, "0.1.69", check.BEHIND),
        # Numbers, not text: 0.1.9 is older than 0.1.10.
        ("0.1.10", 48.0, "0.1.9", check.BEHIND),
        # A readable package that names no release fails at once.
        ("0.1.70", 1.0, check.NO_RELEASE, check.BEHIND),
        ("0.1.70", 48.0, None, check.UNKNOWN),
        (None, 0.0, "0.1.69", check.UNKNOWN),
    ],
)
def test_evaluate(newest, age_hours, served, expected):
    assert check.evaluate(newest, age_hours, served) == expected


def test_evaluate_uses_the_given_grace_period():
    assert check.evaluate("0.1.70", 10.0, "0.1.69", grace_hours=6) == check.BEHIND


def _patch_fetch(monkeypatch, answers):
    asked = []

    def fetch(url):
        asked.append(url)
        return answers.get(url)

    monkeypatch.setattr(check, "_fetch", fetch)
    return asked


def test_flatpark_commit_follows_the_ref_to_the_commit_object(monkeypatch):
    checksum = "7d" + "0" * 62
    ref_url = f"{check.FLATPARK_REPO}/refs/heads/{check.FLATPARK_REF}"
    commit_url = f"{check.FLATPARK_REPO}/objects/7d/{'0' * 62}.commit"
    asked = _patch_fetch(monkeypatch, {ref_url: f"{checksum}\n".encode(), commit_url: b"commit"})
    assert check.flatpark_commit() == b"commit"
    assert asked == [ref_url, commit_url]


@pytest.mark.parametrize("head", [b"", b"not a checksum\n", b"../../summary\n", b"7D" + b"0" * 62, b"\xff" * 64])
def test_flatpark_commit_asks_for_no_object_when_the_ref_is_not_a_checksum(monkeypatch, head):
    ref_url = f"{check.FLATPARK_REPO}/refs/heads/{check.FLATPARK_REF}"
    asked = _patch_fetch(monkeypatch, {ref_url: head})
    # FlatPark answered, and the answer is not a package: that is not "unreadable".
    assert check.flatpark_commit() == check.NO_PACKAGE
    assert asked == [ref_url]


def test_flatpark_commit_is_no_package_when_the_commit_object_is_not_there(monkeypatch):
    checksum = "7d" + "0" * 62
    ref_url = f"{check.FLATPARK_REPO}/refs/heads/{check.FLATPARK_REF}"
    commit_url = f"{check.FLATPARK_REPO}/objects/7d/{'0' * 62}.commit"
    _patch_fetch(monkeypatch, {ref_url: checksum.encode(), commit_url: check.NO_PACKAGE})
    assert check.flatpark_commit() == check.NO_PACKAGE


def test_flatpark_commit_is_none_when_the_ref_is_unreadable(monkeypatch):
    _patch_fetch(monkeypatch, {})
    assert check.flatpark_commit() is None


def _patch_live(monkeypatch, release, commit):
    monkeypatch.setattr(check, "newest_release", lambda repo: release)
    monkeypatch.setattr(check, "flatpark_commit", lambda: commit)


def test_main_passes_when_flatpark_carries_the_release(monkeypatch, capsys):
    _patch_live(monkeypatch, ("0.1.70", 30.0), commit_naming("0.1.70"))
    assert check.main([]) == 0
    out = capsys.readouterr().out
    assert "flatpark: 0.1.70" in out
    assert "FlatPark carries release 0.1.70" in out


def test_main_passes_while_flatpark_is_inside_the_grace_period(monkeypatch, capsys):
    _patch_live(monkeypatch, ("0.1.70", 10.0), commit_naming("0.1.69"))
    assert check.main([]) == 0
    assert "does not carry 0.1.70 yet" in capsys.readouterr().out


def test_main_fails_when_flatpark_is_behind_after_the_grace_period(monkeypatch, capsys):
    _patch_live(monkeypatch, ("0.1.70", 30.0), commit_naming("0.1.69"))
    assert check.main([]) == 1
    captured = capsys.readouterr()
    assert "FlatPark serves 0.1.69" in captured.err
    assert "release 0.1.70 is 30 hours old" in captured.err


def test_main_grace_hours_option_moves_the_limit(monkeypatch):
    _patch_live(monkeypatch, ("0.1.70", 10.0), commit_naming("0.1.69"))
    assert check.main(["--grace-hours", "6"]) == 1


def test_main_fails_when_the_package_names_no_release(monkeypatch, capsys):
    _patch_live(monkeypatch, ("0.1.70", 1.0), commit_naming())
    assert check.main([]) == 1
    assert "names no Tavern release asset" in capsys.readouterr().err


def test_main_fails_when_flatpark_answers_that_the_package_is_not_there(monkeypatch, capsys):
    # A renamed or removed package stays that way. A warning here would pass on every later run.
    _patch_live(monkeypatch, ("0.1.70", 1.0), check.NO_PACKAGE)
    assert check.main([]) == 1
    captured = capsys.readouterr()
    assert f"The FlatPark package {check.FLATPARK_REF} is not there" in captured.err
    assert "update FLATPARK_REF" in captured.err


def test_main_warns_but_passes_when_flatpark_is_unreadable(monkeypatch, capsys):
    _patch_live(monkeypatch, ("0.1.70", 30.0), None)
    assert check.main([]) == 0
    captured = capsys.readouterr()
    assert "warning: could not read FlatPark" in captured.err


def test_main_warns_but_passes_when_the_release_is_unreadable(monkeypatch, capsys):
    _patch_live(monkeypatch, None, commit_naming("0.1.69"))
    assert check.main([]) == 0
    assert "warning: could not read the GitHub Release" in capsys.readouterr().err


class _Result:
    def __init__(self, returncode, stdout, stderr=b""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def test_fetch_returns_the_body_and_asks_curl_for_the_http_status(monkeypatch):
    ran = []

    def run(argv):
        ran.append(argv)
        return _Result(0, b"body", b"200")

    monkeypatch.setattr(check, "_run", run)
    assert check._fetch("https://dl.flatpark.org/x") == b"body"
    assert ran[0][0] == "curl"
    assert "--fail" in ran[0]
    assert ran[0][-3:] == ["--write-out", "%{stderr}%{http_code}", "https://dl.flatpark.org/x"]


def test_fetch_tells_not_there_from_could_not_ask(monkeypatch):
    monkeypatch.setattr(check, "_run", lambda argv: _Result(22, b"", b"404"))
    assert check._fetch("https://dl.flatpark.org/x") == check.NO_PACKAGE


@pytest.mark.parametrize(
    "returncode,status",
    [
        (22, b"500"),  # server error
        (22, b"503"),
        (22, b"403"),
        (22, b""),
        (6, b"000"),  # could not resolve the host
        (28, b"000"),  # timed out
        (1, b"404"),  # not curl's HTTP error exit code
    ],
)
def test_fetch_is_none_when_flatpark_could_not_be_asked(monkeypatch, returncode, status):
    monkeypatch.setattr(check, "_run", lambda argv: _Result(returncode, b"", status))
    assert check._fetch("https://dl.flatpark.org/x") is None


def test_newest_release_reads_version_and_age(monkeypatch):
    from datetime import datetime, timezone

    answer = b'{"publishedAt":"2026-12-14T11:27:13Z","tagName":"v0.1.70"}'
    monkeypatch.setattr(check, "_run", lambda argv: _Result(0, answer))
    now = datetime(2026, 12, 14, 21, 27, 13, tzinfo=timezone.utc)
    assert check.newest_release(now=now) == ("0.1.70", 10.0)


@pytest.mark.parametrize(
    "returncode,stdout",
    [
        (1, b""),
        (0, b"not json"),
        (0, b"{}"),
        (0, b'{"publishedAt":"2026-12-14T11:27:13Z","tagName":"nightly"}'),
        (0, b'{"publishedAt":"soon","tagName":"v0.1.70"}'),
    ],
)
def test_newest_release_is_none_when_the_answer_is_not_a_release(monkeypatch, returncode, stdout):
    monkeypatch.setattr(check, "_run", lambda argv: _Result(returncode, stdout))
    assert check.newest_release() is None
