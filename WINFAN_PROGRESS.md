# WinFan next-level product pass

Last updated: 2026-07-18

## Goal

Make WinFan a premium, local-only Windows thermal and gaming-performance
workspace that stays calm at a glance, reveals depth on demand, and remains
truthful about what the machine actually exposes.

## Workstream

- [x] Read the Windows product brief and inspect the existing implementation.
- [x] Inspect the MacFan source and visual references.
- [x] Establish a baseline compile/runtime/visual smoke result.
- [x] Run independent UI/UX, performance, hardware-safety, and accessibility reviews.
- [x] Land the seven-workspace information architecture and tray popover.
- [x] Land cached, hover-isolated charts and novel thermal/performance visuals.
- [x] Land richer local gamer, battery, sensor, and system telemetry.
- [x] Run unit tests, visual QA, compact-layout QA, and launcher validation.

## Product decisions

- CPU temperature remains the thermal headline.
- “144 Hz ready” means interaction work fits inside a 6.94 ms frame budget; it
  does not mean polling hardware or repainting continuously at 144 Hz.
- The UI does not invent FPS, ping, adapter draw, battery health, or fan range.
  Missing values are shown as unavailable/not exposed.
- LibreHardwareMonitor's direct in-process fan writes cannot provide a
  crash-proof lease. WinFan therefore defaults to **Monitoring only** until a
  separate authenticated watchdog helper can preflight, own, verify, and
  restore every override.
- Reduce Motion and window/page visibility gate animation and expensive redraws.
- All history stays on the machine; no account, analytics, or upload path is
  being added.
- Only finite, fresh, in-order live hardware samples are persisted. Demo,
  stale, unavailable, delayed, and out-of-order samples never enter history.

## Release validation

- Python compilation passed for `winfan`, `scripts`, and `tests`.
- 44 deterministic tests passed on 2026-07-18.
- The cached-chart performance probe reported 143.999 Hz, 0.004 ms p95 hover
  dispatch, one geometry build, and one static-layer build.
- All seven workspaces rendered successfully at 1360x860 and 960x640.
- Compact sidebar and page content report no horizontal overflow.
- The standard-user launcher preflight and a clean startup/quit smoke passed.

## Baseline findings

- The original `WinFan.bat` failed on this PC because `python` was not on PATH.
- The repository had no automated tests.
- The original chart rebuilt all geometry on every hover event.
- Hidden Sensors/System pages continued doing presentation work.
- Existing screenshots were visually coherent, but the app lacked the Battery,
  Settings, and dedicated gamer-performance workspaces from the brief.
- Existing direct fan control was shown active before hardware confirmation and
  could not restore after a forced process kill.

## Resume notes

Read this file first, then run the unit suite and `scripts/ui_smoke.py`. Never
re-enable direct fan writes or claim control readiness without a real helper
preflight, heartbeat lease, readback, RPM-response verification, and hardware
fault-injection tests.
