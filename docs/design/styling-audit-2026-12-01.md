# Tavern styling audit, 2026-12-01

Rubric: GNOME HIG and libadwaita conventions (6/12/18/24 spacing rhythm,
`AdwDialog`, `AdwStatusPage`, `AdwActionRow`, named colors, 360sp minimum).
File and line references point at base commit `86f9aea`, before the fix PR.

## Method and limits

What was verified by running the app:

- Built with meson and ran the real app (libadwaita 1.10, GTK 4.24, Cairo
  renderer) under Xvfb with live Homebrew data.
- Screenshots in light and dark (`ADW_DEBUG_COLOR_SCHEME`), wide (1100x750)
  and narrow (360).
- Measured each page's minimum width with `Gtk.Widget.measure`.
- Re-built after the fixes and re-captured the changed screens.

What was not verified. Treat these as static findings only:

- No window manager or GNOME Shell. Narrow screenshots resize the X window
  without a WM, so they show clipping, not the enlarged window a WM would give.
- Not captured: Add Tap and Trust dialogs, version history, lightbox, About
  dialog, populated task panel, Installed empty state, Homebrew-missing
  banner, Brewfile with packages, populated Stats dialog, error states.
- No Orca run, no high-contrast theme, no RTL, no non-English locale.
  Accessibility findings come from reading the code and the accessibility tree
  names, not from a screen reader.
- App and Devel icons were read as SVG source. They were not reviewed rendered
  at small sizes.

Status key: **Fixed** means fixed in the companion PR. **Open** means in the
tracking issue. **Judgment** means a design decision for the maintainer.

## Evidence

| Image | Shows |
| --- | --- |
| `audit/before-search-light.png` | Search filter pills almost invisible (S1) |
| `audit/before-details-light.png`, `audit/before-details-dark.png` | Details Install button washed out or outlined (S1) |
| `audit/after-search-details-light.png` | Same screens after the fix |
| `audit/before-narrow-360-tile-doctor-tap.png` | At 360: tile clipped, Doctor clipped, Add Tap invisible |
| `audit/after-narrow-360-tile-doctor-tap.png` | Same screens after the fix |
| `audit/before-window-min-width-600.png` | Window still clipped at 600px because of the Doctor page (W1) |
| `audit/before-installed-light.png` | Installed toolbar wider than its content |
| `audit/before-doctor-light.png` | Doctor two-column layout and red stderr text |
| `audit/before-maintenance-dark.png` | Maintenance buttons are icon-only and unlabeled |
| `audit/after-widgets-{360,default}-{light,dark}.png` | Standard widgets for B1, W6, D2, D4, PD1, M1 and focus rings for G6 |
| `audit/after-dialog-focus-{360,800}.png` | Keyboard focus in dialogs, light above dark: command output, Add Tap entry, task row, lightbox (G6) |
| `audit/after-441-360.png`, `audit/after-441-default.png` | Details error, Brewfile, Doctor, Taps and Stats after #441, light and dark |
| `audit/before-narrow-439-360-light.png` | At 360: Taps (twice), Installed, details and Brewfile before #439 |
| `audit/after-narrow-439-{360,default}-{light,dark}.png` | Taps (list closed and, at 360, open), Installed, details and Brewfile after #439 |
| `audit/browse-dark.png`, `audit/task-panel-empty-dark.png`, `audit/menu-dark.png` | Dark reference captures |

## Cross-cutting findings (style.css, tiles, shared)

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| S1 | P1 | `src/style.css:121`, used at `search-page.blp:84,91,98`, `package-details.blp:121,133,140,418`, `tap-page.blp:36`, `maintenance_page.py:54,105` | Custom `.pill` replaces libadwaita's button `.pill`. It sets a 15% tint background with `@accent_fg_color` text, so suggested pills render white on near-white (light) or as outlines (dark). Install, Update, Add Tap, Scan and the Search filter toggles look disabled. | Rename the label variant to `.status-pill`; stop styling `.pill` | Fixed |
| S2 | P1 | `src/style.css:10` | `.package-tile label { color: @window_fg_color }` overrides the text color of every label inside a tile, including the Install and Update button text (dark on blue), type badges and the Installed pill. | Delete the rule | Fixed |
| S3 | P1 | `package-tile.blp:22-23,129`, `style.css:5` | Tile minimum width was 369px. The narrow pages leave 344px, so the Install button clips at 360. | Drop icon margin, shrink the icon box to 48, pill padding 12. Now 341px. | Fixed |
| S4 | P1 | `package-details.blp:441-475` (variants and related flows, 24px page margin) | Tile minimum is 341px but only 312px are left on the details page at 360. Related and Other Versions tiles still clip. | Add a narrow margin of 8 or 12, or a compact tile layout (Install icon button) | Fixed (#439: 8px narrow margin; the hidden progress bar no longer sets the tile minimum) |
| S5 | P2 | `src/style.css:31` | `.badge` text used `@accent_fg_color` (white) on a 18% tint. Visible only because `.type-badge` overrides it; Doctor severity badge inherits it. | Use `@accent_color` | Fixed |
| S6 | P2 | `src/style.css:90-100` | Redefines `.success`, `.error` and `.warning`. libadwaita already provides them with correct contrast. | Delete | Fixed |
| S7 | P2 | `src/style.css:142-150` | Forces `#ffffff` text on suggested and destructive buttons. Breaks custom accent colors that need dark text. | Delete | Fixed |
| S8 | P3 | `src/style.css:16,27,80,167,233` | Hardcoded `rgba(0,0,0,...)` shadows. No named color exists, but use one `alpha(black, x)` token set. | Consolidate | Fixed |
| S9 | P3 | `src/style.css:104` | `.medium-pill` duplicates libadwaita `.pill` with different padding (4/18) and its own hover filter. | Use `.pill` plus `.suggested-action`; drop `filter: brightness` | Fixed (kept compact class; dropped custom hover/active effects) |
| S10 | P3 | `package_tile.py:121` | `.formula-badge` is toggled in code but has no CSS rule. | Add a rule or remove the toggles | Fixed |
| S11 | P3 | `package-tile.blp:31`, `package-details.blp:74` | `icon-dropshadow` (a `filter: drop-shadow`) is applied to symbolic fallback icons. It looks muddy on dark and costs a render pass per tile. | Apply only to full-color art | Fixed |
| S12 | P2 | `package-tile.blp:27` | Every formula without art uses the same dark symbolic gear `application-x-executable-symbolic` at 48px. It is heavy next to colored icons (see `audit/browse-dark.png`). | Generate a letter or color avatar, or use a lighter `package-x-generic` | Fixed (dimmed generic package icon) |
| S13 | P2 | `package-tile.blp:146` vs `package-details.blp:127` | Tile Remove is a plain pill; details Remove is `destructive-action`. | Pick one. HIG suggests plain button plus a confirm. | Fixed (plain Remove on tile and details) |
| S14 | P3 | `browse-page.blp:74,83` and 8 more (`margin-start: 4` on headings) | Heading alignment hack against card edges. | Align with the FlowBox margin instead | Fixed |
| S15 | P2 | `browse/search/tap max-children 3`, `installed 2`, `brewfile 4` | Column counts differ per page, so tiles change width page to page. | One shared policy | Fixed (one to three columns on every tile page) |
| S16 | P2 | `tap_page.py:143,277-281,437-559`, `package_details.py:154`, `doctor_page.py` | Many user strings are not wrapped in `_()` (tap toasts, f-strings, package type). | Wrap and use `.format()` | Fixed (#441) |

## Window and header (`window.blp`)

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| W1 | P1 | `window.blp:149`, `doctor-page.blp:93` | Window minimum width was 613px, although `width-request` is 360. `AdwViewStack` measures every page, and the Doctor page needed 613px. | See D1 | Fixed |
| W2 | P3 | `window.blp:15` | Under 600sp the view switcher is hidden and the header bar has no title. | Show `AdwWindowTitle` at narrow widths | Fixed |
| W3 | P3 | `window.blp:82-87` | `label: _("")` is a translatable empty string. gettext returns the PO header for it. | Remove the property | Fixed |
| W4 | P3 | `style.css` `.task-header-button` | 999px radius on one flat header button; the others use the standard shape. | Drop the class | Fixed (dropped the class) |
| W5 | P3 | `window.blp:208` | "Maintenance…" has an ellipsis but opens a page. | Remove the ellipsis (changes msgid) | Fixed |
| W6 | P2 | `window.blp:109-136`, `browse-page.blp:28`, `installed-page.blp:28`, `package-details.blp:25`, `brewfile-page.blp:15` | Five hand-built spinner screens; Installed has no text. | `AdwStatusPage` with a spinner (`AdwSpinner` on 1.6+) | Fixed (spinner paintable on 1.6+, running `GtkSpinner` before that) |

## Browse and Search

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| B1 | P2 | `search-page.blp:41` | Custom `GtkText` in a `.search-box` frame, with its own focus ring, instead of `GtkSearchEntry`. It has no accessible label. Installed uses a real `SearchEntry`. | Use `SearchEntry` in the search bar pattern | Fixed |
| B2 | P3 | `search-page.blp:142-145` | Bottom margin 30 and 40 off the scale. | 24 | Fixed |
| B3 | P3 | `search_page.py:46` | The filter `MenuButton` next to the pills is a bare square that looks disabled while the query is empty. | Flat style, label "Filters" | Fixed |
| B4 | P3 | `search-page.blp:74-78` | Filter row margins 4 and 8. | 6/12 | Fixed |

## Installed

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| I1 | P2 | `installed-page.blp:58-70` vs `76-79` | The search toolbar is not clamped, while the list is clamped; at 1100px the search box spans the window and the tiles sit in the middle. At narrow width only the list margin changed. | Put the toolbar inside the same `AdwClamp`; narrow margin now applied | Fixed (#439) |
| I2 | P3 | `installed-page.blp:63-64` | Toolbar margins 10 and 2. | 12 and 6 | Fixed |
| I3 | P3 | `installed_page.py:49-55` | Two dropdowns and a filter button on one line at 360. Not checked at 360 because of the window minimum. | Stack the controls below search at the narrow breakpoint; dropdown labels ellipsize to fit. | Fixed |

## Taps

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| T1 | P1 | `tap-page.blp:13-14` | Under 600sp the tap sidebar is hidden with no replacement. A narrow user cannot choose a tap. | `AdwNavigationSplitView` or a dropdown at narrow width | Fixed (#439: overlay sidebar opened by a Choose Tap button) |
| T2 | P2 | `tap-page.blp:68-81` | Add and Remove buttons: tooltip only, no accessible label. | Add labels | Fixed |
| T3 | P3 | `tap-page.blp:54-58` | Sidebar header margins 16/8/8/4. | 12/6/6/6 | Fixed |
| T4 | P3 | `tap-page.blp:27` | Empty state uses the default 128px status icon (large at 360). | `compact` style | Fixed (#441) |

## Doctor

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| D1 | P1 | `doctor-page.blp:22-50,93` | Minimum width 613px. A 280px sidebar plus a header row with title-1, spinner and three buttons. No breakpoint. | `AdwBreakpointBin`: stack columns under 600sp; Configuration button on its own row | Fixed |
| D2 | P2 | `doctor-page.blp:112` | Selectable findings use `boxed-list`, which has no good selected state. | `navigation-sidebar` | Fixed |
| D3 | P2 | `doctor-page.blp:66-72`, `doctor_page.py` | brew stderr progress text ("==> Downloading…") appears in red as the error label. | Show only real failures as errors | Fixed (#441) |
| D4 | P2 | `doctor-page.blp:148-158` | Empty detail pane is a bare label. | `AdwStatusPage` (compact) | Fixed |
| D5 | P3 | `doctor-page.blp:27` | `title-1` "Brew Doctor" repeats the tab name; other pages use `title-2`. | Drop or demote | Fixed (demoted to `title-2`) |
| D6 | P3 | `doctor_page.py:245,286` | Copy buttons have a tooltip but no accessible label. | Add | Fixed |

## Package details

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| PD1 | P2 | `package-details.blp:207-363` | Info rows are hand-built `ListBoxRow` + `Box`, margins 10, with the Homepage row stacked and the others in a line. Use `AdwActionRow` (title, suffix value). | Convert | Fixed |
| PD2 | P2 | `package-details.blp:62-144` | Header keeps a 96px icon beside the title and four buttons at 360. | Stack vertically under 480sp | Fixed (#439) |
| PD3 | P2 | `package-details.blp:147` | Failed operations show a small red caption. | `AdwBanner` or toast | Fixed (#441) |
| PD4 | P2 | `package-details.blp:136-141` | Pin toggle: icon-only, tooltip only. | Accessible label | Fixed |
| PD5 | P3 | `package-details.blp` margins 16/20/40 | Off-scale spacing. | 18/18/36 | Fixed |

## Brewfile

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| F1 | P1 | `brewfile-page.blp:112,136,160` | `min-children-per-line: 2` forces two tiles side by side, about 690px minimum. | 1 | Fixed (#439 adds the 8px narrow margin) |
| F2 | P2 | `brewfile-page.blp:54-71` | The notice is a long body paragraph; the two buttons are unstyled and left-aligned. | `AdwBanner` or a boxed group with `AdwActionRow`s | Fixed (#441) |
| F3 | P2 | `brewfile-page.blp:82` | Taps heading `title-3`, others `title-2`. | `title-2` | Fixed |

## Maintenance (built in Python)

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| M1 | P1 | `maintenance_page.py:52,103,143,415,422,429` | `Gtk.Button(label=..., icon_name=...)` keeps only the icon. Scan, Refresh, the cleanup buttons and Start/Stop/Restart are icon-only with no tooltip or accessible name. | Tooltip and accessible label (now); `AdwButtonContent` is the visual fix | Fixed |
| M2 | P2 | `maintenance_page.py:320,397` | Label pills used the colliding `.pill` class. | `.status-pill` | Fixed |

## Dialogs

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| G1 | P2 | `task_panel.py:109-115` | Cancel and Output buttons: untranslated text, no accessible name on Output, full-weight buttons inside rows. | `flat`, translated labels | Fixed |
| G2 | P3 | `task-panel.blp:30` | Empty state fills the 440x520 dialog with a 128px icon. | `compact` | Fixed |
| G3 | P2 | `stats-dialog.blp:20-141` | Content is not scrollable; the bar chart has no value labels or text alternative; "30d", "90d", "365d" and "Total Installs" were not translatable. | Scroll, labels | Fixed (#441) |
| G4 | P3 | `screenshot_lightbox.py:16`, `style.css:213` | Lightbox is an `AdwWindow`; `.lightbox-close-button` has margin 16 on each of five controls. | `AdwDialog` or `AdwBin` overlay; margin 0 | Fixed (margins fixed in #507; remains an `AdwWindow` for its fullscreen toplevel) |
| G5 | P3 | `tap_page.py:290-529` | Dialog text was not translatable. All use `AdwAlertDialog` with correct response order and appearance. | `_()` | Fixed |
| G6 | P3 | `package-tile.blp:35-80` | Tile is focusable but its focus ring is the generic card outline. Not checked with keyboard. | Verify and style | Fixed (tile ring is visible, no change; added the missing ring on command output and the lightbox image area) |

## Icons and assets

| ID | Sev | Where | Finding | Fix | Status |
| --- | --- | --- | --- | --- | --- |
| A1 | P3 | `data/icons/hicolor/scalable/apps/org.tunaos.tavern.Devel.svg:6` | The Devel app icon differs from the release icon only by background color; the Devel symbolic icon is identical to the release one. | Apply the striped Devel treatment | Settled (no change: the Devel icon already has its own blue palette) |
| A2 | P3 | `data/icons/hicolor/symbolic/apps/` | Symbolic icon is a 16px mug with fill only. Not reviewed at 16px. | Review | Settled (no change: reads as a mug at 16px) |

## Summary

| Severity | Count | Fixed or settled | Open or Judgment |
| --- | --- | --- | --- |
| P1 | 9 | 7 | 2 |
| P2 | 23 | 21 | 2 |
| P3 | 25 | 25 | 0 |

Every remaining open row is covered by draft PR #445 or #447.

W1 and D1 share one root cause but appear in both tables.
