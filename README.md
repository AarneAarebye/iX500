# scanix500

A vendor-independent scan pipeline for the ScanSnap iX500, driving it
directly via SANE instead of ScanSnap Home.

## New here via Dossiary?

If you followed a link from [Dossiary](https://github.com/AarneAarebye/Dossiary)
to get its Scan/Scan Multi toolbar buttons working, here's the fast path:

This project isn't distributed as a downloadable app yet — there's no
release build, just the source. Clone the repo, follow the steps in
"## Install" below (Homebrew dependencies, a Python venv, and building
`python-sane`) plus the menu bar app's own extra install step under
"Phase 2: Menu bar app," then run:

    .venv/bin/scanix500-menubar

Dossiary finds it on `localhost:8765` by itself once it's running. The
first time, Dossiary's scan dialog asks you to pair: choose **"Pair a
Browser…"** in the scanix500 menu and type the 6-digit code it shows.

The rest of this README covers the full project (the CLI scan pipeline,
the menu bar app's own profile system, hardware-button scanning, and the
HTTP bridge's internals) for anyone who wants to understand or build on
it — not required just to get Dossiary's scan buttons working.

## Why

Ricoh/PFU's ScanSnap Home no longer activates this iX500 (red-error badge,
greyed-out Scan button) — a software-lifecycle decision on their side, not
a hardware fault. Rather than depend on Ricoh's shrinking support window,
this drives the scanner directly via the open-source SANE `fujitsu`
backend, which has had funded, maintained iX500 support for years.

See [`docs/superpowers/specs/2026-09-13-scanix500-pipeline-design.md`](docs/superpowers/specs/2026-09-13-scanix500-pipeline-design.md)
for the full design and [`docs/superpowers/plans/2026-09-13-scanix500-cli-pipeline.md`](docs/superpowers/plans/2026-09-13-scanix500-cli-pipeline.md)
for the implementation plan.

## Status

**All four phases are complete, and protocol version 2 (0.4.0) is checked on the real scanner (2026-10-11).**

- **Phase 1 — CLI pipeline.** The `scanix500` command-line tool: ADF duplex capture,
  blank-page detection, splitting on separator sheets, PDF assembly, and OCR.
- **Phase 2 — Menu bar app.** `scanix500-menubar`: a macOS menu bar icon with one
  item per saved profile and Add/Edit/Delete Profile management.
- **Phase 3 — Physical button trigger.** Pressing the Scan button on the iX500 itself
  starts a scan using the "Hardware Button" profile.
- **Phase 4 — HTTP bridge.** A localhost-only HTTP endpoint built into the menu bar
  app so an external caller (Dossiary) can trigger a parameterized scan and receive
  the scanned file(s) directly — see "Phase 4: HTTP bridge" below. Version 0.4.0
  adds protocol version 2 (`GET /scanners`, JSON `POST /scan`), described in
  "Protocol version 2 (0.5.0)" below; `GET /health`, `POST /pair` and the
  query-string `POST /scan` described in this section are version 1, still served.

Automated tests cover all pure logic. Manual hardware and UI tests are documented in the
checklists below and must be run against the physical iX500 — hardware and GUI behavior
is deliberately not mocked.

## Install

macOS's system/Homebrew Python is "externally managed" (PEP 668) and
refuses `pip install` outside a virtual environment — plain `pip` may
also not exist on `PATH` at all. Create a venv first:

    brew install sane-backends ocrmypdf tesseract tesseract-lang
    python3 -m venv .venv
    CPATH="$(brew --prefix sane-backends)/include" LIBRARY_PATH="$(brew --prefix sane-backends)/lib" .venv/bin/pip install python-sane
    .venv/bin/pip install -e ".[dev]"

`python-sane` compiles a C extension against `sane-backends`' headers
(`sane/sane.h`), and pip has no way to find them on its own — a plain
`.venv/bin/pip install python-sane` fails with
`fatal error: 'sane/sane.h' file not found` (confirmed on real hardware
setup). The `CPATH`/`LIBRARY_PATH` exports above point the compiler at
Homebrew's copy; only needed for this one install command.

From here on, replace bare `pip`/`pytest`/`scanix500` with
`.venv/bin/pip`/`.venv/bin/pytest`/`.venv/bin/scanix500` — or run
`source .venv/bin/activate` once per terminal session to use the bare
commands for that session.

## Install as an app on this Mac

To run scanix500 from an installed copy rather than this checkout (so
switching branches here doesn't change the scanner software in use):

    scripts/install-app.sh v0.12.0

This builds a release (using `scripts/build-mac-release.sh`, packaging each
Python dependency as a wheel from PyPI, and compiling `python-sane` against
Homebrew’s SANE), then runs its `install-release.sh` installer, the same
installer Dossiary Sync uses for hub-based updates.

It installs to `/Applications/Dossiary/scanix500/`, creates a new
`venvs/<version>-<time>` environment, and points `venv` to it. It also
configures the `com.scanix500.menubar` LaunchAgent to use that environment
(log: `~/Library/Logs/scanix500.log`) and links `/opt/homebrew/bin/scanix500`
to it.

Before switching, it checks the new installation (`scanix500 --version` and
`import sane`) and waits until no scan is running and no button collection is
open. If anything fails before the switch, the installed copy continues
running unchanged. After the switch, the new menu bar app must write an idle
file (`~/Library/Application Support/scanix500/idle.json`) identifying the new
version within two minutes; otherwise, the previous environment is restored.
The previous environment is kept.

Run it again with a newer tag to update. Tags earlier than v0.12.0 can no
longer be installed this way. This requires the Homebrew packages listed in
“Install” above.

### Updates through Dossiary’s hub

On Macs running Dossiary Sync 0.34.0 or later and paired with a Dossiary hub,
and on the hub Pi, releases published on the hub install automatically:

    scripts/build-mac-release.sh v0.12.1
    #   -> dist/scanix500-0.12.1-macos-arm64-py3.13.tar.gz
    dossiary-sync release publish --component scanix500 --version 0.12.1 --min-hub 0.34.0 dist/scanix500-0.12.1-macos-arm64-py3.13.tar.gz
    dossiary-sync release publish --component scanix500-server --version 0.12.1 --min-hub 0.34.0 dist/scanix500-server_0.12.1_all.deb

The Mac release is compatible only with Macs using the architecture and
Homebrew Python minor version for which it was built. Other Macs hold the
update and notify their administrator, as they do when a Homebrew formula is
missing.

The hub Pi installs `scanix500-server` with apt once no scan is running and no
button collection is open (`/var/lib/scanix500/idle.json`). It checks that the
new version starts within three minutes; if not, it restores the previous
package.

Only the hub Pi updates itself. Other Pis, such as a spare, must be updated
manually with apt.

After installing `scanix500-server` by hand on the hub Pi, keep that package
so the first update through the hub can be undone:

    sudo dossiary-sync updates keep-package ./scanix500-server_<version>_all.deb

## Network scan server (Raspberry Pi)

`scanix500-server` runs the same scanning as the menu bar app without a
screen, so an iX500 on a Raspberry Pi can be shared over the network:
Dossiary Scan Helper on each computer finds it, pairs once (by pressing
the iX500's Scan button, or with `sudo scanix500-server pair`), and lists
it next to local scanners. It listens over HTTPS on port 8767 and accepts
no requests from web pages. `scanix500-server status`, `clients` and
`clients revoke NAME` manage it. Installing it on a Pi as a Debian package
is described in `docs/raspberry-pi.md` -- the package is built by GitHub
Actions for every `v*` tag and attached to the release.

![Dossiary talks to the scan helper on localhost; only the helper's hop to scanix500-server on the Raspberry Pi crosses the network, over HTTPS with a pinned certificate. A measured 6-page duplex scan reaches Dossiary's Inbox after 27 s and is searchable after about 179 s, against 332 s if the Pi recognised the text first.](docs/images/pi-scan-path.svg)

## Canon CanoScan 8800F (flatbed)

The CanoScan 8800F works as a second scanner next to the iX500: one A4 page
per scan from the glass, 150/300/600/1200 dpi, color/gray/black & white, with OCR (PDF).
It uses SANE's `pixma` backend, which `sane-backends` includes. Scanners are
listed in Dossiary only while they are plugged in (the USB bus is checked, SANE
is not opened), so an unplugged scanner disappears from the picker. On the Pi, SANE is limited to the `fujitsu`, `epjitsu` and `pixma` backends (`/etc/scanix500/sane.d/dll.conf`), because network discovery added about 8 s to every scan.

- **On the Mac** (scanix500 0.11.0), the menu bar app collects pages like the
  Pi does, as long as the "Hardware Button" profile makes PDFs. COLOR scans one
  page in color, BLACK & WHITE in black & white, CUSTOM uses the profile as it
  is; each page goes into an open collection. FINISH closes it into one PDF
  named `scan_<date>_<time>.pdf` in the profile's folder (the folder the
  profile had when the first page was scanned), recognises the text once over
  the whole PDF, and shows a notification. COPY, PHOTO/FILM and E-MAIL do
  nothing, and FINISH with nothing collected does nothing. Feeder settings in
  that profile (both sides, split on blank pages) don't apply to the glass and
  are ignored. A JPEG or PNG Hardware Button profile keeps the old behaviour:
  every press is its own single scan. The iX500's Scan button is unchanged.
  - While pages are collected the menu bar shows the "collecting" icon with the
    page count; during a scan, merge or OCR it shows the "scanning" icon. The
    first page shows a notification "Collecting pages. Press FINISH when you
    are done."
  - The menu gets "Finish now (N pages)" and "Discard collected pages…" (asks
    first) below the status line while a collection is open.
  - After 10 minutes without a press the collection is finished by itself.
    Change that with `{"collect_timeout_minutes": 1}` (whole minutes, at least 1)
    in `~/Library/Application Support/scanix500/collection.json`, read at start-up.
  - Pages live in `~/Library/Application Support/scanix500/collection/` (scratch
    scans in `collection-tmp/`). Quitting the app keeps them: after a restart
    the count shows again and FINISH delivers them. Nothing is discarded
    except by "Discard collected pages…"; a page or PDF that cannot be used is
    kept in `collection-tmp/kept` or `collection/damaged`.
- **On `scanix500-server`** it appears in Dossiary Scan Helper like any scanner,
  and its buttons collect pages (scanix500 0.10.0). COLOR, BLACK & WHITE and
  CUSTOM each scan one page into an open collection (COLOR and BLACK & WHITE at
  300 dpi, CUSTOM with `button_custom_mode` and `button_custom_resolution`).
  FINISH, or 10 minutes without a press, closes the collection into one PDF;
  FINISH with nothing collected does nothing. The Pi recognises the text once,
  over the whole PDF, and keeps the PDF on a waiting list until Dossiary Scan
  Helper 0.6.0 or later picks it up (planned, a separate plan in
  dossiary-scan-helper). Until then the PDFs wait on the Pi: for 30 days, or until
  a client deletes them. Nothing is ever discarded by the server. Not done yet:
  the helper's pickup. The server's own button (pairing computers) stays the iX500's.
  `server.conf` keys (`[server]`): `collect_timeout_minutes` (default 10, at
  least 1), `button_custom_mode` (`gray`, `color` or `bw`; default `gray`),
  `button_custom_resolution` (150, 300 or 600; default 300; 1200 is refused, an A4 page would be over the 100-megapixel limit).
  `scanix500-server status` shows "Button scans: collecting 3 pages (closes in
  7 min)" and "Waiting for pickup: 2"; `scanix500-server button-scans list`
  lists the waiting PDFs; `sudo scanix500-server button-scans discard-open`
  throws away the open collection (stop the service first:
  `sudo systemctl stop scanix500-server`). A page is refused when less than
  200 MB is free on the state folder's disk.
- **Button scan protocol** (remote mode only, bearer token required):
  `GET /button-scans` lists the waiting PDFs (`id`, `name`, `pages`, `bytes`,
  `created`, `ocr` as `pending|done|failed|skipped`), `GET /button-scans/<id>` returns
  the PDF (header `X-Scanix500-Ocr: pending` while the text is not yet
  recognised) and `DELETE /button-scans/<id>` removes it; `GET /health` adds
  `"buttonScans": true`. Details: `docs/superpowers/specs/2026-11-10-pi-button-scans-design.md`
  and `docs/superpowers/plans/2026-11-10-pi-button-scans.md`.
- **No OCR on the Pi (0.13.0):** a finished button scan is stored with `ocr`
  `skipped`, without a text layer, and is ready to pick up at once. Dossiary Scan
  Helper (0.8.0 and later) makes it searchable with Vision on the Mac when it picks it
  up. ocrmypdf on a Pi 4 took minutes for a multi-page scan, and the Mac waited for
  it. Older helpers wait up to 30 minutes for a `skipped` scan: update the helper first.
- **Plain pages mean plain pages (0.14.0):** a scan requested with `ocr: false` comes back without text recognition.
  Before, the server ran ocrmypdf page by page before it answered, so the scanner stood still, although Scan Helper
  (0.11.0 and later) and Dossiary for Mac add the text themselves.
- **The tray of new scans (0.14.0):** on a hub that also runs Dossiary Sync (0.46.0 or later), `scans_to = tray` in
  `server.conf` sends finished button scans to `/var/lib/dossiary-scans` instead of the waiting list. Their text is
  recognized there (German and English, one scan at a time, low priority), and the hub's admin files them in Dossiary.
  They never expire. Scan Helpers then find an empty list. A page is refused when less than 500 MB is free.
  The iX500's own button scans too: everything in the feeder, color, 300 dpi, both sides, blank pages left out, as one
  PDF. While a computer waits to pair, a press pairs it instead. The button is ready about 10 seconds after the iX500
  is switched on. After a paper jam, the pages scanned so far are in the tray, marked incomplete.
- **No more files piling up (0.14.1):** with the iX500 switched on, every button check left two files open. After about
  twenty minutes the server stopped answering and kept one processor core busy. The ScanSnap drivers now stay loaded.
- Its pages are not trimmed, snapped to a paper size or checked for blankness:
  the lid is white and a scan is one page. A smaller sheet leaves white margin.
- **Photos:** a scan can come back as a JPEG or PNG instead of a PDF (`--format jpeg|png`
  on the command line, `format` in the protocol), over a chosen scan area (`--area
  a4|a5|a6|10x15|13x18`, `area` in the protocol) at up to 1200 dpi. JPEG can't be black &
  white (use PNG or PDF), and images are not OCR'd (Dossiary does that when it imports
  them). A scan over 100 megapixels is refused with a message, for example A4 at
  1200 dpi: choose a smaller area or a lower resolution. Film is not supported yet.
- **Hardware check on the Pi** (manual, not done yet):
  - [ ] Press COLOR, BLACK & WHITE and CUSTOM, then FINISH: `GET /button-scans` lists one 3-page PDF with the right modes in the right order.
  - [ ] Press twice and wait for the timeout: the 2-page collection closes by itself.
  - [ ] Restart the service with 2 pages collected: they are kept.
  - [ ] `scanix500-server status` shows the open collection and the waiting PDFs.
  - [ ] Hot-plug warning unchanged (see below).
- **Hardware check of Mac collecting** (manual, to be run by the user):
  - [ ] Press COLOR, BLACK & WHITE and CUSTOM, then FINISH: ONE 3-page PDF appears in the Hardware Button folder, with the right modes and a text layer.
  - [ ] With `collect_timeout_minutes` set to 1 in `collection.json`: collect two pages, then wait; the collection closes by itself.
  - [ ] Quit the app with two pages collected and start it again: the count shows and FINISH delivers them.
  - [ ] "Finish now" and "Discard collected pages…" in the menu work.
  - [ ] A JPEG or PNG Hardware Button profile keeps the old one-scan behaviour.
  - [ ] The iX500's Scan button is unchanged.
- On the Raspberry Pi, plug scanners in while it is switched off: hot-plugging
  one has frozen the Pi until its power was cut.

### Button press feedback

A press of an 8800F button is announced at once, so a helper can beep or
flash. `GET /health` shows `"buttonEvent": {"seq": 3, "button": "color"}` to a
paired caller only (valid pairing token; `seq` counts presses since the service
started, `button` is `color`, `bw`, `custom` or `finish`, and `seq` alone is
`0` before the first press). Without a valid token the field is left out.

To make the Pi itself react, set a command in `/etc/scanix500/server.conf`
(section `[server]`; restart the service after a change):

```
button_feedback_command = /usr/bin/scanix500-beep
```

The server runs it with the button name as its last argument (`color`, `bw`,
`custom` or `finish`; with the tray also `scan` for the iX500's button and
`failed` when its scan didn't work, and since 0.15.0 `ready` once its button can be read and `done` when the whole
scan is in the tray), as user `scanix500`, and stops it after 5 seconds. A
failing or slow command never delays a scan. `scanix500-server status` shows
the configured command.

### Sound from the Pi

The package ships `scanix500-beep`, which plays a short sound when a button is
pressed (one beep for `color`, `bw`, `custom` and `scan`, two short high ones for `ready`, a double beep for `finish`
and `done`, three long
ones for `failed`).

What you need: the Pi 4's 3.5 mm jack with a powered (active) speaker or
headphones, or a USB speaker or USB sound card. HDMI audio works too, with
`-D plughw:CARD=vc4hdmi0`.

Wiring:

```
Pi 3.5 mm jack ── audio cable ── powered speaker AUX in
```

The jack gives line level, right for powered speakers; headphones are fine,
passive speakers need an amplifier. The jack carries stereo audio (its fourth pole is composite video, not a
microphone), so use a plain stereo cable.

In an Argon ONE M.2 case the case's interface board moves the jack to the
back panel next to the two full-size HDMI ports; a slim or right-angle plug
fits best. The case's top hatch gives access to the GPIO pins if you would
rather drive an LED from `button_feedback_command`. The service user `scanix500` is not in group `gpio`, and the case itself
uses GPIO4 (power button) and GPIO2/3 (I2C for the fan).

Steps:

1. Make sure `dtparam=audio=on` is in `/boot/firmware/config.txt` (reboot after
   adding it).
2. `aplay -l` lists the sound cards (`Headphones` is the jack, `vc4hdmi0` and
   `vc4hdmi1` are HDMI). The beep uses `Headphones` when it exists, otherwise
   ALSA's default; for another card use `-D`, for example
   `button_feedback_command = /usr/bin/scanix500-beep -D plughw:CARD=<name from aplay -l>`.
3. Test: `sudo -u scanix500 scanix500-beep color`
4. Enable it in `/etc/scanix500/server.conf`, section `[server]`:
   `button_feedback_command = /usr/bin/scanix500-beep`
5. `sudo systemctl restart scanix500-server`

Volume: `alsamixer`, or `amixer -c Headphones sset PCM 80%`. `alsa-utils` saves
the ALSA state at shutdown.

## Languages

The menu bar app (menu, alerts, the profile form, notifications) and `scanix500-server`'s output are
in English, German, Spanish, French, Chinese (Simplified and Traditional) and Armenian. The menu bar
app follows macOS's preferred languages (System Settings › General › Language & Region); the server
follows the locale (`LANG`, e.g. `de_DE.UTF-8`). `SCANIX500_LANG=hy` (or `de`, `es`, `fr`, `zh-Hans`,
`zh-Hant`, `en`) overrides both. Translations live in `src/scanix500/strings.json`, keyed by the
English text; `tests/test_i18n.py` fails on a missing translation, a changed `{field}`, or a key the
code doesn't use. What scanix500 sends to Dossiary, the `scanix500` command's own output and the logs
stay English.

## Run

    .venv/bin/scanix500 ~/Documents/Scans
    .venv/bin/scanix500 ~/Documents/Scans --split-on-blank
    .venv/bin/scanix500 ~/Documents/Scans --skip-ocr
    .venv/bin/scanix500 ~/Documents/Scans --skip-blank-filter

## Automated tests

    .venv/bin/pytest

91 tests cover all pure logic (capture pairing/multi-feed/empty-ADF/odd-frame
handling, SANE device matching, blank detection and splitting, PDF assembly,
page DPI geometry and OCR fallback, output path naming, CLI wiring including
destination-folder creation, all-blank batches and multi-feed partial-batch
processing, the menu bar app's profile storage — seeding, one-time Hardware
Button migration, lookup — the bridge scan-folder setting's atomic-write
storage, the HTTP bridge's routing/validation/handler logic, and scan-output
parsing and executable resolution) using fakes and mocks — no scanner
hardware required. This also includes `app.py`'s own orchestration logic —
`_execute_scan`'s error handling, bridge-startup resilience, and
`_set_bridge_destination` — exercised via `ScanixMenuBarApp.__new__()` to
skip real AppKit initialization and mocking its collaborators.

Live hardware code (`button_watcher.py`) and the actual AppKit
rendering/menu-interaction code in `app.py` have no automated tests by
design; they're covered by the manual checklists below.

## Manual hardware checklist

Run these by hand against the real iX500 after any change to `capture.py` or
`pdf_builder.py` — hardware behavior isn't mocked:

- [x] `scanimage -L` and/or `sane.get_devices()` shows the iX500 via the
      `fujitsu` backend. **Verified 2026-09-13** against a real iX500:
      device string `fujitsu:ScanSnap iX500:1203900`, `get_devices()` returns
      `('fujitsu:ScanSnap iX500:1203900', 'FUJITSU', 'ScanSnap iX500',
      'scanner')` — the existing `"fujitsu" in d[1].lower()` match works
      as-is. **Gotcha found:** a third-party scanning app (VueScan) running
      in the background held the USB device open and caused
      `connect_fd: could not open device` — quit any other scanner app first.
- [x] Load a double-sided stack, run `scanix500 <dest>`: resulting PDF has
      pages in correct front/back/front/back order. **Verified 2026-09-13**
      with real documents — capture, blank-page filtering, and OCR all
      worked correctly end-to-end against physical hardware.
- [x] Default scan settings are A4 @ 300 DPI. **Verified 2026-09-13**:
      `PySaneDevice` sets `resolution=300`, `page_width=210`,
      `page_height=297` (mm) — confirmed setting `page_width`/`page_height`
      auto-syncs the scan area (`br_x`/`br_y`) on real hardware, and a real
      scan produced a PDF page at exactly 210.0x297.0mm.
- [x] **Changed in 0.4.0:** `swdeskew` and `swcrop` are off again --
      `swdeskew` rotated a straight-fed, once-folded sheet by about 20°, and
      `swcrop` cut 13-35 mm of text off a letter's sides. ocrmypdf
      `--deskew` straightens slight tilts, `trim.py` (background = even
      *and* gray) finds the sides, and `snap.py` rounds pages close to a
      standard size to exactly that size. `ald` stays on.
- [x] **Added 2026-10-09, hardware-verified:** the driver's software deskew and crop
      (`swdeskew`, `swcrop`) and automatic length detection (`ald`) are
      on, so each page comes out straightened at its paper's own size (an
      A5 sheet as A5) inside the A4 scan area, like ScanSnap's own
      software. A real A5 scan with only `swdeskew`/`swcrop` came out
      straight but 180x297mm: the ADF background is as light as white
      paper, so the crop found the top and left edges but not the bottom
      or right. `ald` (the scanner's own paper-end sensor) fixed the
      length: the next A5 scan came out 179x211mm. For the width,
      `trim.py` trims the scanner's background from the sides itself: the
      background is perfectly even (a column varies by ~2-3 top to
      bottom), paper isn't (6-10, even a blank margin or the back), so an
      even strip at least 8mm wide at either side is cut off. On that same
      real scan both sides came out at 149-150x211mm with nothing of the
      document lost, and a live scan through Dossiary came out at
      149x212mm.
- [x] **Fixed 2026-09-13, hardware-verified:** scans come out in color, not
      black & white. `PySaneDevice` never set the `mode` option, so it
      silently used the backend's own default — confirmed to be `Lineart`
      (pure 1-bit black & white, not even grayscale) via
      `scanimage --help -d <device>`. Now explicitly sets `mode="Color"`.
      Re-verified with a real double-sided color document: output pages
      came out in full color.
- [x] Load a stack with one intentionally blank backside: resulting PDF
      has that blank page removed.
- [x] **Fixed 2026-09-17, hardware-verified:** `--split-on-blank` never
      split on a real blank separator sheet — `is_blank()`'s pixel cutoff
      (`value < 250`) was too strict for this scanner's actual output. A
      real scanned blank sheet (300 DPI, Color) has 35-40% of its pixels
      in the 240-249 range from normal vignetting/paper-texture noise,
      putting it nowhere near the 2% area threshold; confirmed by dumping
      every raw captured page and computing non-background ratios at
      several cutoffs. Lowering the cutoff to `value < 240` drops the
      same real blank sheet to ~1% while every real content page in the
      same test batch stayed above 3% — a >2.5x margin. Re-verified after
      the fix: a real stack (sheet 1 double-sided, blank separator, 3
      more double-sided sheets) with `--split-on-blank` produced exactly
      two PDFs, 2 pages and 6 pages, matching the physical layout.
- [x] **Fixed 2026-09-13, hardware-verified:** output PDF page size matches
      the original document. Real captures came out ~3x oversized (25.5x33in
      instead of 8.5x11in) because `python-sane`'s `snap()`/`multi_scan()`
      build the PIL image via `Image.frombuffer()` and never set
      `.info["dpi"]` — confirmed by reading `sane.py`'s source. `PySaneDevice`
      now stamps `frame.info["dpi"] = (self._dev.resolution,) * 2` in
      `read_frame()` so `pdf_builder.py`'s existing DPI-aware page sizing
      gets real data instead of always falling back to its 200 DPI default.
      Re-verified after the fix: a 600 DPI real scan produced an
      8.49x11.00in page.
- [x] Multi-feed detection redesigned 2026-09-13 based on real-hardware
      investigation. Findings:
      - The correct sensor is `omr_df` ("OMR or double feed detected"), not
        `double_feed_detected` as originally guessed — confirmed via
        `sane.get_options()` and `scanimage -A -d <device>` (it's hidden from
        plain `scanimage --help`). `multi_feed_detected()` now polls this.
      - Detection is OFF by default and must be explicitly enabled.
        `df-thickness`/`df-skew` start `SANE_CAP_INACTIVE` until `df-action`
        is set to a non-default value — confirmed by reading back capability
        flags before/after. `PySaneDevice.__init__` now sets
        `df_action="Stop"`, `df_thickness=True`, `df_skew=True`.
        `df-length` is deliberately left disabled (would false-positive on
        any page shorter than a full sheet, e.g. receipts).
      - The compiled backend contains the string `"Document feeder jammed"`
        (the standard `SANE_STATUS_JAMMED` message) alongside double-feed
        debug strings, strongly suggesting a real double-feed can abort the
        read itself (raising an exception) rather than only setting a flag
        afterward. `capture_pages()` now catches any non-`StopIteration`
        exception from `read_frame()` and converts it to `MultiFeedError`
        with pages captured so far preserved, instead of crashing uncaught.
      - **Still unconfirmed:** three deliberate attempts to trigger a real
        double-feed (stacked sheets face-to-face, offset/angled, and a
        folded sheet fed folded-edge-first) all failed — the ADF's
        separation mechanism successfully peeled every attempt apart
        cleanly, `omr_df` never moved, no exception was raised. Re-verified
        a normal scan afterward still works correctly with detection
        enabled (no false positives). The exact trigger conditions and
        failure signature remain to be observed from a real accidental
        double-feed during normal use — update this note when one occurs.
- [x] **Fixed 2026-09-14, hardware-verified:** OCR quality on German
      documents. `pdf_builder.py`'s `ocrmypdf` call had no `-l`/`--language`
      flag at all, so it silently defaulted to English-only recognition —
      degrading accuracy on umlauts/ß/German word segmentation even after
      installing the `deu` language pack (`brew install tesseract-lang`),
      since nothing ever told `ocrmypdf` to use it. Now passes
      `-l deu+eng` (`OCR_LANGUAGE` in `pdf_builder.py`) by default.
      Re-verified with a real German document: words containing umlauts
      and ß (e.g. "Grüße", "Datenschutzgrundverordnung") extracted correctly.
- [ ] Resulting PDF text is selectable/searchable (OCR ran) unless
      `--skip-ocr` was passed.
- [ ] Open the resulting PDF and check its physical page size (Preview's
      Inspector, or `pdfinfo`): it should match the original document
      (e.g. A4 / Letter), not an oversized page. This verifies the scan's
      DPI is being carried into the PDF page geometry.
- [ ] Scan a stack to the bottom without intervening: the ADF terminates
      cleanly — the batch ends by itself with no error and no hang once the
      last sheet has fed.

## Phase 2: Menu bar app

### Install

Uses the same venv as above:

    .venv/bin/pip install -e ".[menubar]"

### Run manually

    .venv/bin/scanix500-menubar

A menu bar icon (a page; with two chevrons while scanning; template images
in `src/scanix500/menubar/icons/`, regenerated by
`scripts/make_menubar_icons.py`, the emoji 📄 if a file is missing) appears with one item per saved profile, plus
Add/Edit/Delete Profile submenus. Profiles are stored at
`~/Library/Application Support/scanix500/profiles.json`. A fresh install is
seeded with two profiles on first run: "Default" and "Hardware Button" (the
latter is what the physical Scan button triggers — see
[Phase 3](#phase-3-physical-scan-button-trigger) below). Both are ordinary
profiles and can be edited or deleted like any other.

### Start and stop scripts

    ./start-menubar.sh
    ./stop-menubar.sh

`start-menubar.sh` starts (or restarts) the app and waits until the bridge
answers on `localhost:8765`, printing the last log lines if it doesn't.
With the login item below installed it starts the app through launchd, so
it keeps running after the terminal closes; without it, the app runs in
the background and logs to `/tmp/scanix500-menubar.log`.
`stop-menubar.sh` unloads the login item rather than killing the app,
since its `KeepAlive` would restart a killed app straight away. It loads
again at the next login or with `start-menubar.sh`.

### Auto-launch at login

1. Find the installed script's full path: `cd /path/to/iX500 && pwd -P` then append `/.venv/bin/scanix500-menubar` (or `which scanix500-menubar` if you've activated the venv in your current shell)
2. Copy `packaging/com.scanix500.menubar.plist` to `~/Library/LaunchAgents/`
3. Edit the copied plist's `ProgramArguments` entry to the path from step 1
4. Edit the copied plist's `EnvironmentVariables` → `PATH` value so its first
   entry is the same venv `bin/` directory used in `ProgramArguments` (e.g.
   `/path/to/your/venv/bin:/usr/bin:/bin`). launchd otherwise starts the app
   with a minimal `PATH` that doesn't include the venv, so the `scanix500`
   CLI can't be found. (`runner.py` also resolves `scanix500` next to the
   running interpreter, so this is defense in depth.)
5. `launchctl load ~/Library/LaunchAgents/com.scanix500.menubar.plist`

If the menu bar icon doesn't appear after logging in, check
`/tmp/scanix500-menubar.log` (the plist's `StandardOutPath`/`StandardErrorPath`)
for errors.

To stop it from auto-launching: `launchctl unload ~/Library/LaunchAgents/com.scanix500.menubar.plist`
then remove the plist file.

### Manual UI checklist

Run these by hand — `app.py`'s actual AppKit rendering and menu
interaction have no automated tests, since they're live GUI code (its
orchestration logic, like `_execute_scan` and `_set_bridge_destination`,
is unit-tested — see `tests/menubar/test_app.py`):

- [x] **Fixed 2026-09-13, hardware-verified:** the app crashed on every
      single launch with `NSInternalInconsistencyException - Item to be
      inserted into menu already is in another menu`. `_rebuild_menu()`
      (called from `__init__`) re-added `self.quit_button` before rumps'
      own `initializeStatusBar()` (which runs later, at the end of
      `App.run()`) had ever added it itself — the same `NSMenuItem`
      object can't belong to two menus, and Cocoa raised on the second
      add even though rumps' own title-keyed dict logic would have
      silently ignored the "duplicate." Fixed by only re-adding
      `quit_button` on rebuilds that happen after the app has actually
      started (tracked via a `self._app_started` flag), not the initial
      one from `__init__`. Verified by actually launching
      `scanix500-menubar` and confirming the icon appears in the real
      menu bar with no crash.
- [ ] The first notification may require approving Python/the app in
      System Settings → Notifications — macOS attributes notifications from
      this venv's interpreter to "Python" the first time.
- [ ] Clicking a profile in the menu triggers a scan; the icon changes
      to the "scanning" state and reverts when done.
- [ ] A successful scan shows a "Scan complete" notification naming the
      output path.
- [ ] An all-blank batch shows a notification with that message, no crash.
- [ ] A scanner-not-found or other hard failure shows a "Scan failed"
      notification with a clear message.
- [ ] A multi-feed jam (see Phase 1's manual hardware checklist) shows a
      "Scan partially completed" notification distinct from a bare failure,
      naming the partial output path.
- [ ] Add Profile: opens a single window with an empty name field, OK
      initially disabled. Typing a name enables OK. "Choose…" opens the
      folder picker and updates the displayed destination path. Clicking
      OK with the three checkboxes in any combination creates a profile
      matching them, which appears in the menu and in `profiles.json`.
- [ ] Scanner dropdown (0.10.6): choose "Canon CanoScan 8800F" and the
      "Split on blank separator sheets" box greys out and unchecks; back
      to "ScanSnap iX500" it is enabled again with its earlier state. A
      saved 8800F profile scans single pages from the glass. Editing a
      profile keeps its resolution, colour mode and other fields the
      window does not show.
- [ ] Edit Profile: the window opens pre-filled with that profile's
      current name, destination, and all three checkboxes matching its
      actual current settings (not blank/default) — this is the gap the
      2026-09-14 profile-settings-window change fixed; the old sequential
      prompts never showed the current checkbox values on Edit. Changing
      fields and clicking OK saves the changes and updates the menu.
- [ ] Cancel (in either Add or Edit): closes the window without creating
      or modifying any profile.
- [ ] Add or Edit a profile using a name that collides with an existing
      profile: still shows the existing duplicate-name error alert, same
      as before this change.
- [ ] Delete Profile: confirmation prompt appears; deleting the last
      remaining profile is refused with a clear alert instead of silently
      failing or leaving an empty menu.
- [ ] Clicking a profile, or Add/Edit/Delete, while a scan is already in
      progress does nothing (no double-scan, no crash).
- [ ] After adding/editing/deleting a profile, the menu still has a working
      Quit item (the menu is rebuilt from scratch on each change).
- [ ] Quit and relaunch `scanix500-menubar`: profiles persist correctly
      from `profiles.json`.
- [ ] With paper loaded in the ADF, `curl -i -X POST
      "http://127.0.0.1:8765/scan?skip_blank_filter=false&skip_ocr=false&split_on_blank=false"`
      — the menu bar icon changes to the scanning state, the request
      blocks until the scan completes, and the response is `200` with a
      JSON body naming the output PDF path.
- [ ] The same response's `files` field contains a `content_base64` entry
      for that PDF — decode it locally (e.g.
      `python3 -c "import base64,sys; open('out.pdf','wb').write(base64.b64decode(sys.stdin.read()))"`,
      piping the field's value in) and confirm it opens as a valid PDF.
- [ ] `curl -i http://127.0.0.1:8765/health` → `200` with
      `{"ok": true, "helper": "scanix500", "version": "0.4.0", "protocol": 2, "paired": false, "service": "scanix500-bridge"}`, and the menu bar icon does
      **not** change to its scanning state (proves the probe never
      touches the scanner).
- [ ] `curl -i -X POST "http://127.0.0.1:8765/scan?skip_blank_filter=false"`
      (missing `skip_ocr`/`split_on_blank`) → `400`, naming both missing
      parameters.
- [ ] While a scan is running (from the check above, or a physical button
      press), a second `curl -i -X POST
      "http://127.0.0.1:8765/scan?skip_blank_filter=false&skip_ocr=false&split_on_blank=false"`
      from another terminal → `409`.
- [ ] `curl -i -X OPTIONS -H "Origin: null" http://127.0.0.1:8765/scan`
      → `204` with `Access-Control-Allow-Origin: null`; the same with
      `-H "Origin: https://example.com"` → `403`.
- [ ] **"Pair a Browser…"** shows a code; pairing with it via `curl`
      (see "Pairing" below) returns a token, and a scan `curl` without
      that token answers `401`. **"Forget Paired Browsers…"** makes the
      old token answer `401` too.
- [ ] **"Set Bridge Scan Folder…"** appears in the menu; choosing a new
      folder and then running the smoke-test `curl` above writes the
      safety-net PDF into that new folder, not the old one — confirm by
      checking the folder's contents before and after.
- [x] From Dossiary's own page, clicking Scan/Scan Multi produces a
      readable response body, not an opaque CORS failure — `curl` alone
      exercises none of the browser's own CORS behavior, and CORS is the
      entire reason the bridge's OPTIONS handling and
      `Access-Control-Allow-Origin` header exist in the first place.
      **Verified 2026-09-17** end-to-end against a real Dossiary v1.18.0
      library: both buttons auto-connected with no manual URL entry, and
      a real multi-document Scan Multi request correctly added 2 separate
      documents to the inbox (see the `--split-on-blank` fix below — this
      also caught that bug live).

## Phase 3: Physical Scan-button trigger

No install step beyond what Phase 2 already needs — the button watcher is
built into the menu bar app (`scanix500-menubar`) and requires no extra
dependency.

See [`docs/superpowers/specs/2026-09-13-scanix500-button-trigger-design.md`](docs/superpowers/specs/2026-09-13-scanix500-button-trigger-design.md)
for the design and [`docs/superpowers/plans/2026-09-13-scanix500-button-trigger.md`](docs/superpowers/plans/2026-09-13-scanix500-button-trigger.md)
for the implementation plan.

### Use

With the menu bar app running, press the physical Scan button on the iX500
(with paper loaded in the ADF): a scan starts using the "Hardware Button"
profile, exactly as if you had clicked that profile in the menu. That profile
is created automatically on a fresh install, and added automatically on first
launch for an installation that predates this feature — no manual step either
way. It is an ordinary profile: edit its destination and flags to change what
the button does. If you delete it, the button becomes a permanent no-op — the
profile is not re-created on the next launch.

### Manual checklist

`button_watcher.py` and the `rumps.Timer` wiring in `app.py` have no
automated tests, since they're live hardware/GUI code:

- [ ] Launch `scanix500-menubar` with an existing `profiles.json` from a
      Phase 2 install (i.e. one that does NOT yet have a "Hardware Button"
      profile): confirm the profile is added automatically (check
      `~/Library/Application Support/scanix500/profiles.json` after
      launch, or check the "Edit Profile…"/"Delete Profile…" submenus)
      without any manual step.
- [ ] Press the physical Scan button on the iX500 (with paper loaded):
      confirm a scan starts using the "Hardware Button" profile — icon
      changes to the scanning state, then a completion notification
      appears, exactly like clicking that profile in the menu would.
- [ ] Press the button while a scan is already in progress (from a menu
      click or a previous button press): confirm nothing happens (no
      double-scan, no crash) — same guard as clicking a profile mid-scan.
- [ ] Unplug the scanner while the menu bar app is running: confirm no
      crash, no error notification spam — the app just quietly stops
      detecting presses until it's plugged back in.
- [ ] Press the button once: confirm exactly one scan runs, and no second
      scan starts after it completes (proves the button's sensor state
      clears cleanly after being read, matching the confirmed `0 → 1 → 0`
      transition from testing).
- [ ] Delete or rename the "Hardware Button" profile via the Delete/Edit
      Profile menu, then press the physical button: confirm it's a silent
      no-op (no crash, no notification) rather than triggering the wrong
      profile. Then quit and relaunch `scanix500-menubar`: confirm the
      deleted profile has NOT come back (the one-time migration is recorded
      by a `.hardware_button_seeded` marker file next to `profiles.json`).
- [ ] While the menu bar app is running and polling, confirm another
      application (e.g. VueScan, Image Capture) can still open and use the
      scanner in between polls — the device is not held open continuously.

## Phase 4: HTTP bridge

No install step beyond what Phase 2 already needs — the bridge is built
into the menu bar app (`scanix500-menubar`) and requires no extra
dependency (`http.server` is part of the Python standard library).

### Protocol version 2 (0.5.0)

Dossiary 1.44 and later show the iX500 in their scan dialog and let you pick
one or both sides, color / gray / black & white, 300 or 600 dpi, and
"split on blank pages" / "skip blank pages". The dialog talks to the bridge
with protocol version 2 (`GET /scanners`, then `POST /scan` with a JSON body
and no query string); the contract is dossiary-scan-helper's `PROTOCOL.md`.

- A version 2 scan that asks for OCR (`ocr: true`) is scanned *without* OCR,
  so the pages reach Dossiary at once; each file then gets an `ocrJob` and is
  made searchable in the background with ocrmypdf (`--deskew` on the
  searchable copy only), one job at a time. Dossiary fetches the result from
  `GET /ocr/<id>`; the safety-net copy in the scan folder is replaced by the
  searchable version only if it is still there and unchanged. If queuing a
  job fails, the file has no `ocrJob` and Dossiary runs its own OCR. The
  languages offered are the iX500's list limited to those `tesseract
  --list-langs` reports as installed. Version 1 requests still run OCR
  (`deu+eng`) as part of the scan.
- Older Dossiary releases keep working: a `POST /scan` with a query string is
  still a version 1 request, answered as before.
- `/scanners` lists the known scanners that are plugged in, found on the USB
  bus (`ioreg` on macOS, sysfs on Linux) without opening SANE. A scan for a
  known scanner that is unplugged answers `503`; an unknown scanner id `404`.
- Version 2 file entries are `{name, pages, data}` (see dossiary-scan-helper's
  `PROTOCOL.md`), unlike version 1's `{filename, content_base64}`.
- Black & white is scanned as gray and then thresholded to 1-bit (at 160).
- Checked on the real iX500: one side, gray, black & white at 600 dpi
  (crisp, margins complete, light print readable), skip blank pages on gray
  scans, OCR on black & white PDFs.
- Version 2 error bodies carry the message under both `message` and `error`,
  so Dossiary 1.43 shows them too.
- `scripts/run-conformance.sh [path to dossiary-scan-helper]` runs that
  repo's conformance suite against `scanix500-bridge --fake-scanners` (nine
  fake scanners, pairing code `000000`, testing only; 58 tests pass).
- Pages are no longer straightened or cropped by the scanner driver:
  `swdeskew` rotated a straight-fed, folded sheet by about 20°, and
  `swcrop` cut text off a letter's sides. ocrmypdf's `--deskew` straightens
  slight tilts while adding the text layer, scanix500's own trim cuts off
  only the scanner's gray background (never white paper), and a page within
  5 mm of A4, A5 or A6 comes out at exactly that size. Straightening runs
  with OCR, so a scan with OCR off isn't straightened.

**Background OCR (0.5.0).** A scan request with `"ocr": true` (and optional
`"ocrLanguages"`, e.g. `["deu", "eng"]`; the iX500 offers deu, eng, fra, spa,
chi_sim, chi_tra) runs with OCR off, so the answer comes sooner, and each
returned file carries an `"ocrJob"` id. Dossiary then polls `GET /ocr/<job>`:
`202` while queued or running, `200` with the searchable PDF once done (the
job is deleted), `404` for an unknown, fetched or expired job, `500` if no
searchable PDF could be made. Jobs run one at a time, live on disk under
`~/Library/Application Support/scanix500/ocr-jobs/`, survive a restart and
expire after 7 days. When a job finishes, the safety-net copy in the bridge
folder is replaced by the searchable version. The Scan button and menu
profiles still OCR before saving. `--fake` mode adds `fake:ocr`.

### Use (version 1)

With the menu bar app running, `POST /scan?skip_blank_filter=<true|false>&skip_ocr=<true|false>&split_on_blank=<true|false>`
to `http://127.0.0.1:8765` triggers a scan using exactly those settings —
no profile involved — and blocks until the scan finishes, returning a
JSON body:

```json
{"ok": true, "partial": false, "message": "/path/to/scan.pdf", "output_paths": ["/path/to/scan.pdf"], "files": [{"filename": "scan.pdf", "content_base64": "JVBERi0xLjQK..."}]}
```

All three query parameters are required and must be exactly `true` or
`false`; a missing or malformed one is a `400` naming which parameter(s)
were the problem. `ok: false` with `partial: true` means a partial scan
(e.g. a multi-feed jam) still produced a usable file, named in
`output_paths`. `ok: false` with `partial: false` means the scan failed
outright. A `409` means a scan is already in progress (from any trigger —
menu, hardware button, or another bridge request) and this request was
rejected immediately, not queued.

Every bridge-triggered scan writes its safety-net copy to one shared
folder, not a per-request destination — see **"Set Bridge Scan
Folder…"** below.

**`files` carries the same file(s) named in `output_paths`, base64-encoded**,
so a caller (like Dossiary) doesn't need filesystem access to the
destination folder at all — it can decode each `content_base64` entry and
write the bytes wherever it needs them. `output_paths` is still the
on-disk record: every file is written to the configured Bridge Scan
Folder as an unconditional safety net *before* this response is built,
regardless of whether the caller ever reads `files`. A path that can no
longer be read by the time the response is built (removed, permissions)
is simply omitted from `files` rather than failing the whole response.
Because of that, `files` may be shorter than `output_paths` — don't
assume `files[i]` corresponds to `output_paths[i]`; match entries by
`filename` instead.

**A bridge request blocks until the scan actually resolves — there is no
server-side timeout.** It will also block for as long as any modal dialog
is open in the menu bar app (Add/Edit/Delete Profile, or the folder
picker), since AppKit only services the main thread's queued work in
`NSDefaultRunLoopMode`, and an open modal panel runs the main loop in
`NSModalPanelRunLoopMode` instead — a caller (like Dossiary) that needs to
avoid an indefinite wait should apply its own client-side timeout.

The port defaults to `8765`; override it by setting `SCANIX500_BRIDGE_PORT`
before launching `scanix500-menubar`.

**Pairing (since 0.3.0).** A scan request needs a token: choose **"Pair a
Browser…"** in the menu, which shows a 6-digit code valid for 2 minutes (5
attempts), and send it to `POST /pair`:

    curl -s -X POST -H "Content-Type: application/json" -d '{"code": "123456", "client": "curl"}' http://127.0.0.1:8765/pair

The answer is `{"ok": true, "token": "..."}`. Dossiary does this for you:
its scan dialog shows a code field the first time. A wrong or expired code gets
`403`; a scan without a valid `Authorization: Bearer <token>` header gets
`401`. Only SHA-256 hashes of the tokens are kept, in
`~/Library/Application Support/scanix500/paired_browsers.json`;
**"Forget Paired Browsers…"** clears them, so every browser has to pair
again.

**Smoke test** (with paper loaded in the ADF, and a token from pairing):

    curl -i -X POST -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:8765/scan?skip_blank_filter=false&skip_ocr=false&split_on_blank=false"

**`GET /health`** (and, for version 2, **`GET /scanners`**, which lists the iX500) is a separate, lightweight endpoint a caller can probe
before ever attempting a scan — `200` with
`{"ok": true, "helper": "scanix500", "version": "0.4.0", "protocol": 2, "paired": false, "service": "scanix500-bridge"}` immediately (`paired` says whether
the request's own `Authorization` token is valid), no busy-guard interaction, no scanner
involvement. It exists so a client can auto-detect whether the bridge is
running on the default port before falling back to asking the person to
confirm the port manually:

    curl -i http://127.0.0.1:8765/health

**Every bridge-triggered scan's safety-net copy is written to one shared
folder**, configured via the menu bar app's own **"Set Bridge Scan
Folder…"** menu item (a native folder picker — the same one Add/Edit
Profile already uses). Defaults to `~/Documents/Scans` until you set it
explicitly. This is deliberately not a per-request destination — the
caller (Dossiary) already receives the scanned bytes directly in `files`
(see above), so this folder exists purely as a local backup, not as
something a caller picks per scan.

**Trust model**: the bridge binds to `127.0.0.1` only. Requests carrying
an `Origin` header are refused (`403`) unless it is `null` (a `file://`
page such as Dossiary) or `http://localhost:<port>` /
`http://127.0.0.1:<port>`; an allowed origin is echoed back in
`Access-Control-Allow-Origin` (no more `*`). Requests without an `Origin`
(curl, other local processes) are allowed. The origin check alone can't
keep out a web page, though: any website can send `Origin: null` from a
sandboxed iframe. That's what pairing is for — a scan needs a token that
only a browser you paired (by typing the code the menu showed you) has.
Before 0.3.0 the bridge had no such check, and any web page you visited
could start a scan and read the scanned document back.

Local processes running as you can still pair themselves only if they can
read the code off your screen; anything that can do that can also read
your files directly, so that's outside what the bridge protects against.

### Dossiary integration

[Dossiary](https://github.com/AarneAarebye/Dossiary) (a separate app)
scans through this bridge from its **📷 Scan** dialog. Since Dossiary
v1.44.0, Dossiary uses protocol version 2:

- finds the bridge on `localhost:8765` by itself (a bridge on another port
  can be entered in the dialog or in Field Settings, `scan_bridge_url`);
- lists it as "ScanSnap iX500" (`GET /scanners`), next to any scanners
  [dossiary-scan-helper](https://github.com/AarneAarebye/dossiary-scan-helper)
  offers on port 8766;
- pairs inline the first time (a code field in the dialog);
- sends a JSON `POST /scan` with the chosen sides, color mode, resolution
  and extras (split on blank pages, skip blank pages), and writes the
  returned `files` into the open library's `inbox/`.

**📸 Scan Multi** opens the same dialog with "split on blank pages"
pre-ticked. The query-string `POST /scan` described under "Use (version 1)"
is protocol version 1, used by Dossiary v1.43.0 and earlier: v1.43.0 pairs
through a separate dialog, and older versions can't pair and get `401`.
There's no profile to create and no name to keep in sync — just run
`scanix500-menubar`.

Optionally, change **"Set Bridge Scan Folder…"** if you don't want the
safety-net copy landing in `~/Documents/Scans`.
