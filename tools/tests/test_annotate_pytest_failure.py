"""The CI failure annotation must name what broke (tests.yml, #534)."""

import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "annotate-pytest-failure.sh"


def annotate(tmp_path, log, title="pytest failure"):
    path = tmp_path / "pytest.log"
    path.write_text(log)
    out = subprocess.run(
        ["bash", str(SCRIPT), str(path), title],
        check=True, capture_output=True, text=True,
    ).stdout
    prefix = f"::error title={title}::"
    assert out.startswith(prefix)
    assert out.count("\n") == 1
    return out[len(prefix):-1].split("%0A")


def test_summary_survives_noisy_captured_output(tmp_path):
    log = (
        "ERROR    root:test_y.py:3 retry 0\n" * 45
        + '  File "noise.py", line 1, in f\n' * 45
        + "FAILED tests/test_y.py::test_culprit - assert 100% == 0\n"
        + "ERROR tests/test_z.py - ImportError\n"
    )
    assert annotate(tmp_path, log) == [
        "FAILED tests/test_y.py::test_culprit - assert 100%25 == 0",
        "ERROR tests/test_z.py - ImportError",
    ]


def test_crash_names_the_running_test_and_its_frames(tmp_path):
    log = (
        '  File "earlier.py", line 1, in logged\n' * 45
        + "tests/test_y.py::test_boom Fatal Python error: Segmentation fault\n"
        + "\n"
        + "Current thread 0x1 (most recent call first):\n"
        + '  File "tests/test_y.py", line 2 in test_boom\n'
    )
    assert annotate(tmp_path, log) == [
        "tests/test_y.py::test_boom Fatal Python error: Segmentation fault",
        '  File "tests/test_y.py", line 2 in test_boom',
    ]


def test_without_summary_or_crash_the_log_tail_is_reported(tmp_path):
    log = (
        "ERROR    root:test_y.py:3 retry 0\n"
        + '  File "noise.py", line 1, in f\n'
        + "".join(f"line {i}\n" for i in range(40))
        + "xvfb-run: error: Xvfb failed to start\n"
    )
    report = annotate(tmp_path, log, "pytest failure (Flatpak sandbox)")
    assert report[0] == "line 11"
    assert report[-1] == "xvfb-run: error: Xvfb failed to start"
    assert len(report) == 30
