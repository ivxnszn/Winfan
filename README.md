# WinFan

[![CI](https://github.com/ivxnszn/Winfan/actions/workflows/ci.yml/badge.svg)](https://github.com/ivxnszn/Winfan/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-6f42c1.svg)](LICENSE)

WinFan is a local-first Windows thermal and gaming-performance workspace: CPU
temperature stays the headline, cooling response is shown beside the demand
that produced it, and deeper sensor/system context is one click away.

It is the Windows counterpart of [MacFan](https://github.com/ivxnszn/MacFan),
adapted for the much less predictable Windows hardware ecosystem.

## What it feels like

- **One-glance thermal story** — a Load → Heat → Cooling flow, thermal
  headroom, observed fan RPM, and a restrained live trend.
- **Gaming context without invented numbers** — CPU/GPU pressure, memory,
  storage and local network throughput, clocks/power when exposed, and a
  pressure radar that never pretends to know FPS or ping.
- **Deep history** — cached temperature and fan-response charts with exact
  sample hover, keyboard inspection, peak annotations, thresholds, gaps, and
  ranges from 1H to 30D.
- **Seven coherent workspaces** — Overview, Performance, Insights, Sensors,
  Battery, System, and Settings.
- **Fast tray access** — the tray popover keeps CPU state, cooling, the four
  familiar modes, one useful insight, and dashboard shortcuts above the fold.
- **Progressive depth** — a calm default view, searchable technical sensors,
  truthful unavailable states, and local evidence behind findings.

## Preview

![WinFan Overview](docs/screenshots/overview.png)

The repository also keeps the original [MacFan visual references](docs/reference/)
that informed the Windows port, while the screenshots above are captured from
the current WinFan build.

## The control promise

WinFan currently ships as **Monitoring only**.

LibreHardwareMonitor can expose direct fan-control surfaces on some boards,
but a Python GUI process cannot guarantee restoration after a forced kill,
sleep transition, worker hang, or process crash. WinFan therefore detects those
surfaces for diagnostics but does not write them or label them “Control ready.”
Auto remains the truthful state and Windows/firmware keeps ownership.
If a future override cannot prove that firmware control was restored, WinFan
must show **Unknown**, never Auto.

Smart, Max, and Manual stay visible so the product model remains understandable,
but they are locked until WinFan has a separate authenticated watchdog helper
that can preflight fan mappings, clamp discovered limits, confirm readback and
RPM response, expire a heartbeat lease, and restore firmware control during
fault injection. Monitoring is a complete product in the meantime.

## Run it

Double-click:

```text
WinFan.bat
```

The launcher uses the project-local `.venv` when it exists. On a fresh copy it
can create that environment from Python 3.10+ and install the pinned
`requirements.txt`. It always runs WinFan as the current standard user and
never elevates the user-writable project, Python environment, or bundled
libraries. The app itself performs no network requests. First-run dependency
installation may contact PyPI; the optional hardware-backend fetch below
contacts only the pinned NuGet package URLs.

You can validate the launcher without opening the app:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/launch.ps1 -Check
```

The current in-process LibreHardwareMonitor backend requires administrator
access for its driver, so a standard-user launch falls back to clearly labelled
local demonstration data. A future privileged component must be a separately
installed, authenticated, narrowly scoped helper; the GUI will not be elevated.

### Optional hardware backend

The LibreHardwareMonitor and HidSharp assemblies are intentionally not checked
into Git. After cloning, run this explicit, pinned fetch once if you want to
attempt live LHM sensors:

```powershell
.venv\Scripts\python.exe scripts/fetch_lhm.py
```

If the driver is unavailable or the process is not elevated, WinFan continues
in clearly labelled demo mode. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
for the upstream components and licenses.

## Smoothness and 144 Hz

Hardware is sampled at a sensible cadence; it is never polled at display refresh
rate. The 144 Hz target applies to scrolling, hover, and short interactions:

- chart axes, geometry, fills, and series are cached per data/size/DPI revision;
- hover selection uses binary search and repaints only the overlay;
- hidden pages retain lightweight models but skip layout/chart presentation;
- custom visuals are static while idle;
- Reduce Motion follows the Windows client-area animation preference;
- database writes are not tied to animation frames.

Run the deterministic chart budget check with:

```powershell
.venv\Scripts\python.exe scripts\perf_smoke.py
```

The check uses 500 samples across three series, verifies that pointer movement
does not rebuild geometry/static layers, and fails if p95 hover dispatch exceeds
the 6.94 ms interval of a 144 Hz display.

## Telemetry and privacy

- Local SQLite history: `%LOCALAPPDATA%\WinFan\telemetry.sqlite`
- Only finite, fresh, live hardware samples enter durable history; demo,
  stale, unavailable, delayed, and out-of-order samples are rejected
- No account, cloud service, advertising, analytics, or telemetry upload
- Signed battery power is shown only when a real directional sensor exposes it
- Adapter wattage, battery health, FPS, and latency are never guessed
- Settings includes local storage context and a clear-history action

## Tests and visual QA

```powershell
.venv\Scripts\python.exe -m unittest discover -v
.venv\Scripts\python.exe scripts\ui_smoke.py .\ui-smoke
```

The suite covers invalid/stale/delayed thermal samples, live-only persistence,
safe duty clamping, capability loss, write failures, local metric direction
semantics, telemetry gaps, truthful insights, chart
thresholds/overshoot/cache behavior, keyboard chart inspection, compact-layout
containment, and custom-widget accessibility.

The visual smoke script seeds deterministic local history and captures every
workspace at both 1360×860 and the supported 960×640 minimum window.

## Project map

```text
WinFan.bat                 one-click entry point
scripts/launch.ps1         runtime discovery, dependency repair, standard-user launch
scripts/ui_smoke.py        deterministic seven-page screenshot pass
scripts/perf_smoke.py      cached-chart interaction budget check
winfan/core/backend.py     LHM read-only sensors + psutil gamer/battery metrics
winfan/core/engine.py      sampling, validity checks, Auto safety semantics
winfan/core/telemetry.py   local history, coverage, retention, deletion
winfan/core/insights.py    evidence-aware findings
winfan/ui/charts.py        cached charts + Thermal Flow/Radar/Battery visuals
winfan/ui/pages.py         seven responsive workspaces
winfan/ui/popover.py       compact tray surface
winfan/ui/main_window.py   navigation, visibility gating, tray lifecycle
tests/                     deterministic core/chart/accessibility checks
```

See [WINFAN_PROGRESS.md](WINFAN_PROGRESS.md) for the resumable implementation
record and the explicit safety boundary.

Contributions and bug reports are welcome through the repository templates;
see [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

WinFan source code is released under the [MIT License](LICENSE). Optional
runtime assemblies remain under their respective upstream licenses; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
