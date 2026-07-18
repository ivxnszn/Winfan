from __future__ import annotations

import math
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from winfan.core import insights
from winfan.core.backend import (
    DemoBackend,
    Fan,
    FanControlUnavailableError,
    FanVerification,
    Snapshot,
    SystemMetricsCollector,
    _counter_rate,
    _signed_battery_power,
    unavailable_snapshot,
)
from winfan.core.engine import (
    Engine,
    clamp_manual_duty,
    curve_duty,
    snapshot_has_valid_cpu,
)
from winfan.core.telemetry import Telemetry


class FakeControlBackend:
    def __init__(self, *, fail_writes: bool = False,
                 fail_restore: bool = False,
                 fail_verification: bool = False,
                 response_confirmed: bool = True,
                 readback_offset: float = 0.0) -> None:
        self.fail_writes = fail_writes
        self.fail_restore = fail_restore
        self.fail_verification = fail_verification
        self.response_confirmed = response_confirmed
        self.readback_offset = readback_offset
        self.set_calls: list[tuple[str, float | None]] = []
        self.verify_calls: list[dict[str, float]] = []
        self.restore_calls = 0

    def set_fan(self, key: str, percent: float | None) -> bool:
        self.set_calls.append((key, percent))
        if self.fail_writes:
            raise RuntimeError("simulated write failure")
        return True

    def restore_all(self) -> bool:
        self.restore_calls += 1
        if self.fail_restore:
            raise RuntimeError("simulated restore failure")
        return True

    def verify_fan_targets(
            self, targets: dict[str, float]) -> dict[str, FanVerification]:
        self.verify_calls.append(dict(targets))
        if self.fail_verification:
            raise RuntimeError("simulated verification failure")
        return {
            key: FanVerification(
                readback_percent=value + self.readback_offset,
                rpm=1600.0,
                response_confirmed=self.response_confirmed,
            )
            for key, value in targets.items()
        }


class AckOnlyControlBackend:
    """Legacy acknowledgements deliberately lack authoritative readback."""

    def __init__(self) -> None:
        self.set_calls: list[tuple[str, float | None]] = []
        self.restore_calls = 0

    def set_fan(self, key: str, percent: float | None) -> bool:
        self.set_calls.append((key, percent))
        return True

    def restore_all(self) -> bool:
        self.restore_calls += 1
        return True


def live_snapshot(temp=70.0, *, available=True, controllable=True) -> Snapshot:
    return Snapshot(
        ts=time.time(),
        cpu_temp=temp,
        gpu_temp=60.0,
        fans=[Fan("fan/0", "CPU fan", rpm=1600,
                  controllable=controllable)],
        control_available=available,
        source="test",
    )


class CurveAndClampTests(unittest.TestCase):
    def test_curve_interpolates_and_boost_wins(self) -> None:
        self.assertAlmostEqual(curve_duty(60.0, 85.0), 37.5)
        self.assertEqual(curve_duty(85.0, 85.0), 100.0)
        self.assertEqual(curve_duty(30.0, 85.0), 0.0)

    def test_curve_rejects_nonfinite_input(self) -> None:
        with self.assertRaises(ValueError):
            curve_duty(math.nan, 85.0)
        with self.assertRaises(ValueError):
            curve_duty(70.0, math.inf)

    def test_manual_duty_uses_conservative_bounds(self) -> None:
        self.assertEqual(clamp_manual_duty(0), 35.0)
        self.assertEqual(clamp_manual_duty(150), 100.0)
        self.assertEqual(clamp_manual_duty(20, 45, 80), 45.0)
        self.assertEqual(clamp_manual_duty(90, 45, 80), 80.0)
        with self.assertRaises(ValueError):
            clamp_manual_duty(math.nan)


class EngineSafetyTests(unittest.TestCase):
    def test_invalid_cpu_forces_auto_and_restore(self) -> None:
        backend = FakeControlBackend()
        engine = Engine()

        # A valid capability snapshot is required before accepting a request.
        engine._apply_mode(backend, live_snapshot())
        self.assertTrue(engine.set_mode("smart"))
        active = live_snapshot(78.0)
        engine._apply_mode(backend, active)
        self.assertEqual(engine.mode, "smart")
        self.assertTrue(backend.set_calls)
        self.assertGreaterEqual(backend.set_calls[-1][1], 35.0)

        invalid = live_snapshot(None)
        engine._apply_mode(backend, invalid)
        self.assertEqual(engine.mode, "auto")
        self.assertEqual(engine.requested_mode, "auto")
        self.assertFalse(invalid.control_available)
        self.assertIsNone(invalid.fans[0].target)
        self.assertGreaterEqual(backend.restore_calls, 1)

    def test_restore_failure_never_confirms_auto(self) -> None:
        backend = FakeControlBackend()
        engine = Engine()
        engine._apply_mode(backend, live_snapshot())
        self.assertTrue(engine.set_mode("smart"))
        engine._apply_mode(backend, live_snapshot(78.0))
        self.assertEqual(engine.mode, "smart")

        backend.fail_restore = True
        invalid = live_snapshot(None)
        engine._apply_mode(backend, invalid)

        self.assertEqual(engine.mode, "unknown")
        self.assertEqual(engine.requested_mode, "auto")
        self.assertTrue(engine._restore_pending)
        self.assertFalse(invalid.control_available)
        self.assertIn("Could not confirm firmware", invalid.control_reason)

    def test_legacy_write_ack_without_readback_fails_safe(self) -> None:
        backend = AckOnlyControlBackend()
        engine = Engine()
        engine._apply_mode(backend, live_snapshot())
        self.assertTrue(engine.set_mode("max"))
        snap = live_snapshot(82.0)
        engine._apply_mode(backend, snap)

        self.assertTrue(backend.set_calls)
        self.assertGreaterEqual(backend.restore_calls, 1)
        self.assertEqual(engine.mode, "auto")
        self.assertEqual(engine.requested_mode, "auto")
        self.assertFalse(snap.control_available)
        self.assertIsNone(snap.fans[0].target)
        self.assertIn("authoritative target/RPM verification", snap.control_reason)

    def test_unconfirmed_rpm_response_never_applies_override(self) -> None:
        backend = FakeControlBackend(response_confirmed=False)
        engine = Engine()
        engine._apply_mode(backend, live_snapshot())
        self.assertTrue(engine.set_mode("manual"))
        snap = live_snapshot(75.0)
        engine._apply_mode(backend, snap)

        self.assertTrue(backend.verify_calls)
        self.assertEqual(engine.mode, "auto")
        self.assertEqual(engine._applied, {})
        self.assertIsNone(snap.fans[0].target)
        self.assertIn("RPM response was not confirmed", snap.control_reason)

    def test_shutdown_records_unknown_when_restore_is_unconfirmed(self) -> None:
        engine = Engine()

        class OneShotBackend:
            def poll(self):
                engine.stop()
                return live_snapshot(available=False, controllable=False)

            @staticmethod
            def restore_all():
                raise RuntimeError("restore acknowledgement lost")

            @staticmethod
            def close():
                return True

        modes: list[str] = []
        telemetry = SimpleNamespace(
            record=lambda *_: None,
            record_mode=lambda _ts, mode: modes.append(mode),
            close=lambda: None,
        )
        with patch("winfan.core.engine.create_backend",
                   return_value=(OneShotBackend(), None)), \
                patch("winfan.core.engine.Telemetry", return_value=telemetry):
            engine.run()

        self.assertEqual(engine.mode, "unknown")
        self.assertEqual(modes[-1], "unknown")
        self.assertNotEqual(modes[-1], "auto")

    def test_only_live_samples_enter_source_less_durable_history(self) -> None:
        for sample_state in ("demo", "stale", "unavailable"):
            with self.subTest(sample_state=sample_state):
                engine = Engine()

                class OneShotBackend:
                    def poll(self):
                        engine.stop()
                        return Snapshot(
                            ts=time.time(), cpu_temp=71.0, gpu_temp=60.0,
                            source="demo" if sample_state == "demo" else "lhm",
                            sample_state=sample_state,
                        )

                    @staticmethod
                    def restore_all():
                        return True

                    @staticmethod
                    def close():
                        return True

                records: list[tuple] = []
                modes: list[tuple] = []
                telemetry = SimpleNamespace(
                    record=lambda *args: records.append(args),
                    record_mode=lambda *args: modes.append(args),
                    close=lambda: None,
                )
                with patch("winfan.core.engine.create_backend",
                           return_value=(OneShotBackend(), None)), \
                        patch("winfan.core.engine.Telemetry", return_value=telemetry):
                    engine.run()

                self.assertEqual(records, [])
                self.assertEqual(modes, [])

    def test_demo_reason_is_not_relabelled_as_a_missing_live_sensor(self) -> None:
        backend = DemoBackend()
        snapshot = backend.poll()
        engine = Engine()
        engine._apply_mode(backend, snapshot)
        self.assertEqual(snapshot.sample_state, "demo")
        self.assertIn("demo data cannot control hardware", snapshot.control_reason)
        self.assertNotIn("temperature is missing", snapshot.control_reason)

    def test_nonfinite_out_of_range_and_stale_are_invalid(self) -> None:
        now = 10_000.0
        for value in (None, math.nan, math.inf, -2.0, 140.0):
            snap = Snapshot(now, value, None)
            self.assertFalse(snapshot_has_valid_cpu(snap, now=now))
        self.assertFalse(snapshot_has_valid_cpu(
            Snapshot(now - 30, 70.0, None), now=now))
        self.assertTrue(snapshot_has_valid_cpu(
            Snapshot(now, 70.0, None), now=now))
        self.assertFalse(snapshot_has_valid_cpu(
            Snapshot(now, 70.0, None, sample_state="stale"), now=now))

    def test_capability_loss_does_not_reapply_on_recovery(self) -> None:
        backend = FakeControlBackend()
        engine = Engine()
        engine._apply_mode(backend, live_snapshot())
        self.assertTrue(engine.set_mode("max"))
        engine._apply_mode(backend, live_snapshot())
        writes_before_loss = len(backend.set_calls)
        self.assertEqual(engine.mode, "max")

        engine._apply_mode(
            backend, live_snapshot(available=False, controllable=False))
        self.assertEqual(engine.mode, "auto")
        self.assertEqual(engine.requested_mode, "auto")

        engine._apply_mode(backend, live_snapshot())
        self.assertEqual(len(backend.set_calls), writes_before_loss)
        self.assertEqual(engine.mode, "auto")

    def test_write_failure_is_not_reported_as_applied(self) -> None:
        backend = FakeControlBackend(fail_writes=True)
        engine = Engine()
        engine._apply_mode(backend, live_snapshot())
        self.assertTrue(engine.set_mode("manual"))
        snap = live_snapshot()
        engine._apply_mode(backend, snap)
        self.assertEqual(engine.mode, "auto")
        self.assertFalse(snap.control_available)
        self.assertIsNone(snap.fans[0].target)
        self.assertGreaterEqual(backend.restore_calls, 1)


class FakePsutil:
    def __init__(self) -> None:
        self.disk = SimpleNamespace(read_bytes=1000, write_bytes=2000)
        self.net = SimpleNamespace(bytes_recv=4000, bytes_sent=8000)
        self.battery = SimpleNamespace(
            percent=80.0, power_plugged=True, secsleft=-2)

    @staticmethod
    def cpu_percent(interval=None):
        del interval
        return 42.0

    @staticmethod
    def cpu_freq():
        return SimpleNamespace(current=3600.0)

    @staticmethod
    def virtual_memory():
        return SimpleNamespace(used=8 * 2**30, percent=50.0)

    def disk_io_counters(self):
        return self.disk

    def net_io_counters(self):
        return self.net

    def sensors_battery(self):
        return self.battery


class MetricSemanticsTests(unittest.TestCase):
    def test_counter_rates_need_an_interval_and_do_not_hide_resets(self) -> None:
        self.assertIsNone(_counter_rate(100, None, 2))
        self.assertEqual(_counter_rate(160, 100, 2), 30.0)
        self.assertIsNone(_counter_rate(90, 100, 2))

    def test_collector_rates_and_connected_is_not_called_charging(self) -> None:
        fake = FakePsutil()
        ticks = iter((10.0, 12.0))
        collector = SystemMetricsCollector(fake, lambda: next(ticks))

        first = collector.collect(wall_ts=100.0)
        self.assertIsNone(first.disk_read_bps)
        self.assertIsNone(first.network_recv_bps)
        self.assertEqual(first.battery_state, "connected")
        self.assertIsNone(first.battery_power_w)

        fake.disk = SimpleNamespace(read_bytes=1600, write_bytes=2600)
        fake.net = SimpleNamespace(bytes_recv=5000, bytes_sent=8600)
        second = collector.collect(wall_ts=102.0)
        self.assertEqual(second.disk_read_bps, 300.0)
        self.assertEqual(second.disk_write_bps, 300.0)
        self.assertEqual(second.network_recv_bps, 500.0)
        self.assertEqual(second.network_sent_bps, 300.0)
        self.assertEqual(second.cpu_load_percent, 42.0)
        self.assertEqual(second.cpu_frequency_mhz, 3600.0)

    def test_battery_power_requires_real_direction_semantics(self) -> None:
        self.assertIsNone(_signed_battery_power("Battery Power", 25.0))
        self.assertEqual(_signed_battery_power("Discharge Rate", 25.0), -25.0)
        self.assertEqual(_signed_battery_power("Charge Rate", 25.0), 25.0)
        self.assertEqual(_signed_battery_power("Battery Power", -12.0), -12.0)

    def test_demo_is_explicitly_monitoring_only(self) -> None:
        backend = DemoBackend()
        snapshot = backend.poll()
        self.assertFalse(snapshot.control_available)
        self.assertEqual(snapshot.source, "demo")
        self.assertEqual(snapshot.sample_state, "demo")
        self.assertTrue(all(sensor.is_demo for sensor in snapshot.sensors))
        with self.assertRaises(FanControlUnavailableError):
            backend.set_fan("demo/fan/0", 100)

    def test_unavailable_snapshot_contains_no_cached_live_values(self) -> None:
        snapshot = unavailable_snapshot(
            "Sensor poll failed", source="lhm", state="stale", ts=42.0)
        self.assertEqual(snapshot.sample_state, "stale")
        self.assertEqual(snapshot.source, "lhm")
        self.assertIsNone(snapshot.cpu_temp)
        self.assertIsNone(snapshot.gpu_temp)
        self.assertEqual(snapshot.sensors, [])
        self.assertEqual(snapshot.fans, [])
        self.assertFalse(snapshot.control_available)


class TelemetryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.telemetry = Telemetry(Path(self.tempdir.name) / "test.sqlite")

    def tearDown(self) -> None:
        self.telemetry.close()
        self.tempdir.cleanup()

    def test_duration_does_not_bridge_large_gaps(self) -> None:
        self.telemetry.record(0.0, {"cpu_temp": 90.0})
        self.telemetry.record(2.0, {"cpu_temp": 70.0})
        self.telemetry.record(100.0, {"cpu_temp": 90.0})

        recorded = self.telemetry.recorded_seconds(
            "cpu_temp", 200, sample_interval=2, now=102, max_gap=6)
        above = self.telemetry.seconds_above(
            "cpu_temp", 80, 200, sample_interval=2, now=102, max_gap=6)
        self.assertEqual(recorded, 6.0)
        self.assertEqual(above, 4.0)

    def test_nonfinite_values_are_not_stored(self) -> None:
        self.telemetry.record(time.time(), {
            "ok": 1.0, "nan": math.nan, "inf": math.inf})
        self.assertEqual(self.telemetry.stats("ok", 100)["count"], 1)
        self.assertEqual(self.telemetry.stats("nan", 100)["count"], 0)

    def test_clear_history_and_storage_helpers(self) -> None:
        now = time.time()
        self.telemetry.record(now, {"cpu_temp": 70.0})
        self.telemetry.record_mode(now, "auto")
        self.assertGreater(self.telemetry.storage_bytes(), 0)
        deleted = self.telemetry.clear_history()
        self.assertEqual(deleted["samples"], 1)
        self.assertEqual(deleted["modes"], 1)
        self.assertEqual(self.telemetry.stats("cpu_temp", 100)["count"], 0)

    def test_minute_rollups_cover_long_series_and_stats_without_overlap(self) -> None:
        now = 2_000_000.0
        old_bucket = math.floor((now - 25 * 3600) / 60) * 60
        for offset, value in ((0, 60.0), (2, 70.0),
                              (4, 80.0), (6, 90.0)):
            self.telemetry.record(old_bucket + offset, {"cpu_temp": value})

        self.telemetry._rollup_and_prune(now)
        raw_count = self.telemetry._db.execute(
            "SELECT COUNT(*) FROM samples WHERE key = 'cpu_temp'").fetchone()[0]
        rollup = self.telemetry._db.execute(
            "SELECT min_value, max_value, avg_value, last_value,"
            " sample_count, duration_s, max_ts FROM sample_rollups"
            " WHERE key = 'cpu_temp'").fetchone()
        self.assertEqual(raw_count, 0)
        self.assertEqual(rollup[:6], (60.0, 90.0, 75.0, 90.0, 4, 8.0))
        self.assertEqual(rollup[6], old_bucket + 6)

        # Add raw detail and ensure combined stats count every observation once.
        self.telemetry.record(now - 2, {"cpu_temp": 100.0})
        self.telemetry.record(now, {"cpu_temp": 80.0})
        stats = self.telemetry.stats("cpu_temp", 30 * 86400, now=now)
        self.assertEqual(stats["count"], 6)
        self.assertEqual(stats["min"], 60.0)
        self.assertEqual(stats["max"], 100.0)
        self.assertEqual(stats["avg"], 80.0)
        self.assertEqual(stats["peak_ts"], now - 2)
        self.assertTrue(self.telemetry.series(
            "cpu_temp", 30 * 86400, now=now))

        certain, possible = self.telemetry.seconds_above_bounds(
            "cpu_temp", 75.0, 30 * 86400, now=now)
        self.assertLess(certain, possible)
        self.assertGreaterEqual(possible, 8.0)


class InsightTruthTests(unittest.TestCase):
    def test_missing_cpu_is_explicit_and_no_firmware_claim_is_made(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tele = Telemetry(Path(directory) / "insights.sqlite")
            vm = SimpleNamespace(percent=40.0, available=8 * 2**30)
            swap = SimpleNamespace(used=0)
            with (patch.object(insights.psutil, "virtual_memory", return_value=vm),
                  patch.object(insights.psutil, "swap_memory", return_value=swap),
                  patch.object(insights.psutil, "cpu_percent", return_value=12.0),
                  patch.object(insights.psutil, "boot_time", return_value=time.time() - 60)):
                result = insights.compute(tele, "auto", False, None)
            tele.close()
        self.assertEqual(
            result["right_now"][0].title, "CPU temperature unavailable")
        activity_text = " ".join(
            finding.title + " " + finding.detail
            for finding in result["activity"])
        self.assertNotIn("stayed under firmware control", activity_text.lower())
        self.assertIn("No confirmed override mode recorded", activity_text)


if __name__ == "__main__":
    unittest.main()
