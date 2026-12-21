#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check that the FlatPark package carries the newest Tavern release.

FlatPark is the install the README recommends. Its package holds the AppImage
of one numbered release, and FlatPark picks a new release up by itself, some
hours after the GitHub Release (4 hours for v0.1.69). No job in this
repository waits for that step: the release parity gate reads the GitHub
Release assets and the Homebrew cask only (#436). A release can thus stay
absent from FlatPark, a security release included, and nothing fails.

This tool reads the version that FlatPark serves and compares it with the
newest GitHub Release. It blocks no release: run it on a schedule. The
decision is pure and unit tested; ``newest_release`` and ``flatpark_commit``
only gather live state.

The result is one of four states:

- ``current`` -- FlatPark serves the newest release, or a newer one.
- ``waiting`` -- FlatPark serves an older release, and the newest release is
  younger than the grace period. FlatPark needs some hours; this passes.
- ``behind``  -- FlatPark serves an older release after the grace period, or
  its package names no Tavern release at all, or FlatPark answers that the
  package is not there. This fails.
- ``unknown`` -- FlatPark or the GitHub Release could not be asked (network,
  scope). This is a warning and does not fail, so a transient read failure
  is not reported as a late package.

"Not there" is an answer and not a read failure: FlatPark says 404 for the
package, or its ref is not a commit id. That state does not go away by
itself. If it were a warning, a renamed package would turn this check off
and every later run would still pass.
"""

import argparse
import json
import re
import subprocess
import sys
from datetime import datetime, timezone

REPO = "tuna-os/Tavern"
FLATPARK_REPO = "https://dl.flatpark.org"
FLATPARK_REF = "app/org.tunaos.tavern/x86_64/stable"

# FlatPark lists the release AppImage as an extra-data source of the package
# commit. That URL is the only place where the commit names the version.
RELEASE_ASSET = re.compile(
    rb"https://github\.com/tuna-os/Tavern/releases/download/v(\d+(?:\.\d+)+)/Tavern-Linux\.AppImage"
)

# FlatPark carried v0.1.69 four hours after its GitHub Release. One day
# leaves room for a slow run and still reports a package that does not move.
GRACE_HOURS = 24

CURRENT = "current"
WAITING = "waiting"
BEHIND = "behind"
UNKNOWN = "unknown"

# What the package commit names when it is readable but has no release URL.
NO_RELEASE = ""

# The package commit when FlatPark answers that the package is not there. It
# names no release, so the check fails as it does for NO_RELEASE.
NO_PACKAGE = b""


def version_key(version):
    """Return a version as a tuple of numbers, so 0.1.10 sorts after 0.1.9."""
    return tuple(int(part) for part in version.split("."))


def served_version(commit):
    """Return the Tavern release that a FlatPark package commit names.

    ``commit`` is the raw commit object. The result is the version without the
    v prefix, or ``NO_RELEASE`` when the commit names no Tavern release asset.
    """
    versions = {match.decode("ascii") for match in RELEASE_ASSET.findall(commit)}
    if not versions:
        return NO_RELEASE
    return max(versions, key=version_key)


def evaluate(newest, age_hours, served, grace_hours=GRACE_HOURS):
    """Return the state for one reading.

    ``newest`` is the newest GitHub Release version and ``age_hours`` its age.
    ``served`` is the version that FlatPark serves, ``NO_RELEASE`` when its
    package names none, or ``None`` when FlatPark could not be read.
    """
    if newest is None or served is None:
        return UNKNOWN
    if served == NO_RELEASE:
        return BEHIND
    if version_key(served) >= version_key(newest):
        return CURRENT
    if age_hours < grace_hours:
        return WAITING
    return BEHIND


def _run(argv):
    return subprocess.run(argv, capture_output=True, check=False)


# curl exits with this code when --fail meets an HTTP status of 400 or more.
CURL_HTTP_ERROR = 22


def _fetch(url):
    """Return the body of ``url``, ``NO_PACKAGE`` for a 404, or None if it could not be asked."""
    result = _run(
        ["curl", "--fail", "--location", "--silent", "--max-time", "60", "--write-out", "%{stderr}%{http_code}", url]
    )
    if result.returncode == 0:
        return result.stdout
    if result.returncode == CURL_HTTP_ERROR and result.stderr.strip() == b"404":
        return NO_PACKAGE
    return None


def flatpark_commit(repo_url=FLATPARK_REPO, ref=FLATPARK_REF):
    """Return the raw commit object of the FlatPark package.

    The result is None when FlatPark could not be asked, and ``NO_PACKAGE``
    when it answers that the ref or its commit is not there.
    """
    head = _fetch(f"{repo_url}/refs/heads/{ref}")
    if head is None:
        return None
    checksum = head.decode("ascii", errors="replace").strip()
    # The checksum goes into the next URL. Accept only what a commit id is.
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        return NO_PACKAGE
    return _fetch(f"{repo_url}/objects/{checksum[:2]}/{checksum[2:]}.commit")


def newest_release(repo=REPO, now=None):
    """Return ``(version, age_hours)`` of the newest GitHub Release, or None if unreadable."""
    result = _run(["gh", "release", "view", "--repo", repo, "--json", "tagName,publishedAt"])
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
        version = data["tagName"].removeprefix("v")
        version_key(version)
        published = datetime.fromisoformat(data["publishedAt"].replace("Z", "+00:00"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    now = now or datetime.now(timezone.utc)
    return version, (now - published).total_seconds() / 3600


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check that FlatPark carries the newest Tavern release.")
    parser.add_argument("--repo", default=REPO, help="Tavern repository (owner/name)")
    parser.add_argument(
        "--grace-hours",
        type=float,
        default=GRACE_HOURS,
        help="hours that FlatPark has to pick a release up before this fails",
    )
    args = parser.parse_args(argv)

    release = newest_release(args.repo)
    newest, age_hours = release if release is not None else (None, 0.0)
    commit = flatpark_commit()
    served = served_version(commit) if commit is not None else None
    state = evaluate(newest, age_hours, served, args.grace_hours)

    if newest is not None:
        print(f"github_release: {newest} (published {age_hours:.1f} hours ago)")
    if served is not None:
        print(f"flatpark: {served or 'no Tavern release named'}")

    if state == UNKNOWN:
        unread = "the GitHub Release" if newest is None else "FlatPark"
        print(f"warning: could not read {unread}; the FlatPark package is not verified", file=sys.stderr)
        return 0
    if state == CURRENT:
        print(f"FlatPark carries release {newest}.")
        return 0
    if state == WAITING:
        print(f"FlatPark does not carry {newest} yet; it has {args.grace_hours:g} hours from the release.")
        return 0
    if served == NO_RELEASE:
        print(
            f"The FlatPark package {FLATPARK_REF} is not there, or it names no Tavern release asset. "
            "Its packaging changed; update FLATPARK_REF or RELEASE_ASSET in this tool.",
            file=sys.stderr,
        )
        return 1
    print(
        f"FlatPark serves {served}, and release {newest} is {age_hours:.0f} hours old. "
        "Users of the recommended install do not get this release, and the fixes in it, "
        "until the FlatPark package moves.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
