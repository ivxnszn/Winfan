"""Sampling, telemetry, and conservative control-state coordination.

The shipped LHM backend is intentionally monitoring-only.  The control path
remains testable for a future watchdog-backed helper, but a command acceptance
never confirms a mode. Independent target readback and RPM-response evidence
is required, and invalid telemetry or any failed verification requests Auto.
"""

from __future__ import annotations

import math
import threading
import time

from PySide6.QtCore import QObject, QThread, Signal

from .backend import FanVerification, Snapshot, create_backend, unavailable_snapshot
from .telemetry import Telemetry

SAMPLE_INTERVAL = 2.0
MODES = ("auto", "smart", "max", "manual")

CPU_TEMP_MIN_C = 1.0
CPU_TEMP_MAX_C = 125.0
MAX_SNAPSHOT_AGE = 6.0
MIN_SAFE_DUTY = 35.0
MAX_SAFE_DUTY = 100.0
TARGET_READBACK_TOLERANCE = 2.0

# Smart mode: temperature -> duty request.  The eventual helper must still
# provide hardware-specific bounds; Engine never sends below MIN_SAFE_DUTY.
SMART_CURVE = [(45.0, 0.0), (55.0, 30.0), (65.0, 45.0),
               (75.0, 62.0), (85.0, 85.0), (92.0, 100.0)]
SMART_HYSTERESIS = 3.0
SMART_STEP_LIMIT = 8.0


def _finite(value) -> bool:
    try:
        return math.isfinite(float(value))
    except (TypeError, ValueError, OverflowError):
        return False


def curve_duty(temp: float, boost_at: float) -> float:
    """Interpolate the Smart curve; invalid inputs are never treated as cool."""
    if not _finite(temp) or not _finite(boost_at):
        raise ValueError("temperature and boost threshold must be finite")
    temp = float(temp)
    boost_at = float(boost_at)
    if temp >= boost_at:
        return 100.0
    if temp <= SMART_CURVE[0][0]:
        return SMART_CURVE[0][1]
    if temp >= SMART_CURVE[-1][0]:
        return SMART_CURVE[-1][1]
    for (t0, d0), (t1, d1) in zip(SMART_CURVE, SMART_CURVE[1:]):
        if t0 <= temp <= t1:
            fraction = (temp - t0) / (t1 - t0)
            return d0 + fraction * (d1 - d0)
    return SMART_CURVE[-1][1]


def clamp_manual_duty(percent: float, minimum: float = MIN_SAFE_DUTY,
                      maximum: float = MAX_SAFE_DUTY) -> float:
    """Clamp a finite manual request to conservative, ordered bounds."""
    if not all(_finite(value) for value in (percent, minimum, maximum)):
        raise ValueError("fan duty and bounds must be finite")
    low = max(MIN_SAFE_DUTY, float(minimum))
    high = min(MAX_SAFE_DUTY, float(maximum))
    if low > high:
        raise ValueError("fan duty bounds do not contain a safe range")
    return max(low, min(high, float(percent)))


def snapshot_has_valid_cpu(snapshot: Snapshot, *, now: float | None = None,
                           max_age: float = MAX_SNAPSHOT_AGE) -> bool:
    """Validate the thermal signal that guards every override mode."""
    if getattr(snapshot, "sample_state", "live") != "live":
        return False
    if not _finite(snapshot.cpu_temp):
        return False
    temperature = float(snapshot.cpu_temp)
    if not CPU_TEMP_MIN_C <= temperature <= CPU_TEMP_MAX_C:
        return False
    if not _finite(snapshot.ts):
        return False
    current = time.time() if now is None else float(now)
    age = current - float(snapshot.ts)
    return -1.0 <= age <= max_age


class Engine(QThread):
    snapshot = Signal(object)
    status = Signal(str)
    mode_changed = Signal(str)       # confirmed mode only
    mode_requested = Signal(str)     # optional applying-state hook for the UI

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._running = True
        self._stop_event = threading.Event()
        self._state_lock = threading.RLock()
        self._mode = "auto"               # backend-confirmed state
        self._requested_mode = "auto"
        self._boost_at = 85.0
        self._manual: dict[str, float] = {}
        self._applied: dict[str, float] = {}
        self._restore_pending = False
        self._capability_ready = False
        self._smart_temp_high = 0.0
        self._failures = 0
        self.problem: str | None = None

    # ----------------------------------------------------------- public state
    def set_mode(self, mode: str) -> bool:
        """Request a mode; ``mode`` is not confirmed until a backend tick."""
        if mode not in MODES:
            return False
        with self._state_lock:
            if mode != "auto" and (
                    not self._capability_ready or self._restore_pending or
                    self._mode == "unknown"):
                return False
            if mode == self._requested_mode:
                return True
            self._requested_mode = mode
            if mode == "smart":
                self._smart_temp_high = 0.0
        self.mode_requested.emit(mode)
        return True

    @property
    def mode(self) -> str:
        with self._state_lock:
            return self._mode

    @property
    def requested_mode(self) -> str:
        with self._state_lock:
            return self._requested_mode

    def set_boost_threshold(self, celsius: float) -> None:
        if not _finite(celsius):
            raise ValueError("boost threshold must be finite")
        with self._state_lock:
            self._boost_at = max(70.0, min(95.0, float(celsius)))

    @property
    def boost_threshold(self) -> float:
        with self._state_lock:
            return self._boost_at

    def set_manual_duty(self, fan_key: str, percent: float) -> None:
        if not fan_key:
            raise ValueError("fan key must not be empty")
        duty = clamp_manual_duty(percent)
        with self._state_lock:
            self._manual[fan_key] = duty

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()

    # --------------------------------------------------------------- lifecycle
    def run(self) -> None:  # noqa: C901
        backend, problem = create_backend()
        self.problem = problem
        self.status.emit(problem or "")
        telemetry = Telemetry()
        last_mode_recorded: str | None = None
        last_sample_source = "unavailable"
        had_live_sample = False

        try:
            while self._running:
                started = time.monotonic()
                try:
                    snap = backend.poll()
                    last_sample_source = snap.source
                    self._failures = 0
                except Exception as exc:
                    self._failures += 1
                    self._capability_ready = False
                    message = f"Sensor poll failed: {exc}"
                    self._emit_problem(message)
                    self._force_auto(backend, message)
                    self.snapshot.emit(unavailable_snapshot(
                        message,
                        source=last_sample_source,
                        state="stale",
                    ))
                    self._stop_event.wait(SAMPLE_INTERVAL)
                    continue

                self._apply_mode(backend, snap)

                # The durable store has intentionally simple numeric rows and
                # no source column.  Persisting demo or unavailable samples
                # would therefore contaminate later hardware history.  Only a
                # finite-timestamp live sample may enter that store.
                sample_is_live = (
                    getattr(snap, "sample_state", "live") == "live"
                    and _finite(snap.ts)
                )
                if sample_is_live:
                    had_live_sample = True
                    values: dict[str, float] = {}
                    if _finite(snap.cpu_temp):
                        values["cpu_temp"] = float(snap.cpu_temp)
                    if _finite(snap.gpu_temp):
                        values["gpu_temp"] = float(snap.gpu_temp)
                    for fan in snap.fans:
                        if _finite(fan.rpm):
                            values[f"fan_rpm:{fan.key}"] = float(fan.rpm)
                        if _finite(fan.target):
                            values[f"fan_target:{fan.key}"] = float(fan.target)
                    for sensor in snap.sensors:
                        if _finite(sensor.value):
                            values[f"sensor:{sensor.key}"] = float(sensor.value)
                    metrics = getattr(snap, "metrics", None)
                    if metrics is not None:
                        for key, value in metrics.numeric_values().items():
                            values[f"metric:{key}"] = value
                    telemetry.record(snap.ts, values)

                    confirmed_mode = self.mode
                    if confirmed_mode != last_mode_recorded:
                        telemetry.record_mode(snap.ts, confirmed_mode)
                        last_mode_recorded = confirmed_mode

                self.snapshot.emit(snap)
                remaining = max(0.0, SAMPLE_INTERVAL - (time.monotonic() - started))
                self._stop_event.wait(remaining)
        finally:
            self._force_auto(backend, "WinFan is stopping")
            try:
                backend.close()
            except Exception as exc:
                self._emit_problem(f"Hardware backend close failed: {exc}")
            if had_live_sample:
                telemetry.record_mode(time.time(), self.mode)
            telemetry.close()

    # ---------------------------------------------------------- control safety
    def _emit_problem(self, message: str) -> None:
        if self.problem == message:
            return
        self.problem = message
        self.status.emit(message)

    def _confirm_mode(self, mode: str) -> None:
        changed = False
        with self._state_lock:
            if self._mode != mode:
                self._mode = mode
                changed = True
        if changed:
            self.mode_changed.emit(mode)

    @staticmethod
    def _clear_targets(snapshot: Snapshot | None) -> None:
        if snapshot is not None:
            for fan in snapshot.fans:
                fan.target = None

    def _restore(self, backend) -> bool:
        try:
            restored = backend.restore_all()
            if restored is not True:
                raise RuntimeError("backend did not confirm firmware restore")
        except Exception as exc:
            self._restore_pending = True
            self._capability_ready = False
            self._emit_problem(f"Could not confirm firmware fan control: {exc}")
            return False
        self._restore_pending = False
        self._applied.clear()
        return True

    def _force_auto(self, backend, reason: str,
                    snapshot: Snapshot | None = None) -> bool:
        with self._state_lock:
            self._requested_mode = "auto"
            self._smart_temp_high = 0.0
        restored = self._restore(backend)
        if restored:
            self._clear_targets(snapshot)
            self._confirm_mode("auto")
        else:
            if snapshot is not None:
                snapshot.control_available = False
                snapshot.control_reason = self.problem or reason
                for fan in snapshot.fans:
                    fan.target = self._applied.get(fan.key)
            # Neither Auto nor the previous override can be claimed after a
            # failed release. The only truthful confirmed state is unknown.
            self._confirm_mode("unknown")
        return restored

    @staticmethod
    def _verify_targets(backend, duties: dict[str, float],
                        fans: list[object]) -> dict[str, FanVerification]:
        verifier = getattr(backend, "verify_fan_targets", None)
        if not callable(verifier):
            raise RuntimeError(
                "backend exposes no authoritative target/RPM verification")
        evidence = verifier(dict(duties))
        if not isinstance(evidence, dict):
            raise RuntimeError("backend returned no fan verification evidence")
        by_key = {fan.key: fan for fan in fans}
        for key, requested in duties.items():
            item = evidence.get(key)
            if not isinstance(item, FanVerification):
                raise RuntimeError(f"missing verification for {key}")
            if not _finite(item.readback_percent) or not _finite(item.rpm):
                raise RuntimeError(f"non-finite verification for {key}")
            if abs(float(item.readback_percent) - requested) > TARGET_READBACK_TOLERANCE:
                raise RuntimeError(f"target readback mismatch for {key}")
            if float(item.rpm) < 0:
                raise RuntimeError(f"invalid RPM verification for {key}")
            fan = by_key[key]
            if requested > 0 and float(item.rpm) <= 0 and not fan.zero_rpm_supported:
                raise RuntimeError(f"no RPM response for {key}")
            if item.response_confirmed is not True:
                raise RuntimeError(f"RPM response was not confirmed for {key}")
        return evidence

    @staticmethod
    def _fan_bounds(fan) -> tuple[float, float]:
        reported_min = (float(fan.min_percent)
                        if _finite(fan.min_percent) else MIN_SAFE_DUTY)
        reported_max = (float(fan.max_percent)
                        if _finite(fan.max_percent) else MAX_SAFE_DUTY)
        low = max(MIN_SAFE_DUTY, reported_min)
        high = min(MAX_SAFE_DUTY, reported_max)
        if low > high:
            raise ValueError(f"{fan.name or fan.key} has no safe duty range")
        return low, high

    def _apply_mode(self, backend, snap: Snapshot) -> None:  # noqa: C901
        self._clear_targets(snap)

        sample_state = getattr(snap, "sample_state", "live")
        if sample_state != "live":
            # Demo/offline states are already explicit provenance, not failed
            # live CPU readings. Preserve that truthful reason instead of
            # overwriting it with a contradictory "temperature missing" fault.
            snap.control_available = False
            self._capability_ready = False
            if not snap.control_reason:
                snap.control_reason = (
                    "Monitoring only: demonstration data cannot control hardware."
                    if sample_state == "demo" else
                    "Monitoring only: a current live hardware sample is unavailable."
                )
            if self.mode != "auto" or self.requested_mode != "auto" \
                    or self._applied or self._restore_pending:
                self._force_auto(backend, snap.control_reason, snap)
            return

        if not snapshot_has_valid_cpu(snap):
            snap.control_available = False
            snap.control_reason = (
                "Monitoring only: CPU temperature is missing, stale, or invalid; "
                "firmware control was requested.")
            self._capability_ready = False
            self._emit_problem(snap.control_reason)
            self._force_auto(backend, snap.control_reason, snap)
            return

        controllable = [fan for fan in snap.fans if fan.controllable]
        capability_ready = bool(snap.control_available and controllable)
        self._capability_ready = capability_ready
        if not capability_ready:
            if snap.control_available and not controllable:
                snap.control_available = False
                snap.control_reason = (
                    "Monitoring only: the backend exposed no confirmed fan targets.")
            if self.mode != "auto" or self.requested_mode != "auto" \
                    or self._applied or self._restore_pending:
                reason = snap.control_reason or "Fan-control capability was lost"
                self._emit_problem(reason)
                self._force_auto(backend, reason, snap)
            return

        requested = self.requested_mode
        if requested == "auto":
            if self.mode != "auto" or self._applied or self._restore_pending:
                if self._restore(backend):
                    self._confirm_mode("auto")
            else:
                self._confirm_mode("auto")
            return

        with self._state_lock:
            boost_at = self._boost_at
            manual = dict(self._manual)

        try:
            bounds = {fan.key: self._fan_bounds(fan) for fan in controllable}
            if requested == "max":
                duties = {fan.key: bounds[fan.key][1] for fan in controllable}
            elif requested == "manual":
                duties = {}
                for fan in controllable:
                    fallback = (float(fan.percent) if _finite(fan.percent) else 50.0)
                    duties[fan.key] = clamp_manual_duty(
                        manual.get(fan.key, fallback), *bounds[fan.key])
            else:  # smart
                temperature = float(snap.cpu_temp)
                if temperature > self._smart_temp_high:
                    self._smart_temp_high = temperature
                elif self._smart_temp_high - temperature > SMART_HYSTERESIS:
                    self._smart_temp_high = temperature + SMART_HYSTERESIS
                requested_duty = curve_duty(self._smart_temp_high, boost_at)
                duties = {}
                for fan in controllable:
                    low, high = bounds[fan.key]
                    duty = max(low, min(high, requested_duty))
                    previous = self._applied.get(fan.key, duty)
                    step = max(-SMART_STEP_LIMIT,
                               min(SMART_STEP_LIMIT, duty - previous))
                    duties[fan.key] = max(low, min(high, previous + step))
        except Exception as exc:
            snap.control_available = False
            snap.control_reason = f"Monitoring only: unsafe fan capability data ({exc})."
            self._capability_ready = False
            self._emit_problem(snap.control_reason)
            self._force_auto(backend, snap.control_reason, snap)
            return

        try:
            for fan in controllable:
                duty = duties[fan.key]
                previous = self._applied.get(fan.key)
                if previous is not None and abs(previous - duty) < 1.0:
                    continue
                accepted = backend.set_fan(fan.key, duty)
                if accepted is not True:
                    raise RuntimeError(
                        f"backend did not accept target for {fan.name or fan.key}")
            evidence = self._verify_targets(backend, duties, controllable)
        except Exception as exc:
            snap.control_available = False
            snap.control_reason = (
                f"Monitoring only: fan request could not be verified ({exc}).")
            self._capability_ready = False
            self._force_auto(backend, snap.control_reason, snap)
            self._emit_problem(snap.control_reason)
            return

        # Commit a whole batch only after independent target readback and RPM
        # response evidence exists for every fan.
        self._applied = dict(duties)
        for fan in controllable:
            fan.target = float(evidence[fan.key].readback_percent)
        self._confirm_mode(requested)
