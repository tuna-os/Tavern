# test_doctor.py - Report parsing and the caching service, without GTK
# SPDX-License-Identifier: GPL-3.0-or-later

import json
from types import SimpleNamespace

import pytest

from tavern.doctor import (
    REPORT_TTL,
    DoctorError,
    DoctorService,
    export_text,
    parse_json_report,
    parse_report,
)


def _json(findings, tier=1):
    return json.dumps({'findings': findings, 'tier': tier})


class _FakeStateDb:
    """Stands in for StateDB: ``get`` returns (data, stale) like the real one."""

    def __init__(self, cached=None, stale=False):
        self.cached = cached
        self.stale = stale
        self.get_calls = []
        self.set_calls = []

    def get(self, key, max_age=None, *, now=None):
        self.get_calls.append((key, max_age, now))
        return self.cached, self.stale

    def set(self, key, data, updated_at=None):
        self.set_calls.append((key, data))


class _Runner:
    def __init__(self, **result):
        self.result = SimpleNamespace(**result)
        self.calls = 0

    def __call__(self):
        self.calls += 1
        return self.result


# ── parse_report (text format) ──────────────────────────────────────────────


def test_text_report_strips_ansi_and_sorts_unsupported_then_error_then_warning():
    output = (
        '\x1b[33mWarning:\x1b[0m Stray dylibs\n  /usr/local/lib/a.dylib\n\n'
        'Error: Broken symlinks\n  brew cleanup\n\n'
        'Warning: Unsupported configuration\nYou are on a Tier 3 configuration.\n'
    )
    report = parse_report(output, 1)
    assert [(i.title, i.severity) for i in report.issues] == [
        ('Unsupported configuration', 'unsupported'),
        ('Broken symlinks', 'error'),
        ('Stray dylibs', 'warning'),
    ]
    assert '\x1b' not in report.raw_output


def test_text_report_without_findings_and_exit_zero_is_healthy():
    report = parse_report('Your system is ready to brew.', 0)
    assert report.issues == ()
    assert report.raw_output == 'Your system is ready to brew.'


def test_text_report_marks_tier_3_in_the_body_as_unsupported():
    report = parse_report('Warning: Old macOS\nThis is a tier 3 configuration.\n', 1)
    assert report.issues[0].severity == 'unsupported'


@pytest.mark.parametrize('returncode', [2, 127, -9])
def test_text_report_unexpected_exit_status_is_an_error_even_with_findings(returncode):
    with pytest.raises(DoctorError) as error:
        parse_report('Warning: Partial transcript\n  brew cleanup\n', returncode)
    assert 'Partial transcript' in str(error.value)


def test_text_report_exit_one_without_findings_is_an_error():
    with pytest.raises(DoctorError, match='boom'):
        parse_report('boom: not a finding', 1)


def test_text_report_empty_failure_names_the_exit_status():
    with pytest.raises(DoctorError, match='status 3'):
        parse_report('', 3)


def test_text_report_title_with_colon_becomes_the_first_block_caption():
    report = parse_report('Warning: The following kegs are unlinked:\n  foo\n  bar\n', 1)
    blocks = report.issues[0].blocks
    assert blocks[0].caption == 'The following kegs are unlinked:'
    assert blocks[0].value == ('foo', 'bar')


def test_text_report_finding_without_body_has_no_blocks():
    report = parse_report('Warning: Just a title\n', 1)
    assert report.issues[0].body == ''
    assert report.issues[0].blocks == ()


def test_text_report_dispatches_json_output_to_the_json_parser():
    report = parse_report(_json([{'text': 'Title\nbody'}], tier=2), 1)
    assert report.tier == 2
    assert report.issues[0].title == 'Title'


# ── parse_json_report ───────────────────────────────────────────────────────


def test_json_report_builds_command_block_from_remediation():
    report = parse_json_report(_json([{
        'text': 'Unbrewed files:\n  detail',
        'remediation': {'text': 'Fix it with:', 'commands': ['brew cleanup']},
    }]), 1)
    issue = report.issues[0]
    assert (issue.title, issue.severity) == ('Unbrewed files:', 'warning')
    assert issue.is_runnable
    step = issue.runnable_block.runnable_step
    assert step.arguments == ('cleanup',)


def test_json_report_command_only_remediation_gets_brews_own_caption():
    report = parse_json_report(_json([{
        'text': 'Title\nbody',
        'remediation': {'commands': ['brew cleanup']},
    }]), 1)
    assert 'You can solve this by running:' in report.issues[0].body
    assert report.issues[0].is_runnable


def test_json_report_adds_affects_and_links_not_already_in_the_text():
    report = parse_json_report(_json([{
        'text': 'Title\nmentions shown-pkg and https://shown.example',
        'affects': ['shown-pkg', 'hidden-pkg'],
        'links': ['https://shown.example', 'https://hidden.example'],
    }]), 0)
    blocks = report.issues[0].blocks
    data = [b for b in blocks if b.caption == 'Affects:'][0]
    link = [b for b in blocks if b.caption == 'More information:'][0]
    assert data.value == ('shown-pkg', 'hidden-pkg')
    assert [(x.url, x.role) for x in link.value] == [('https://hidden.example', 'reference')]


def test_json_report_omits_affects_and_links_already_in_the_text():
    report = parse_json_report(_json([{
        'text': 'Title\npkg https://shown.example',
        'affects': ['pkg'],
        'links': ['https://shown.example'],
    }]), 0)
    assert not [b for b in report.issues[0].blocks if b.caption in ('Affects:', 'More information:')]


def test_json_report_unsupported_findings_sort_first_whatever_their_order():
    report = parse_json_report(_json([
        {'text': 'Plain\nbody'},
        {'text': 'Odd platform\nbody', 'tier': 3},
        {'text': 'Odder platform\nbody', 'tier': 'unsupported'},
    ]), 1)
    assert [(i.title, i.severity) for i in report.issues] == [
        ('Odd platform', 'unsupported'),
        ('Odder platform', 'unsupported'),
        ('Plain', 'warning'),
    ]


@pytest.mark.parametrize('tier', [1, 2, 3, 'unsupported'])
def test_json_report_keeps_the_support_tier(tier):
    assert parse_json_report(_json([], tier=tier), 0).tier == tier


@pytest.mark.parametrize('text, returncode', [
    ('not json', 0),
    ('[]', 0),
    (json.dumps({'tier': 1}), 0),
    (json.dumps({'findings': []}), 0),
    (json.dumps({'findings': {}, 'tier': 1}), 0),
    (json.dumps({'findings': [], 'tier': 4}), 0),
    (json.dumps({'findings': [], 'tier': 1}), 2),
    (json.dumps({'findings': [], 'tier': 1}), 1),
    (json.dumps({'findings': ['text'], 'tier': 1}), 0),
    (json.dumps({'findings': [{'text': 5}], 'tier': 1}), 0),
    (json.dumps({'findings': [{'text': '  \n '}], 'tier': 1}), 0),
    (json.dumps({'findings': [{'text': 'T', 'remediation': 'run it'}], 'tier': 1}), 0),
    (json.dumps({'findings': [{'text': 'T', 'remediation': {'commands': 'x'}}], 'tier': 1}), 0),
    (json.dumps({'findings': [{'text': 'T', 'remediation': {'commands': [1]}}], 'tier': 1}), 0),
    (json.dumps({'findings': [{'text': 'T', 'remediation': {'text': 7}}], 'tier': 1}), 0),
])
def test_json_report_rejects_malformed_documents(text, returncode):
    with pytest.raises(DoctorError, match='Invalid Homebrew diagnostic JSON'):
        parse_json_report(text, returncode)


# ── DoctorService ───────────────────────────────────────────────────────────


def _service(runner, state_db=None, clock=None, now=lambda: 1000.0):
    ticks = clock if clock is not None else (lambda: 0.0)
    return DoctorService(runner, clock=ticks, state_db=state_db, now=now)


def test_load_reuses_the_in_memory_report_within_the_ttl():
    runner = _Runner(stdout='Ready to brew', stderr='', returncode=0)
    now = [0.0]
    service = _service(runner, clock=lambda: now[0])
    first = service.load()
    now[0] = REPORT_TTL - 1
    assert service.load() is first
    assert runner.calls == 1


def test_load_runs_again_once_the_ttl_has_passed():
    runner = _Runner(stdout='Ready to brew', stderr='', returncode=0)
    now = [0.0]
    service = _service(runner, clock=lambda: now[0])
    service.load()
    now[0] = REPORT_TTL
    service.load()
    assert runner.calls == 2


def test_load_force_bypasses_memory_and_the_database():
    db = _FakeStateDb()
    runner = _Runner(stdout='Ready to brew', stderr='', returncode=0)
    service = _service(runner, state_db=db)
    service.load()
    service.load(force=True)
    assert runner.calls == 2
    assert len(db.get_calls) == 1  # only the first, unforced, load asked


def test_load_serves_a_fresh_database_report_without_running_brew():
    db = _FakeStateDb(cached={
        'stdout': _json([{'text': 'Cached title\nbody'}]),
        'returncode': 1,
        'doctor_json': True,
    })
    runner = _Runner(stdout='', stderr='', returncode=0)
    report = _service(runner, state_db=db).load()
    assert report.issues[0].title == 'Cached title'
    assert runner.calls == 0
    assert db.get_calls == [('doctor_report', REPORT_TTL, 1000.0)]


def test_load_parses_a_cached_text_payload_with_the_text_parser():
    db = _FakeStateDb(cached={'stdout': 'Warning: Cached text\n  brew cleanup\n', 'returncode': 1})
    runner = _Runner(stdout='', stderr='', returncode=0)
    report = _service(runner, state_db=db).load()
    assert report.issues[0].title == 'Cached text'
    assert runner.calls == 0


def test_load_appends_cached_stderr_to_the_report_and_keeps_it_as_warnings():
    db = _FakeStateDb(cached={'stdout': 'Ready to brew', 'returncode': 0, 'stderr': 'Extra warning'})
    report = _service(_Runner(stdout='', stderr='', returncode=0), state_db=db).load()
    assert report.raw_output == 'Ready to brew\n\nExtra warning'
    assert report.warnings == 'Extra warning'


def test_load_ignores_a_stale_database_report():
    db = _FakeStateDb(cached={'stdout': 'Warning: Old\n  x\n', 'returncode': 1}, stale=True)
    runner = _Runner(stdout='Ready to brew', stderr='', returncode=0)
    report = _service(runner, state_db=db).load()
    assert report.issues == ()
    assert runner.calls == 1


@pytest.mark.parametrize('payload', [
    'not a dict',
    {'stdout': 'garbage that is not json', 'returncode': 0, 'doctor_json': True},
    {'stdout': '', 'returncode': 9},
])
def test_load_falls_back_to_brew_when_the_cached_payload_is_unusable(payload):
    db = _FakeStateDb(cached=payload)
    runner = _Runner(stdout='Ready to brew', stderr='', returncode=0)
    report = _service(runner, state_db=db).load()
    assert report.raw_output == 'Ready to brew'
    assert runner.calls == 1


def test_load_stores_the_raw_result_in_the_database_after_a_run():
    db = _FakeStateDb()
    runner = _Runner(stdout='Warning: W\n  x\n', stderr='note', returncode=1, doctor_json=False)
    _service(runner, state_db=db).load()
    assert db.set_calls == [('doctor_report', {
        'stdout': 'Warning: W\n  x\n',
        'returncode': 1,
        'stderr': 'note',
        'doctor_json': False,
    })]


def test_load_records_the_json_flag_so_a_cached_report_reparses_as_json():
    db = _FakeStateDb()
    runner = _Runner(stdout=_json([]), stderr='', returncode=0, doctor_json=True)
    _service(runner, state_db=db).load()
    assert db.set_calls[0][1]['doctor_json'] is True


def test_load_does_not_store_a_failed_run():
    db = _FakeStateDb()
    runner = _Runner(stdout='nope', stderr='', returncode=2)
    with pytest.raises(DoctorError):
        _service(runner, state_db=db).load()
    assert db.set_calls == []


def test_load_error_carries_stderr_and_leaves_no_cached_report():
    runner = _Runner(stdout='nope', stderr='brew: command not found', returncode=2)
    service = _service(runner)
    with pytest.raises(DoctorError, match='brew: command not found'):
        service.load()
    with pytest.raises(DoctorError):
        service.load()
    assert runner.calls == 2


def test_load_tolerates_a_result_with_no_stdout_or_stderr_attributes():
    runner = _Runner(stdout=None, returncode=0)
    report = _service(runner).load()
    assert report.issues == ()


def test_set_state_db_takes_effect_on_the_next_load():
    runner = _Runner(stdout='Ready to brew', stderr='', returncode=0)
    service = _service(runner)
    db = _FakeStateDb()
    service.set_state_db(db)
    service.load()
    assert len(db.set_calls) == 1


# ── export_text (saved report file) ─────────────────────────────────────────

RAW_HEADING = '\n\nRaw output:\n'


def test_export_ends_with_the_raw_output_unchanged():
    # Paths, blank lines, stderr progress and the missing final newline all stay.
    runner = _Runner(stdout='Warning: Stray dylibs\n  /home/me/lib/a.dylib\n\n',
                     stderr='==> Downloading https://example.org\n\n  ünïcode  ', returncode=1)
    report = _service(runner).load()

    _summary, raw = export_text(report).split(RAW_HEADING, 1)

    assert raw == report.raw_output
    assert runner.calls == 1


def test_export_lists_the_structured_findings_and_support_tier():
    report = parse_json_report(_json([
        {'text': 'Old Xcode\nUpdate it.', 'tier': 1,
         'remediation': {'text': '', 'commands': ['brew cleanup']}},
        {'text': 'Unsupported system', 'tier': 3},
    ], tier=3), 1)

    summary, raw = export_text(report).split(RAW_HEADING, 1)

    assert summary == (
        'Tavern Brew Doctor report\n'
        'Support tier: 3\n'
        '\n'
        'Findings: 2\n'
        '\n'
        '[unsupported] Unsupported system\n'
        '\n'
        '[warning] Old Xcode\n'
        '  Update it.\n'
        '  You can solve this by running:\n'
        '    brew cleanup'
    )
    assert raw == report.raw_output


def test_export_of_a_healthy_text_report_has_no_findings_or_tier():
    report = parse_report('Your system is ready to brew.', 0)
    assert export_text(report) == (
        'Tavern Brew Doctor report\n\nFindings: 0\n\nRaw output:\nYour system is ready to brew.')


def test_export_of_a_report_with_empty_raw_output():
    report = _service(_Runner(stdout='', returncode=0)).load()
    assert report.raw_output == ''
    assert export_text(report) == 'Tavern Brew Doctor report\n\nFindings: 0\n\nRaw output:\n'


def test_a_finding_cannot_imitate_the_raw_output_heading():
    report = parse_report('Warning: Odd\nfirst\n\nRaw output:\nfake\n', 1)
    assert export_text(report).split(RAW_HEADING, 1)[1] == report.raw_output
