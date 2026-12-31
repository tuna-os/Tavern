# test_unreleased_fixes_workflow.py
# SPDX-License-Identifier: GPL-3.0-or-later
"""The unreleased fix check also counts fixes by their GitHub label (#545)."""

from pathlib import Path

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "unreleased-fixes.yml"


def test_unreleased_fixes_job_counts_security_labelled_fixes():
    text = WORKFLOW.read_text(encoding="utf-8")
    job = text.split("\n  unreleased-fixes:\n", 1)[1].split("\n  flatpark:\n", 1)[0]

    assert "ref: c5ffc479983b078915b6ac277ca9d60d323642bd\n" in job
    assert "--github-label security" in job
    for scope in ("contents", "pull-requests", "issues"):
        assert f"\n      {scope}: read" in job
    assert "GH_TOKEN: ${{ github.token }}" in job
    assert (
        "--path . \\\n"
        "            --path ':(exclude).github' --path ':(exclude)docs' --path ':(exclude)*.md' \\\n"
        "            --path ':(exclude)tests' --path ':(exclude)tools' --path ':(exclude)scripts' \\\n"
        "            --path ':(exclude)changelog.d'"
    ) in job
