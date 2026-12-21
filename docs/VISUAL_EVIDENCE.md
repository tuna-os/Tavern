# Visual evidence receipts

Screenshots only count when they say which artifact and scenario they show.
`tools/visual_evidence.py` is the acceptance oracle for that (#315).

## Lanes

| Lane | What is photographed | Source binding |
|---|---|---|
| `published-artifact` | The published `org.tunaos.tavern` Flatpak from FlatPark | always `unknown`; never inferred from the checked-out PR |
| `candidate-build` | A bundle built from the checked-out commit and installed from that bundle | `bundle-built-from-commit`, with bundle SHA-256 and commit |

A good published screenshot never qualifies a candidate. Each lane reports
its own result.

Until the published package includes #501, its missing app-state readback is
reported as `UNVERIFIED`, not as a pass. Other published-lane failures remain
visible and fail the check. The published lane does not gate candidate build
or capture.

## Scenarios

- `no-homebrew`: app reports `brew_available=false`, the missing-Homebrew
  banner shows, the no-Homebrew message is present, and the expected `browse`
  screen is visible. GitHub's Ubuntu images ship Homebrew, so both lanes hide
  it: `flatpak run --no-talk-name=org.freedesktop.Flatpak` stops the app from
  running host commands, and `--nofilesystem=/home/linuxbrew` removes the
  prefix from the sandbox.
- `populated-fixture`: the app loads a fixed fixture catalog. This is fixture
  state, not a real supported host with Homebrew; it must also show the
  expected `browse` screen.

## Verification

```bash
python3 tools/visual_evidence.py verify --receipt out/receipt.json \
  --out-dir out --lane candidate-build --scenario no-homebrew \
  --run-id "$GITHUB_RUN_ID" --run-attempt "$GITHUB_RUN_ATTEMPT" \
  --runtime "$EXPECTED_RUNTIME" \
  --runtime-commit "$EXPECTED_RUNTIME_COMMIT" \
  --source-sha "$GITHUB_SHA" --bundle-sha256 "$BUNDLE_SHA256"
```

`--runtime` is required for both lanes. `--source-sha` and `--bundle-sha256`
are required for `candidate-build`. The command also exits 1 if any of them
is missing or empty. `--runtime-commit` is also required and must match the
commit of the installed runtime.

The published lane may pass `--allow-unverified-published` while older
published builds lack app-state readback. The verifier then returns exit code
2 and prints `UNVERIFIED`; it still rejects artifact, frame, capture-window,
failure, or cleanup problems. Candidate verification never uses this option.

The command exits 1 if any of these is true:

- The lane, scenario or run is wrong.
- A published package replaces the expected one.
- The app, runtime, source or bundle digest is wrong.
- The runtime commit is missing or differs from the installed runtime.
- The app readback is missing its expected screen or reports another screen.
- A PNG is malformed, cannot be decoded, has dimensions that differ from the
  receipt, or does not match the receipt hash.
- The output directory holds extra images.
- The selected X11 window is missing or is not Tavern's window.
- The screen shows a load or error state.
- The app-state readback or expected message is missing (unless the published
  lane explicitly opts into the unverified outcome below).
- Frames are missing.
- The receipt records failures, including any that `capture-window` reported.
- The cleanup result is missing.

## Freshness and limits

A receipt is JSON (schema 1) with a fixed list of fields. The fields are lane,
scenario, run id, run try number, artifact, source, environment, state, frame
hashes, failures and cleanup. It holds no environment dump, secrets or user data.
Its `environment.render` records `$DISPLAY` (or `unknown`), each PNG's IHDR
frame dimensions, and the `xdpyinfo` screen dimensions when available (or
`unknown`).

Use a fresh output directory for each run. The verifier never accepts
committed `docs/screenshots/` images as evidence, and CI never updates them.
Not run yet: any interaction with the app and its readback (the lanes only
look at the first screen), the populated fixture scenario (the app has no
fixture catalog), a real supported host with Homebrew, other desktops, and
other architectures.

## App-state readback

Set `TAVERN_VISUAL_STATE_FILE=<path>` and the window writes what it shows
(`window_owner`, `screen`, `brew_available`, `brew_missing_banner_revealed`,
`no_homebrew_message`) to that path. The capture command also records the X11
window ID, GTK application ID and WM_CLASS from the live display using the
shared action's app-PID, descendant-PID, then class-fallback selection order.
The recorded ID must remain stable and belong to Tavern while the action runs.
`no_homebrew_message` contains the revealed banner's actual title. The
`no-homebrew` verifier requires the expected title, “Homebrew is not installed.
Tavern requires Homebrew to install and manage packages.”; another non-empty
title does not pass.
If you leave the readback variable unset, the app writes nothing. The readback
never writes `fixture_loaded`: the `populated-fixture` scenario has no fixture
catalog in the app yet, so it cannot pass.

### Window identity

GTK sets `_GTK_APPLICATION_ID` only when the app registers on a session bus,
which a CI runner may not have. `capture-window.json` therefore records which
property identified the window, in `identity`:

- `gtk-application-id`: the property is present and is `org.tunaos.tavern`. If
  it names another app, the window is rejected, whatever its class.
- `wm-class`: the property is absent (`application_id` is `null`) and the
  WM_CLASS is `tavern`, the program name, or the app ID. This is the weaker
  evidence.

### Capture errors

The shared action discards the output and exit code of `capture-window`, so
the action can pass although the command failed. The command writes both to
`capture-window-status.json` as `exit_status` and `error`. `receipt` copies
the error to `failures`; a missing status file is also a failure. A normal
capture ends when the action sends SIGTERM: `exit_status` is 143 and `error`
is `null`.

## Workflow

`.github/workflows/screenshots.yml` runs three jobs, all with
`contents: read` only. The published lane is independent of the candidate
jobs, but `candidate-capture` needs `candidate-build`'s bundle, so a build
failure skips capture. It runs on manual dispatch and on PRs touching
`src/`, `data/`, `po/`, the manifest, `meson.build`,
`tools/visual_evidence.py` or the workflow.

- `published-artifact`: installs the published app from FlatPark and captures
  it. Source binding is `unknown`. A lane with missing state is explicitly
  reported as unverified, never passed. Verification output is retained in
  `verify.log`, including failures. Its runtime ref and commit
  are checked against the runtime installed for that published app, rather
  than assuming the current candidate's runtime.
- `candidate-build`: builds `org.tunaos.tavern.json` into a bundle in the
  `flatpak-builder` container and records its SHA-256.
- `candidate-capture`: downloads that bundle, checks the digest, installs it
  with `flatpak install --bundle` (only Flathub is added, for the runtime, so
  there is no FlatPark remote to fall back to), captures it and verifies the
  `candidate-build` lane receipt bound to `github.sha` and the digest.

Each capture job writes to `$RUNNER_TEMP/evidence/<lane>/` (PNG, `state.json`,
`capture-window.json`, `capture-window-status.json`, `receipt.json`,
`manifest.json`, `verify.log`) with `tools/visual_evidence.py receipt`, always runs `verify`, and uploads that
directory as `screenshots-<lane>` even on failure. `receipt` never invents
state: a missing `state.json` leaves app assertions empty and verification
fails.

Not run yet: interaction with readback, `populated-fixture` (no fixture catalog
in the app) and a real host with Homebrew.
