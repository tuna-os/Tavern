# SPDX-License-Identifier: GPL-3.0-or-later
import re
from pathlib import Path


WORKFLOW = Path(__file__).resolve().parents[2] / '.github' / 'workflows' / 'declared-checks.yml'


def test_declared_checks_are_blocking_on_pull_requests():
    workflow = WORKFLOW.read_text()

    assert re.search(r'(?m)^  pull_request:$', workflow)
    assert re.search(
        r'(?ms)^  declared-checks:\n'
        r'    uses: [^\n]*declared-checks\.yml@[0-9a-f]{40}[^\n]*\n'
        r'    with:\n'
        r'      blocking: true\s*$',
        workflow,
    )
