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
- `no-homebrew-search`: the same host state, but the capture first presses
  Ctrl+F and the app must report that it moved from `browse` to `search`. The
  banner and its message must still show. The receipt must hold a complete
  [interaction record](#interaction-record). Only the candidate lane runs it.
- `populated-fixture`: the app runs its normal loading code against a fixed
  catalog and a stub `brew`, without network (see [Fixture mode](#fixture-mode)).
  The app must show the `browse` screen with its content, hide the
  missing-Homebrew banner, and report exactly the packages of the fixture. Here
  `brew_available=true` means that the app found the stub. This is fixture
  state: it does not show that Tavern works on a real supported host with
  Homebrew. Only the candidate lane runs it.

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
commit of the installed runtime. `--fixture-dir` is required for
`populated-fixture`: it names the checked-out fixture directory.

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
- The scenario needs an interaction and its record is missing or incomplete,
  has the wrong screen before or after, lacks app readback, or finished after
  the frame was captured.
- The scenario is `populated-fixture` and the reported package lists or the
  fixture file digests differ from the checkout, or the fixture cannot be read.
- The scenario is `no-homebrew` or `no-homebrew-search` and the state holds
  `fixture_loaded`, `fixture` or `fixture_files`.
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
Not run yet: a real supported host with Homebrew, other desktops, and other
architectures. The fixture scenario does not replace any of them.
The published lane looks only at the first screen: it does not run the
interaction or the fixture.

## App-state readback

Set `TAVERN_VISUAL_STATE_FILE=<path>` and the window writes what it shows
(`window_owner`, `screen`, `brew_available`, `brew_missing_banner_revealed`,
`no_homebrew_message`) to that path. It writes the file again on each page
change, and each time the catalog, installed or outdated packages change, so the
last file shows the settled state. The capture command also records the X11
window ID, GTK application ID and WM_CLASS from the live display using the
shared action's app-PID, descendant-PID, then class-fallback selection order.
The recorded ID must remain stable and belong to Tavern while the action runs.
`no_homebrew_message` contains the revealed banner's actual title. The
`no-homebrew` and `no-homebrew-search` scenarios require the expected title, “Homebrew is not installed.
Tavern requires Homebrew to install and manage packages.”; another non-empty
title does not pass.
If you leave the readback variable unset, the app writes nothing.

### Fixture mode

Set `TAVERN_VISUAL_FIXTURE_DIR=<directory>` and the app uses that directory in
place of Homebrew. `tools/fixtures/visual-populated/` is the fixture for the
`populated-fixture` scenario. It is not installed with the app. It has:

- `formulae.json` and `casks.json`: a small catalog in the Homebrew API format.
  Each description starts with `Fixture:`, so the screenshot shows it too.
- `brew`: a stub that answers the read commands of the app's startup with fixed
  output. It refuses all other commands, such as `install`, with exit code 1.

In this mode:

- Each `brew` command runs the stub directly, also in Flatpak. If the stub is
  missing or not executable, the app reports that Homebrew is missing. It never
  looks for a real Homebrew and does not scan the host's taps.
- The app uses a new temporary cache with the fixture catalog in it, and removes
  the cache at shutdown. It does not read or write the user's cache. If it cannot
  read the catalog, it logs an error and shows no window, so the capture fails.
- The readback also has `fixture`, with sorted name lists for `formulae`,
  `casks`, `installed` and `outdated`, and `fixture_loaded`. The lists come from
  the running backend, not from the fixture files. `fixture_loaded` is true only
  when the catalog names equal those in the files and the browse page shows its
  content.

If you leave the variable unset, nothing changes, and the readback has neither
key, so it holds no package names of the user.

`receipt --fixture-dir` records the SHA-256 of each fixture file in
`state.fixture_files`. `verify --fixture-dir` compares these digests with the
checkout. It also reads the names from the checked-out JSON files, runs the
checked-out stub, and compares the result with `state.fixture`.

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

### Interaction record

`capture-window --interaction search --state-file <state.json>` drives the app
once. After it identifies the window, it waits until the app reports `browse`
(at most `--timeout` seconds), focuses the window and presses Ctrl+F through
XTEST. Then it waits up to 5 seconds for the app to report `search`, and tries
at most 3 times. The window checks continue during all of this.

It writes `interaction.json` next to `capture-window.json`:

- `action`: `key ctrl+f`.
- `attempts`, and `failed_attempts` with the error of each failed attempt.
- `before` and `after`: the app-state readback on each side of the key press.
- `completed_at`: when the app reported `search`, in epoch seconds.

The file exists from the start with `completed_at` set to `null`, so a timeout
or an early SIGTERM leaves an incomplete record. Both also put an error in
`capture-window-status.json`. `receipt --interaction-file` copies the record to
`state.interaction`. It records a failure if the file is missing or unreadable,
or if `completed_at` is later than the modification time of the PNG.

## Workflow

`.github/workflows/screenshots.yml` runs three jobs, all with
`contents: read` only. The published lane is independent of the candidate
jobs, but `candidate-capture` needs `candidate-build`'s bundle, so a build
failure skips capture. It runs on manual dispatch and on PRs touching
`src/`, `data/`, `po/`, the manifest, `meson.build`,
`tools/visual_evidence.py`, `tools/fixtures/` or the workflow.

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
  `candidate-build` lane receipt bound to `github.sha` and the digest. It is a
  matrix with one leg for each of `no-homebrew`, `no-homebrew-search` and
  `populated-fixture`. All legs install the same bundle, and one failed leg does
  not stop the others.
  The search leg waits 30 seconds before the frame, not 15, so that the
  interaction finishes and the page paints first. Only the fixture leg sets
  `TAVERN_VISUAL_FIXTURE_DIR`, with read-only access to that directory and with
  `--unshare=network`. It hides the runner's Homebrew as the other legs do.

Each capture job writes to its own directory in `$RUNNER_TEMP/evidence/` (PNG,
`state.json`, `capture-window.json`, `capture-window-status.json`,
`receipt.json`, `manifest.json`, `verify.log`, and `interaction.json` on the
search leg) with `tools/visual_evidence.py receipt`, always runs `verify`, and
uploads that directory even on failure. The artifacts are
`screenshots-published-artifact`, `screenshots-candidate-build-no-homebrew`,
`screenshots-candidate-build-no-homebrew-search` and
`screenshots-candidate-build-populated-fixture`. `receipt` never invents
state: a missing `state.json` leaves app assertions empty and verification
fails.

Not run yet: a real host with Homebrew. The published lane does not run the
interaction or the fixture, because the published package has no readback yet.
It stays `UNVERIFIED` until that package has one.
