"""Deterministic tests for cached custom chart behavior."""

from __future__ import annotations

import os
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication

from winfan.ui import theme
from winfan.ui.charts import (
    BatteryGauge,
    PerformanceRadar,
    Series,
    ThermalFlow,
    TimeSeriesChart,
    _monotone_path,
    pressure_color,
    temperature_color,
    thermal_band,
)


class ChartTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _render(self, widget) -> None:
        widget.show()
        self.app.processEvents()
        pixmap = widget.grab()
        self.assertFalse(pixmap.isNull())
        self.app.processEvents()

    def test_hover_does_not_rebuild_geometry_or_static_layers(self) -> None:
        start = 1_700_000_000.0
        points = [(start + index * 2.0, 55.0 + (index % 9))
                  for index in range(120)]
        chart = TimeSeriesChart(unit="°")
        chart.resize(720, 280)
        chart.set_chart_data(
            [Series(points, theme.ACCENT, name="CPU")],
            threshold=(80.0, "Smart", theme.AMBER),
        )
        self._render(chart)
        before = chart.performance_metrics()

        for x in (110.0, 190.0, 310.0, 480.0, 620.0):
            event = QMouseEvent(
                QEvent.MouseMove,
                QPointF(x, 120.0),
                QPointF(x, 120.0),
                Qt.NoButton,
                Qt.NoButton,
                Qt.NoModifier,
            )
            QApplication.sendEvent(chart, event)
            self._render(chart)

        after = chart.performance_metrics()
        self.assertEqual(before["geometry_rebuilds"], after["geometry_rebuilds"])
        self.assertEqual(before["axes_layer_rebuilds"], after["axes_layer_rebuilds"])
        self.assertEqual(before["series_layer_rebuilds"], after["series_layer_rebuilds"])
        self.assertGreater(after["hover_updates"], before["hover_updates"])
        self.assertIn(chart.selected_timestamp, {timestamp for timestamp, _ in points})
        chart.close()

    def test_keyboard_navigation_uses_exact_sample_timestamps(self) -> None:
        start = time.mktime((2026, 1, 2, 3, 4, 5, 0, 0, -1))
        points = [(start + offset, value)
                  for offset, value in ((0, 50), (3, 61), (11, 58))]
        chart = TimeSeriesChart(unit="°")
        chart.resize(520, 230)
        chart.set_series([Series(points, theme.ACCENT, name="CPU package")])
        self._render(chart)

        QApplication.sendEvent(
            chart, QKeyEvent(QEvent.KeyPress, Qt.Key_End, Qt.NoModifier))
        self.assertEqual(points[-1][0], chart.selected_timestamp)
        self.assertIn(
            time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(points[-1][0])),
            chart.accessibleDescription(),
        )
        QApplication.sendEvent(
            chart, QKeyEvent(QEvent.KeyPress, Qt.Key_Left, Qt.NoModifier))
        self.assertEqual(points[-2][0], chart.selected_timestamp)
        chart.close()

    def test_keyboard_focus_is_visible_before_a_sample_is_selected(self) -> None:
        chart = TimeSeriesChart(unit="°")
        chart.resize(520, 230)
        chart.set_series([Series([(1.0, 50.0), (2.0, 61.0)],
                                 theme.ACCENT, name="CPU package")])
        self._render(chart)
        chart._set_hover_index(None)
        chart.setFocus(Qt.TabFocusReason)
        self.app.processEvents()
        before = chart.performance_metrics()["focus_indicator_paints"]
        self._render(chart)

        self.assertTrue(chart.hasFocus())
        self.assertIsNone(chart.selected_timestamp)
        self.assertGreater(
            chart.performance_metrics()["focus_indicator_paints"], before)
        chart.close()

    def test_thermal_threshold_boundaries_and_colors(self) -> None:
        cases = (
            (None, "Unavailable", theme.FAINT),
            (0.0, "Unavailable", theme.FAINT),
            (64.999, "Nominal", theme.GREEN),
            (65.0, "Warm", theme.ACCENT_HI),
            (79.999, "Warm", theme.ACCENT_HI),
            (80.0, "Elevated", theme.AMBER),
            (89.999, "Elevated", theme.AMBER),
            (90.0, "Critical", theme.RED),
        )
        for value, expected_label, expected_color in cases:
            with self.subTest(value=value):
                self.assertEqual((expected_label, expected_color), thermal_band(value))
                self.assertEqual(expected_color, temperature_color(value))

    def test_pressure_colors_use_explicit_measured_boundaries(self) -> None:
        cases = (
            (None, theme.FAINT),
            (-1.0, theme.FAINT),
            (0.0, theme.GREEN),
            (64.999, theme.GREEN),
            (65.0, theme.ACCENT_HI),
            (80.0, theme.AMBER),
            (90.0, theme.RED),
            (101.0, theme.FAINT),
        )
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(expected, pressure_color(value))

    def test_monotone_path_stays_inside_measured_extrema(self) -> None:
        samples = ((0.0, 60.0), (20.0, 10.0), (40.0, 58.0),
                   (60.0, 20.0), (80.0, 45.0))
        path = _monotone_path(samples)
        bounds = path.boundingRect()
        measured = [value for _, value in samples]
        self.assertGreaterEqual(bounds.top(), min(measured) - 1e-6)
        self.assertLessEqual(bounds.bottom(), max(measured) + 1e-6)

    def test_new_visuals_are_cached_and_accessibly_truthful(self) -> None:
        visuals = (
            ThermalFlow(),
            PerformanceRadar(),
            BatteryGauge(),
        )
        visuals[0].set_values(72.0, 78.0, 54.0, 85.0)
        visuals[1].set_values(cpu=75.0, gpu=None, memory=61.0,
                              thermal=80.0, storage=22.0)
        visuals[2].set_status(67.0, "connected_idle", "External power detected")
        for visual in visuals:
            visual.resize(360, 220)
            self._render(visual)
            rebuilds = visual.performance_metrics()["layer_rebuilds"]
            self._render(visual)
            self.assertEqual(rebuilds,
                             visual.performance_metrics()["layer_rebuilds"])
            self.assertTrue(visual.accessibleDescription())
            visual.close()
        self.assertIn("No combined performance score",
                      visuals[1].accessibleDescription())
        self.assertIn("Connected", visuals[2].accessibleDescription())

    def test_connected_battery_does_not_claim_idle_direction(self) -> None:
        gauge = BatteryGauge()
        gauge.set_status(67.0, "connected", "External power detected")
        gauge.resize(360, 220)
        self._render(gauge)

        description = gauge.accessibleDescription().lower()
        self.assertEqual(gauge.state, "connected")
        self.assertIn("direction unknown", description)
        self.assertNotIn("idle", description)
        self.assertEqual(gauge._fill_color(), theme.BLUE)
        gauge.close()


if __name__ == "__main__":
    unittest.main()
