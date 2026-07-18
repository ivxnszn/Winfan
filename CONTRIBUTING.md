# Contributing to WinFan

Thanks for helping improve WinFan. The project is intentionally local-first and
monitoring-only until a separately authenticated safety helper exists.

## Before opening a pull request

```powershell
.venv\Scripts\python.exe -m unittest discover -v
.venv\Scripts\python.exe -m compileall -q .\winfan .\scripts .\tests
.venv\Scripts\python.exe scripts\perf_smoke.py
```

For UI changes, also run the deterministic visual smoke capture:

```powershell
.venv\Scripts\python.exe scripts\ui_smoke.py .\ui-smoke
```

Keep values truthful: unavailable sensors must remain unavailable, demo data
must remain labelled, and no fan write may be added without the watchdog,
readback, RPM-response, lease-expiry, and fault-injection guarantees described
in the README.
