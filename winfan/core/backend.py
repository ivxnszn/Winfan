"""Hardware access and truthful local metric collection.

LibreHardwareMonitor (LHM) is used as a read-only sensor source.  Direct
in-process fan writes are deliberately disabled: a GUI process cannot provide
the independent heartbeat/watchdog needed to promise that overrides are
released after a crash, hang, sleep transition, or forced termination.
"""

from __future__ import annotations

import ctypes
import math
import random
import sys
import time
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any, Callable

import psutil

LIBS_DIR = Path(__file__).resolve().parent.parent.parent / "libs"

DIRECT_CONTROL_REASON = (
    "Monitoring only: direct LibreHardwareMonitor fan writes are disabled "
    "until WinFan has an independent watchdog helper."
)
DEMO_CONTROL_REASON = "Monitoring only: demo data cannot control hardware."
SAMPLE_STATES = frozenset({"live", "demo", "stale", "unavailable"})


class FanControlError(RuntimeError):
    """Base class for a fan command that was not confirmed."""


class FanControlUnavailableError(FanControlError):
    """Raised when the active backend cannot safely own fan control."""


def is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _finite(value: Any) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


# ---------------------------------------------------------------- model

@dataclass
class Sensor:
    key: str
    name: str
    kind: str
    unit: str
    value: float = 0.0
    session_min: float = math.inf
    session_max: float = -math.inf
    last_seen: float | None = None
    source: str = "lhm"
    is_demo: bool = False

    def push(self, value: float, ts: float | None = None) -> bool:
        """Store a finite observation and return whether it was accepted."""
        if not _finite(value):
            return False
        v = float(value)
        self.value = v
        self.session_min = min(self.session_min, v)
        self.session_max = max(self.session_max, v)
        self.last_seen = time.time() if ts is None else float(ts)
        return True


@dataclass
class Fan:
    key: str
    name: str
    rpm: float = 0.0
    percent: float | None = None      # read-only duty sensor, if exposed
    max_rpm: float = 0.0              # highest RPM observed this session
    controllable: bool = False        # true only for a watchdog-backed backend
    target: float | None = None       # verified target readback, never inferred
    min_percent: float | None = None
    max_percent: float | None = None
    zero_rpm_supported: bool = False
    last_seen: float | None = None


@dataclass(frozen=True)
class FanVerification:
    """Independent evidence returned after a fan command batch.

    A command acknowledgement is not evidence that hardware accepted a target.
    A future watchdog-backed helper must return the target read back from the
    hardware, an observed RPM, and an explicit response decision made after its
    bounded verification window.
    """

    readback_percent: float
    rpm: float
    response_confirmed: bool


@dataclass
class SystemMetrics:
    """Non-blocking local metrics sampled alongside a hardware snapshot.

    Rate fields are ``None`` on the first sample because no interval exists.
    ``battery_power_w`` is signed (+ charging, - discharging) only when an LHM
    power sensor itself provides enough direction semantics; it is never
    derived from a charger rating, capacity, or guessed voltage.
    """

    ts: float | None = None
    cpu_load_percent: float | None = None
    cpu_frequency_mhz: float | None = None
    memory_used_bytes: int | None = None
    memory_percent: float | None = None
    disk_read_bps: float | None = None
    disk_write_bps: float | None = None
    network_recv_bps: float | None = None
    network_sent_bps: float | None = None
    gpu_load_percent: float | None = None
    gpu_power_w: float | None = None
    battery_state: str | None = None
    battery_percent: float | None = None
    battery_seconds: float | None = None
    battery_time_kind: str | None = None
    battery_power_w: float | None = None
    external_power: bool | None = None
    sources: dict[str, str] = field(default_factory=dict)

    def numeric_values(self) -> dict[str, float]:
        """Return finite numeric fields suitable for local telemetry storage."""
        result: dict[str, float] = {}
        excluded = {"ts", "sources", "battery_state", "battery_time_kind"}
        for item in fields(self):
            if item.name in excluded:
                continue
            value = getattr(self, item.name)
            if isinstance(value, bool):
                result[item.name] = 1.0 if value else 0.0
            elif _finite(value):
                result[item.name] = float(value)
        return result


@dataclass
class Snapshot:
    ts: float
    cpu_temp: float | None
    gpu_temp: float | None
    sensors: list[Sensor] = field(default_factory=list)
    fans: list[Fan] = field(default_factory=list)
    control_available: bool = False
    source: str = "demo"              # "lhm" | "demo" | "unavailable"
    metrics: SystemMetrics = field(default_factory=SystemMetrics)
    control_reason: str = ""
    control_detected: bool = False
    control_surfaces: list[str] = field(default_factory=list)
    sample_state: str = "live"        # live | demo | stale | unavailable
    sample_reason: str = ""

    def __post_init__(self) -> None:
        if self.sample_state not in SAMPLE_STATES:
            raise ValueError(f"unknown sample state: {self.sample_state}")


def unavailable_snapshot(reason: str, *, source: str = "unavailable",
                         state: str = "unavailable",
                         ts: float | None = None) -> Snapshot:
    """Create a value-free snapshot that cannot be mistaken for live data."""
    timestamp = time.time() if ts is None else float(ts)
    return Snapshot(
        ts=timestamp,
        cpu_temp=None,
        gpu_temp=None,
        sensors=[],
        fans=[],
        control_available=False,
        source=source,
        metrics=SystemMetrics(ts=timestamp),
        control_reason=f"Monitoring only: {reason}",
        sample_state=state,
        sample_reason=reason,
    )


# ---------------------------------------------------------- system metrics

def _counter_rate(current: float | int | None, previous: float | int | None,
                  elapsed: float | None) -> float | None:
    """Return a counter delta rate without inventing data after a reset."""
    if current is None or previous is None or elapsed is None or elapsed <= 0:
        return None
    delta = float(current) - float(previous)
    if not math.isfinite(delta) or delta < 0:
        return None
    return delta / elapsed


class SystemMetricsCollector:
    """Cheap psutil counters plus explicitly sourced LHM gamer metrics."""

    def __init__(self, psutil_module=psutil,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._psutil = psutil_module
        self._clock = clock
        self._last_clock: float | None = None
        self._last_disk: tuple[int, int] | None = None
        self._last_net: tuple[int, int] | None = None

    @staticmethod
    def _safe(callable_, default=None):
        try:
            return callable_()
        except Exception:
            return default

    def collect(self, *, wall_ts: float | None = None,
                gpu_load_percent: float | None = None,
                gpu_power_w: float | None = None,
                battery_power_w: float | None = None,
                gpu_load_source: str | None = None,
                gpu_power_source: str | None = None,
                battery_power_source: str | None = None) -> SystemMetrics:
        now_mono = float(self._clock())
        elapsed = (now_mono - self._last_clock
                   if self._last_clock is not None else None)
        self._last_clock = now_mono

        cpu_load = self._safe(lambda: self._psutil.cpu_percent(interval=None))
        freq = self._safe(self._psutil.cpu_freq)
        vm = self._safe(self._psutil.virtual_memory)
        disk = self._safe(self._psutil.disk_io_counters)
        net = self._safe(self._psutil.net_io_counters)
        battery = self._safe(self._psutil.sensors_battery)

        disk_now = ((int(disk.read_bytes), int(disk.write_bytes))
                    if disk is not None else None)
        net_now = ((int(net.bytes_recv), int(net.bytes_sent))
                   if net is not None else None)

        metrics = SystemMetrics(ts=time.time() if wall_ts is None else wall_ts)
        if _finite(cpu_load):
            metrics.cpu_load_percent = max(0.0, min(100.0, float(cpu_load)))
            metrics.sources["cpu_load_percent"] = "psutil"
        if freq is not None and _finite(getattr(freq, "current", None)):
            metrics.cpu_frequency_mhz = max(0.0, float(freq.current))
            metrics.sources["cpu_frequency_mhz"] = "psutil"
        if vm is not None:
            if _finite(getattr(vm, "used", None)):
                metrics.memory_used_bytes = max(0, int(vm.used))
                metrics.sources["memory_used_bytes"] = "psutil"
            if _finite(getattr(vm, "percent", None)):
                metrics.memory_percent = max(0.0, min(100.0, float(vm.percent)))
                metrics.sources["memory_percent"] = "psutil"

        if disk_now is not None:
            previous = self._last_disk
            metrics.disk_read_bps = _counter_rate(
                disk_now[0], previous[0] if previous else None, elapsed)
            metrics.disk_write_bps = _counter_rate(
                disk_now[1], previous[1] if previous else None, elapsed)
            self._last_disk = disk_now
            if metrics.disk_read_bps is not None:
                metrics.sources["disk_read_bps"] = "psutil"
                metrics.sources["disk_write_bps"] = "psutil"
        if net_now is not None:
            previous = self._last_net
            metrics.network_recv_bps = _counter_rate(
                net_now[0], previous[0] if previous else None, elapsed)
            metrics.network_sent_bps = _counter_rate(
                net_now[1], previous[1] if previous else None, elapsed)
            self._last_net = net_now
            if metrics.network_recv_bps is not None:
                metrics.sources["network_recv_bps"] = "psutil"
                metrics.sources["network_sent_bps"] = "psutil"

        if _finite(gpu_load_percent):
            metrics.gpu_load_percent = max(
                0.0, min(100.0, float(gpu_load_percent)))
            metrics.sources["gpu_load_percent"] = gpu_load_source or "lhm"
        if _finite(gpu_power_w) and float(gpu_power_w) >= 0:
            metrics.gpu_power_w = float(gpu_power_w)
            metrics.sources["gpu_power_w"] = gpu_power_source or "lhm"
        if _finite(battery_power_w):
            metrics.battery_power_w = float(battery_power_w)
            metrics.sources["battery_power_w"] = (
                battery_power_source or "lhm")

        if battery is not None:
            if _finite(getattr(battery, "percent", None)):
                metrics.battery_percent = max(
                    0.0, min(100.0, float(battery.percent)))
                metrics.sources["battery_percent"] = "psutil"
            plugged = bool(getattr(battery, "power_plugged", False))
            metrics.external_power = plugged
            metrics.sources["external_power"] = "psutil"
            seconds = getattr(battery, "secsleft", None)
            if _finite(seconds) and float(seconds) >= 0:
                metrics.battery_seconds = float(seconds)
                metrics.battery_time_kind = (
                    "reported" if plugged else "remaining")
                metrics.sources["battery_seconds"] = "psutil"

            power = metrics.battery_power_w
            if power is not None and power > 0.5:
                metrics.battery_state = "charging"
            elif power is not None and power < -0.5:
                metrics.battery_state = "discharging"
            elif power is not None and abs(power) <= 0.5 and plugged:
                metrics.battery_state = "connected_idle"
            elif plugged:
                # psutil proves external power, not that cells are charging.
                metrics.battery_state = "connected"
            else:
                metrics.battery_state = "discharging"
        elif metrics.battery_power_w is not None:
            metrics.battery_state = (
                "charging" if metrics.battery_power_w > 0 else
                "discharging" if metrics.battery_power_w < 0 else "unknown")

        return metrics


# ---------------------------------------------------------------- LHM

CPU_PREFERRED = (
    "core (tctl/tdie)", "cpu package", "core average", "core max", "cpu")
GPU_TEMP_PREFERRED = ("gpu core", "gpu package", "gpu hot spot", "hot spot")
GPU_LOAD_PREFERRED = ("gpu core", "gpu total", "d3d 3d", "3d")
GPU_POWER_PREFERRED = (
    "gpu package", "total board power", "board power", "gpu power")

_GENERIC_SENSOR_UNITS = (
    ("Temperature", "°C"),
    ("Load", "%"),
    ("Clock", "MHz"),
    ("Power", "W"),
    ("Voltage", "V"),
    ("Current", "A"),
    ("Data", "GB"),
    ("SmallData", "MB"),
    ("Throughput", "B/s"),
    ("Energy", "mWh"),
    ("Level", "%"),
    ("Frequency", "Hz"),
    ("Humidity", "%"),
)


def _preferred(candidates: list[tuple[str, float, str]],
               names: tuple[str, ...], *, fallback_max: bool = True
               ) -> tuple[float | None, str | None]:
    for preferred_name in names:
        for name, value, source in candidates:
            if preferred_name in name:
                return value, source
    if not candidates:
        return None, None
    chosen = max(candidates, key=lambda item: item[1]) if fallback_max else candidates[0]
    return chosen[1], chosen[2]


def _signed_battery_power(name: str, value: float) -> float | None:
    """Normalize only direction that the real sensor name/value establishes."""
    if not _finite(value):
        return None
    lower = name.lower()
    v = float(value)
    if "discharge" in lower:
        return -abs(v)
    if "charge" in lower:
        return abs(v)
    if v < 0:
        # A negative raw power value already exposes direction.
        return v
    return None


class LhmBackend:
    """LibreHardwareMonitor read-only backend."""

    def __init__(self) -> None:
        dll = LIBS_DIR / "LibreHardwareMonitorLib.dll"
        if not dll.exists():
            raise RuntimeError(
                f"LibreHardwareMonitorLib.dll not found in {LIBS_DIR} "
                "(run: python scripts/fetch_lhm.py)")
        if not is_admin():
            raise RuntimeError("administrator rights required for the sensor driver")

        import clr  # pythonnet
        clr.AddReference(str(dll))
        from LibreHardwareMonitor.Hardware import Computer, SensorType  # noqa

        self._SensorType = SensorType
        self._computer = Computer()
        self._computer.IsCpuEnabled = True
        self._computer.IsGpuEnabled = True
        self._computer.IsMotherboardEnabled = True
        self._computer.IsControllerEnabled = True
        self._computer.IsStorageEnabled = True
        self._computer.IsMemoryEnabled = True
        self._computer.IsBatteryEnabled = True
        self._computer.Open()

        self._sensors: dict[str, Sensor] = {}
        self._fans: dict[str, Fan] = {}
        # Observed read-only surfaces.  No ownership or writes are implied.
        self._controls: dict[str, object] = {}
        self._metrics = SystemMetricsCollector()

    @staticmethod
    def _kind(hw_type: str) -> str:
        lower = hw_type.lower()
        if "cpu" in lower:
            return "cpu"
        if "gpu" in lower:
            return "gpu"
        if "storage" in lower:
            return "storage"
        if "battery" in lower:
            return "battery"
        return "other"

    def _walk(self, hardware, out: list) -> None:
        hardware.Update()
        for sub in hardware.SubHardware:
            self._walk(sub, out)
        for sensor in hardware.Sensors:
            out.append((hardware, sensor))

    def _unit_for(self, sensor_type) -> str | None:
        st = self._SensorType
        for enum_name, unit in _GENERIC_SENSOR_UNITS:
            enum_value = getattr(st, enum_name, None)
            if enum_value is not None and sensor_type == enum_value:
                return unit
        return None

    def poll(self) -> Snapshot:  # noqa: C901
        st = self._SensorType
        pairs: list = []
        for hardware in self._computer.Hardware:
            self._walk(hardware, pairs)

        now = time.time()
        cpu_candidates: list[tuple[str, float, str]] = []
        gpu_temp_candidates: list[tuple[str, float, str]] = []
        gpu_load_candidates: list[tuple[str, float, str]] = []
        gpu_power_candidates: list[tuple[str, float, str]] = []
        battery_power_candidates: list[tuple[str, float, str]] = []
        control_values: dict[str, tuple[object, float | None, str]] = {}
        seen_fans: set[str] = set()
        seen_sensors: set[str] = set()

        for fan in self._fans.values():
            fan.controllable = False
            fan.percent = None
            fan.target = None

        for hardware, raw_sensor in pairs:
            key = str(raw_sensor.Identifier)
            name = f"{hardware.Name} {raw_sensor.Name}".strip()
            kind = self._kind(str(hardware.HardwareType))
            sensor_type = raw_sensor.SensorType

            if sensor_type == st.Control and raw_sensor.Control is not None:
                value = (float(raw_sensor.Value)
                         if _finite(raw_sensor.Value) else None)
                control_values[key] = (raw_sensor, value, name)
                continue
            if raw_sensor.Value is None or not _finite(raw_sensor.Value):
                continue
            value = float(raw_sensor.Value)

            if sensor_type == st.Fan:
                if value < 0:
                    continue
                fan = self._fans.get(key)
                if fan is None:
                    fan = self._fans[key] = Fan(key=key, name=str(raw_sensor.Name))
                fan.rpm = value
                fan.max_rpm = max(fan.max_rpm, value)
                fan.last_seen = now
                seen_fans.add(key)
                continue

            unit = self._unit_for(sensor_type)
            if unit is None:
                continue
            sensor = self._sensors.get(key)
            if sensor is None:
                sensor = self._sensors[key] = Sensor(
                    key=key, name=name, kind=kind, unit=unit, source="lhm")
            else:
                sensor.name, sensor.kind, sensor.unit = name, kind, unit
            if not sensor.push(value, now):
                continue
            seen_sensors.add(key)

            candidate = (str(raw_sensor.Name).lower(), value, key)
            if sensor_type == st.Temperature:
                if kind == "cpu":
                    cpu_candidates.append(candidate)
                elif kind == "gpu":
                    gpu_temp_candidates.append(candidate)
            elif sensor_type == getattr(st, "Load", None) and kind == "gpu":
                gpu_load_candidates.append(candidate)
            elif sensor_type == getattr(st, "Power", None):
                if kind == "gpu":
                    gpu_power_candidates.append(candidate)
                elif kind == "battery":
                    battery_power_candidates.append(candidate)

        cpu_temp, _ = _preferred(cpu_candidates, CPU_PREFERRED)
        gpu_temp, _ = _preferred(gpu_temp_candidates, GPU_TEMP_PREFERRED)
        gpu_load, gpu_load_source = _preferred(
            gpu_load_candidates, GPU_LOAD_PREFERRED)
        gpu_power, gpu_power_source = _preferred(
            gpu_power_candidates, GPU_POWER_PREFERRED)

        battery_power = battery_power_source = None
        for name, value, source in battery_power_candidates:
            signed = _signed_battery_power(name, value)
            if signed is not None:
                battery_power, battery_power_source = signed, source
                break

        # Associate a read-only duty reading with an RPM sensor for display.
        # The heuristic is never used to grant write capability.
        self._controls = {key: item[0] for key, item in control_values.items()}
        for control_key, (_, value, _) in control_values.items():
            stem = control_key.rsplit("/", 2)[0]
            index = control_key.rsplit("/", 1)[-1]
            for fan_key in seen_fans:
                if fan_key.startswith(stem) and fan_key.endswith("/" + index):
                    self._fans[fan_key].percent = value

        control_surfaces = [
            f"{name} [{key}]" for key, (_, _, name) in sorted(control_values.items())]
        metrics = self._metrics.collect(
            wall_ts=now,
            gpu_load_percent=gpu_load,
            gpu_power_w=gpu_power,
            battery_power_w=battery_power,
            gpu_load_source=gpu_load_source,
            gpu_power_source=gpu_power_source,
            battery_power_source=battery_power_source,
        )

        return Snapshot(
            ts=now,
            cpu_temp=cpu_temp,
            gpu_temp=gpu_temp,
            sensors=sorted(
                (self._sensors[key] for key in seen_sensors),
                key=lambda sensor: -sensor.value),
            fans=[self._fans[key] for key in sorted(seen_fans)],
            control_available=False,
            source="lhm",
            metrics=metrics,
            control_reason=DIRECT_CONTROL_REASON,
            control_detected=bool(control_values),
            control_surfaces=control_surfaces,
            sample_state="live",
            sample_reason=("" if cpu_temp is not None else
                           "CPU temperature is not exposed in the current hardware sample."),
        )

    def set_fan(self, key: str, percent: float | None) -> bool:
        del key, percent
        raise FanControlUnavailableError(DIRECT_CONTROL_REASON)

    def restore_all(self) -> bool:
        # This backend can never acquire an override, so there is nothing to
        # restore.  Returning True is an explicit, truthful acknowledgement.
        return True

    def close(self) -> bool:
        self._computer.Close()
        return True


# ---------------------------------------------------------------- demo

class DemoBackend:
    """Synthetic thermal fixtures plus real, non-privileged system counters."""

    def __init__(self) -> None:
        self._t0 = time.time()
        self._temp = 58.0
        self._rpm = 1800.0
        self._sensors = [
            Sensor("demo/cpu/pkg", "CPU Package (demo)", "cpu", "°C",
                   source="demo", is_demo=True),
            Sensor("demo/cpu/c0", "CPU Core #1 (demo)", "cpu", "°C",
                   source="demo", is_demo=True),
            Sensor("demo/cpu/c1", "CPU Core #2 (demo)", "cpu", "°C",
                   source="demo", is_demo=True),
            Sensor("demo/gpu/core", "GPU Core (demo)", "gpu", "°C",
                   source="demo", is_demo=True),
            Sensor("demo/ssd", "SSD (demo)", "storage", "°C",
                   source="demo", is_demo=True),
            Sensor("demo/mb", "Motherboard (demo)", "other", "°C",
                   source="demo", is_demo=True),
            Sensor("demo/gpu/load", "GPU Load (demo)", "gpu", "%",
                   source="demo", is_demo=True),
            Sensor("demo/gpu/power", "GPU Power (demo)", "gpu", "W",
                   source="demo", is_demo=True),
        ]
        self._fans = [Fan("demo/fan/0", "System fan (demo)")]
        self._metrics = SystemMetricsCollector()

    def poll(self) -> Snapshot:
        now = time.time()
        t = now - self._t0
        base = 58 + 9 * math.sin(t / 47) + 5 * math.sin(t / 13)
        self._temp += (base - self._temp) * 0.3 + random.uniform(-1.2, 1.2)
        temp = max(38.0, min(96.0, self._temp))

        offsets = [0, -3.5, -2.0, -8.0, -18.0, -22.0]
        for sensor, offset in zip(self._sensors[:6], offsets):
            sensor.push(round(temp + offset + random.uniform(-0.8, 0.8), 1), now)
        gpu_load = max(0.0, min(100.0, 48 + 35 * math.sin(t / 19)))
        gpu_power = 28 + gpu_load * 1.45
        self._sensors[6].push(round(gpu_load, 1), now)
        self._sensors[7].push(round(gpu_power, 1), now)

        target = 1200 + max(0.0, temp - 45) * 65
        self._rpm += (target - self._rpm) * 0.2
        fan = self._fans[0]
        fan.rpm = round(self._rpm)
        fan.max_rpm = max(fan.max_rpm, fan.rpm)
        fan.last_seen = now
        fan.target = None
        fan.controllable = False

        metrics = self._metrics.collect(
            wall_ts=now,
            gpu_load_percent=gpu_load,
            gpu_power_w=gpu_power,
            gpu_load_source="demo",
            gpu_power_source="demo",
        )
        return Snapshot(
            ts=now,
            cpu_temp=self._sensors[0].value,
            gpu_temp=self._sensors[3].value,
            sensors=sorted(self._sensors, key=lambda sensor: -sensor.value),
            fans=list(self._fans),
            control_available=False,
            source="demo",
            metrics=metrics,
            control_reason=DEMO_CONTROL_REASON,
            sample_state="demo",
            sample_reason="Values are generated locally for demonstration and are not hardware readings.",
        )

    def set_fan(self, key: str, percent: float | None) -> bool:
        del key, percent
        raise FanControlUnavailableError(DEMO_CONTROL_REASON)

    def restore_all(self) -> bool:
        return True

    def close(self) -> bool:
        return True


def create_backend() -> tuple[object, str | None]:
    """Return ``(backend, problem)``; ``problem`` is absent for live LHM."""
    if sys.platform != "win32":
        return DemoBackend(), "WinFan sensors require Windows"
    try:
        return LhmBackend(), None
    except Exception as exc:
        return DemoBackend(), str(exc)
