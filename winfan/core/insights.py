"""Cautious insights derived from locally recorded observations."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

import psutil

from .telemetry import Telemetry

DAY = 86400
HOT_LINE = 80.0


@dataclass
class Finding:
    icon: str
    title: str
    detail: str
    tone: str          # "info" | "warn" | "good"


def _fmt_dur(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 86400:
        return f"{seconds // 86400} d {(seconds % 86400) // 3600} h"
    if seconds >= 3600:
        return f"{seconds // 3600} h {(seconds % 3600) // 60} min"
    if seconds >= 60:
        return f"{seconds // 60} min"
    return f"{seconds} s"


def _valid_cpu(value) -> float | None:
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(numeric) or not 1.0 <= numeric <= 125.0:
        return None
    return numeric


def compute(tele: Telemetry, mode: str, control_ready: bool,
            cpu_now: float | None, machine=None,
            cpu_fresh: bool | None = None) -> dict:
    """Return evidence blocks without presenting hypotheses as observations.

    ``cpu_fresh=False`` lets a caller explicitly mark a cached reading stale.
    The extra argument is optional so existing UI callers remain compatible.
    """
    del mode  # requested mode is not evidence; confirmed events come from Telemetry
    stats24 = tele.stats("cpu_temp", DAY)
    recorded = tele.recorded_seconds("cpu_temp", DAY)
    above = tele.seconds_above("cpu_temp", HOT_LINE, DAY)
    controlled = tele.controlled_seconds(DAY)

    now_rows: list[Finding] = []
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    load = psutil.cpu_percent(interval=None)

    cpu_value = None if cpu_fresh is False else _valid_cpu(cpu_now)
    if cpu_value is None:
        now_rows.append(Finding(
            "warning", "CPU temperature unavailable",
            "The live CPU reading is missing, stale, or invalid. WinFan cannot "
            "draw a current thermal conclusion.", "warn"))
    elif cpu_value < 65:
        now_rows.append(Finding(
            "checkcircle", "Below the warm line",
            "The current CPU sample is below WinFan's 65°C display line.", "good"))
    elif cpu_value >= HOT_LINE:
        now_rows.append(Finding(
            "warning", "Running hot right now",
            f"CPU is at {cpu_value:.0f}°C — above the {HOT_LINE:.0f}°C line.",
            "warn"))
    else:
        now_rows.append(Finding(
            "info", "CPU is in the warm band",
            "The current sample is between WinFan's 65°C and 80°C display lines.",
            "info"))

    now_rows.append(Finding(
        "chip", f"{load:.0f}% CPU load",
        "Sustained load can contribute to heat; this sample alone does not "
        "establish the cause.", "warn" if load > 80 else "info"))
    if swap.used > 512 * 1024 * 1024:
        now_rows.append(Finding(
            "hdd", f"{swap.used / 2**30:.1f} GB of swap in use",
            "Swap activity may add background I/O; correlate it with recorded "
            "temperature before drawing a conclusion.", "info"))
    if machine is not None and machine.has_battery:
        battery = psutil.sensors_battery()
        if battery is not None:
            if battery.power_plugged:
                now_rows.append(Finding(
                    "power", f"Plugged in · {battery.percent:.0f}%",
                    "External power can permit a higher performance policy; it "
                    "does not prove the source of heat.", "info"))
            else:
                now_rows.append(Finding(
                    "battery", f"On battery · {battery.percent:.0f}%",
                    "The active Windows power policy may limit performance while "
                    "on battery.", "info"))
    now_rows.append(Finding(
        "memory", f"{vm.percent:.0f}% memory in use",
        f"{vm.available / 2**30:.1f} GB available.",
        "warn" if vm.percent > 90 else "info"))

    record_rows: list[Finding] = []
    peak = stats24.get("max")
    if peak is not None:
        peak_ts = stats24.get("peak_ts")
        when = time.strftime("%H:%M", time.localtime(peak_ts)) if peak_ts else "—"
        record_rows.append(Finding(
            "flame" if peak >= HOT_LINE else "trend",
            f"Peak {peak:.0f}°C at {when}",
            "The hottest recorded sample in the last 24 hours"
            + (f" crossed the {HOT_LINE:.0f}°C line." if peak >= HOT_LINE
               else f" stayed under the {HOT_LINE:.0f}°C line."),
            "warn" if peak >= HOT_LINE else "good"))
        record_rows.append(Finding(
            "clock", f"{_fmt_dur(above)} above {HOT_LINE:.0f}°C" if above
            else f"No observed time above {HOT_LINE:.0f}°C",
            "Observed intervals at or above the hot line; telemetry gaps are "
            "not counted as continuous exposure.",
            "warn" if above > 1800 else "good" if above == 0 else "info"))

    activity_rows = [
        Finding(
            "fan", f"Non-Auto mode recorded for {_fmt_dur(controlled)}"
            if controlled else "No confirmed override mode recorded",
            "Based on confirmed app-mode events; this is not proof of a specific "
            "fan RPM response.", "info"),
        Finding(
            "history", f"Uptime {_fmt_dur(time.time() - psutil.boot_time())}",
            "Time since the last Windows boot.", "info"),
        Finding(
            "shield", "Control ready" if control_ready else "Monitoring only",
            "A watchdog-backed backend reports control capability; each request "
            "still requires confirmation."
            if control_ready else
            "No watchdog-backed fan control is available in this session.",
            "good" if control_ready else "info"),
    ]

    findings = len(now_rows) + len(record_rows) + len(activity_rows)
    return {
        "now_c": cpu_value,
        "peak_24h": peak,
        "recorded": _fmt_dur(recorded) if recorded else "0 min",
        "findings": findings,
        "right_now": now_rows,
        "thermal_record": record_rows,
        "activity": activity_rows,
    }
