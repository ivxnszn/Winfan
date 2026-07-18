"""Dashboard pages: Overview, Insights, Sensors, System."""

from __future__ import annotations

import platform
import time
from collections import deque
from types import SimpleNamespace

import psutil
from PySide6.QtCore import Qt, Signal, QTimer
from PySide6.QtWidgets import (QBoxLayout, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QProgressBar, QPushButton, QScrollArea,
                               QSizePolicy, QVBoxLayout, QWidget, QFrame)

from ..core import insights as insights_mod
from ..core.backend import Snapshot
from ..core.telemetry import Telemetry, RANGES
from . import theme
from . import charts as chart_widgets
from .charts import Series, Sparkline, TimeSeriesChart
from .widgets import (AnimatedNumberLabel, Badge, Card, ChipBar, FluentIcon,
                      InsightRow, LiveDot, RingGauge, StatCell, fluent,
                      fluent_qicon, icon_title, label, section_label)


def _v(margins=(28, 20, 28, 28), spacing=16) -> QVBoxLayout:
    lay = QVBoxLayout()
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    return lay


def _wrapped_label(text: str, size: float = 8.5,
                   color: str = theme.MUTED, weight: int = 400) -> QLabel:
    widget = label(text, size, color, weight)
    widget.setWordWrap(True)
    widget.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
    return widget


def _as_float(value) -> float | None:
    """Return a finite-looking numeric value without inventing a fallback."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def _metric(snap: Snapshot | None, *names: str) -> float | None:
    """Read evolving Snapshot/SystemMetrics fields without coupling page code."""
    if snap is None:
        return None
    metrics = getattr(snap, "metrics", None)
    for owner in (metrics, snap):
        if owner is None:
            continue
        for name in names:
            value = owner.get(name) if isinstance(owner, dict) else getattr(owner, name, None)
            number = _as_float(value)
            if number is not None:
                return number
    return None


def _metric_text(snap: Snapshot | None, *names: str) -> str | None:
    if snap is None:
        return None
    metrics = getattr(snap, "metrics", None)
    for owner in (metrics, snap):
        if owner is None:
            continue
        for name in names:
            value = owner.get(name) if isinstance(owner, dict) else getattr(owner, name, None)
            if value is not None and str(value).strip():
                return str(value)
    return None


def _sensor_value(snap: Snapshot | None, terms: tuple[str, ...],
                  units: tuple[str, ...] = ()) -> float | None:
    """Best-effort technical fallback, still based only on reported sensors."""
    if snap is None:
        return None
    for sensor in getattr(snap, "sensors", ()):  # old fixtures omit richer metrics
        haystack = f"{getattr(sensor, 'key', '')} {getattr(sensor, 'name', '')}".lower()
        unit = str(getattr(sensor, "unit", ""))
        if all(term.lower() in haystack for term in terms) and (not units or unit in units):
            return _as_float(getattr(sensor, "value", None))
    return None


def _bytes_rate(value: float | None) -> tuple[float | None, str]:
    if value is None:
        return None, ""
    magnitude = abs(value)
    if magnitude >= 1024 ** 2:
        return value / 1024 ** 2, "MB/s"
    if magnitude >= 1024:
        return value / 1024, "KB/s"
    return value, "B/s"


def _temperature_state(value: float | None) -> tuple[str, str]:
    if value is None:
        return "Waiting for CPU temperature", theme.FAINT
    state, color = theme.temp_badge(value)
    return state, color


def _fan_observation(snap: Snapshot | None) -> tuple[float | None, float | None]:
    fans = list(getattr(snap, "fans", ()) or ()) if snap else []
    rpms = [_as_float(getattr(fan, "rpm", None)) for fan in fans]
    rpms = [rpm for rpm in rpms if rpm is not None and rpm >= 0]
    duties = [_as_float(getattr(fan, "percent", None)) for fan in fans]
    duties = [duty for duty in duties if duty is not None]
    average_rpm = sum(rpms) / len(rpms) if rpms else None
    average_duty = sum(duties) / len(duties) if duties else None
    return average_rpm, average_duty


def _new_visualization(name: str, accessible_name: str, minimum_height: int) -> QWidget:
    cls = getattr(chart_widgets, name, None)
    if cls is not None:
        widget = cls()
        widget.setMinimumHeight(minimum_height)
        widget.setAccessibleName(accessible_name)
        return widget
    # Keeps the app importable while optional visualization modules are absent.
    fallback = QFrame()
    fallback.setMinimumHeight(minimum_height)
    fallback.setStyleSheet(
        f"background: {theme.BG}; border: 1px solid {theme.BORDER}; border-radius: 12px;")
    layout = QVBoxLayout(fallback)
    message = label("Visualization unavailable in this build", 8.5, theme.MUTED)
    message.setAlignment(Qt.AlignCenter)
    layout.addWidget(message)
    fallback.setAccessibleName(accessible_name)
    return fallback


def _screen_capability(widget: QWidget) -> str:
    screen = widget.screen()
    if screen is None:
        return "Display capability unavailable"
    rate = _as_float(screen.refreshRate())
    dpi = _as_float(screen.logicalDotsPerInch())
    name = screen.name() or "Current display"
    rate_text = f"{rate:.1f} Hz" if rate is not None and rate > 1 else "refresh not reported"
    dpi_text = f"{dpi:.0f} logical DPI" if dpi is not None else "DPI not reported"
    return f"{name} · {rate_text} · {dpi_text}"


class _ActivePage(QWidget):
    """Visibility contract shared by pages with potentially expensive charts."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = True

    def set_active(self, active: bool) -> None:
        next_active = bool(active)
        if self._active == next_active:
            return
        self._active = next_active
        if next_active:
            QTimer.singleShot(0, self._became_active)

    def _became_active(self) -> None:
        """Subclasses render the already-ingested model here."""


class MetricModule(Card):
    """Compact supporting metric with honest unavailable and source states."""

    def __init__(self, icon: str, title: str, tint: str, parent=None):
        super().__init__(parent, hover=True)
        self._tint = tint
        self._last: tuple | None = None
        self.setMinimumSize(150, 94)
        layout = _v((14, 11, 14, 11), 5)
        self.setLayout(layout)
        head = QHBoxLayout()
        head.setSpacing(7)
        head.addWidget(FluentIcon(icon, 8.5, tint))
        head.addWidget(label(title, 8, theme.MUTED, 600), 1)
        layout.addLayout(head)
        value_row = QHBoxLayout()
        value_row.setSpacing(4)
        self.value = AnimatedNumberLabel(None, decimals=0, size=16)
        self.value.setAccessibleName(title)
        self.unit = label("", 8.5, theme.FAINT, 600)
        value_row.addWidget(self.value)
        value_row.addWidget(self.unit, 0, Qt.AlignBottom)
        value_row.addStretch()
        layout.addLayout(value_row)
        self.detail = label("Unavailable", 7.5, theme.FAINT)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(3)
        self.bar.setStyleSheet(
            f"QProgressBar {{ background: {theme.BORDER}; border: none; border-radius: 1px; }}"
            f"QProgressBar::chunk {{ background: {tint}; border-radius: 1px; }}")
        layout.addWidget(self.bar)

    def set_metric(self, value: float | None, unit: str = "",
                   detail: str = "", fraction: float | None = None,
                   decimals: int = 0) -> None:
        state = (value, unit, detail, fraction, decimals)
        if state == self._last:
            return
        self._last = state
        self.value._decimals = decimals  # stable component, variable presentation
        self.value.set_value(value, animate=self._active_window())
        self.unit.setText(unit if value is not None else "")
        self.detail.setText(detail or ("Unavailable" if value is None else "Live"))
        self.bar.setVisible(fraction is not None)
        if fraction is not None:
            self.bar.setValue(int(max(0.0, min(1.0, fraction)) * 1000))
        spoken = "Unavailable" if value is None else f"{value:.{decimals}f} {unit}"
        self.setAccessibleName(f"{spoken}. {self.detail.text()}")

    def _active_window(self) -> bool:
        return bool(self.window() and self.window().isVisible() and self.isVisible())


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        self._box = lay
        lay.setContentsMargins(0, 0, 0, 0)
        col = QVBoxLayout()
        col.setSpacing(3)
        col.addWidget(label(title, 16, theme.TEXT, 700))
        sub = QHBoxLayout()
        sub.setSpacing(6)
        sub.addWidget(LiveDot())
        self.subtitle = _wrapped_label(subtitle, 8.5, theme.MUTED)
        # `_wrapped_label` intentionally has an Ignored horizontal size policy
        # so long copy can shrink on compact windows. Give it the remaining
        # row width explicitly; a trailing expanding spacer would otherwise
        # collapse it to zero and turn one line into a tall invisible wrap.
        sub.addWidget(self.subtitle, 1)
        col.addLayout(sub)
        lay.addLayout(col, 1)
        self.right = QHBoxLayout()
        lay.addLayout(self.right)

    def resizeEvent(self, event) -> None:
        self._box.setDirection(
            QBoxLayout.TopToBottom if self.width() < 760
            else QBoxLayout.LeftToRight)
        super().resizeEvent(event)


class _Scroller(QScrollArea):
    viewportResized = Signal(int)

    def __init__(self, inner: QWidget, parent=None):
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setWidget(inner)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.viewportResized.emit(self.viewport().width())


# ================================================================ Overview

class OverviewPage(_ActivePage):
    def __init__(self, tele: Telemetry, machine=None, parent=None):
        super().__init__(parent)
        self.tele = tele
        self.machine = machine
        self.range_key = "1H"
        self.mode = "auto"
        self.boost_at = 85.0
        self._last_snap: Snapshot | None = None
        self._spark = deque(maxlen=120)
        self._module_columns = 0

        inner = QWidget()
        lay = _v()
        inner.setLayout(lay)

        self.header = PageHeader("Overview", "starting…")
        self.range_bar = ChipBar(list(RANGES), "1H")
        self.range_bar.changed.connect(self._range_changed)
        self.header.right.addWidget(self.range_bar)
        lay.addWidget(self.header)

        # --- thermal-first hero: demand -> heat -> observed cooling
        self.flow_card = Card()
        flow = QHBoxLayout(self.flow_card)
        self.flow_layout = flow
        flow.setContentsMargins(22, 18, 22, 18)
        flow.setSpacing(24)
        story = QVBoxLayout()
        story.setSpacing(7)
        story.addWidget(icon_title("trend", "Load  →  Heat  →  Cooling",
                                   10.5, icon_color=theme.ACCENT_HI))
        value_row = QHBoxLayout()
        value_row.setSpacing(8)
        self.flow_temp = AnimatedNumberLabel(None, suffix="°", size=32)
        self.flow_temp.setAccessibleName("Current CPU temperature")
        self.flow_badge = Badge("—", theme.FAINT)
        value_row.addWidget(self.flow_temp)
        value_row.addWidget(self.flow_badge, 0, Qt.AlignVCenter)
        value_row.addStretch()
        story.addLayout(value_row)
        self.flow_state = label("Waiting for a complete thermal sample", 9,
                                theme.MUTED)
        self.flow_state.setWordWrap(True)
        story.addWidget(self.flow_state)
        self.flow_evidence = label(
            "Each stage is independently reported; the view does not infer causation.",
            7.5, theme.FAINT)
        self.flow_evidence.setWordWrap(True)
        story.addWidget(self.flow_evidence)
        flow.addLayout(story, 4)
        self.thermal_flow = _new_visualization(
            "ThermalFlow", "Load to heat to cooling thermal flow", 126)
        flow.addWidget(self.thermal_flow, 6)
        lay.addWidget(self.flow_card)

        # --- stat cards row
        row = QHBoxLayout()
        self.stat_layout = row
        row.setSpacing(14)

        self.temp_card = Card()
        tc = _v((20, 16, 20, 16), 6)
        self.temp_card.setLayout(tc)
        tc.addWidget(icon_title("flame", "CPU temperature", 9.5, theme.MUTED))
        mid = QHBoxLayout()
        self.temp_value = label("—", 27, theme.TEXT, 700)
        self.temp_badge = Badge("—", theme.FAINT)
        mid.addWidget(self.temp_value)
        mid.addWidget(self.temp_badge, 0, Qt.AlignVCenter)
        mid.addStretch()
        self.temp_spark = Sparkline(theme.ACCENT)
        self.temp_spark.setFixedSize(176, 44)
        mid.addWidget(self.temp_spark)
        tc.addLayout(mid)
        self.temp_delta = _wrapped_label("", 8.5, theme.MUTED)
        tc.addWidget(self.temp_delta)
        row.addWidget(self.temp_card, 5)

        self.cool_card = Card()
        cc = _v((20, 16, 20, 16), 6)
        self.cool_card.setLayout(cc)
        cool_top = QHBoxLayout()
        cool_top.addWidget(icon_title("fan", "Cooling", 9.5, theme.MUTED,
                                      icon_color=theme.CYAN))
        self.mode_badge = Badge("Auto", theme.ACCENT)
        cool_top.addWidget(self.mode_badge)
        cc.addLayout(cool_top)
        rpm_row = QHBoxLayout()
        rpm_col = QVBoxLayout()
        rpm_val_row = QHBoxLayout()
        self.rpm_value = label("—", 27, theme.TEXT, 700)
        rpm_val_row.addWidget(self.rpm_value)
        rpm_val_row.addWidget(label("RPM", 9, theme.FAINT), 0, Qt.AlignBottom)
        rpm_val_row.addStretch()
        rpm_col.addLayout(rpm_val_row)
        self.cool_sub = _wrapped_label("", 8.5, theme.MUTED)
        rpm_col.addWidget(self.cool_sub)
        rpm_row.addLayout(rpm_col, 1)
        self.cool_ring = RingGauge(theme.CYAN)
        rpm_row.addWidget(self.cool_ring, 0, Qt.AlignVCenter)
        cc.addLayout(rpm_row)
        row.addWidget(self.cool_card, 4)

        self.peak_card = Card()
        pc = _v((20, 16, 20, 16), 6)
        self.peak_card.setLayout(pc)
        peak_top = QHBoxLayout()
        peak_top.addWidget(icon_title("trend", "Highest recorded", 9.5,
                                      theme.MUTED, icon_color=theme.AMBER))
        self.peak_range_lbl = label("1H", 8, theme.FAINT, 600)
        peak_top.addWidget(self.peak_range_lbl)
        pc.addLayout(peak_top)
        self.peak_value = label("—", 27, theme.AMBER, 700)
        pc.addWidget(self.peak_value)
        self.peak_sub = _wrapped_label("", 8.5, theme.MUTED)
        pc.addWidget(self.peak_sub)
        row.addWidget(self.peak_card, 4)
        lay.addLayout(row)

        # --- supporting context. Dense, but subordinate to the thermal story.
        modules_head = QHBoxLayout()
        modules_head.addWidget(icon_title("grid", "Live context", 10.5))
        modules_head.addStretch()
        self.modules_hint = label("Reported locally · open Performance for depth",
                                  8, theme.FAINT)
        modules_head.addWidget(self.modules_hint)
        lay.addLayout(modules_head)
        self.module_grid = QGridLayout()
        self.module_grid.setHorizontalSpacing(10)
        self.module_grid.setVerticalSpacing(10)
        self.modules = {
            "cpu": MetricModule("chip", "CPU load", theme.ACCENT),
            "gpu": MetricModule("grid", "GPU", theme.CYAN),
            "memory": MetricModule("memory", "Memory", theme.ACCENT_HI),
            "network": MetricModule("globe", "Network", theme.CYAN),
            "disk": MetricModule("hdd", "Disk", theme.ACCENT),
            "battery": MetricModule("battery", "Battery", theme.GREEN),
        }
        lay.addLayout(self.module_grid)
        self._layout_modules(3)

        # --- CPU temperature chart
        chart_card = Card()
        cl = _v((20, 16, 20, 14), 8)
        chart_card.setLayout(cl)
        head = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(1)
        col.addWidget(icon_title("chart", "CPU temperature", 10.5))
        self.chart_sub = label("", 8, theme.MUTED)
        col.addWidget(self.chart_sub)
        head.addLayout(col, 1)
        self.avg_cell = StatCell("Average")
        self.peak_cell = StatCell("Peak")
        head.addWidget(self.avg_cell)
        head.addSpacing(18)
        head.addWidget(self.peak_cell)
        cl.addLayout(head)
        self.temp_chart = TimeSeriesChart(unit="°")
        self.temp_chart.setMinimumHeight(230)
        cl.addWidget(self.temp_chart)
        lay.addWidget(chart_card)

        # --- fan response chart
        fan_card = Card()
        fl = _v((20, 16, 20, 14), 8)
        fan_card.setLayout(fl)
        fh = QHBoxLayout()
        fh.addWidget(icon_title("fan", "Fan response", 10.5,
                                icon_color=theme.CYAN))
        fh.addStretch()
        for name, color in (("actual RPM", theme.CYAN),):
            dot = LiveDot(color)
            fh.addWidget(dot)
            fh.addWidget(label(name, 8, theme.MUTED))
            fh.addSpacing(8)
        fl.addLayout(fh)
        self.fan_chart = TimeSeriesChart(unit="", y_min=0)
        self.fan_chart.setMinimumHeight(170)
        fl.addWidget(self.fan_chart)
        lay.addWidget(fan_card)

        # --- what changed
        wc_head = QHBoxLayout()
        wc_head.addWidget(icon_title("lightning", "What changed", 10.5))
        wc_head.addStretch()
        wc_head.addWidget(label("Selected range", 8, theme.FAINT))
        lay.addLayout(wc_head)
        wc_row = QHBoxLayout()
        self.changes_layout = wc_row
        wc_row.setSpacing(16)
        self.change_cards = []
        for _ in range(3):
            card = Card()
            v = _v((18, 13, 18, 13), 4)
            card.setLayout(v)
            head_l = QHBoxLayout()
            head_l.setSpacing(8)
            icon = FluentIcon("info", 9.5)
            title = label("", 9.5, theme.TEXT, 600)
            head_l.addWidget(icon)
            head_l.addWidget(title, 1)
            v.addLayout(head_l)
            sub = label("", 8, theme.MUTED)
            sub.setWordWrap(True)
            v.addWidget(sub)
            self.change_cards.append((icon, title, sub))
            wc_row.addWidget(card, 1)
        lay.addLayout(wc_row)
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroller = _Scroller(inner)
        self.scroller.viewportResized.connect(self._overview_width_changed)
        outer.addWidget(self.scroller)

    # ---------------------------------------------------------------
    def _range_changed(self, key: str) -> None:
        self.range_key = key
        self.peak_range_lbl.setText(key)
        if self._active:
            self.refresh_charts()

    def _overview_width_changed(self, width: int) -> None:
        self.flow_layout.setDirection(
            QBoxLayout.TopToBottom if width < 820 else QBoxLayout.LeftToRight)
        self.stat_layout.setDirection(
            QBoxLayout.TopToBottom if width < 900 else QBoxLayout.LeftToRight)
        self.changes_layout.setDirection(
            QBoxLayout.TopToBottom if width < 860 else QBoxLayout.LeftToRight)
        self.thermal_flow.setMinimumWidth(0 if width < 820 else 270)
        self.modules_hint.setVisible(width >= 820)
        columns = 6 if width >= 1260 else 3 if width >= 820 else 2 if width >= 500 else 1
        self._layout_modules(columns)

    def _layout_modules(self, columns: int) -> None:
        columns = max(1, columns)
        if columns == self._module_columns:
            return
        self._module_columns = columns
        for index, module in enumerate(self.modules.values()):
            self.module_grid.addWidget(module, index // columns, index % columns)

    def _became_active(self) -> None:
        if self._last_snap is not None:
            self._render_snapshot(self._last_snap)
        self.refresh_charts()

    def update_snapshot(self, snap: Snapshot) -> None:
        self._last_snap = snap
        sample_state = getattr(snap, "sample_state", "live")
        if snap.cpu_temp is not None and sample_state in ("live", "demo"):
            self._spark.append(snap.cpu_temp)
        if not self._active:
            return
        self._render_snapshot(snap)

    def _render_snapshot(self, snap: Snapshot) -> None:
        n_temp = sum(1 for s in snap.sensors if s.unit == "°C")
        sample_state = getattr(snap, "sample_state", "live")
        src = (
            "Sensor data stale" if sample_state == "stale" else
            "Sensors unavailable" if sample_state == "unavailable" else
            "Demo data" if sample_state == "demo" else
            "Live hardware sensors")
        chassis = f" · {self.machine.chassis_label}" if self.machine else ""
        fan_word = "fan" if len(snap.fans) == 1 else "fans"
        self.header.subtitle.setText(
            f"{src}{chassis} · {n_temp} sensors · {len(snap.fans)} {fan_word}")

        if snap.cpu_temp is not None:
            self.temp_value.setText(f"{snap.cpu_temp:.0f}°")
            txt, color = theme.temp_badge(snap.cpu_temp)
            self.temp_badge.setText(txt)
            self.temp_badge.set_color(color)
            self.temp_spark.set_values(list(self._spark))
            self.flow_temp.set_value(snap.cpu_temp)
            self.flow_badge.setText(txt)
            self.flow_badge.set_color(color)
        else:
            self.temp_value.setText("—")
            self.temp_badge.setText(
                "Stale" if sample_state == "stale" else "Unavailable")
            self.temp_badge.set_color(
                theme.RED if sample_state == "stale" else theme.FAINT)
            self.temp_spark.set_values([])
            self.flow_temp.set_value(None)
            self.flow_badge.setText(
                "Stale" if sample_state == "stale" else "Unavailable")
            self.flow_badge.set_color(
                theme.RED if sample_state == "stale" else theme.FAINT)

        average_rpm, reported_duty = _fan_observation(snap)
        self.rpm_value.setText(f"{average_rpm:,.0f}" if average_rpm is not None else "—")
        self.cool_ring.setVisible(reported_duty is not None)
        if reported_duty is not None:
            self.cool_ring.set_value(reported_duty / 100)
        fan_detail = f"{len(snap.fans)} {fan_word}"
        fan_detail += (f" · {reported_duty:.0f}% reported duty" if reported_duty is not None
                       else " · duty range not reported")
        self.cool_sub.setText(fan_detail)
        self.mode_badge.setText(self.mode.capitalize())
        self.mode_badge.set_color(
            theme.ACCENT if self.mode == "auto" else
            theme.GREEN if self.mode == "smart" else
            theme.CYAN if self.mode == "max" else theme.AMBER)

        cpu_load = _metric(snap, "cpu_load_percent", "cpu_load", "cpu_percent")
        gpu_load = _metric(snap, "gpu_load_percent", "gpu_load", "gpu_percent")
        memory = _metric(snap, "memory_percent", "memory_load_percent")
        disk_read = _metric(snap, "disk_read_bps", "disk_read_bytes_per_second")
        disk_write = _metric(snap, "disk_write_bps", "disk_write_bytes_per_second")
        net_down = _metric(snap, "network_recv_bps", "network_receive_bps")
        net_up = _metric(snap, "network_sent_bps", "network_send_bps")
        battery = _metric(snap, "battery_percent")
        battery_state = _metric_text(snap, "battery_state") or "State unavailable"

        state, _ = _temperature_state(snap.cpu_temp)
        observations = [state]
        if cpu_load is not None:
            observations.append(f"CPU load {cpu_load:.0f}%")
        observations.append(
            f"fans {average_rpm:,.0f} RPM observed" if average_rpm is not None
            else "fan RPM unavailable")
        self.flow_state.setText(" · ".join(observations))
        metrics = getattr(snap, "metrics", None)
        sources = getattr(metrics, "sources", {}) if metrics is not None else {}
        if isinstance(sources, dict) and sources:
            used = []
            for key in ("cpu_load_percent", "cpu_temp", "fan_rpm"):
                source = sources.get(key)
                if source and source not in used:
                    used.append(source)
            self.flow_evidence.setText(
                "Independent local readings" + (f" · sources: {', '.join(used)}" if used else ""))
        else:
            self.flow_evidence.setText(
                getattr(snap, "sample_reason", "") or
                "No current telemetry source is available")
        if hasattr(self.thermal_flow, "set_values"):
            self.thermal_flow.set_values(cpu_load, snap.cpu_temp,
                                         reported_duty, self.boost_at)

        self.modules["cpu"].set_metric(
            cpu_load, "%", "Reported processor utilization",
            None if cpu_load is None else cpu_load / 100, 0)
        gpu_temp = getattr(snap, "gpu_temp", None)
        gpu_detail = (f"{gpu_temp:.0f}°C reported" if gpu_temp is not None
                      else "Temperature unavailable")
        self.modules["gpu"].set_metric(
            gpu_load, "%", gpu_detail,
            None if gpu_load is None else gpu_load / 100, 0)
        self.modules["memory"].set_metric(
            memory, "%", "Physical memory in use",
            None if memory is None else memory / 100, 0)
        network_total = (None if net_down is None and net_up is None
                         else (net_down or 0) + (net_up or 0))
        network_value, network_unit = _bytes_rate(network_total)
        network_detail = ("Local throughput · no latency probe" if network_total is not None
                          else "Throughput unavailable · ping not measured")
        self.modules["network"].set_metric(
            network_value, network_unit, network_detail, decimals=1)
        disk_total = (None if disk_read is None and disk_write is None
                      else (disk_read or 0) + (disk_write or 0))
        disk_value, disk_unit = _bytes_rate(disk_total)
        self.modules["disk"].set_metric(
            disk_value, disk_unit,
            "Read + write throughput" if disk_total is not None else "Throughput unavailable",
            decimals=1)
        self.modules["battery"].set_metric(
            battery, "%", battery_state.replace("_", " ").title(),
            None if battery is None else battery / 100, 0)

    def refresh_charts(self) -> None:
        if not self._active:
            return
        seconds = RANGES[self.range_key]
        pts = [(p.ts, p.value) for p in self.tele.series("cpu_temp", seconds)]
        temperature_series = [Series(pts, theme.ACCENT)]
        if hasattr(self.temp_chart, "set_chart_data"):
            self.temp_chart.set_chart_data(
                temperature_series, (self.boost_at, "Smart", theme.AMBER))
        else:
            self.temp_chart.set_series(temperature_series)
            self.temp_chart.set_threshold(self.boost_at, "Smart")
        stats = self.tele.stats("cpu_temp", seconds)
        if stats["avg"] is not None:
            self.avg_cell.set(f"{stats['avg']:.0f}°")
            self.peak_cell.set(f"{stats['max']:.0f}°", theme.ACCENT_HI)
            self.peak_value.setText(f"{stats['max']:.0f}°C")
            when = (time.strftime("%H:%M", time.localtime(stats["peak_ts"]))
                    if stats["peak_ts"] else "—")
            hot_txt, _ = theme.temp_badge(stats["max"])
            self.peak_sub.setText(f"Recorded {when} · {hot_txt}")
            delta = 0.0
            if self._last_snap and self._last_snap.cpu_temp is not None:
                delta = self._last_snap.cpu_temp - stats["avg"]
            sign = "+" if delta >= 0 else "−"
            self.temp_delta.setText(
                f"CPU thermal   {sign}{abs(delta):.0f}° vs {self.range_key} average")
        coverage = self.tele.recorded_seconds("cpu_temp", seconds)
        self.chart_sub.setText(
            f"{min(100, coverage / seconds * 100):.0f}% recorded · "
            f"{self.range_key.lower()} window")

        # Stay in measured RPM. Requested duty is not converted into invented RPM.
        series = []
        if self._last_snap:
            for i, f in enumerate(self._last_snap.fans[:3]):
                pts_f = [(p.ts, p.value)
                         for p in self.tele.series(f"fan_rpm:{f.key}", seconds)]
                color = (theme.CYAN, theme.ACCENT_HI, theme.ACCENT)[i]
                series.append(Series(pts_f, color, fill=(i == 0),
                                     name=f.name or f"Fan {i + 1}"))
        self.fan_chart.set_series(series)
        self._refresh_changes(seconds, stats)

    def refresh(self) -> None:
        self.refresh_charts()

    def _refresh_changes(self, seconds: int, stats: dict) -> None:
        cards = []
        if stats.get("max") is not None:
            hot = stats["max"] >= 80
            cards.append(("flame" if hot else "trend",
                          f"Peak {stats['max']:.0f}°C",
                          "Crossed the 80°C line in this range." if hot else
                          "Stayed below the 80°C hot line in this range.",
                          theme.AMBER if hot else theme.GREEN))
        def bounds(threshold: float) -> tuple[float, float]:
            if hasattr(self.tele, "seconds_above_bounds"):
                return self.tele.seconds_above_bounds(
                    "cpu_temp", threshold, seconds)
            exact = self.tele.seconds_above("cpu_temp", threshold, seconds)
            return exact, exact

        above_boost, possible_boost = bounds(self.boost_at)
        boost_uncertain = possible_boost > above_boost
        cards.append((
            "info" if boost_uncertain and above_boost == 0 else
            "checkcircle" if above_boost == 0 else "warning",
            "Threshold exposure bounded" if boost_uncertain else
            "Below Smart threshold" if above_boost == 0 else
            f"{int(above_boost // 60)} min above Smart threshold",
            (f"Rollups bound exposure between {int(above_boost // 60)} and "
             f"{int(possible_boost // 60)} min at {self.boost_at:.0f}°C."
             if boost_uncertain else
             f"Smart threshold is {self.boost_at:.0f}°C."),
            theme.ACCENT_HI if boost_uncertain else
            theme.GREEN if above_boost == 0 else theme.AMBER))
        above80, possible80 = bounds(80.0)
        elevated_uncertain = possible80 > above80
        cards.append((
            "info" if elevated_uncertain and above80 < 120 else
            "checkcircle" if above80 < 120 else "clock",
            "Elevated time bounded" if elevated_uncertain else
            "No elevated episode" if above80 < 120 else
            f"Elevated for {int(above80 // 60)} min",
            (f"Rollups bound time above 80°C between {int(above80 // 60)} and "
             f"{int(possible80 // 60)} min."
             if elevated_uncertain else
             "No sustained time above 80°C was recorded." if above80 < 120
             else "Sustained periods above 80°C were recorded."),
            theme.ACCENT_HI if elevated_uncertain else
            theme.GREEN if above80 < 120 else theme.AMBER))
        for (icon, title, sub), data in zip(self.change_cards, cards):
            icon.set_glyph(data[0])
            icon.set_color(data[3])
            title.setText(data[1])
            sub.setText(data[2])


# ================================================================ Insights

class InsightsPage(_ActivePage):
    def __init__(self, tele: Telemetry, machine=None, parent=None):
        super().__init__(parent)
        self.tele = tele
        self.machine = machine
        self._last_context: tuple[str, bool, float | None] | None = None
        inner = QWidget()
        lay = _v()
        inner.setLayout(lay)

        self.header = PageHeader("Insights", "Derived from your recorded history")
        lay.addWidget(self.header)

        brief = Card()
        bl = QHBoxLayout(brief)
        self.brief_layout = bl
        bl.setContentsMargins(20, 16, 20, 16)
        col = QVBoxLayout()
        col.setSpacing(2)
        col.addWidget(icon_title("insights", "Thermal brief", 10.5,
                                 icon_color=theme.AMBER))
        col.addWidget(_wrapped_label(
            "A calm summary of what WinFan actually observed.", 8.5, theme.MUTED))
        bl.addLayout(col, 1)
        self.brief_stats = QHBoxLayout()
        self.brief_stats.setSpacing(14)
        self.cells = {}
        for name, color in (("NOW", theme.ACCENT_HI), ("24H PEAK", theme.AMBER),
                            ("RECORDED", theme.TEXT), ("FINDINGS", theme.CYAN)):
            cell = StatCell(name)
            cell.value.setStyleSheet(
                f"color: {color}; font-size: 13pt; font-weight: 700;"
                " background: transparent; border:none;")
            self.cells[name] = cell
            self.brief_stats.addWidget(cell, 1)
        bl.addLayout(self.brief_stats, 2)
        lay.addWidget(brief)

        self._sections: dict[str, QVBoxLayout] = {}
        self._section_heads: list[QBoxLayout] = []
        for key, title, sub in (
                ("right_now", "Right now", "Live Windows context"),
                ("thermal_record", "Thermal record", "Peaks, exposure, and cooling response"),
                ("activity", "Activity", "WinFan control and host context")):
            head = QHBoxLayout()
            self._section_heads.append(head)
            head.addWidget(label(title, 11, theme.TEXT, 700))
            head.addSpacing(8)
            head.addWidget(_wrapped_label(sub, 8.5, theme.FAINT))
            head.addStretch()
            lay.addLayout(head)
            box = QVBoxLayout()
            box.setSpacing(8)
            lay.addLayout(box)
            self._sections[key] = box

        foot = label("Computed locally from recorded telemetry — no cloud or analytics",
                     8, theme.FAINT)
        foot.setAlignment(Qt.AlignCenter)
        foot.setWordWrap(True)
        foot.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        lay.addSpacing(6)
        lay.addWidget(foot)
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroller = _Scroller(inner)
        self.scroller.viewportResized.connect(self._insights_width_changed)
        outer.addWidget(self.scroller)
        self._rows: dict[str, list[InsightRow]] = {k: [] for k in self._sections}

    def refresh(self, mode: str, control_ready: bool, cpu_now: float | None) -> None:
        self._last_context = (mode, control_ready, cpu_now)
        if not self._active:
            return
        data = insights_mod.compute(self.tele, mode, control_ready, cpu_now,
                                    machine=self.machine)
        self.cells["NOW"].value.setText(
            f"{data['now_c']:.0f}°C" if data["now_c"] is not None else "—")
        self.cells["24H PEAK"].value.setText(
            f"{data['peak_24h']:.0f}°C" if data["peak_24h"] is not None else "—")
        self.cells["RECORDED"].value.setText(data["recorded"])
        self.cells["FINDINGS"].value.setText(str(data["findings"]))

        for key in self._sections:
            findings = data[key]
            rows = self._rows[key]
            while len(rows) < len(findings):
                row = InsightRow()
                row.title.setWordWrap(True)
                row.title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                self._sections[key].addWidget(row)
                rows.append(row)
            for row, f in zip(rows, findings):
                row.set_finding(self._truthful_finding(f))
                row.show()
            for row in rows[len(findings):]:
                row.hide()

    def _became_active(self) -> None:
        if self._last_context is not None:
            self.refresh(*self._last_context)

    def _insights_width_changed(self, width: int) -> None:
        self.brief_layout.setDirection(
            QBoxLayout.TopToBottom if width < 850 else QBoxLayout.LeftToRight)
        for head in self._section_heads:
            head.setDirection(
                QBoxLayout.TopToBottom if width < 560 else QBoxLayout.LeftToRight)

    @staticmethod
    def _truthful_finding(f):
        """Remove causal language that the recorded counters cannot establish."""
        title = f.title
        detail = f.detail
        if "usual source of heat" in detail.lower():
            detail = ("CPU load was observed in the same local sample. "
                      "That timing alone does not establish the source of heat.")
        elif "allows full performance" in detail.lower():
            detail = ("External power was reported in this sample; no power or "
                      "thermal consequence is inferred.")
        elif "swap use can add" in detail.lower():
            detail = ("Swap use was observed. WinFan does not infer a thermal "
                      "effect without aligned evidence.")
        return SimpleNamespace(icon=f.icon, title=title, detail=detail, tone=f.tone)


# ============================================================ Performance

class PerformancePage(_ActivePage):
    """Gamer-oriented local performance context without invented FPS or ping."""

    def __init__(self, machine=None, parent=None):
        super().__init__(parent)
        self.machine = machine
        self._last_snap: Snapshot | None = None
        self._last_ts: float | None = None
        self._cpu_history: deque = deque(maxlen=600)
        self._gpu_history: deque = deque(maxlen=600)
        self._network_history: deque = deque(maxlen=600)
        self._disk_history: deque = deque(maxlen=600)

        inner = QWidget()
        lay = _v()
        inner.setLayout(lay)
        self.header = PageHeader(
            "Performance", "Local counters and hardware sensors · no synthetic scores")
        lay.addWidget(self.header)

        display = Card()
        dl = QHBoxLayout(display)
        self.display_layout = dl
        dl.setContentsMargins(16, 12, 16, 12)
        dl.setSpacing(10)
        dl.addWidget(FluentIcon("speed", 9, theme.ACCENT_HI))
        dcol = QVBoxLayout()
        dcol.setSpacing(2)
        dcol.addWidget(label("Display capability", 9, theme.TEXT, 600))
        self.display_detail = _wrapped_label(
            "Reading the current display…", 8, theme.MUTED)
        dcol.addWidget(self.display_detail)
        dl.addLayout(dcol, 1)
        self.display_note = Badge("Capability, not measured app FPS", theme.CYAN)
        dl.addWidget(self.display_note)
        lay.addWidget(display)

        radar_card = Card()
        rl = QHBoxLayout(radar_card)
        self.radar_layout = rl
        rl.setContentsMargins(20, 16, 20, 16)
        rl.setSpacing(24)
        radar_copy = QVBoxLayout()
        radar_copy.setSpacing(7)
        radar_copy.addWidget(icon_title("gauge", "Observed performance pressure", 10.5))
        self.performance_summary = _wrapped_label(
            "Waiting for processor, graphics, and memory readings.", 9, theme.MUTED)
        radar_copy.addWidget(self.performance_summary)
        self.frame_truth = _wrapped_label(
            "FPS and frame time are unavailable until a named local frame source reports them.",
            8, theme.FAINT)
        radar_copy.addWidget(self.frame_truth)
        self.latency_truth = _wrapped_label(
            "Network lanes show local throughput only; WinFan does not run a ping probe.",
            8, theme.FAINT)
        radar_copy.addWidget(self.latency_truth)
        radar_copy.addStretch()
        rl.addLayout(radar_copy, 4)
        self.radar = _new_visualization(
            "PerformanceRadar", "Observed local performance pressure radar", 210)
        rl.addWidget(self.radar, 3)
        lay.addWidget(radar_card)

        metrics_head = QHBoxLayout()
        metrics_head.addWidget(icon_title("grid", "Live lanes", 10.5))
        metrics_head.addStretch()
        metrics_head.addWidget(label("Missing dimensions remain unavailable", 8, theme.FAINT))
        lay.addLayout(metrics_head)
        metric_row = QHBoxLayout()
        self.performance_metric_layout = metric_row
        metric_row.setSpacing(10)
        self.performance_modules = {
            "cpu": MetricModule("chip", "CPU", theme.ACCENT),
            "gpu": MetricModule("grid", "GPU", theme.CYAN),
            "memory": MetricModule("memory", "Memory", theme.ACCENT_HI),
            "clock": MetricModule("speed", "CPU clock", theme.GREEN),
            "power": MetricModule("lightning", "GPU power", theme.AMBER),
        }
        for module in self.performance_modules.values():
            metric_row.addWidget(module, 1)
        lay.addLayout(metric_row)

        load_card = Card()
        ll = _v((20, 16, 20, 14), 8)
        load_card.setLayout(ll)
        lh = QHBoxLayout()
        lh.addWidget(icon_title("chart", "Processor and graphics load", 10.5))
        lh.addStretch()
        lh.addWidget(LiveDot(theme.ACCENT))
        lh.addWidget(label("CPU", 8, theme.MUTED))
        lh.addWidget(LiveDot(theme.CYAN))
        lh.addWidget(label("GPU", 8, theme.MUTED))
        ll.addLayout(lh)
        self.load_chart = TimeSeriesChart(unit="%", y_min=0, y_max=100)
        self.load_chart.setMinimumHeight(210)
        ll.addWidget(self.load_chart)
        lay.addWidget(load_card)

        throughput_card = Card()
        tl = _v((20, 16, 20, 14), 8)
        throughput_card.setLayout(tl)
        th = QHBoxLayout()
        th.addWidget(icon_title("globe", "Local throughput", 10.5,
                                icon_color=theme.CYAN))
        th.addStretch()
        self.throughput_note = label(
            "Read/write and receive/send totals · no latency measurement", 8, theme.FAINT)
        self.throughput_note.setWordWrap(True)
        self.throughput_note.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        th.addWidget(self.throughput_note)
        tl.addLayout(th)
        self.throughput_chart = TimeSeriesChart(unit=" MB/s", y_min=0)
        self.throughput_chart.setMinimumHeight(180)
        tl.addWidget(self.throughput_chart)
        lay.addWidget(throughput_card)
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroller = _Scroller(inner)
        self.scroller.viewportResized.connect(self._performance_width_changed)
        outer.addWidget(self.scroller)

    def _performance_width_changed(self, width: int) -> None:
        compact = width < 860
        self.radar_layout.setDirection(
            QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)
        self.performance_metric_layout.setDirection(
            QBoxLayout.TopToBottom if width < 940 else QBoxLayout.LeftToRight)
        self.display_layout.setDirection(
            QBoxLayout.TopToBottom if width < 860 else QBoxLayout.LeftToRight)
        self.radar.setMinimumWidth(0 if compact else 250)

    @staticmethod
    def _append(history: deque, ts: float, value: float | None) -> None:
        if value is not None:
            history.append((ts, value))

    def update_snapshot(self, snap: Snapshot) -> None:
        self._last_snap = snap
        ts = _as_float(getattr(snap, "ts", None)) or time.time()
        if ts != self._last_ts:
            self._last_ts = ts
            self._append(self._cpu_history, ts,
                         _metric(snap, "cpu_load_percent", "cpu_load", "cpu_percent"))
            self._append(self._gpu_history, ts,
                         _metric(snap, "gpu_load_percent", "gpu_load", "gpu_percent"))
            network = self._sum_metrics(snap, "network_recv_bps", "network_sent_bps")
            disk = self._sum_metrics(snap, "disk_read_bps", "disk_write_bps")
            self._append(self._network_history, ts,
                         None if network is None else network / 1024 ** 2)
            self._append(self._disk_history, ts,
                         None if disk is None else disk / 1024 ** 2)
        if self._active:
            self._render_snapshot(snap)

    @staticmethod
    def _sum_metrics(snap: Snapshot, first: str, second: str) -> float | None:
        a, b = _metric(snap, first), _metric(snap, second)
        return None if a is None and b is None else (a or 0) + (b or 0)

    def _render_snapshot(self, snap: Snapshot) -> None:
        cpu = _metric(snap, "cpu_load_percent", "cpu_load", "cpu_percent")
        gpu = _metric(snap, "gpu_load_percent", "gpu_load", "gpu_percent")
        memory = _metric(snap, "memory_percent", "memory_load_percent")
        clock = _metric(snap, "cpu_frequency_mhz", "cpu_clock_mhz")
        gpu_power = _metric(snap, "gpu_power_w")
        disk_pressure = _metric(snap, "disk_busy_percent", "storage_load_percent")
        thermal_pressure = _metric(snap, "thermal_pressure_percent")
        gpu_temp = getattr(snap, "gpu_temp", None)

        self.performance_modules["cpu"].set_metric(
            cpu, "%", "Reported utilization", None if cpu is None else cpu / 100)
        self.performance_modules["gpu"].set_metric(
            gpu, "%", f"{gpu_temp:.0f}°C" if gpu_temp is not None else "Temperature unavailable",
            None if gpu is None else gpu / 100)
        self.performance_modules["memory"].set_metric(
            memory, "%", "Physical memory in use",
            None if memory is None else memory / 100)
        self.performance_modules["clock"].set_metric(
            None if clock is None else clock / 1000, "GHz",
            "Reported current frequency" if clock is not None else "Frequency unavailable",
            decimals=2)
        self.performance_modules["power"].set_metric(
            gpu_power, "W", "Reported sensor power" if gpu_power is not None else "Power unavailable",
            decimals=1)
        if hasattr(self.radar, "set_values"):
            self.radar.set_values(cpu=cpu, gpu=gpu, memory=memory,
                                  thermal=thermal_pressure, storage=disk_pressure)

        present = [name for name, value in (("CPU", cpu), ("GPU", gpu),
                                             ("memory", memory)) if value is not None]
        self.performance_summary.setText(
            "Live dimensions: " + ", ".join(present) if present
            else "No performance-load counters are available in this sample.")
        frame_source = _metric_text(snap, "frame_source", "fps_source")
        fps = _metric(snap, "fps", "frames_per_second")
        frame_ms = _metric(snap, "frame_time_ms")
        if frame_source and (fps is not None or frame_ms is not None):
            values = []
            if fps is not None:
                values.append(f"{fps:.0f} FPS")
            if frame_ms is not None:
                values.append(f"{frame_ms:.2f} ms frame time")
            self.frame_truth.setText(f"{frame_source}: " + " · ".join(values))
        else:
            self.frame_truth.setText(
                "FPS and frame time unavailable · no named local frame source attached.")
        self._refresh_charts()

    def _refresh_charts(self) -> None:
        if not self._active:
            return
        self.load_chart.set_series([
            Series(list(self._cpu_history), theme.ACCENT, name="CPU"),
            Series(list(self._gpu_history), theme.CYAN, fill=False, name="GPU"),
        ])
        self.throughput_chart.set_series([
            Series(list(self._network_history), theme.CYAN, name="Network"),
            Series(list(self._disk_history), theme.ACCENT, fill=False, name="Disk"),
        ])

    def _became_active(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        if not self._active:
            return
        self.display_detail.setText(_screen_capability(self))
        if self._last_snap is not None:
            self._render_snapshot(self._last_snap)
        else:
            self._refresh_charts()


# ================================================================= Battery

class BatteryPage(_ActivePage):
    """Dedicated battery workspace using only reported Windows/LHM semantics."""

    def __init__(self, machine=None, parent=None):
        super().__init__(parent)
        self.machine = machine
        self._last_snap: Snapshot | None = None
        self._last_ts: float | None = None
        self._charge_history: deque = deque(maxlen=900)
        self._power_history: deque = deque(maxlen=900)

        inner = QWidget()
        lay = _v()
        inner.setLayout(lay)
        self.header = PageHeader(
            "Battery", "Charge, state, and cell-side power when Windows exposes them")
        lay.addWidget(self.header)

        hero = Card()
        hl = QHBoxLayout(hero)
        self.battery_hero_layout = hl
        hl.setContentsMargins(22, 18, 22, 18)
        hl.setSpacing(28)
        self.battery_gauge = _new_visualization(
            "BatteryGauge", "Battery charge and power state", 190)
        self.battery_gauge.setMinimumWidth(280)
        hl.addWidget(self.battery_gauge, 4)
        summary = QVBoxLayout()
        summary.setSpacing(7)
        summary.addWidget(icon_title("battery", "Battery state", 10.5,
                                     icon_color=theme.GREEN))
        percent_row = QHBoxLayout()
        self.battery_percent = AnimatedNumberLabel(None, suffix="%", size=34)
        self.battery_badge = Badge("Unavailable", theme.FAINT)
        percent_row.addWidget(self.battery_percent)
        percent_row.addWidget(self.battery_badge, 0, Qt.AlignVCenter)
        percent_row.addStretch()
        summary.addLayout(percent_row)
        self.battery_detail = _wrapped_label(
            "Waiting for a reported battery percentage and direction.", 9, theme.MUTED)
        summary.addWidget(self.battery_detail)
        self.battery_truth = _wrapped_label(
            "Power flow is shown only when a signed cell-side reading is exposed.",
            8, theme.FAINT)
        summary.addWidget(self.battery_truth)
        summary.addStretch()
        hl.addLayout(summary, 5)
        lay.addWidget(hero)

        modules = QHBoxLayout()
        self.battery_metric_layout = modules
        modules.setSpacing(10)
        self.battery_modules = {
            "time": MetricModule("clock", "Remaining", theme.ACCENT),
            "power": MetricModule("lightning", "Battery flow", theme.GREEN),
            "health": MetricModule("health", "Health", theme.CYAN),
            "temperature": MetricModule("flame", "Temperature", theme.AMBER),
        }
        for module in self.battery_modules.values():
            modules.addWidget(module, 1)
        lay.addLayout(modules)

        charge_card = Card()
        cl = _v((20, 16, 20, 14), 8)
        charge_card.setLayout(cl)
        ch = QHBoxLayout()
        ch.addWidget(icon_title("chart", "Charge history", 10.5,
                                icon_color=theme.GREEN))
        ch.addStretch()
        ch.addWidget(label("Visible local samples", 8, theme.FAINT))
        cl.addLayout(ch)
        self.charge_chart = TimeSeriesChart(unit="%", y_min=0, y_max=100)
        self.charge_chart.setMinimumHeight(180)
        cl.addWidget(self.charge_chart)
        lay.addWidget(charge_card)

        power_card = Card()
        pl = _v((20, 16, 20, 14), 8)
        power_card.setLayout(pl)
        ph = QHBoxLayout()
        self.power_header_layout = ph
        ph.addWidget(icon_title("power", "Signed battery power flow", 10.5,
                                icon_color=theme.CYAN))
        ph.addStretch()
        self.power_legend = label("+ charging · − discharging", 8, theme.FAINT)
        ph.addWidget(self.power_legend)
        pl.addLayout(ph)
        self.power_chart = TimeSeriesChart(unit=" W")
        self.power_chart.setMinimumHeight(180)
        pl.addWidget(self.power_chart)
        self.power_unavailable = label(
            "No signed power source is exposed; WinFan does not estimate adapter consumption.",
            8.5, theme.MUTED)
        self.power_unavailable.setAlignment(Qt.AlignCenter)
        self.power_unavailable.setWordWrap(True)
        pl.addWidget(self.power_unavailable)
        lay.addWidget(power_card)
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroller = _Scroller(inner)
        self.scroller.viewportResized.connect(self._battery_width_changed)
        outer.addWidget(self.scroller)

    def _battery_width_changed(self, width: int) -> None:
        compact = width < 850
        self.battery_hero_layout.setDirection(
            QBoxLayout.TopToBottom if compact else QBoxLayout.LeftToRight)
        self.battery_metric_layout.setDirection(
            QBoxLayout.TopToBottom if width < 800 else QBoxLayout.LeftToRight)
        self.power_header_layout.setDirection(
            QBoxLayout.TopToBottom if width < 850 else QBoxLayout.LeftToRight)
        self.battery_gauge.setMinimumWidth(0 if compact else 280)

    def update_snapshot(self, snap: Snapshot) -> None:
        self._last_snap = snap
        ts = _as_float(getattr(snap, "ts", None)) or time.time()
        if ts != self._last_ts:
            self._last_ts = ts
            percent = _metric(snap, "battery_percent")
            power = _metric(snap, "battery_power_w", "battery_signed_power_w")
            if percent is not None:
                self._charge_history.append((ts, percent))
            if power is not None:
                self._power_history.append((ts, power))
        if self._active:
            self._render_snapshot(snap)

    def _render_snapshot(self, snap: Snapshot) -> None:
        percent = _metric(snap, "battery_percent")
        state = (_metric_text(snap, "battery_state") or "unknown").lower()
        seconds = _metric(snap, "battery_seconds", "battery_seconds_remaining")
        time_kind = _metric_text(snap, "battery_time_kind") or "estimate"
        power = _metric(snap, "battery_power_w", "battery_signed_power_w")
        health = _metric(snap, "battery_health_percent", "battery_health")
        temperature = (_metric(snap, "battery_temperature_c", "battery_temp_c")
                       or _sensor_value(snap, ("battery",), ("°C",)))
        detail = self._state_detail(state, seconds, time_kind)
        if hasattr(self.battery_gauge, "set_status"):
            self.battery_gauge.set_status(percent, state, detail)
        self.battery_percent.set_value(percent)
        state_label = {
            "charging": "Charging", "discharging": "On battery",
            "connected_idle": "Connected · idle", "connected": "Connected",
            "full": "Full", "unknown": "State unavailable",
        }.get(state, state.replace("_", " ").title())
        tone = (theme.GREEN if state in ("charging", "full") else
                theme.ACCENT_HI if state == "discharging" else theme.FAINT)
        self.battery_badge.setText(state_label)
        self.battery_badge.set_color(tone)
        self.battery_detail.setText(detail)

        minutes = None if seconds is None else seconds / 60
        self.battery_modules["time"].set_metric(
            minutes, "min", time_kind.replace("_", " ").title() if seconds is not None
            else "Windows provided no matching estimate", decimals=0)
        flow_detail = self._flow_detail(power, state)
        self.battery_modules["power"].set_metric(
            power, "W", flow_detail, decimals=1)
        self.battery_modules["health"].set_metric(
            health, "%", "Capacity-backed reading" if health is not None
            else "Not exposed · charge is not health",
            None if health is None else health / 100)
        self.battery_modules["temperature"].set_metric(
            temperature, "°C", "Reported battery sensor" if temperature is not None
            else "Not exposed", decimals=0)
        self.power_unavailable.setVisible(power is None and not self._power_history)
        self.power_chart.setVisible(bool(self._power_history))
        self._refresh_charts()

    @staticmethod
    def _state_detail(state: str, seconds: float | None, kind: str) -> str:
        state_text = {
            "charging": "Energy direction reported into the battery",
            "discharging": "Energy direction reported out of the battery",
            "connected_idle": "External power connected; battery is idle",
            "connected": "External power reported; charge direction unavailable",
            "full": "Battery reported full",
            "unknown": "Battery direction is not reported",
        }.get(state, "Battery state reported by the local source")
        if seconds is not None and seconds > 0:
            state_text += f" · about {seconds / 60:.0f} min {kind.replace('_', ' ')}"
        return state_text

    @staticmethod
    def _flow_detail(power: float | None, state: str) -> str:
        if power is None:
            return "Signed cell-side power unavailable"
        if abs(power) < 0.05:
            return "Near-zero cell-side flow"
        return "Into battery" if power > 0 else "Out of battery"

    def _refresh_charts(self) -> None:
        if not self._active:
            return
        self.charge_chart.set_series([
            Series(list(self._charge_history), theme.GREEN, name="Charge")])
        self.power_chart.set_series([
            Series(list(self._power_history), theme.CYAN, name="Signed power")])

    def _became_active(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        if not self._active:
            return
        if self._last_snap is not None:
            self._render_snapshot(self._last_snap)
        else:
            self._refresh_charts()


# ================================================================ Sensors

class SensorTile(Card):
    clicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent, hover=True)
        self.key = ""
        self._focused_sensor = False
        self._has_keyboard_focus = False
        self._last_payload: tuple | None = None
        self._last_spark: tuple[float, ...] = ()
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(112)
        lay = _v((15, 11, 15, 11), 4)
        self.setLayout(lay)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.kind_icon = FluentIcon("chip", 8, theme.FAINT)
        top.addWidget(self.kind_icon)
        self.kind_lbl = label("", 8, theme.MUTED, 600)
        top.addWidget(self.kind_lbl, 1)
        top.addWidget(FluentIcon("chart", 8, theme.FAINT))
        lay.addLayout(top)
        mid = QHBoxLayout()
        self.value_lbl = label("—", 16, theme.TEXT, 700)
        mid.addWidget(self.value_lbl)
        mid.addStretch()
        self.spark = Sparkline(theme.ACCENT)
        self.spark.setFixedSize(90, 30)
        mid.addWidget(self.spark)
        lay.addLayout(mid)
        bottom = QHBoxLayout()
        self.name_lbl = label("", 7.5, theme.FAINT)
        self.name_lbl.setWordWrap(True)
        bottom.addWidget(self.name_lbl, 1)
        self.peak_lbl = label("", 7.5, theme.FAINT)
        bottom.addWidget(self.peak_lbl)
        lay.addLayout(bottom)
        self._apply_style()

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            self.clicked.emit(self.key)
            e.accept()
            return
        super().mousePressEvent(e)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            self.clicked.emit(self.key)
            event.accept()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event) -> None:
        self._has_keyboard_focus = True
        self._apply_style()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        self._has_keyboard_focus = False
        self._apply_style()
        super().focusOutEvent(event)

    def set_focused(self, focused: bool) -> None:
        focused = bool(focused)
        if focused == self._focused_sensor:
            return
        self._focused_sensor = focused
        self._apply_style()

    def _apply_style(self) -> None:
        border = theme.ACCENT_HI if self._has_keyboard_focus else \
            theme.ACCENT if self._focused_sensor else theme.BORDER
        width = 2 if self._has_keyboard_focus else 1
        self.setStyleSheet(
            f"QFrame#Card {{ background: {theme.CARD}; border: {width}px solid {border};"
            " border-radius: 14px; }"
            f"QFrame#Card:hover {{ background: {theme.CARD_2}; }}")

    def update_sensor(self, sensor, history, glyph: str, kind_name: str) -> None:
        values = tuple(float(v) for _, v in list(history)[-90:])
        payload = (sensor.key, sensor.name, sensor.value, sensor.session_max,
                   glyph, kind_name)
        self.key = sensor.key
        if payload != self._last_payload:
            self._last_payload = payload
            self.kind_icon.set_glyph(glyph)
            self.kind_lbl.setText(kind_name)
            self.value_lbl.setText(f"{sensor.value:.0f}°")
            self.name_lbl.setText(sensor.name)
            self.peak_lbl.setText(f"peak {sensor.session_max:.0f}°")
            self.setToolTip(sensor.name)
            self.setAccessibleName(f"{sensor.name}, {sensor.value:.0f} degrees Celsius")
            self.setAccessibleDescription(
                f"{kind_name} sensor. Session peak {sensor.session_max:.0f} degrees. "
                "Press Enter or Space to inspect.")
        if values != self._last_spark:
            self._last_spark = values
            self.spark.set_values(list(values))


KIND_META = {"cpu": ("chip", "CPU"), "gpu": ("tiles", "GPU"),
             "storage": ("hdd", "Storage"), "battery": ("battery", "Battery"),
             "other": ("bullseye", "Other")}


class SensorsPage(_ActivePage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.history: dict[str, deque] = {}
        self.meta: dict[str, object] = {}
        self.focus_key: str | None = None
        self._filter = "All"
        self._search = ""
        self._t0 = time.time()
        self._columns = 4
        self._last_snap: Snapshot | None = None

        inner = QWidget()
        lay = _v()
        inner.setLayout(lay)
        self.header = PageHeader("Sensors", "Live readings with session statistics")
        lay.addWidget(self.header)

        controls = QHBoxLayout()
        self.controls_layout = controls
        controls.setSpacing(12)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search sensors")
        self.search.addAction(fluent_qicon("search", theme.FAINT),
                              QLineEdit.LeadingPosition)
        self.search.setFixedWidth(240)
        self.search.textChanged.connect(self._search_changed)
        controls.addWidget(self.search)
        self.filter_bar = ChipBar(["All", "CPU", "GPU", "Storage", "Battery", "Other"])
        self.filter_bar.changed.connect(self._filter_changed)
        controls.addWidget(self.filter_bar)
        controls.addStretch()
        sort_row = QHBoxLayout()
        sort_row.setSpacing(6)
        sort_row.addWidget(FluentIcon("arrow_up", 8, theme.FAINT))
        sort_row.addWidget(label("Hottest first", 8.5, theme.MUTED))
        controls.addLayout(sort_row)
        lay.addLayout(controls)

        strip = Card()
        sl = QHBoxLayout(strip)
        sl.setContentsMargins(20, 12, 20, 12)
        self.strip_cells = {}
        for name in ("CPU", "GPU", "Hottest", "Live sensors"):
            cell = StatCell(name)
            self.strip_cells[name] = cell
            sl.addWidget(cell, 1)
        lay.addWidget(strip)

        self.focus_card = Card()
        fl = _v((18, 14, 18, 12), 8)
        self.focus_card.setLayout(fl)
        fh = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(1)
        self.focus_title = label("—", 10.5, theme.TEXT, 600)
        self.focus_sub = label("Focused sensor", 8, theme.MUTED)
        col.addWidget(self.focus_title)
        col.addWidget(self.focus_sub)
        fh.addLayout(col, 1)
        self.focus_now = label("—", 15, theme.ACCENT_HI, 700)
        fh.addWidget(self.focus_now)
        fl.addLayout(fh)
        self.focus_chart = TimeSeriesChart(unit="°")
        self.focus_chart.setMinimumHeight(200)
        fl.addWidget(self.focus_chart)
        stats_row = QHBoxLayout()
        self.focus_cells = {}
        for name in ("Minimum", "Average", "Maximum", "Change", "Duration"):
            cell = StatCell(name)
            self.focus_cells[name] = cell
            stats_row.addWidget(cell, 1)
        fl.addLayout(stats_row)
        lay.addWidget(self.focus_card)

        grid_head = QHBoxLayout()
        grid_head.addWidget(label("All sensors", 10.5, theme.TEXT, 700))
        grid_head.addStretch()
        grid_head.addWidget(label("Select a sensor to inspect", 8, theme.FAINT))
        lay.addLayout(grid_head)
        self.grid = QGridLayout()
        self.grid.setSpacing(12)
        lay.addLayout(self.grid)
        self.tiles: list[SensorTile] = []
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroller = _Scroller(inner)
        self.scroller.viewportResized.connect(self._viewport_resized)
        outer.addWidget(self.scroller)

    def _filter_changed(self, f: str) -> None:
        self._filter = f
        self._relayout()

    def _search_changed(self, text: str) -> None:
        self._search = text.lower().strip()
        self._relayout()

    def _visible_keys(self) -> list[str]:
        keys = []
        for key, sensor in self.meta.items():
            if self._filter != "All" and sensor.kind != self._filter.lower():
                continue
            if self._search and self._search not in sensor.name.lower():
                continue
            keys.append(key)
        keys.sort(key=lambda k: -self.meta[k].value)
        return keys

    def update_snapshot(self, snap: Snapshot) -> None:
        self._last_snap = snap
        temps = []
        for s in snap.sensors:
            if s.unit != "°C":
                continue
            temps.append(s)
            hist = self.history.setdefault(s.key, deque(maxlen=900))
            hist.append((snap.ts, s.value))
        # ``meta`` is current-sample state, not a discovery cache. Historical
        # deques remain available, but a sensor absent now must not stay live.
        self.meta = {sensor.key: sensor for sensor in temps}
        if self.focus_key not in self.meta:
            self.focus_key = None
        if self.focus_key is None and temps:
            self.focus_key = temps[0].key
        if not self._active:
            return
        self._render_snapshot(snap, temps)

    def _render_snapshot(self, snap: Snapshot,
                         temps: list | None = None) -> None:
        temps = temps if temps is not None else [s for s in snap.sensors if s.unit == "°C"]
        cpu = snap.cpu_temp
        self.strip_cells["CPU"].set(f"{cpu:.0f}°" if cpu is not None else "—")
        self.strip_cells["GPU"].set(
            f"{snap.gpu_temp:.0f}°" if snap.gpu_temp is not None else "—")
        if temps:
            hottest = max(temps, key=lambda s: s.value)
            self.strip_cells["Hottest"].set(f"{hottest.value:.0f}°", theme.ACCENT_HI)
        else:
            self.strip_cells["Hottest"].set("—")
        self.strip_cells["Live sensors"].set(str(len(temps)))
        sample_state = getattr(snap, "sample_state", "live")
        if sample_state == "stale":
            subtitle = "Sensor updates are stale · cached live values cleared"
        elif sample_state == "unavailable":
            subtitle = "Current sensor readings unavailable"
        elif sample_state == "demo":
            subtitle = "Demo data with session statistics"
        else:
            subtitle = "Live hardware readings with session statistics"
        self.header.subtitle.setText(subtitle)
        self._relayout()
        self._refresh_focus()

    def _viewport_resized(self, width: int) -> None:
        self.controls_layout.setDirection(
            QBoxLayout.TopToBottom if width < 900 else QBoxLayout.LeftToRight)
        columns = 4 if width >= 1080 else 3 if width >= 800 else 2 if width >= 520 else 1
        if columns != self._columns:
            self._columns = columns
            self._relayout()

    def _relayout(self) -> None:
        if not self._active:
            return
        keys = self._visible_keys()
        while len(self.tiles) < len(keys):
            tile = SensorTile()
            tile.clicked.connect(self._focus)
            self.tiles.append(tile)
        for i, tile in enumerate(self.tiles):
            if i >= len(keys):
                tile.hide()
                continue
            key = keys[i]
            s = self.meta[key]
            hist = self.history.get(key, ())
            glyph, kind_name = KIND_META.get(s.kind, ("bullseye", "Other"))
            tile.update_sensor(s, hist, glyph, kind_name)
            tile.set_focused(key == self.focus_key)
            self.grid.addWidget(tile, i // self._columns, i % self._columns)
            tile.show()

    def _focus(self, key: str) -> None:
        self.focus_key = key
        self._relayout()
        self._refresh_focus()

    def _refresh_focus(self) -> None:
        if not self._active:
            return
        key = self.focus_key
        if key is None or key not in self.meta:
            self.focus_title.setText("No current sensor")
            self.focus_sub.setText("Waiting for an available temperature reading")
            self.focus_now.setText("—")
            self.focus_chart.set_series([])
            for cell in self.focus_cells.values():
                cell.set("—")
            return
        s = self.meta[key]
        hist = list(self.history.get(key, ()))
        self.focus_title.setText(s.name)
        self.focus_sub.setText(
            f"Focused sensor · {KIND_META.get(s.kind, ('', 'Other'))[1]}")
        self.focus_now.setText(f"{s.value:.0f}°C")
        self.focus_chart.set_series([Series(hist, theme.ACCENT)])
        if hist:
            vals = [v for _, v in hist]
            self.focus_cells["Minimum"].set(f"{min(vals):.0f}°C")
            self.focus_cells["Average"].set(f"{sum(vals) / len(vals):.0f}°C")
            self.focus_cells["Maximum"].set(f"{max(vals):.0f}°C")
            delta = vals[-1] - vals[0]
            self.focus_cells["Change"].set(f"{'+' if delta >= 0 else ''}{delta:.0f}°")
            dur = hist[-1][0] - hist[0][0]
            self.focus_cells["Duration"].set(f"{int(dur // 60)}m {int(dur % 60)}s")

    def _became_active(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        if self._active and self._last_snap is not None:
            self._render_snapshot(self._last_snap)


# ================================================================ Settings

class SettingsPage(_ActivePage):
    """Policy and capability workspace; no control is shown without an action."""

    def __init__(self, tele: Telemetry | None = None, machine=None, parent=None):
        super().__init__(parent)
        self.tele = tele
        self.machine = machine
        self._last_snap: Snapshot | None = None

        inner = QWidget()
        lay = _v()
        inner.setLayout(lay)
        self.header = PageHeader(
            "Settings", "Privacy, sampling behavior, appearance, and control safety")
        lay.addWidget(self.header)

        privacy, privacy_lay = self._card(
            "shield", "Privacy and local history", theme.GREEN,
            "WinFan has no account, analytics, advertising, or telemetry upload.")
        self.data_path = _wrapped_label("Local database path unavailable")
        privacy_lay.addWidget(self.data_path)
        self.storage_detail = _wrapped_label("Storage size unavailable")
        privacy_lay.addWidget(self.storage_detail)
        privacy_lay.addWidget(_wrapped_label(
            "Detailed samples and compact rollups are retained locally according to the telemetry store policy.",
            8.5, theme.MUTED))
        delete_row = QHBoxLayout()
        self.delete_history_button = QPushButton("Delete local history…")
        self.delete_history_button.setCursor(Qt.PointingHandCursor)
        self.delete_history_button.setAccessibleName("Delete local WinFan history")
        self.delete_history_button.setAccessibleDescription(
            "Opens a confirmation before deleting local samples, rollups, and mode events.")
        self.delete_history_button.setStyleSheet(
            f"QPushButton {{ color: {theme.RED}; background: {theme.CARD_2};"
            f" border: 1px solid {theme.BORDER_2}; border-radius: 8px;"
            " padding: 7px 12px; font-weight: 600; }"
            f"QPushButton:hover {{ background: {theme.CARD_3}; }}")
        self.delete_history_button.clicked.connect(self._delete_history)
        self.delete_history_button.setEnabled(self.tele is not None)
        delete_row.addWidget(self.delete_history_button)
        delete_row.addStretch()
        privacy_lay.addLayout(delete_row)
        self.delete_result = _wrapped_label("", 8, theme.MUTED)
        privacy_lay.addWidget(self.delete_result)
        lay.addWidget(privacy)

        sampling, sampling_lay = self._card(
            "clock", "Sampling and performance", theme.CYAN,
            "Hardware sampling is independent from paint refresh. Hidden workspaces stop chart and layout work.")
        self.sampling_detail = _wrapped_label(
            "Current engine cadence is reported by the runtime; this page does not pretend to change it.",
            8.5, theme.MUTED)
        sampling_lay.addWidget(self.sampling_detail)
        self.display_setting = _wrapped_label("Display capability unavailable")
        sampling_lay.addWidget(self.display_setting)
        lay.addWidget(sampling)

        control, control_lay = self._card(
            "fan", "Control safety", theme.AMBER,
            "Monitoring remains useful when firmware exposes no safe direct control surface.")
        self.control_status = Badge("Waiting for preflight", theme.FAINT)
        control_lay.addWidget(self.control_status, 0, Qt.AlignLeft)
        self.control_reason = _wrapped_label(
            "No capability result has been received yet.", 8.5, theme.MUTED)
        control_lay.addWidget(self.control_reason)
        control_lay.addWidget(_wrapped_label(
            "Every override must restore system control on quit, invalid telemetry, sleep, or watchdog loss.",
            8.5, theme.MUTED))
        lay.addWidget(control)

        appearance, appearance_lay = self._card(
            "grid", "Appearance and accessibility", theme.ACCENT_HI,
            "Animations are finite and respect the Windows Reduce Motion preference.")
        appearance_lay.addWidget(_wrapped_label(
            "Telemetry uses stable numeric columns. Keyboard focus, readable contrast, and non-color status labels remain available.",
            8.5, theme.MUTED))
        lay.addWidget(appearance)

        ownership, ownership_lay = self._card(
            "info", "What can be configured here", theme.ACCENT,
            "This build exposes verified policy and capability information. Controls are added only when they are wired to persistent behavior.")
        ownership_lay.addWidget(_wrapped_label(
            "There are no decorative toggles: a switch never appears unless changing it has a real, testable effect.",
            8.5, theme.MUTED))
        lay.addWidget(ownership)
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroller = _Scroller(inner)
        outer.addWidget(self.scroller)

    @staticmethod
    def _card(icon: str, title: str, tint: str,
              summary: str) -> tuple[Card, QVBoxLayout]:
        card = Card()
        layout = _v((18, 15, 18, 15), 8)
        card.setLayout(layout)
        layout.addWidget(icon_title(icon, title, 10.5, icon_color=tint))
        text = _wrapped_label(summary, 9, theme.TEXT)
        layout.addWidget(text)
        return card, layout

    def update_snapshot(self, snap: Snapshot) -> None:
        self._last_snap = snap
        if self._active:
            self._render_snapshot(snap)

    def _render_snapshot(self, snap: Snapshot) -> None:
        available = bool(getattr(snap, "control_available", False))
        detected = getattr(snap, "control_detected", None)
        reason = (getattr(snap, "control_reason", None)
                  or ("A verified control surface is available." if available
                      else "No verified writable fan surface is exposed."))
        self.control_status.setText("Control ready" if available else "Monitoring only")
        self.control_status.set_color(theme.GREEN if available else theme.AMBER)
        prefix = "A potential surface was detected, but writes remain disabled. " \
            if detected and not available else ""
        self.control_reason.setText(prefix + str(reason))

    def _became_active(self) -> None:
        self.refresh()

    def _delete_history(self) -> None:
        if self.tele is None or not hasattr(self.tele, "clear_history"):
            self.delete_result.setText("History deletion is unavailable in this build.")
            return
        answer = QMessageBox.warning(
            self,
            "Delete all local history?",
            "This permanently removes WinFan samples, compact rollups, and mode "
            "events stored on this PC. Live monitoring will continue.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            deleted = self.tele.clear_history()
            total = sum(int(count) for count in deleted.values())
            self.delete_result.setText(
                f"Deleted {total:,} local records. New live samples may begin recording immediately.")
            self.refresh()
        except Exception as exc:
            self.delete_result.setText(f"History could not be deleted: {exc}")

    def refresh(self) -> None:
        if not self._active:
            return
        path = getattr(self.tele, "path", None) if self.tele is not None else None
        self.data_path.setText(f"Database: {path}" if path else "Database path unavailable")
        size = None
        if self.tele is not None and hasattr(self.tele, "storage_bytes"):
            try:
                size = int(self.tele.storage_bytes())
            except Exception:
                size = None
        if size is None:
            self.storage_detail.setText("Storage size unavailable")
        elif size >= 1024 ** 2:
            self.storage_detail.setText(f"Current local storage: {size / 1024 ** 2:.1f} MB")
        else:
            self.storage_detail.setText(f"Current local storage: {size / 1024:.0f} KB")
        self.display_setting.setText(
            _screen_capability(self) + " · capability only, not a UI benchmark")
        if self._last_snap is not None:
            self._render_snapshot(self._last_snap)


# ================================================================ System

class SystemPage(_ActivePage):
    def __init__(self, machine=None, parent=None):
        super().__init__(parent)
        self.machine = machine
        self._cpu_hist: deque = deque(maxlen=240)
        self._ram_hist: deque = deque(maxlen=240)
        self._last_snap: Snapshot | None = None
        self._last_ts: float | None = None

        inner = QWidget()
        lay = _v()
        inner.setLayout(lay)
        self.header = PageHeader("System", "Host usage and machine details")
        lay.addWidget(self.header)

        context = Card()
        cx = QHBoxLayout(context)
        self.context_layout = cx
        cx.setContentsMargins(16, 12, 16, 12)
        cx.setSpacing(10)
        cx.addWidget(FluentIcon("system", 9, theme.ACCENT_HI))
        ccol = QVBoxLayout()
        ccol.setSpacing(2)
        self.display_context = _wrapped_label(
            "Current display capability unavailable", 8.5, theme.TEXT, 600)
        ccol.addWidget(self.display_context)
        self.sources_context = _wrapped_label(
            "Telemetry sources will appear after a live sample", 8, theme.MUTED)
        ccol.addWidget(self.sources_context)
        cx.addLayout(ccol, 1)
        cx.addWidget(Badge("Capability, not benchmark", theme.CYAN))
        lay.addWidget(context)

        strip = Card()
        sl = QHBoxLayout(strip)
        sl.setContentsMargins(20, 12, 20, 12)
        self.cells = {}
        for name in ("CPU load", "Memory", "Processes", "Uptime"):
            cell = StatCell(name)
            self.cells[name] = cell
            sl.addWidget(cell, 1)
        lay.addWidget(strip)

        metric_row = QHBoxLayout()
        self.metric_layout = metric_row
        metric_row.setSpacing(10)
        self.system_modules = {
            "gpu": MetricModule("grid", "GPU load", theme.CYAN),
            "clock": MetricModule("speed", "CPU frequency", theme.GREEN),
            "disk": MetricModule("hdd", "Disk throughput", theme.ACCENT),
            "network": MetricModule("globe", "Network throughput", theme.CYAN),
        }
        for module in self.system_modules.values():
            metric_row.addWidget(module, 1)
        lay.addLayout(metric_row)

        charts = QHBoxLayout()
        self.chart_layout = charts
        charts.setSpacing(16)
        for glyph, title, color, attr in (
                ("chip", "CPU load", theme.ACCENT, "cpu_chart"),
                ("memory", "Memory", theme.CYAN, "ram_chart")):
            card = Card()
            cl = _v((20, 16, 20, 14), 8)
            card.setLayout(cl)
            cl.addWidget(icon_title(glyph, title, 10.5, icon_color=color))
            chart = TimeSeriesChart(unit="%", y_min=0, y_max=100)
            chart.setMinimumHeight(180)
            setattr(self, attr, chart)
            cl.addWidget(chart)
            charts.addWidget(card, 1)
        lay.addLayout(charts)

        info = Card()
        il = QGridLayout(info)
        il.setContentsMargins(20, 16, 20, 16)
        il.setVerticalSpacing(12)
        vm = psutil.virtual_memory()
        m = self.machine
        rows = [
            ("Edition", f"{platform.system()} {platform.release()}"
                        f" (build {platform.version().split('.')[-1]})"),
            ("Chassis", (f"{m.chassis_label} — {m.manufacturer} {m.model}".strip(" —")
                         if m else "Unknown")),
            ("Motherboard", m.board if m and m.board else "Unknown"),
            ("Processor", m.cpu_name if m else (platform.processor() or "Unknown")),
            ("Cores", f"{psutil.cpu_count(logical=False)} physical · "
                      f"{psutil.cpu_count()} logical"),
            ("Memory installed", f"{vm.total / 2**30:.0f} GB"),
            ("Machine name", platform.node()),
            ("Python", platform.python_version()),
        ]
        if m and m.has_battery:
            batt = psutil.sensors_battery()
            state = ("charging" if batt and batt.power_plugged else "on battery")
            rows.insert(2, ("Battery",
                            f"{batt.percent:.0f}% · {state}" if batt else "present"))
        for i, (k, v) in enumerate(rows):
            il.addWidget(label(k.upper(), 7.5, theme.FAINT, 600), i, 0)
            il.addWidget(_wrapped_label(v, 9.5, theme.TEXT), i, 1)
        il.setColumnStretch(1, 1)
        lay.addWidget(info)
        lay.addStretch()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroller = _Scroller(inner)
        self.scroller.viewportResized.connect(self._viewport_resized)
        outer.addWidget(self.scroller)

    def _viewport_resized(self, width: int) -> None:
        compact_context = width < 760
        self.context_layout.setDirection(
            QBoxLayout.TopToBottom if compact_context else QBoxLayout.LeftToRight)
        self.metric_layout.setDirection(
            QBoxLayout.TopToBottom if width < 800 else QBoxLayout.LeftToRight)
        self.chart_layout.setDirection(
            QBoxLayout.TopToBottom if width < 900 else QBoxLayout.LeftToRight)

    def update_snapshot(self, snap: Snapshot) -> None:
        self._last_snap = snap
        ts = _as_float(getattr(snap, "ts", None)) or time.time()
        if ts != self._last_ts:
            self._last_ts = ts
            cpu = _metric(snap, "cpu_load_percent", "cpu_load", "cpu_percent")
            memory = _metric(snap, "memory_percent", "memory_load_percent")
            if cpu is not None:
                self._cpu_hist.append((ts, cpu))
            if memory is not None:
                self._ram_hist.append((ts, memory))
        if self._active:
            self._render_snapshot(snap)

    def _render_snapshot(self, snap: Snapshot) -> None:
        cpu = _metric(snap, "cpu_load_percent", "cpu_load", "cpu_percent")
        memory = _metric(snap, "memory_percent", "memory_load_percent")
        gpu = _metric(snap, "gpu_load_percent", "gpu_load", "gpu_percent")
        clock = _metric(snap, "cpu_frequency_mhz", "cpu_clock_mhz")
        disk_read = _metric(snap, "disk_read_bps")
        disk_write = _metric(snap, "disk_write_bps")
        network_recv = _metric(snap, "network_recv_bps")
        network_sent = _metric(snap, "network_sent_bps")

        self.cells["CPU load"].set(f"{cpu:.0f}%" if cpu is not None else "—")
        self.cells["Memory"].set(f"{memory:.0f}%" if memory is not None else "—")
        self.cells["Processes"].set(str(len(psutil.pids())))
        up = time.time() - psutil.boot_time()
        self.cells["Uptime"].set(f"{int(up // 86400)} d {int(up % 86400 // 3600)} h")

        self.system_modules["gpu"].set_metric(
            gpu, "%", "Reported graphics utilization",
            None if gpu is None else gpu / 100)
        self.system_modules["clock"].set_metric(
            None if clock is None else clock / 1000, "GHz",
            "Reported current frequency" if clock is not None else "Frequency unavailable",
            decimals=2)
        disk = None if disk_read is None and disk_write is None else (disk_read or 0) + (disk_write or 0)
        disk_value, disk_unit = _bytes_rate(disk)
        self.system_modules["disk"].set_metric(
            disk_value, disk_unit, "Read + write" if disk is not None else "Unavailable",
            decimals=1)
        network = (None if network_recv is None and network_sent is None
                   else (network_recv or 0) + (network_sent or 0))
        network_value, network_unit = _bytes_rate(network)
        self.system_modules["network"].set_metric(
            network_value, network_unit,
            "Receive + send · no ping probe" if network is not None else "Unavailable · ping not measured",
            decimals=1)

        metrics = getattr(snap, "metrics", None)
        sources = getattr(metrics, "sources", {}) if metrics is not None else {}
        if isinstance(sources, dict) and sources:
            names = []
            for source in sources.values():
                if source and source not in names:
                    names.append(str(source))
            self.sources_context.setText("Local telemetry sources: " + ", ".join(names))
        else:
            self.sources_context.setText(
                "Telemetry source details are unavailable for this sample")
        self._refresh_charts()

    def _refresh_charts(self) -> None:
        if not self._active:
            return
        self.cpu_chart.set_series([Series(list(self._cpu_hist), theme.ACCENT)])
        self.ram_chart.set_series([Series(list(self._ram_hist), theme.CYAN)])

    def _became_active(self) -> None:
        self.refresh()

    def refresh(self) -> None:
        if not self._active:
            return
        self.display_context.setText(_screen_capability(self))
        if self._last_snap is not None:
            self._render_snapshot(self._last_snap)
            return
        # Pre-core compatibility: local psutil counters are still real, named
        # host readings, and only sampled while this workspace is visible.
        now = time.time()
        cpu = psutil.cpu_percent(interval=None)
        memory = psutil.virtual_memory().percent
        self._cpu_hist.append((now, cpu))
        self._ram_hist.append((now, memory))
        self.cells["CPU load"].set(f"{cpu:.0f}%")
        self.cells["Memory"].set(f"{memory:.0f}%")
        self.cells["Processes"].set(str(len(psutil.pids())))
        up = now - psutil.boot_time()
        self.cells["Uptime"].set(f"{int(up // 86400)} d {int(up % 86400 // 3600)} h")
        self._refresh_charts()
