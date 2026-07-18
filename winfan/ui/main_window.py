"""WinFan dashboard shell, visibility-aware workspaces, tray, and popover."""

from __future__ import annotations

import ctypes
import math
import sys
import time
from functools import lru_cache

from PySide6.QtCore import QEvent, Qt, QTimer, Slot
from PySide6.QtGui import (QAction, QCloseEvent, QColor, QFont, QIcon,
                           QKeySequence, QLinearGradient, QPainter, QPixmap,
                           QRadialGradient, QShortcut)
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QMainWindow,
                               QMenu, QScrollArea, QSlider, QStackedWidget,
                               QSizePolicy, QSystemTrayIcon, QVBoxLayout,
                               QWidget)

from ..core.backend import Snapshot, unavailable_snapshot
from ..core.engine import MAX_SNAPSHOT_AGE, Engine
from ..core.machine import detect as detect_machine
from ..core.telemetry import Telemetry
from . import theme
from .pages import (BatteryPage, InsightsPage, OverviewPage, PerformancePage,
                    SensorsPage, SettingsPage, SystemPage)
from .popover import TrayPopover
from .widgets import (Badge, Card, FanRow, FluentIcon, ModeButton, NavButton,
                      label, section_label)


PAGE_SPECS = (
    ("overview", "overview", "Overview"),
    ("performance", "performance", "Performance"),
    ("insights", "insights", "Insights"),
    ("sensors", "sensors", "Sensors"),
    ("battery", "battery", "Battery"),
    ("system", "system", "System"),
    ("settings", "settings", "Settings"),
)


@lru_cache(maxsize=128)
def _tray_icon(temp: int | None) -> QIcon:
    """Cache the tray bitmap; integer temperature is its full visual state."""
    pix = QPixmap(64, 64)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    grad = QLinearGradient(0, 0, 64, 64)
    grad.setColorAt(0, QColor(theme.thermal_color(float(temp or 0))))
    grad.setColorAt(1, QColor(theme.ACCENT_2))
    painter.setBrush(grad)
    painter.drawRoundedRect(1, 1, 62, 62, 18, 18)
    painter.setPen(QColor("#ffffff"))
    font = QFont("Segoe UI Variable Display", 23 if temp is None or temp < 100 else 19)
    font.setBold(True)
    painter.setFont(font)
    painter.drawText(pix.rect(), Qt.AlignCenter, str(temp) if temp is not None else "—")
    painter.end()
    return QIcon(pix)


def _apply_dark_titlebar(window: QWidget) -> None:
    """Use a native dark Windows caption without replacing window chrome."""
    try:
        hwnd = int(window.winId())
        dwm = ctypes.windll.dwmapi
        one = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(one), 4)
        color = QColor(theme.BG)
        colorref = ctypes.c_uint(
            (color.blue() << 16) | (color.green() << 8) | color.red())
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(colorref), 4)
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(colorref), 4)
    except Exception:
        pass


class AmbientRoot(QWidget):
    """Quiet depth behind opaque cards; there is no continuous background work."""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.BG))
        width, height = self.width(), self.height()
        first = QRadialGradient(width * 0.31, -height * 0.12, width * 0.58)
        first.setColorAt(0, theme.qcolor(theme.ACCENT, 22))
        first.setColorAt(1, theme.qcolor(theme.ACCENT, 0))
        painter.fillRect(self.rect(), first)
        second = QRadialGradient(width * 1.03, height * 0.9, width * 0.48)
        second.setColorAt(0, theme.qcolor(theme.CYAN, 9))
        second.setColorAt(1, theme.qcolor(theme.CYAN, 0))
        painter.fillRect(self.rect(), second)


class Sidebar(QFrame):
    def __init__(self, window: "MainWindow", parent=None):
        super().__init__(parent)
        self.window = window
        self.setFixedWidth(238)
        self.setObjectName("Sidebar")
        self.setStyleSheet(
            "QFrame#Sidebar { background: rgba(12,13,20,0.94);"
            f" border-right: 1px solid {theme.BORDER}; }}")

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(12, 16, 12, 16)
        layout.setSpacing(5)

        identity = QHBoxLayout()
        logo = FluentIcon("fan", 13, "#ffffff")
        logo.setFixedSize(38, 38)
        logo.setAlignment(Qt.AlignCenter)
        logo.setStyleSheet(
            f"font-family: '{theme.ICON_FONT}'; font-size: 13pt; color: white;"
            "background: qlineargradient(x1:0,y1:0,x2:1,y2:1,"
            f"stop:0 {theme.ACCENT}, stop:1 {theme.BLUE});"
            "border-radius: 11px; border: none;")
        identity.addWidget(logo)
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(label("WinFan", 11.5, theme.TEXT, 700))
        self.identity_subtitle = label(
            f"Thermal control · {window.machine.chassis_label}",
            7.8, theme.MUTED)
        names.addWidget(self.identity_subtitle)
        identity.addLayout(names, 1)
        temp_column = QVBoxLayout()
        temp_column.setSpacing(0)
        self.temp_label = label("—", 13, theme.TEXT, 700)
        self.temp_label.setFixedWidth(38)
        self.temp_label.setAlignment(Qt.AlignRight)
        self.temp_label.setAccessibleName("CPU temperature")
        temp_column.addWidget(self.temp_label)
        cpu = label("CPU", 7, theme.MUTED, 600)
        cpu.setFixedWidth(38)
        cpu.setAlignment(Qt.AlignRight)
        temp_column.addWidget(cpu)
        identity.addLayout(temp_column)
        layout.addLayout(identity)
        layout.addSpacing(10)

        layout.addWidget(section_label("Workspaces"))
        self.nav_buttons: list[NavButton] = []
        for index, (_, icon, title) in enumerate(PAGE_SPECS):
            button = NavButton(icon, title)
            button.clicked.connect(lambda _=False, value=index:
                                   self.window.show_page(value))
            layout.addWidget(button)
            self.nav_buttons.append(button)
        self.nav_buttons[0].setChecked(True)
        layout.addSpacing(8)

        self.status_card = Card()
        status_layout = QVBoxLayout(self.status_card)
        status_layout.setContentsMargins(13, 11, 13, 11)
        status_layout.setSpacing(6)
        status_head = QHBoxLayout()
        self.status_icon = FluentIcon("shield", 9, theme.AMBER)
        status_head.addWidget(self.status_icon)
        self.status_title = label("Monitoring only", 9.2, theme.TEXT, 700)
        self.status_title.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Preferred)
        status_head.addWidget(self.status_title, 1)
        self.status_badge = Badge("SAFE", theme.GREEN)
        status_head.addWidget(self.status_badge)
        status_layout.addLayout(status_head)
        self.status_text = label(
            "WinFan is reading local sensors. Firmware keeps ownership of cooling.",
            7.8, theme.MUTED)
        self.status_text.setWordWrap(True)
        self.status_text.setSizePolicy(
            QSizePolicy.Ignored, QSizePolicy.Preferred)
        status_layout.addWidget(self.status_text)
        layout.addWidget(self.status_card)
        layout.addSpacing(8)

        layout.addWidget(section_label("Cooling mode"))
        self.mode_buttons: dict[str, ModeButton] = {}
        for mode, icon, title, subtitle, tint in (
                ("auto", "moon", "Auto", "Firmware control", theme.ACCENT),
                ("smart", "lightning", "Smart", "Heat aware", theme.GREEN),
                ("max", "speed", "Max", "Full cooling", theme.RED),
                ("manual", "equalizer", "Manual", "Per-fan target", theme.CYAN)):
            button = ModeButton(icon, title, subtitle, tint=tint)
            button.clicked.connect(lambda _=False, value=mode:
                                   self.window.select_mode(value))
            layout.addWidget(button)
            self.mode_buttons[mode] = button
        self.mode_buttons["auto"].setChecked(True)

        boost = QHBoxLayout()
        boost.setSpacing(7)
        boost.addWidget(FluentIcon("lightning", 8.5, theme.GREEN))
        boost_title = label("Smart threshold", 8.2, theme.MUTED, 600)
        boost_title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        boost.addWidget(boost_title, 1)
        self.boost_label = label("85°C", 8.2, theme.TEXT, 700)
        boost.addWidget(self.boost_label)
        layout.addSpacing(4)
        layout.addLayout(boost)
        self.boost_slider = QSlider(Qt.Horizontal)
        self.boost_slider.setRange(70, 95)
        self.boost_slider.setValue(85)
        self.boost_slider.setAccessibleName("Smart cooling threshold")
        self.boost_slider.setAccessibleDescription("Temperature in degrees Celsius")
        self.boost_slider.valueChanged.connect(self.window.set_boost)
        self.boost_slider.setEnabled(False)
        layout.addWidget(self.boost_slider)

        self.manual_box = QWidget()
        self.manual_layout = QVBoxLayout(self.manual_box)
        self.manual_layout.setContentsMargins(0, 4, 0, 0)
        self.manual_layout.setSpacing(4)
        layout.addWidget(self.manual_box)
        self.manual_box.hide()
        self._manual_sliders: dict[str, QSlider] = {}

        layout.addSpacing(8)
        layout.addWidget(section_label("Fan bank"))
        self.fan_box = QVBoxLayout()
        self.fan_box.setSpacing(8)
        layout.addLayout(self.fan_box)
        self._fan_rows: dict[str, FanRow] = {}
        layout.addStretch()
        privacy = label("Local telemetry · no cloud · no analytics",
                        7.2, theme.MUTED)
        privacy.setWordWrap(True)
        layout.addWidget(privacy)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        self._compact = False

    def set_compact(self, compact: bool) -> None:
        """Trim redundant labels before allowing the sidebar to clip."""
        self._compact = bool(compact)
        self.identity_subtitle.setVisible(not compact)
        self.status_badge.setVisible(not compact)

    def update_snapshot(self, snapshot: Snapshot) -> None:
        sample_state = getattr(snapshot, "sample_state", "live")
        if snapshot.cpu_temp is not None and sample_state in ("live", "demo"):
            self.temp_label.setText(f"{snapshot.cpu_temp:.0f}°")
            self.temp_label.setAccessibleDescription(
                f"{snapshot.cpu_temp:.0f} degrees Celsius")
        else:
            self.temp_label.setText("—")
            self.temp_label.setAccessibleDescription(
                getattr(snapshot, "sample_reason", "") or
                "CPU temperature unavailable")

        current_fans = {fan.key for fan in snapshot.fans}
        for key, row in list(self._fan_rows.items()):
            if key in current_fans:
                continue
            self.fan_box.removeWidget(row)
            row.deleteLater()
            del self._fan_rows[key]
        for fan in snapshot.fans:
            row = self._fan_rows.get(fan.key)
            if row is None:
                row = FanRow(fan.name or "Fan")
                self._fan_rows[fan.key] = row
                self.fan_box.addWidget(row)
            row.update_fan(fan.rpm, fan.max_rpm, fan.target, fan.controllable)

        ready = bool(snapshot.control_available and sample_state == "live")
        for mode in ("smart", "max", "manual"):
            self.mode_buttons[mode].set_locked(not ready)
        self.boost_slider.setEnabled(ready)
        self.manual_box.setEnabled(ready)
        reason = getattr(snapshot, "control_reason", "")
        sample_reason = getattr(snapshot, "sample_reason", "")
        if sample_state == "stale":
            self.status_title.setText("Sensor data stale")
            self.status_icon.set_color(theme.RED)
            self.status_badge.setText("STALE")
            self.status_badge.set_color(theme.RED)
            self.status_text.setText(
                sample_reason or "Live sensor updates stopped; cached values were cleared.")
        elif sample_state == "unavailable":
            self.status_title.setText("Sensors unavailable")
            self.status_icon.set_color(theme.AMBER)
            self.status_badge.setText("OFFLINE")
            self.status_badge.set_color(theme.AMBER)
            self.status_text.setText(
                sample_reason or "No current sensor sample is available.")
        elif reason:
            self.status_title.setText("Control ready" if ready else "Monitoring only")
            self.status_icon.set_color(theme.GREEN if ready else theme.AMBER)
            self.status_badge.setText("READY" if ready else
                                      "DEMO" if sample_state == "demo" else "SAFE")
            self.status_badge.set_color(theme.GREEN if ready else theme.AMBER)
            self.status_text.setText(reason)
        elif snapshot.source == "demo":
            self.status_title.setText("Demonstration data")
            self.status_icon.set_color(theme.AMBER)
            self.status_badge.setText("DEMO")
            self.status_badge.set_color(theme.AMBER)
            self.status_text.setText(
                "Demonstration sensors are active. Run WinFan.bat with the driver available for live readings.")
        elif self.window.machine.chassis == "laptop":
            self.status_title.setText("Monitoring only")
            self.status_icon.set_color(theme.AMBER)
            self.status_badge.setText("SAFE")
            self.status_badge.set_color(theme.GREEN)
            self.status_text.setText(
                "This laptop keeps fan ownership in firmware. Live monitoring remains fully available.")
        else:
            self.status_title.setText("Monitoring only")
            self.status_icon.set_color(theme.AMBER)
            self.status_badge.setText("SAFE")
            self.status_badge.set_color(theme.GREEN)
            self.status_text.setText(
                "Firmware owns cooling. WinFan will not claim an override without watchdog verification.")

        if self._compact:
            self.status_title.setText({
                "Monitoring only": "Monitoring",
                "Sensor data stale": "Sensors stale",
                "Sensors unavailable": "Offline",
                "Demonstration data": "Demo data",
            }.get(self.status_title.text(), self.status_title.text()))

        for fan in (item for item in snapshot.fans if item.controllable):
            if fan.key in self._manual_sliders:
                continue
            name = label(fan.name or "Fan", 8, theme.MUTED)
            slider = QSlider(Qt.Horizontal)
            slider.setRange(int(fan.min_percent or 30), int(fan.max_percent or 100))
            slider.setValue(int(fan.percent or fan.min_percent or 50))
            slider.setAccessibleName(f"{fan.name or 'Fan'} manual target")
            slider.valueChanged.connect(
                lambda value, key=fan.key: self.window.engine.set_manual_duty(key, value))
            self.manual_layout.addWidget(name)
            self.manual_layout.addWidget(slider)
            self._manual_sliders[fan.key] = slider

    def set_mode_checked(self, mode: str) -> None:
        for name, button in self.mode_buttons.items():
            button.setChecked(name == mode)
        self.manual_box.setVisible(mode == "manual")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("WinFan — Thermal & Gaming Performance")
        self.setWindowIcon(_tray_icon(None))
        self.setMinimumSize(960, 640)
        self.resize(1360, 860)
        self.setAccessibleName("WinFan thermal dashboard")

        self.machine = detect_machine()
        self.tele = Telemetry()
        self.engine = Engine()
        self.engine.snapshot.connect(self.on_snapshot)
        self.engine.mode_changed.connect(self.on_mode_changed)
        self.engine.status.connect(self.on_backend_status)
        self._last_snapshot: Snapshot | None = None
        self._tray_temperature: int | None = None
        self._backend_problem = ""
        self._close_notice_shown = False
        self._started_at = time.time()
        self._started_monotonic = time.monotonic()
        self._last_current_arrival: float | None = None
        self._last_current_sample_ts: float | None = None
        self._stale_cutoff_ts: float | None = None

        root = AmbientRoot()
        root.setObjectName("Root")
        root_layout = QHBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)
        self.sidebar = Sidebar(self)
        root_layout.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        self.pages = {
            "overview": OverviewPage(self.tele, self.machine),
            "performance": PerformancePage(self.machine),
            "insights": InsightsPage(self.tele, self.machine),
            "sensors": SensorsPage(),
            "battery": BatteryPage(self.machine),
            "system": SystemPage(self.machine),
            "settings": SettingsPage(self.tele, self.machine),
        }
        self.page_keys = list(self.pages)
        for key, page in self.pages.items():
            page.setObjectName(f"page_{key}")
            self.stack.addWidget(page)
        root_layout.addWidget(self.stack, 1)
        self.setCentralWidget(root)

        self.popover = TrayPopover(self.machine)
        self.popover.navigate.connect(self.open_workspace)
        self.popover.mode_selected.connect(self.select_mode)

        self.tray = QSystemTrayIcon(_tray_icon(None), self)
        self.tray.setToolTip("WinFan · starting local sensors")
        self._build_tray_menu()
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()

        self._slow_timer = QTimer(self)
        self._slow_timer.setInterval(5000)
        self._slow_timer.timeout.connect(self.slow_refresh)
        self._slow_timer.start()

        self._freshness_timer = QTimer(self)
        self._freshness_timer.setInterval(1000)
        self._freshness_timer.timeout.connect(self._check_snapshot_freshness)
        self._freshness_timer.start()

        for index in range(len(self.page_keys)):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(lambda value=index: self.show_page(value))
        restore = QShortcut(QKeySequence("Ctrl+Shift+A"), self)
        restore.activated.connect(lambda: self.select_mode("auto"))

        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(lambda _state: self._sync_page_activity())

        self.show_page(0)
        self.engine.start()

    def _build_tray_menu(self) -> None:
        menu = QMenu()
        open_action = QAction("Open WinFan", menu)
        open_action.triggered.connect(lambda: self.open_workspace("overview"))
        menu.addAction(open_action)
        performance = QAction("Gaming performance", menu)
        performance.triggered.connect(lambda: self.open_workspace("performance"))
        menu.addAction(performance)
        battery = QAction("Battery", menu)
        battery.triggered.connect(lambda: self.open_workspace("battery"))
        menu.addAction(battery)
        menu.addSeparator()
        self._tray_modes: dict[str, QAction] = {}
        for mode, title in (("auto", "Auto — firmware control"),
                            ("smart", "Smart — heat aware"),
                            ("max", "Max — full cooling"),
                            ("manual", "Manual — per fan")):
            action = QAction(title, menu)
            action.setCheckable(True)
            action.triggered.connect(lambda _=False, value=mode:
                                     self.select_mode(value))
            menu.addAction(action)
            self._tray_modes[mode] = action
        self._tray_modes["auto"].setChecked(True)
        menu.addSeparator()
        quit_action = QAction("Quit WinFan", menu)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)

    def show_page(self, page: int | str) -> None:
        if isinstance(page, str):
            if page not in self.pages:
                return
            index = self.page_keys.index(page)
        else:
            index = max(0, min(int(page), len(self.page_keys) - 1))
        self.stack.setCurrentIndex(index)
        for candidate, button in enumerate(self.sidebar.nav_buttons):
            button.setChecked(candidate == index)
        self._sync_page_activity()
        self.slow_refresh()

    def open_workspace(self, key: str) -> None:
        self.popover.hide()
        self.show_page(key)
        self.show_normal()

    def select_mode(self, mode: str) -> None:
        snapshot = self._last_snapshot
        sample_state = (getattr(snapshot, "sample_state", "unavailable")
                        if snapshot is not None else "unavailable")
        display_mode = (
            self.engine.mode if sample_state == "live"
            else "auto" if sample_state == "demo"
            else "unknown"
        )
        if mode != "auto" and (snapshot is None or not snapshot.control_available):
            self.on_mode_changed(display_mode)
            reason = (getattr(snapshot, "control_reason", "") if snapshot else "")
            self.tray.showMessage(
                "Monitoring only",
                reason or "Firmware keeps ownership until a verified watchdog helper is available.",
                QSystemTrayIcon.Information, 3500)
            return
        self.engine.set_mode(mode)
        self.on_mode_changed(
            self.engine.mode if sample_state == "live" else display_mode)

    @Slot(str)
    def on_mode_changed(self, mode: str) -> None:
        self.sidebar.set_mode_checked(mode)
        self.popover.set_mode(mode)
        overview = self.pages.get("overview")
        if overview is not None:
            overview.mode = mode
        for name, action in self._tray_modes.items():
            action.setChecked(name == mode)

    @Slot(str)
    def on_backend_status(self, problem: str) -> None:
        self._backend_problem = problem

    def set_boost(self, value: int) -> None:
        self.engine.set_boost_threshold(float(value))
        self.sidebar.boost_label.setText(f"{value}°C")
        overview = self.pages.get("overview")
        if overview is not None:
            overview.boost_at = float(value)

    @Slot(object)
    def on_snapshot(self, snapshot: Snapshot) -> None:
        sample_state = getattr(snapshot, "sample_state", "live")
        current = sample_state in ("live", "demo")

        if current:
            try:
                sample_ts = float(snapshot.ts)
            except (TypeError, ValueError, OverflowError):
                sample_ts = math.nan
            now = time.time()
            age = now - sample_ts if math.isfinite(sample_ts) else math.inf
            out_of_order = (
                math.isfinite(sample_ts)
                and self._last_current_sample_ts is not None
                and sample_ts <= self._last_current_sample_ts
            )
            before_cutoff = (
                math.isfinite(sample_ts)
                and self._stale_cutoff_ts is not None
                and sample_ts <= self._stale_cutoff_ts
            )
            if (not math.isfinite(sample_ts) or age < -1.0
                    or age > MAX_SNAPSHOT_AGE or out_of_order or before_cutoff):
                reason = (
                    "A delayed, out-of-order, or invalid sensor sample was rejected; "
                    "cached values remain cleared."
                )
                snapshot = unavailable_snapshot(
                    reason,
                    source=getattr(snapshot, "source", "unavailable"),
                    state="stale",
                )
                sample_state = "stale"
                current = False
            else:
                self._last_current_sample_ts = sample_ts
                self._last_current_arrival = time.monotonic()

        if not current:
            try:
                cutoff = float(snapshot.ts)
            except (TypeError, ValueError, OverflowError):
                cutoff = time.time()
            if not math.isfinite(cutoff):
                cutoff = time.time()
            self._stale_cutoff_ts = max(
                cutoff,
                self._stale_cutoff_ts if self._stale_cutoff_ts is not None else cutoff,
            )
            self._last_current_arrival = None

        # A heartbeat loss invalidates what the UI may claim, even if the
        # worker is blocked before it can emit a restore result.  A subsequent
        # current sample resynchronizes from the Engine's verified state.
        display_mode = (
            self.engine.mode if sample_state == "live"
            else "auto" if sample_state == "demo"
            else "unknown"
        )
        self.on_mode_changed(display_mode)
        self._last_snapshot = snapshot
        self.sidebar.update_snapshot(snapshot)
        self.popover.update_snapshot(snapshot)
        for page in self.pages.values():
            update = getattr(page, "update_snapshot", None)
            if update is not None:
                update(snapshot)

        control_ready = bool(snapshot.control_available and sample_state == "live")
        for name, action in self._tray_modes.items():
            action.setEnabled(name == "auto" or control_ready)

        # Insights has no cheap per-snapshot widget updater, so keep its model
        # current here.  Hidden pages only cache this tuple; a visible page
        # clears NOW synchronously on stale/offline/demo input.
        insights_page = self.pages.get("insights")
        if insights_page is not None:
            insights_page.refresh(
                display_mode,
                control_ready,
                snapshot.cpu_temp if sample_state == "live" else None,
            )

        if snapshot.cpu_temp is not None and sample_state in ("live", "demo"):
            rounded = int(round(snapshot.cpu_temp))
            if rounded != self._tray_temperature:
                self._tray_temperature = rounded
                icon = _tray_icon(rounded)
                self.tray.setIcon(icon)
                self.setWindowIcon(icon)
            state, _ = theme.temp_badge(snapshot.cpu_temp)
            source = "DEMO · " if sample_state == "demo" else ""
            self.tray.setToolTip(
                f"WinFan · {source}CPU {snapshot.cpu_temp:.0f}°C · {state} · {self.engine.mode.capitalize()}")
        else:
            self._tray_temperature = None
            icon = _tray_icon(None)
            self.tray.setIcon(icon)
            self.setWindowIcon(icon)
            state = ("Sensor data stale" if sample_state == "stale" else
                     "CPU temperature unavailable")
            self.tray.setToolTip(f"WinFan · {state} · Monitoring only")

    def _check_snapshot_freshness(self) -> None:
        snapshot = self._last_snapshot
        if snapshot is None:
            if time.monotonic() - self._started_monotonic <= MAX_SNAPSHOT_AGE:
                return
            self.on_snapshot(unavailable_snapshot(
                "No sensor sample has arrived; live values are unavailable.",
                state="unavailable",
            ))
            return
        if getattr(snapshot, "sample_state", "live") not in ("live", "demo"):
            return
        age = (time.monotonic() - self._last_current_arrival
               if self._last_current_arrival is not None else math.inf)
        if age > MAX_SNAPSHOT_AGE:
            self.on_snapshot(unavailable_snapshot(
                "Sensor updates stopped; cached values were cleared.",
                source=snapshot.source,
                state="stale",
            ))

    def slow_refresh(self) -> None:
        current = self.stack.currentWidget()
        if current is self.pages["overview"]:
            current.refresh_charts()
        elif current is self.pages["insights"]:
            snapshot = self._last_snapshot
            sample_state = (getattr(snapshot, "sample_state", "unavailable")
                            if snapshot is not None else "unavailable")
            display_mode = (
                self.engine.mode if sample_state == "live"
                else "auto" if sample_state == "demo"
                else "unknown"
            )
            current.refresh(
                display_mode,
                bool(snapshot and snapshot.control_available
                     and sample_state == "live"),
                snapshot.cpu_temp if snapshot and sample_state == "live" else None)
        elif current is self.pages["system"]:
            current.refresh()
        else:
            refresh = getattr(current, "refresh", None)
            if refresh is not None:
                refresh()

    def _sync_page_activity(self) -> None:
        app = QApplication.instance()
        app_active = app is None or app.applicationState() != Qt.ApplicationSuspended
        window_active = self.isVisible() and not self.isMinimized() and app_active
        current = self.stack.currentWidget()
        for page in self.pages.values():
            setter = getattr(page, "set_active", None)
            if setter is not None:
                setter(window_active and page is current)

    def _tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            if self.popover.isVisible():
                self.popover.hide()
            else:
                self.popover.show_anchored()
        elif reason == QSystemTrayIcon.DoubleClick:
            self.open_workspace("overview")

    def show_normal(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self._sync_page_activity()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._sync_page_activity)

    def resizeEvent(self, event) -> None:
        compact = self.width() < 1180
        self.sidebar.setFixedWidth(216 if compact else 248)
        self.sidebar.set_compact(compact)
        super().resizeEvent(event)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.WindowStateChange, QEvent.ActivationChange):
            QTimer.singleShot(0, self._sync_page_activity)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.tray.isVisible():
            self.hide()
            self.popover.hide()
            self._sync_page_activity()
            if not self._close_notice_shown:
                self._close_notice_shown = True
                self.tray.showMessage(
                    "WinFan is still monitoring",
                    "Local sampling continues at a quiet cadence. Right-click the tray icon to quit.",
                    QSystemTrayIcon.Information, 3000)
            event.ignore()
            return
        self.quit_app()
        event.accept()

    def quit_app(self) -> None:
        self.popover.hide()
        self.tray.hide()
        self.engine.set_mode("auto")
        self.engine.stop()
        if not self.engine.wait(8000):
            self.engine.requestInterruption()
            self.engine.wait(2000)
        try:
            self.tele.close()
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            app.quit()


def run() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("WinFan")
    app.setOrganizationName("WinFan")
    app.setQuitOnLastWindowClosed(False)
    app.setStyleSheet(theme.GLOBAL_QSS)
    window = MainWindow()
    _apply_dark_titlebar(window)
    window.show()
    return app.exec()
