from __future__ import annotations

import os
import math
import time
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QScrollArea

from winfan.core.backend import Fan, Snapshot, unavailable_snapshot
from winfan.ui import theme
from winfan.ui.main_window import MainWindow, Sidebar
from winfan.ui.popover import TrayPopover
from winfan.ui.widgets import (
    AnimatedNumberLabel,
    Badge,
    Chip,
    FluentIcon,
    ModeButton,
    NavButton,
    StatCell,
)


class _StyleChangeCounter(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.count = 0

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.StyleChange:
            self.count += 1
        return super().eventFilter(watched, event)


def _luminance(color: str) -> float:
    c = QColor(color)
    channels = [c.redF(), c.greenF(), c.blueF()]
    linear = [value / 12.92 if value <= 0.04045
              else ((value + 0.055) / 1.055) ** 2.4
              for value in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def _contrast(foreground: str, background: str) -> float:
    a, b = sorted((_luminance(foreground), _luminance(background)), reverse=True)
    return (a + 0.05) / (b + 0.05)


class UiAccessibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyleSheet(theme.GLOBAL_QSS)

    def test_meaningful_text_tokens_meet_normal_text_contrast(self) -> None:
        self.assertGreaterEqual(_contrast(theme.MUTED, theme.CARD), 4.5)
        self.assertGreaterEqual(_contrast(theme.FAINT, theme.CARD), 4.5)

    def test_custom_buttons_have_accessible_names(self) -> None:
        widgets = [
            NavButton("overview", "Overview"),
            ModeButton("moon", "Auto", "Firmware control"),
            Chip("24H"),
        ]
        for widget in widgets:
            with self.subTest(widget=type(widget).__name__):
                self.assertTrue(widget.accessibleName().strip())
                self.assertNotEqual(widget.focusPolicy().name, "NoFocus")

    def test_animated_number_has_stable_unavailable_semantics(self) -> None:
        value = AnimatedNumberLabel(None, "°C")
        self.assertEqual(value.text(), "—")
        self.assertEqual(value.accessibleDescription(), "Unavailable")
        value.set_value(72, animate=False)
        self.assertEqual(value.text(), "72°C")
        self.assertIn("72", value.accessibleDescription())

    def test_popover_keeps_all_modes_visible_but_locks_unavailable_writes(self) -> None:
        popover = TrayPopover()
        popover.update_snapshot(Snapshot(
            ts=1.0,
            cpu_temp=72.0,
            gpu_temp=61.0,
            sensors=[],
            fans=[],
            control_available=False,
            source="demo",
            sample_state="demo",
        ))
        self.assertEqual(set(popover.mode_buttons), {"auto", "smart", "max", "manual"})
        self.assertTrue(popover.mode_buttons["auto"].isEnabled())
        self.assertFalse(popover.mode_buttons["smart"].isEnabled())
        self.assertEqual(popover.control_badge.text(), "Monitoring only")

    def test_popover_deduplicates_samples_and_warms_first_open_trend(self) -> None:
        popover = TrayPopover()
        first = Snapshot(
            ts=1.0, cpu_temp=72.0, gpu_temp=None, sensors=[], fans=[],
            control_available=False, source="demo", sample_state="demo")
        second = Snapshot(
            ts=2.0, cpu_temp=73.0, gpu_temp=None, sensors=[], fans=[],
            control_available=False, source="demo", sample_state="demo")
        popover.update_snapshot(first)
        popover.update_snapshot(first)
        popover.update_snapshot(second)
        self.assertEqual(list(popover._history), [72.0, 73.0])
        self.assertEqual(popover.spark.values, [])

        popover.show_anchored()
        self.app.processEvents()
        self.assertEqual(popover.spark.values, [72.0, 73.0])
        popover.hide()

    def test_stale_snapshot_clears_popover_and_sidebar_live_values(self) -> None:
        live = Snapshot(
            ts=1.0,
            cpu_temp=72.0,
            gpu_temp=61.0,
            sensors=[],
            fans=[Fan("fan/0", "CPU fan", rpm=1600.0, max_rpm=2000.0)],
            source="lhm",
            sample_state="live",
        )
        stale = unavailable_snapshot(
            "Sensor updates stopped; cached values were cleared.",
            source="lhm",
            state="stale",
            ts=10.0,
        )

        popover = TrayPopover()
        popover.update_snapshot(live)
        self.assertNotEqual(popover.temperature.text(), "—")
        popover.update_snapshot(stale)
        self.assertEqual(popover.temperature.text(), "—")
        self.assertEqual(popover.source_label.text(), "Sensor data stale")
        self.assertEqual(popover.live_label.text(), "STALE")
        self.assertEqual(list(popover._history), [])

        window = SimpleNamespace(
            machine=SimpleNamespace(chassis="laptop", chassis_label="Laptop"),
            show_page=lambda *_: None,
            select_mode=lambda *_: None,
            set_boost=lambda *_: None,
            engine=SimpleNamespace(set_manual_duty=lambda *_: None),
        )
        sidebar = Sidebar(window)
        sidebar.update_snapshot(live)
        self.assertEqual(len(sidebar._fan_rows), 1)
        sidebar.update_snapshot(stale)
        self.assertEqual(sidebar.temp_label.text(), "—")
        self.assertEqual(sidebar.status_title.text(), "Sensor data stale")
        self.assertEqual(sidebar._fan_rows, {})
        self.assertFalse(sidebar.mode_buttons["smart"].isEnabled())

    def test_compact_sidebar_does_not_hide_horizontal_content(self) -> None:
        host = SimpleNamespace(
            machine=SimpleNamespace(chassis="desktop", chassis_label="Desktop"),
            show_page=lambda *_: None,
            select_mode=lambda *_: None,
            set_boost=lambda *_: None,
            engine=SimpleNamespace(set_manual_duty=lambda *_: None),
        )
        sidebar = Sidebar(host)
        sidebar.setFixedWidth(216)
        sidebar.set_compact(True)
        sidebar.resize(216, 640)
        sidebar.show()
        sidebar.update_snapshot(Snapshot(
            ts=time.time(), cpu_temp=62.0, gpu_temp=55.0,
            fans=[Fan("demo/fan/0", "System fan (demo)",
                      rpm=1880.0, max_rpm=1880.0)],
            source="demo", sample_state="demo",
            control_reason="Monitoring only: demo data cannot control hardware.",
        ))
        self.app.processEvents()
        scroll = sidebar.findChild(QScrollArea)
        self.assertIsNotNone(scroll)
        self.assertEqual(scroll.horizontalScrollBar().maximum(), 0)
        self.assertLessEqual(scroll.widget().minimumSizeHint().width(),
                             scroll.viewport().width())
        sidebar.close()
        sidebar.deleteLater()

    def test_watchdog_rejects_delayed_samples_and_invalidates_override_claims(self) -> None:
        with tempfile.TemporaryDirectory(dir=os.getcwd()) as runtime, \
                patch.dict(os.environ, {"LOCALAPPDATA": runtime}), \
                patch("winfan.ui.main_window.Engine.start", return_value=None):
            window = MainWindow()
            try:
                window.engine._confirm_mode("max")
                # MainWindow is intentionally not shown in this offscreen unit
                # test; mark the page active without scheduling a deferred
                # activation callback that could outlive the temporary DB.
                window.pages["insights"]._active = True
                live = Snapshot(
                    ts=time.time(), cpu_temp=76.0, gpu_temp=64.0,
                    sensors=[], fans=[], control_available=True,
                    source="lhm", sample_state="live")
                window.on_snapshot(live)
                self.assertEqual(window.popover.mode_note.text(), "Verified override")
                self.assertNotEqual(window.sidebar.temp_label.text(), chr(0x2014))
                self.assertEqual(window.pages["insights"]._last_context[2], 76.0)

                window._last_current_arrival = time.monotonic() - 7.0
                window._check_snapshot_freshness()
                self.assertEqual(window._last_snapshot.sample_state, "stale")
                self.assertEqual(window.sidebar.temp_label.text(), chr(0x2014))
                self.assertEqual(window.popover.mode_note.text(), "Control state unknown")
                self.assertFalse(any(
                    button.isChecked() for button in window.sidebar.mode_buttons.values()))
                self.assertIsNone(window.pages["insights"]._last_context[2])

                # A queued copy of the pre-timeout sample must not repopulate UI.
                window.on_snapshot(live)
                self.assertEqual(window._last_snapshot.sample_state, "stale")
                self.assertEqual(window.sidebar.temp_label.text(), chr(0x2014))

                invalid = Snapshot(
                    ts=math.nan, cpu_temp=80.0, gpu_temp=None,
                    source="lhm", sample_state="live")
                window.on_snapshot(invalid)
                self.assertEqual(window._last_snapshot.sample_state, "stale")
                self.assertEqual(window.sidebar.temp_label.text(), chr(0x2014))
            finally:
                window._slow_timer.stop()
                window._freshness_timer.stop()
                window.tray.hide()
                window.popover.hide()
                window.engine.stop()
                window.deleteLater()
                self.app.processEvents()
                window.tele.close()

    def test_temperature_state_boundaries_are_stable(self) -> None:
        self.assertEqual(theme.temp_badge(64.9)[0], "Nominal")
        self.assertEqual(theme.temp_badge(65.0)[0], "Warm")
        self.assertEqual(theme.temp_badge(80.0)[0], "Elevated")
        self.assertEqual(theme.temp_badge(90.0)[0], "Critical")

    def test_unchanged_widget_state_does_not_trigger_repolish(self) -> None:
        icon = FluentIcon("info", color=theme.MUTED)
        badge = Badge("Live", theme.ACCENT)
        mode = ModeButton("moon", "Auto", "Firmware control")
        stat = StatCell("Average")
        stat.set("42%", theme.TEXT)
        watched = (icon, badge, mode, mode._icon, mode._title, mode._sub,
                   stat.value)
        counters = []
        for widget in watched:
            counter = _StyleChangeCounter()
            counters.append(counter)
            widget.installEventFilter(counter)

        icon.set_color(theme.MUTED)
        badge.set_color(theme.ACCENT)
        mode.set_locked(False)
        mode._restyle()
        stat.set("42%", theme.TEXT)
        self.app.processEvents()

        self.assertTrue(all(counter.count == 0 for counter in counters))


if __name__ == "__main__":
    unittest.main()
