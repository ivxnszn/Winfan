"""Compact system-tray surface for the one-glance thermal story."""

from __future__ import annotations

from collections import deque

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QCursor, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout,
                               QPushButton, QVBoxLayout, QWidget)

from ..core.backend import Snapshot
from . import theme
from .charts import Sparkline
from .widgets import (AnimatedNumberLabel, Badge, Card, FluentIcon, LiveDot,
                      label)


def _action(text: str, accent: bool = False) -> QPushButton:
    button = QPushButton(text)
    button.setCursor(Qt.PointingHandCursor)
    button.setFocusPolicy(Qt.StrongFocus)
    button.setAccessibleName(text)
    bg = "rgba(124,109,242,0.18)" if accent else theme.CARD_2
    border = "rgba(165,152,250,0.5)" if accent else theme.BORDER
    button.setStyleSheet(f"""
        QPushButton {{
            min-height: 34px; padding: 0 12px; color: {theme.TEXT};
            background: {bg}; border: 1px solid {border};
            border-radius: 10px; font-size: 9pt; font-weight: 600;
        }}
        QPushButton:hover {{ background: {theme.CARD_3}; }}
        QPushButton:focus {{ border: 2px solid {theme.ACCENT_HI}; }}
        QPushButton:disabled {{ color: {theme.FAINT}; background: {theme.CARD}; }}
    """)
    return button


class TrayPopover(QWidget):
    """Fast controls and live context without constructing the dashboard."""

    navigate = Signal(str)
    mode_selected = Signal(str)

    def __init__(self, machine=None, parent=None):
        super().__init__(parent, Qt.Popup | Qt.FramelessWindowHint)
        self.machine = machine
        self._history: deque[float] = deque(maxlen=90)
        self._last_history_ts: float | None = None
        self._last_snapshot: Snapshot | None = None
        self._mode = "auto"
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(410, 540)
        self.setObjectName("TrayPopover")
        self.setAccessibleName("WinFan quick controls")

        shell = QFrame()
        shell.setObjectName("PopoverShell")
        shell.setStyleSheet(f"""
            QFrame#PopoverShell {{
                background: rgba(13,15,23,0.98);
                border: 1px solid {theme.BORDER_2}; border-radius: 20px;
            }}
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.addWidget(shell)
        lay = QVBoxLayout(shell)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(13)

        identity = QHBoxLayout()
        mark = FluentIcon("fan", 13, "#ffffff")
        mark.setFixedSize(38, 38)
        mark.setAlignment(Qt.AlignCenter)
        mark.setStyleSheet(
            f"font-family: '{theme.ICON_FONT}'; font-size: 13pt; color: white;"
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:1,"
            f"stop:0 {theme.ACCENT}, stop:1 {theme.BLUE});"
            "border-radius: 11px; border: none;")
        identity.addWidget(mark)
        titles = QVBoxLayout()
        titles.setSpacing(1)
        titles.addWidget(label("WinFan", 12, theme.TEXT, 700))
        self.source_label = label("Starting local sensors…", 8, theme.MUTED)
        titles.addWidget(self.source_label)
        identity.addLayout(titles, 1)
        self.control_badge = Badge("Monitoring only", theme.AMBER)
        identity.addWidget(self.control_badge)
        lay.addLayout(identity)

        hero = Card()
        hv = QVBoxLayout(hero)
        hv.setContentsMargins(18, 15, 18, 14)
        hv.setSpacing(6)
        htop = QHBoxLayout()
        htop.addWidget(label("CPU THERMAL", 7.5, theme.MUTED, 700))
        htop.addStretch()
        self.live_dot = LiveDot()
        htop.addWidget(self.live_dot)
        self.live_label = label("WAITING", 7, theme.MUTED, 600)
        htop.addWidget(self.live_label)
        hv.addLayout(htop)
        hmid = QHBoxLayout()
        temp_col = QVBoxLayout()
        temp_col.setSpacing(3)
        self.temperature = AnimatedNumberLabel(None, "°", 0, 36)
        self.temperature.setAccessibleName("CPU temperature")
        temp_col.addWidget(self.temperature)
        state_row = QHBoxLayout()
        self.state_badge = Badge("Waiting", theme.FAINT)
        state_row.addWidget(self.state_badge)
        self.trend_label = label("Collecting a trend", 8, theme.MUTED)
        state_row.addWidget(self.trend_label)
        state_row.addStretch()
        temp_col.addLayout(state_row)
        hmid.addLayout(temp_col, 1)
        self.spark = Sparkline(theme.ACCENT)
        self.spark.setFixedSize(150, 60)
        hmid.addWidget(self.spark, 0, Qt.AlignBottom)
        hv.addLayout(hmid)
        lay.addWidget(hero)

        vitals = Card()
        vg = QGridLayout(vitals)
        vg.setContentsMargins(16, 12, 16, 12)
        vg.setHorizontalSpacing(12)
        vg.setVerticalSpacing(4)
        for col, title in enumerate(("COOLING", "CPU LOAD", "GPU")):
            vg.addWidget(label(title, 7, theme.MUTED, 700), 0, col)
        self.fan_value = label("—", 13, theme.TEXT, 700)
        self.load_value = label("—", 13, theme.TEXT, 700)
        self.gpu_value = label("—", 13, theme.TEXT, 700)
        vg.addWidget(self.fan_value, 1, 0)
        vg.addWidget(self.load_value, 1, 1)
        vg.addWidget(self.gpu_value, 1, 2)
        self.fan_sub = label("Firmware policy", 7.5, theme.MUTED)
        self.load_sub = label("Local reading", 7.5, theme.MUTED)
        self.gpu_sub = label("Temperature", 7.5, theme.MUTED)
        vg.addWidget(self.fan_sub, 2, 0)
        vg.addWidget(self.load_sub, 2, 1)
        vg.addWidget(self.gpu_sub, 2, 2)
        lay.addWidget(vitals)

        mode_head = QHBoxLayout()
        mode_head.addWidget(label("COOLING MODE", 7.5, theme.MUTED, 700))
        mode_head.addStretch()
        self.mode_note = label("Firmware owns the fans", 7.5, theme.MUTED)
        mode_head.addWidget(self.mode_note)
        lay.addLayout(mode_head)

        modes = QHBoxLayout()
        modes.setSpacing(7)
        self.mode_buttons: dict[str, QPushButton] = {}
        for mode, title in (("auto", "Auto"), ("smart", "Smart"),
                            ("max", "Max"), ("manual", "Manual")):
            button = _action(title)
            button.setCheckable(True)
            button.clicked.connect(lambda _=False, value=mode:
                                   self.mode_selected.emit(value))
            modes.addWidget(button, 1)
            self.mode_buttons[mode] = button
        lay.addLayout(modes)

        insight = Card()
        iv = QHBoxLayout(insight)
        iv.setContentsMargins(14, 11, 14, 11)
        icon = FluentIcon("insights", 10, theme.ACCENT_HI)
        icon.setFixedSize(28, 28)
        icon.setAlignment(Qt.AlignCenter)
        iv.addWidget(icon)
        self.insight = label("WinFan is building your local thermal baseline.",
                             8.5, theme.MUTED)
        self.insight.setWordWrap(True)
        iv.addWidget(self.insight, 1)
        lay.addWidget(insight)

        footer = QHBoxLayout()
        dashboard = _action("Open dashboard", accent=True)
        dashboard.clicked.connect(lambda: self.navigate.emit("overview"))
        battery = _action("Battery")
        battery.clicked.connect(lambda: self.navigate.emit("battery"))
        settings = _action("Settings")
        settings.clicked.connect(lambda: self.navigate.emit("settings"))
        footer.addWidget(dashboard, 1)
        footer.addWidget(battery)
        footer.addWidget(settings)
        lay.addLayout(footer)

        QShortcut(QKeySequence(Qt.Key_Escape), self, activated=self.hide)
        self.set_mode("auto")

    def set_mode(self, mode: str) -> None:
        self._mode = mode
        for name, button in self.mode_buttons.items():
            button.setChecked(name == mode)
        if mode == "unknown":
            self.mode_note.setText("Control state unknown")
        elif mode == "auto":
            self.mode_note.setText("Firmware owns the fans")
        else:
            self.mode_note.setText("Verified override")

    def update_snapshot(self, snap: Snapshot) -> None:
        self._last_snapshot = snap
        sample_state = getattr(snap, "sample_state", "live")
        sample_reason = getattr(snap, "sample_reason", "")
        temp = snap.cpu_temp
        current = temp is not None and sample_state in ("live", "demo")
        if current:
            # Opening the popover reuses the latest snapshot; only actual sample
            # timestamps belong in the trend.
            if snap.ts != self._last_history_ts:
                self._history.append(float(temp))
                self._last_history_ts = snap.ts
            self.temperature.set_value(temp, animate=self.isVisible())
            state, color = theme.temp_badge(temp)
            self.state_badge.setText(state)
            self.state_badge.set_color(color)
            if len(self._history) >= 2:
                delta = self._history[-1] - self._history[max(0, len(self._history) - 8)]
                if abs(delta) < 0.7:
                    trend = "Holding steady"
                else:
                    trend = f"{abs(delta):.0f}° {'warmer' if delta > 0 else 'cooler'} recently"
                self.trend_label.setText(trend)
            if self.isVisible():
                self.spark.set_values(list(self._history))
        else:
            self.temperature.set_value(None, animate=False)
            self._history.clear()
            self._last_history_ts = None
            self.spark.set_values([])
            state_text = "Stale" if sample_state == "stale" else "Unavailable"
            self.state_badge.setText(state_text)
            self.state_badge.set_color(
                theme.RED if sample_state == "stale" else theme.AMBER)
            self.trend_label.setText(
                "Waiting for a current sample" if not sample_reason else
                "Cached value cleared")

        if sample_state == "stale":
            source, activity = "Sensor data stale", "STALE"
        elif sample_state == "unavailable":
            source, activity = "Sensors unavailable", "OFFLINE"
        elif sample_state == "demo":
            source, activity = "Demonstration data", "DEMO"
        elif temp is None:
            source, activity = "CPU temperature unavailable", "UNAVAILABLE"
        else:
            source, activity = "Live hardware", "LIVE"
        self.source_label.setText(source)
        self.live_label.setText(activity)
        self.live_dot.setVisible(activity == "LIVE")
        ready = bool(snap.control_available and sample_state == "live")
        self.control_badge.setText("Control ready" if ready else "Monitoring only")
        self.control_badge.set_color(theme.GREEN if ready else theme.AMBER)
        for name, button in self.mode_buttons.items():
            button.setEnabled(name == "auto" or ready)

        rpms = [fan.rpm for fan in snap.fans if fan.rpm > 0]
        self.fan_value.setText(f"{max(rpms):,.0f} RPM" if rpms else "Not exposed")
        self.fan_sub.setText(
            "Control state unknown" if self._mode == "unknown" else
            "Verified override" if self._mode != "auto" else
            "Firmware policy")

        metrics = getattr(snap, "metrics", None)
        cpu_load = getattr(metrics, "cpu_load_percent", None) if metrics else None
        if cpu_load is None:
            cpu_load = getattr(snap, "cpu_load", None)
        self.load_value.setText(f"{cpu_load:.0f}%" if cpu_load is not None else "—")
        self.gpu_value.setText(f"{snap.gpu_temp:.0f}°C"
                               if snap.gpu_temp is not None else "Not exposed")

        if sample_state == "stale":
            self.insight.setText(
                sample_reason or "Sensor updates stopped; cached values were cleared.")
        elif sample_state == "unavailable" or temp is None:
            self.insight.setText(
                sample_reason or "CPU temperature is unavailable in the current sample.")
        elif temp >= 80 and not rpms:
            self.insight.setText(
                "CPU heat is elevated, but fan RPM is not exposed. Firmware may still be cooling it.")
        elif temp < 65:
            self.insight.setText("Thermal pressure is calm; firmware control is the safest default.")
        else:
            self.insight.setText("Temperature is active but below the hot line. Open Overview for context.")

    def show_anchored(self) -> None:
        # Hidden snapshots keep the deque warm without repainting. Populate the
        # cached spark layer once here so the very first open already has a trend.
        self.spark.set_values(list(self._history))
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        area = screen.availableGeometry()
        self.move(area.right() - self.width() - 14,
                  area.bottom() - self.height() - 14)
        self.show()
        self.raise_()
        self.activateWindow()
