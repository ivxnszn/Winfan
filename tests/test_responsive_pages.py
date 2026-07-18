from __future__ import annotations

import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from winfan.core.backend import Fan, Sensor, Snapshot, SystemMetrics
from winfan.ui.pages import (
    BatteryPage,
    InsightsPage,
    OverviewPage,
    PerformancePage,
    SensorsPage,
    SettingsPage,
    SystemPage,
)


class ResponsivePageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_all_pages_reflow_without_hidden_horizontal_overflow(self) -> None:
        telemetry = SimpleNamespace()
        pages = [
            OverviewPage(telemetry),
            PerformancePage(),
            InsightsPage(telemetry),
            SensorsPage(),
            BatteryPage(),
            SystemPage(),
            SettingsPage(),
        ]
        snapshot = Snapshot(
            ts=1.0,
            cpu_temp=72.0,
            gpu_temp=64.0,
            sensors=[Sensor(
                "cpu-package", "CPU Package Temperature", "cpu", "°C",
                value=72.0, session_min=61.0, session_max=78.0,
            )],
            fans=[Fan("cpu-fan", "CPU cooling fan", rpm=1480.0)],
            source="lhm",
            metrics=SystemMetrics(
                cpu_load_percent=54.0,
                cpu_frequency_mhz=4875.0,
                memory_percent=68.0,
                gpu_load_percent=81.0,
                gpu_power_w=212.0,
                disk_read_bps=24_000_000.0,
                disk_write_bps=8_000_000.0,
                network_recv_bps=6_000_000.0,
                network_sent_bps=1_000_000.0,
                battery_state="discharging",
                battery_percent=73.0,
                battery_power_w=-18.5,
                sources={"cpu": "psutil", "gpu": "LibreHardwareMonitor"},
            ),
            control_reason=(
                "A potential firmware surface was detected, but safe writes "
                "remain disabled until watchdog restore is verified."
            ),
        )

        try:
            for page in pages:
                page.resize(742, 640)
                page.show()

            for page in pages:
                updater = getattr(page, "update_snapshot", None)
                if updater is not None:
                    updater(snapshot)
            pages[1].refresh()  # Includes the runtime display capability string.
            pages[4].refresh()
            pages[5].refresh()
            pages[6].refresh()

            # Resize signals and scroll-area geometry settle over posted events.
            for _ in range(4):
                self.app.processEvents()

            for page in pages:
                with self.subTest(page=type(page).__name__):
                    self.assertGreaterEqual(page.scroller.viewport().width(), 700)
                    self.assertEqual(
                        page.scroller.horizontalScrollBar().maximum(),
                        0,
                        "compact layout must not hide horizontally clipped content",
                    )
        finally:
            for page in pages:
                page.close()
                page.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
