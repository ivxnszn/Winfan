# Security policy

## Reporting a vulnerability

Please report security issues privately through GitHub's Security Advisories
for this repository rather than opening a public issue with exploit details.
Include the affected version, operating-system context, reproduction steps, and
any relevant logs with secrets removed.

## Safety boundary

WinFan is monitoring-only. The shipped GUI does not write fan controls, request
UAC elevation, or upload telemetry. Any future control helper must be separately
authenticated, narrowly scoped, lease-based, and verified through readback,
RPM response, restore confirmation, and fault-injection tests.
