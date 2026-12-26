#!/usr/bin/env bash
# Usage: annotate-pytest-failure.sh LOG TITLE
# Prints a GitHub error annotation naming what broke in a pytest log.

# pytest's summary comes last, after captured output that can look like it
# (log records start with "ERROR "), so match only lines naming a test file.
report=$(grep -E '^(FAILED|ERROR) tests/' "$1")
# No summary after a crash. The crash line also carries the running test's name.
[[ $report ]] ||
  report=$(sed -n '/Fatal Python error/,$p' "$1" | grep -E 'Fatal Python error|^ +File "')
[[ $report ]] || report=$(tail -n 30 "$1")
report=$(head -n 40 <<<"$report")
report=${report//'%'/%25}
echo "::error title=$2::${report//$'\n'/%0A}"
