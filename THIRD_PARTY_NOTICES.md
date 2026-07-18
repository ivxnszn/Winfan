# Third-party notices

WinFan does not commit vendor assemblies to this repository. The optional
hardware backend downloads the exact versions below into the ignored `libs/`
directory via `scripts/fetch_lhm.py`.

## LibreHardwareMonitorLib 0.9.4

- Project: [LibreHardwareMonitor](https://github.com/LibreHardwareMonitor/LibreHardwareMonitor)
- Package: `librehardwaremonitorlib` 0.9.4
- License: [Mozilla Public License 2.0](https://www.mozilla.org/en-US/MPL/2.0/)
- Scope: read-only hardware sensor access in the optional LHM backend

LibreHardwareMonitor includes additional third-party components with their own
terms. Consult the upstream repository's `THIRD-PARTY-LICENSES` materials when
redistributing its assemblies.

## HidSharp 2.1.0

- Project: [HidSharp](https://www.nuget.org/packages/HidSharp/2.1.0)
- Package: `hidsharp` 2.1.0
- License: [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)
- Scope: USB/HID access used by LibreHardwareMonitor

These notices apply to the optional fetched assemblies, not to WinFan source
code. WinFan source is licensed separately under the MIT License.
