# Tavern Roadmap

**Last updated**: 2026-12-14

Part of the [TunaOS](https://tunaos.org) ecosystem.

## Done

- ✅ Brewfile support — open, display, bulk install/remove
- ✅ Filter macOS-only Casks on Linux
- ✅ Icons and screenshots for packages
- ✅ Discover section (replaced reverse-alphabetical "Recently Added")
- ✅ Tap Manager — add, remove, update, list taps; view tap contents; trust status
- ✅ Related Packages — dependencies, same-tap siblings, and versioned variants on the details page
- ✅ Version pinning — pin/unpin formulae and casks; pinned packages excluded from update prompts
- ✅ Preferences and Keyboard Shortcuts dialogs; header-bar search (Ctrl+F)
- ✅ Indexed search off the main thread ([#49](https://github.com/tuna-os/Tavern/issues/49))
- ✅ Font cask previews ([#39](https://github.com/tuna-os/Tavern/issues/39))
- ✅ Read-only Brew Doctor report, retry, raw output, and copy (#170 phase 1, #176)
- ✅ Homebrew 7 diagnostics, security scans, install previews, user services, and cleanup previews (#177)
- ✅ Complete Brewfile source preservation and confirmed tasks; no automatic tap changes on open (#113)
- ✅ Explicit historical formula installs through `brew version-install`
- ✅ Released version `v0.1.64` with Homebrew 7 maintenance and repair cache freshness (#178)
- ✅ Prioritize system bins over Homebrew in PATH (Bluefin parity) (#281)
- ✅ Missing Homebrew detection, interactive terminal install offer, and live detection retry (#281)
- ✅ Released version `v0.1.65` with system-first PATH ordering and missing-brew onboard dialog
- ✅ Brew Doctor two-column layout and queued fixes for single `brew` commands (#241, #319)
- ✅ Focused backend state tests (#153) and one owner for catalog and package state, `CatalogStore` (#172)
- ✅ GitHub Releases no longer stall behind tags; the Release workflow checks each channel after it publishes (#104)

## Release health

Tavern's distribution channels use one release contract.
The latest GitHub Release is on the
[releases page](https://github.com/tuna-os/Tavern/releases).

A new version is stable across all channels only when it passes the
release-parity gate. The `Verify release parity` job checks each tag
([Releasing Tavern](docs/RELEASING.md#release-parity-gate)). The gate means:

- choose one intentional promotion event and source commit as the canonical
  version;
- produce matching GitHub Release, Flatpak OCI, Homebrew cask, AppImage, and
  macOS artifacts from that promotion;
- record artifact/version verification for every supported channel; and
- reconcile or clearly mark tags that do not represent a published release.

Success means a user can identify the current stable version and obtain the
same release through every supported install path. Until this gate passes,
new tags alone are not evidence of a stable release.

## Planned

- **Release parity** — make the `Verify release parity` job pass for each release.
  #436 tracks the removal of the retired Flatpak OCI channel from the gate.
- **Brew Doctor** — report export (save the raw output to a file) per the [implementation proposal](docs/BREW_DOCTOR_PROPOSAL.md) (#442).
- **Performance** — measure the proposals in #171 before changing search,
  list widgets, or cache policy. Keep feature and performance work incremental.
- **Cask lifecycle steps** — assess Homebrew 7 declarative steps in the org tap before Ruby flight hooks expire in December 2027.
- **Local icon/screenshot cache** — ORAS-based database for faster loads

## Maintenance policy

Tavern stays a standalone Python and GTK application. A Rust rewrite needs a
measured product benefit and a separate migration proposal. Shared release
tools can serve multiple languages without an application rewrite.
Small native components are an option for measured CPU bottlenecks. First
improve the algorithm, then compare a native prototype with the Python path.
Keep a narrow data interface and equivalent behavior tests. Include Linux,
macOS, and Flatpak build costs in the decision. Network waits and excess UI
work need design fixes regardless of language.
Use current stable dependencies and keep development and production manifests
aligned. Validate updates with both test jobs and the Flatpak build.
Keep quality checks tied to real behavior; empty scorecard files are not work.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).
