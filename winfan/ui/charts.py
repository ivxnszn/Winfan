"""Fast, factual custom-painted charts and compact telemetry visuals.

The large time-series chart deliberately separates data geometry, static
axes/series layers, and the interactive hover overlay. Pointer movement can
therefore remain cheap on high-refresh displays: it selects an already-known
sample and repaints only the old/new overlay regions.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
import math
from statistics import median
import time
from typing import Mapping, Sequence

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from . import theme


_UNSET = object()


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _finite_number(value: float | None) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _valid_percent(value: float | None) -> float | None:
    """Return a truthful 0..100 percentage or ``None`` for invalid input."""
    number = _finite_number(value)
    if number is None or not 0.0 <= number <= 100.0:
        return None
    return number


def thermal_band(celsius: float | None) -> tuple[str, str]:
    """Return the product thermal label and color at exact boundaries.

    This helper is shared by charts and higher-level visuals so a threshold
    cannot quietly acquire a different meaning in another widget.
    """
    if celsius is None:
        return "Unavailable", theme.FAINT
    try:
        value = float(celsius)
    except (TypeError, ValueError):
        return "Unavailable", theme.FAINT
    if not math.isfinite(value) or value <= 0:
        return "Unavailable", theme.FAINT
    if value >= 90.0:
        return "Critical", theme.RED
    if value >= 80.0:
        return "Elevated", theme.AMBER
    if value >= 65.0:
        return "Warm", theme.ACCENT_HI
    return "Nominal", theme.GREEN


def temperature_color(celsius: float | None) -> str:
    """Color corresponding to :func:`thermal_band`."""
    return thermal_band(celsius)[1]


def pressure_color(percent: float | None) -> str:
    """Color a measured pressure without converting it into a score."""
    value = _valid_percent(percent)
    if value is None:
        return theme.FAINT
    if value >= 90.0:
        return theme.RED
    if value >= 80.0:
        return theme.AMBER
    if value >= 65.0:
        return theme.ACCENT_HI
    return theme.GREEN


def _nice_ticks(lo: float, hi: float, count: int = 5) -> list[float]:
    if not math.isfinite(lo) or not math.isfinite(hi):
        return [0.0, 1.0]
    if hi <= lo:
        hi = lo + 1.0
    raw_step = (hi - lo) / max(1, count - 1)
    magnitude = 10.0 ** math.floor(math.log10(max(raw_step, 1e-12)))
    normalized = raw_step / magnitude
    nice = next((candidate for candidate in (1, 2, 2.5, 5, 10)
                 if candidate >= normalized), 10)
    step = nice * magnitude
    start = math.floor(lo / step) * step
    ticks: list[float] = []
    value = start
    limit = hi + step * 0.01
    while value <= limit and len(ticks) < 100:
        if value >= lo - step * 0.01:
            ticks.append(0.0 if abs(value) < step * 1e-9 else value)
        value += step
    return ticks or [lo, hi]


class Series:
    """A chart series. ``points`` are ``(unix_timestamp, value)`` pairs."""

    def __init__(self, points: list[tuple[float, float]], color: str,
                 fill: bool = True, step: bool = False, name: str = ""):
        self.points = points
        self.color = color
        self.fill = fill
        self.step = step
        self.name = name


def _normalise_points(points: Sequence[tuple[float, float]]) -> tuple[tuple[float, float], ...]:
    """Sort, remove invalid values, and keep the last duplicate timestamp."""
    clean: list[tuple[float, float]] = []
    for raw_t, raw_v in points:
        try:
            timestamp, value = float(raw_t), float(raw_v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(timestamp) and math.isfinite(value):
            clean.append((timestamp, value))
    clean.sort(key=lambda point: point[0])
    deduped: list[tuple[float, float]] = []
    for point in clean:
        if deduped and point[0] == deduped[-1][0]:
            deduped[-1] = point
        else:
            deduped.append(point)
    return tuple(deduped)


def _monotone_path(xy: Sequence[tuple[float, float]]) -> QPainterPath:
    """Build a smooth monotone cubic path that cannot overshoot samples.

    Catmull-Rom curves can visually report values hotter or colder than any
    adjacent measurement. This is a Fritsch-Carlson-style monotone Hermite
    interpolation: smooth where the data is smooth, flat at local extrema,
    and bounded by every pair of neighboring samples.
    """
    path = QPainterPath()
    if not xy:
        return path
    path.moveTo(*xy[0])
    if len(xy) == 1:
        return path
    if len(xy) == 2:
        path.lineTo(*xy[1])
        return path

    n = len(xy)
    widths = [max(1e-9, xy[i + 1][0] - xy[i][0]) for i in range(n - 1)]
    slopes = [(xy[i + 1][1] - xy[i][1]) / widths[i] for i in range(n - 1)]
    tangents = [0.0] * n
    tangents[0] = slopes[0]
    tangents[-1] = slopes[-1]

    for i in range(1, n - 1):
        left, right = slopes[i - 1], slopes[i]
        if left == 0.0 or right == 0.0 or left * right <= 0.0:
            tangents[i] = 0.0
        else:
            w1 = 2.0 * widths[i] + widths[i - 1]
            w2 = widths[i] + 2.0 * widths[i - 1]
            tangents[i] = (w1 + w2) / (w1 / left + w2 / right)

    # Limit endpoint/interior tangents to the monotone region for each span.
    for i, slope in enumerate(slopes):
        if abs(slope) < 1e-12:
            tangents[i] = tangents[i + 1] = 0.0
            continue
        a = tangents[i] / slope
        b = tangents[i + 1] / slope
        if a < 0.0:
            tangents[i] = 0.0
            a = 0.0
        if b < 0.0:
            tangents[i + 1] = 0.0
            b = 0.0
        length = math.hypot(a, b)
        if length > 3.0:
            scale = 3.0 / length
            tangents[i] = scale * a * slope
            tangents[i + 1] = scale * b * slope

    for i in range(n - 1):
        x0, y0 = xy[i]
        x1, y1 = xy[i + 1]
        width = x1 - x0
        path.cubicTo(
            x0 + width / 3.0, y0 + tangents[i] * width / 3.0,
            x1 - width / 3.0, y1 - tangents[i + 1] * width / 3.0,
            x1, y1,
        )
    return path


# Kept for compatibility with local callers that imported the old helper.
_smooth_path = _monotone_path


def _step_path(xy: Sequence[tuple[float, float]]) -> QPainterPath:
    path = QPainterPath()
    if not xy:
        return path
    path.moveTo(*xy[0])
    for previous, current in zip(xy, xy[1:]):
        path.lineTo(current[0], previous[1])
        path.lineTo(*current)
    return path


def _nearest_index(values: Sequence[float], target: float) -> int:
    if not values:
        return -1
    index = bisect_left(values, target)
    if index <= 0:
        return 0
    if index >= len(values):
        return len(values) - 1
    before, after = values[index - 1], values[index]
    return index - 1 if target - before <= after - target else index


def _format_time(timestamp: float, span: float, exact: bool = False) -> str:
    if exact:
        pattern = "%d %b %H:%M:%S" if span > 86400 else "%H:%M:%S"
    else:
        pattern = "%d %b" if span > 2 * 86400 else "%H:%M"
    return time.strftime(pattern, time.localtime(timestamp))


def _new_layer(widget: QWidget) -> QPixmap:
    dpr = max(1.0, widget.devicePixelRatioF())
    width = max(1, int(math.ceil(widget.width() * dpr)))
    height = max(1, int(math.ceil(widget.height() * dpr)))
    layer = QPixmap(width, height)
    layer.setDevicePixelRatio(dpr)
    layer.fill(Qt.transparent)
    return layer


@dataclass(slots=True)
class _SeriesGeometry:
    source: Series
    points: tuple[tuple[float, float], ...]
    timestamps: tuple[float, ...]
    segments: tuple[tuple[tuple[float, float], ...], ...]
    paths: tuple[QPainterPath, ...]
    fill_paths: tuple[QPainterPath | None, ...]
    hover_tolerance: float


@dataclass(slots=True)
class _ChartGeometry:
    plot: QRectF
    t_lo: float
    t_hi: float
    v_lo: float
    v_hi: float
    series: tuple[_SeriesGeometry, ...]
    timeline: tuple[float, ...]
    peak: tuple[float, float, str] | None


class TimeSeriesChart(QWidget):
    """Cached interactive time-series chart.

    Existing callers can continue using :meth:`set_series` and
    :meth:`set_threshold`. Geometry and both static layers are only rebuilt
    when data, scale, theme-relevant inputs, DPR, or size changes.
    """

    _MARGINS = (42.0, 14.0, 10.0, 26.0)  # left, right, top, bottom

    def __init__(self, unit: str = "°", y_min: float | None = None,
                 y_max: float | None = None, parent=None):
        super().__init__(parent)
        self.unit = unit
        self.series: list[Series] = []
        self.threshold: tuple[float, str, str] | None = None
        self.y_min_hint = y_min
        self.y_max_hint = y_max
        self.show_peak_annotation = True

        self._series_signature: tuple = ()
        self._geometry: _ChartGeometry | None = None
        self._geometry_dirty = True
        self._axes_layer: QPixmap | None = None
        self._series_layer: QPixmap | None = None
        self._layers_dirty = True
        self._cache_dpr = 0.0
        self._cache_size = (-1, -1)

        self._hover_index: int | None = None
        self._pointer_x: float | None = None
        self._preferred_timestamp: float | None = None
        self._hover_payload_cache: dict[int, tuple] = {}
        self._base_accessibility = "Time-series chart. No samples yet."
        self._metrics: dict[str, int | float] = {
            "geometry_rebuilds": 0,
            "axes_layer_rebuilds": 0,
            "series_layer_rebuilds": 0,
            "hover_updates": 0,
            "focus_indicator_paints": 0,
            "paint_events": 0,
            "last_geometry_ms": 0.0,
            "last_layers_ms": 0.0,
            "last_paint_ms": 0.0,
        }

        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMinimumHeight(160)
        self.setAccessibleName("Telemetry history chart")
        self.setAccessibleDescription(self._base_accessibility)

    # -- public data API ---------------------------------------------
    def set_series(self, series: list[Series]) -> None:
        self._set_series(series, schedule=True)

    def _set_series(self, series: list[Series], schedule: bool) -> bool:
        signature = tuple(
            (item.color, bool(item.fill), bool(item.step), item.name,
             _normalise_points(item.points))
            for item in series
        )
        if signature == self._series_signature:
            return False
        self._preferred_timestamp = self.selected_timestamp
        self.series = list(series)
        self._series_signature = signature
        self._invalidate_geometry(schedule)
        return True

    def set_threshold(self, value: float | None, label: str = "",
                      color: str = theme.AMBER) -> None:
        number = _finite_number(value)
        new_threshold = ((number, label, color) if number is not None else None)
        if new_threshold == self.threshold:
            return
        self.threshold = new_threshold
        self._invalidate_geometry(schedule=True)

    def set_chart_data(self, series: list[Series], threshold=_UNSET,
                       threshold_label: str = "",
                       threshold_color: str = theme.AMBER) -> None:
        """Atomically update series and, optionally, the threshold.

        ``threshold`` may be a numeric value, ``None``, or a full
        ``(value, label, color)`` tuple. Omitting it preserves the current
        threshold. This avoids two layer invalidations in refresh code.
        """
        changed = self._set_series(series, schedule=False)
        if threshold is not _UNSET:
            if isinstance(threshold, tuple):
                if len(threshold) != 3:
                    raise ValueError("threshold tuple must be (value, label, color)")
                value, label, color = threshold
                number = _finite_number(value)
                new_threshold = ((number, str(label), str(color))
                                 if number is not None else None)
            else:
                number = _finite_number(threshold)
                new_threshold = ((number, threshold_label, threshold_color)
                                 if number is not None else None)
            if new_threshold != self.threshold:
                self.threshold = new_threshold
                self._invalidate_geometry(schedule=False)
                changed = True
        if changed:
            self.update()

    def set_peak_annotation(self, visible: bool) -> None:
        visible = bool(visible)
        if visible == self.show_peak_annotation:
            return
        self.show_peak_annotation = visible
        self._layers_dirty = True
        self.update()

    @property
    def selected_timestamp(self) -> float | None:
        geometry = self._geometry
        if (geometry is None or self._hover_index is None
                or not 0 <= self._hover_index < len(geometry.timeline)):
            return None
        return geometry.timeline[self._hover_index]

    def performance_metrics(self) -> dict[str, int | float]:
        """Cheap copy of rebuild/paint counters for deterministic tests."""
        metrics = dict(self._metrics)
        metrics["geometry_cached"] = int(not self._geometry_dirty)
        metrics["layers_cached"] = int(not self._layers_dirty)
        return metrics

    def reset_performance_metrics(self) -> None:
        for key in tuple(self._metrics):
            self._metrics[key] = 0.0 if key.startswith("last_") else 0

    # -- invalidation/cache ------------------------------------------
    def _invalidate_geometry(self, schedule: bool) -> None:
        self._geometry_dirty = True
        self._layers_dirty = True
        self._hover_payload_cache.clear()
        self._axes_layer = None
        self._series_layer = None
        if schedule:
            self.update()

    def _invalidate_size(self) -> None:
        self._geometry_dirty = True
        self._layers_dirty = True
        self._hover_payload_cache.clear()
        self._axes_layer = None
        self._series_layer = None

    def resizeEvent(self, event) -> None:
        self._invalidate_size()
        super().resizeEvent(event)

    def _plot_rect(self) -> QRectF:
        left, right, top, bottom = self._MARGINS
        return QRectF(
            left,
            top,
            max(1.0, self.width() - left - right),
            max(1.0, self.height() - top - bottom),
        )

    def _ensure_cache(self) -> None:
        dpr = max(1.0, self.devicePixelRatioF())
        size = (self.width(), self.height())
        if abs(dpr - self._cache_dpr) > 1e-3 or size != self._cache_size:
            self._cache_dpr = dpr
            self._cache_size = size
            self._invalidate_size()
        if self._geometry_dirty or self._geometry is None:
            self._rebuild_geometry()
        if self._layers_dirty or self._axes_layer is None or self._series_layer is None:
            self._rebuild_layers()

    def _ensure_geometry(self) -> None:
        dpr = max(1.0, self.devicePixelRatioF())
        size = (self.width(), self.height())
        if abs(dpr - self._cache_dpr) > 1e-3 or size != self._cache_size:
            self._cache_dpr = dpr
            self._cache_size = size
            self._invalidate_size()
        if self._geometry_dirty or self._geometry is None:
            self._rebuild_geometry()

    def _rebuild_geometry(self) -> None:  # noqa: C901
        started = time.perf_counter()
        plot = self._plot_rect()
        normalized = [
            (item, _normalise_points(item.points))
            for item in self.series
        ]
        points_all = [point for _, points in normalized for point in points]

        if points_all:
            t_lo = min(point[0] for point in points_all)
            t_hi = max(point[0] for point in points_all)
            if t_hi - t_lo < 1.0:
                t_hi = t_lo + 1.0
            raw_lo = min(point[1] for point in points_all)
            raw_hi = max(point[1] for point in points_all)
            if self.threshold is not None:
                raw_lo = min(raw_lo, self.threshold[0])
                raw_hi = max(raw_hi, self.threshold[0])
            padding = max(1.0, (raw_hi - raw_lo) * 0.15)
            v_lo = (float(self.y_min_hint) if self.y_min_hint is not None
                    else raw_lo - padding)
            v_hi = (float(self.y_max_hint) if self.y_max_hint is not None
                    else raw_hi + padding)
            if v_hi <= v_lo:
                v_hi = v_lo + 1.0
        else:
            now = time.time()
            t_lo, t_hi = now - 1.0, now
            v_lo = float(self.y_min_hint) if self.y_min_hint is not None else 0.0
            v_hi = float(self.y_max_hint) if self.y_max_hint is not None else 1.0
            if v_hi <= v_lo:
                v_hi = v_lo + 1.0

        def x_for(timestamp: float) -> float:
            return plot.left() + ((timestamp - t_lo) / (t_hi - t_lo)) * plot.width()

        def y_for(value: float) -> float:
            return plot.bottom() - ((value - v_lo) / (v_hi - v_lo)) * plot.height()

        geometries: list[_SeriesGeometry] = []
        timeline: tuple[float, ...] = ()
        peak: tuple[float, float, str] | None = None
        for item, points in normalized:
            timestamps = tuple(point[0] for point in points)
            positive_deltas = [
                current[0] - previous[0]
                for previous, current in zip(points, points[1:])
                if current[0] > previous[0]
            ]
            typical = median(positive_deltas) if positive_deltas else 0.0
            gap_limit = max(20.0, typical * 5.0) if typical else math.inf
            hover_tolerance = max(1.0, typical * 2.5) if typical else math.inf

            point_segments: list[list[tuple[float, float]]] = []
            for point in points:
                if (not point_segments
                        or point[0] - point_segments[-1][-1][0] > gap_limit):
                    point_segments.append([point])
                else:
                    point_segments[-1].append(point)

            xy_segments: list[tuple[tuple[float, float], ...]] = []
            paths: list[QPainterPath] = []
            fill_paths: list[QPainterPath | None] = []
            for segment in point_segments:
                xy = tuple((x_for(timestamp), y_for(value))
                           for timestamp, value in segment)
                xy_segments.append(xy)
                path = _step_path(xy) if item.step else _monotone_path(xy)
                paths.append(path)
                if item.fill and len(xy) >= 2:
                    fill = QPainterPath(path)
                    fill.lineTo(xy[-1][0], plot.bottom())
                    fill.lineTo(xy[0][0], plot.bottom())
                    fill.closeSubpath()
                    fill_paths.append(fill)
                else:
                    fill_paths.append(None)

            geometries.append(_SeriesGeometry(
                source=item,
                points=points,
                timestamps=timestamps,
                segments=tuple(xy_segments),
                paths=tuple(paths),
                fill_paths=tuple(fill_paths),
                hover_tolerance=hover_tolerance,
            ))
            if not timeline and timestamps:
                timeline = timestamps
                peak_point = max(points, key=lambda point: point[1])
                peak = (peak_point[0], peak_point[1], item.color)

        old_timestamp = self._preferred_timestamp
        if old_timestamp is None and self._hover_index is not None and self._geometry:
            old_timestamp = self.selected_timestamp
        self._geometry = _ChartGeometry(
            plot=plot,
            t_lo=t_lo,
            t_hi=t_hi,
            v_lo=v_lo,
            v_hi=v_hi,
            series=tuple(geometries),
            timeline=timeline,
            peak=peak,
        )
        self._hover_payload_cache.clear()
        self._geometry_dirty = False
        self._layers_dirty = True
        self._hover_index = None
        if timeline:
            if self._pointer_x is not None and plot.left() <= self._pointer_x <= plot.right():
                target = self._time_for_x(self._pointer_x)
                self._hover_index = _nearest_index(timeline, target)
            elif old_timestamp is not None:
                self._hover_index = _nearest_index(timeline, old_timestamp)
        self._preferred_timestamp = None
        self._update_accessibility()

        elapsed = (time.perf_counter() - started) * 1000.0
        self._metrics["geometry_rebuilds"] += 1
        self._metrics["last_geometry_ms"] = elapsed

    def _rebuild_layers(self) -> None:
        started = time.perf_counter()
        self._axes_layer = _new_layer(self)
        axes = QPainter(self._axes_layer)
        axes.setRenderHint(QPainter.Antialiasing)
        self._paint_axes(axes)
        axes.end()
        self._metrics["axes_layer_rebuilds"] += 1

        self._series_layer = _new_layer(self)
        series_painter = QPainter(self._series_layer)
        series_painter.setRenderHint(QPainter.Antialiasing)
        self._paint_series(series_painter)
        series_painter.end()
        self._metrics["series_layer_rebuilds"] += 1

        self._layers_dirty = False
        self._metrics["last_layers_ms"] = (time.perf_counter() - started) * 1000.0

    # -- cached static painting --------------------------------------
    def _paint_axes(self, painter: QPainter) -> None:
        geometry = self._geometry
        if geometry is None:
            return
        plot = geometry.plot
        if not any(item.points for item in geometry.series):
            painter.setPen(QPen(theme.qcolor(theme.FAINT)))
            painter.drawText(self.rect(), Qt.AlignCenter, "Collecting data…")
            return

        font = QFont("Segoe UI")
        font.setPointSizeF(7.3)
        painter.setFont(font)
        grid_pen = QPen(theme.qcolor(theme.BORDER, 110), 1, Qt.DotLine)
        for tick in _nice_ticks(geometry.v_lo, geometry.v_hi, 5):
            y = self._y_for(tick)
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(QPen(theme.qcolor(theme.FAINT)))
            painter.drawText(
                QRectF(0, y - 8, plot.left() - 8, 16),
                Qt.AlignRight | Qt.AlignVCenter,
                f"{tick:.0f}{self.unit}",
            )

        count = max(2, int(plot.width() // 130))
        span = geometry.t_hi - geometry.t_lo
        for index in range(count + 1):
            timestamp = geometry.t_lo + span * index / count
            alignment = (Qt.AlignLeft if index == 0 else
                         Qt.AlignRight if index == count else Qt.AlignHCenter)
            painter.setPen(QPen(theme.qcolor(theme.FAINT)))
            painter.drawText(
                QRectF(self._x_for(timestamp) - 42, plot.bottom() + 6, 84, 15),
                alignment | Qt.AlignVCenter,
                _format_time(timestamp, span),
            )

        if self.threshold is not None:
            value, label, color = self.threshold
            y = self._y_for(value)
            painter.save()
            painter.setClipRect(plot.adjusted(0, -1, 0, 1))
            painter.setPen(QPen(theme.qcolor(color, 180), 1, Qt.DashLine))
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.restore()
            if plot.top() <= y <= plot.bottom() and label:
                painter.setPen(QPen(theme.qcolor(color, 210)))
                painter.drawText(
                    QRectF(plot.right() - 150, max(plot.top(), y - 17), 148, 15),
                    Qt.AlignRight | Qt.AlignVCenter,
                    f"{label} {value:.0f}{self.unit}",
                )

    def _paint_series(self, painter: QPainter) -> None:
        geometry = self._geometry
        if geometry is None:
            return
        plot = geometry.plot
        painter.save()
        painter.setClipRect(plot.adjusted(-4, -4, 4, 4))
        for item in geometry.series:
            if not item.points:
                continue
            gradient = QLinearGradient(0, plot.top(), 0, plot.bottom())
            gradient.setColorAt(0.0, theme.qcolor(item.source.color, 70))
            gradient.setColorAt(1.0, theme.qcolor(item.source.color, 0))
            for segment, path, fill in zip(item.segments, item.paths, item.fill_paths):
                if fill is not None:
                    painter.fillPath(fill, gradient)
                if len(segment) == 1:
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(theme.qcolor(item.source.color))
                    painter.drawEllipse(QPointF(*segment[0]), 2.0, 2.0)
                    continue
                glow = QPen(theme.qcolor(item.source.color, 42), 5.0)
                glow.setCapStyle(Qt.RoundCap)
                glow.setJoinStyle(Qt.RoundJoin)
                painter.setPen(glow)
                painter.setBrush(Qt.NoBrush)
                painter.drawPath(path)
                core = QPen(theme.qcolor(item.source.color), 1.8)
                core.setCapStyle(Qt.RoundCap)
                core.setJoinStyle(Qt.RoundJoin)
                painter.setPen(core)
                painter.drawPath(path)
        painter.restore()

        if self.show_peak_annotation and geometry.peak is not None:
            self._paint_peak(painter, geometry.peak)

    def _paint_peak(self, painter: QPainter, peak: tuple[float, float, str]) -> None:
        geometry = self._geometry
        if geometry is None or geometry.plot.width() < 180:
            return
        timestamp, value, color = peak
        x, y = self._x_for(timestamp), self._y_for(value)
        painter.setPen(QPen(theme.qcolor(color, 90), 1))
        painter.setBrush(theme.qcolor(theme.CARD_3, 235))
        font = QFont("Segoe UI")
        font.setPointSizeF(7.2)
        font.setBold(True)
        painter.setFont(font)
        text = f"Peak {value:.0f}{self.unit} · {_format_time(timestamp, geometry.t_hi - geometry.t_lo, True)}"
        metrics = QFontMetricsF(font)
        width = metrics.horizontalAdvance(text) + 16
        box_x = min(max(geometry.plot.left(), x - width / 2),
                    geometry.plot.right() - width)
        box_y = y - 28 if y - 28 >= geometry.plot.top() else y + 9
        box = QRectF(box_x, box_y, width, 21)
        painter.drawRoundedRect(box, 6, 6)
        painter.setPen(QPen(theme.qcolor(theme.TEXT)))
        painter.drawText(box, Qt.AlignCenter, text)
        painter.setPen(QPen(theme.qcolor(color), 1.5))
        painter.setBrush(theme.qcolor(theme.CARD))
        painter.drawEllipse(QPointF(x, y), 3.2, 3.2)

    # -- coordinate/hover helpers -----------------------------------
    def _x_for(self, timestamp: float) -> float:
        geometry = self._geometry
        if geometry is None:
            return 0.0
        return geometry.plot.left() + ((timestamp - geometry.t_lo)
                                       / (geometry.t_hi - geometry.t_lo)
                                       * geometry.plot.width())

    def _y_for(self, value: float) -> float:
        geometry = self._geometry
        if geometry is None:
            return 0.0
        return geometry.plot.bottom() - ((value - geometry.v_lo)
                                         / (geometry.v_hi - geometry.v_lo)
                                         * geometry.plot.height())

    def _time_for_x(self, x: float) -> float:
        geometry = self._geometry
        if geometry is None:
            return 0.0
        ratio = _clamp01((x - geometry.plot.left()) / geometry.plot.width())
        return geometry.t_lo + ratio * (geometry.t_hi - geometry.t_lo)

    def _hover_payload(self, index: int | None = None):
        geometry = self._geometry
        index = self._hover_index if index is None else index
        if (geometry is None or index is None
                or not 0 <= index < len(geometry.timeline)):
            return None
        cached = self._hover_payload_cache.get(index)
        if cached is not None:
            return cached
        timestamp = geometry.timeline[index]
        x = self._x_for(timestamp)
        samples: list[tuple[str, str, float, float, str]] = []
        multi = len([item for item in geometry.series if item.points]) > 1
        for series_index, item in enumerate(geometry.series):
            if not item.timestamps:
                continue
            sample_index = _nearest_index(item.timestamps, timestamp)
            sample_t, sample_v = item.points[sample_index]
            if series_index and abs(sample_t - timestamp) > item.hover_tolerance:
                continue
            name = item.source.name or (f"Series {series_index + 1}" if multi else "Value")
            samples.append((name, f"{sample_v:.1f}{self.unit}",
                            sample_t, sample_v, item.source.color))

        font = QFont("Segoe UI")
        font.setPointSizeF(7.5)
        metrics = QFontMetricsF(font)
        stamp_text = _format_time(timestamp, geometry.t_hi - geometry.t_lo, True)
        widest = metrics.horizontalAdvance(stamp_text)
        for name, value_text, *_ in samples:
            widest = max(widest, metrics.horizontalAdvance(name) + 28
                         + metrics.horizontalAdvance(value_text))
        width = min(max(126.0, widest + 22.0), max(126.0, geometry.plot.width()))
        height = 23.0 + max(1, len(samples)) * 16.0
        box_x = x + 10.0
        if box_x + width > geometry.plot.right():
            box_x = x - width - 10.0
        box_x = min(max(geometry.plot.left(), box_x), geometry.plot.right() - width)
        box_y = geometry.plot.top() + 6.0
        box = QRectF(box_x, box_y, width, height)
        payload = timestamp, x, stamp_text, samples, font, box
        self._hover_payload_cache[index] = payload
        return payload

    def _hover_visual_rect(self, index: int | None) -> QRectF:
        payload = self._hover_payload(index)
        geometry = self._geometry
        if payload is None or geometry is None:
            return QRectF()
        _, x, _, samples, _, box = payload
        dirty = QRectF(x - 5, geometry.plot.top(), 10, geometry.plot.height())
        dirty = dirty.united(box.adjusted(-3, -3, 3, 3))
        for _, _, sample_t, sample_v, _ in samples:
            dirty = dirty.united(QRectF(self._x_for(sample_t) - 6,
                                        self._y_for(sample_v) - 6, 12, 12))
        return dirty

    def _set_hover_index(self, index: int | None) -> None:
        geometry = self._geometry
        if geometry is None or not geometry.timeline:
            index = None
        elif index is not None:
            index = max(0, min(len(geometry.timeline) - 1, index))
        if index == self._hover_index:
            return
        old_rect = self._hover_visual_rect(self._hover_index)
        self._hover_index = index
        new_rect = self._hover_visual_rect(self._hover_index)
        dirty = old_rect.united(new_rect).toAlignedRect().adjusted(-2, -2, 2, 2)
        self._metrics["hover_updates"] += 1
        self._update_accessibility()
        if dirty.isValid() and not dirty.isEmpty():
            self.update(dirty)
        else:
            self.update()

    def _update_accessibility(self) -> None:
        geometry = self._geometry
        if geometry is None or not any(item.points for item in geometry.series):
            self._base_accessibility = "Time-series chart. No samples yet."
            self.setAccessibleDescription(self._base_accessibility)
            return
        summaries: list[str] = []
        multi = len([item for item in geometry.series if item.points]) > 1
        for index, item in enumerate(geometry.series):
            if not item.points:
                continue
            values = [point[1] for point in item.points]
            name = item.source.name or (f"Series {index + 1}" if multi else "Series")
            latest_t, latest_v = item.points[-1]
            summaries.append(
                f"{name}: latest {latest_v:.1f}{self.unit} at "
                f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(latest_t))}; "
                f"minimum {min(values):.1f}{self.unit}; maximum {max(values):.1f}{self.unit}"
            )
        if self.threshold is not None:
            summaries.append(f"Threshold {self.threshold[1] or 'line'} "
                             f"{self.threshold[0]:.1f}{self.unit}")
        summaries.append("Use Left and Right arrows to inspect exact samples")
        self._base_accessibility = ". ".join(summaries) + "."

        selected = ""
        payload = self._hover_payload()
        if payload is not None:
            timestamp, _, _, samples, _, _ = payload
            values = ", ".join(f"{name} {value}" for name, value, *_ in samples)
            selected = (f" Selected {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(timestamp))}"
                        + (f": {values}." if values else "."))
        self.setAccessibleDescription(self._base_accessibility + selected)

    # -- events/interactive overlay ---------------------------------
    def mouseMoveEvent(self, event) -> None:
        self._pointer_x = event.position().x()
        self._ensure_geometry()
        geometry = self._geometry
        if (geometry is None or not geometry.timeline
                or not geometry.plot.left() <= self._pointer_x <= geometry.plot.right()):
            self._set_hover_index(None)
            return
        self._set_hover_index(_nearest_index(
            geometry.timeline, self._time_for_x(self._pointer_x)))

    def leaveEvent(self, event) -> None:
        self._pointer_x = None
        self._set_hover_index(None)
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def keyPressEvent(self, event) -> None:
        self._ensure_geometry()
        geometry = self._geometry
        if geometry is None or not geometry.timeline:
            super().keyPressEvent(event)
            return
        key = event.key()
        if key in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End):
            if key == Qt.Key_Home:
                index = 0
            elif key == Qt.Key_End:
                index = len(geometry.timeline) - 1
            elif self._hover_index is None:
                index = 0 if key == Qt.Key_Right else len(geometry.timeline) - 1
            else:
                index = self._hover_index + (1 if key == Qt.Key_Right else -1)
            self._pointer_x = None
            self._set_hover_index(index)
            event.accept()
            return
        if key == Qt.Key_Escape:
            self._pointer_x = None
            self._set_hover_index(None)
            event.accept()
            return
        super().keyPressEvent(event)

    def _paint_hover(self, painter: QPainter) -> None:
        payload = self._hover_payload()
        geometry = self._geometry
        if payload is None or geometry is None:
            return
        _, x, stamp_text, samples, font, box = payload
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(theme.qcolor(theme.FAINT, 145), 1, Qt.DashLine))
        painter.drawLine(QPointF(x, geometry.plot.top()),
                         QPointF(x, geometry.plot.bottom()))
        for _, _, sample_t, sample_v, color in samples:
            painter.setPen(QPen(theme.qcolor(color), 1.5))
            painter.setBrush(theme.qcolor(theme.CARD_3))
            painter.drawEllipse(QPointF(self._x_for(sample_t), self._y_for(sample_v)), 3.5, 3.5)

        painter.setPen(QPen(theme.qcolor(theme.BORDER_2)))
        painter.setBrush(theme.qcolor(theme.CARD_3, 245))
        painter.drawRoundedRect(box, 7, 7)
        painter.setFont(font)
        painter.setPen(QPen(theme.qcolor(theme.MUTED)))
        painter.drawText(QRectF(box.left() + 10, box.top() + 3,
                                box.width() - 20, 17),
                         Qt.AlignLeft | Qt.AlignVCenter, stamp_text)
        y = box.top() + 22
        for name, value_text, _, _, color in samples:
            painter.setPen(Qt.NoPen)
            painter.setBrush(theme.qcolor(color))
            painter.drawEllipse(QPointF(box.left() + 10, y + 7), 2.4, 2.4)
            painter.setPen(QPen(theme.qcolor(theme.TEXT)))
            painter.drawText(QRectF(box.left() + 18, y,
                                    box.width() - 70, 15),
                             Qt.AlignLeft | Qt.AlignVCenter, name)
            painter.setPen(QPen(theme.qcolor(theme.TEXT)))
            painter.drawText(QRectF(box.right() - 62, y, 52, 15),
                             Qt.AlignRight | Qt.AlignVCenter, value_text)
            y += 16

    def _paint_focus_indicator(self, painter: QPainter) -> None:
        """Paint keyboard focus independently of the hover/crosshair state."""
        if not self.hasFocus():
            return
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(theme.qcolor(theme.ACCENT_HI, 230), 2.0)
        pen.setJoinStyle(Qt.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1.5, 1.5, -1.5, -1.5),
                                8.0, 8.0)
        painter.restore()
        self._metrics["focus_indicator_paints"] += 1

    def paintEvent(self, event) -> None:
        started = time.perf_counter()
        self._ensure_cache()
        painter = QPainter(self)
        painter.setClipRegion(event.region())
        if self._axes_layer is not None:
            painter.drawPixmap(0, 0, self._axes_layer)
        if self._series_layer is not None:
            painter.drawPixmap(0, 0, self._series_layer)
        self._paint_hover(painter)
        self._paint_focus_indicator(painter)
        painter.end()
        self._metrics["paint_events"] += 1
        self._metrics["last_paint_ms"] = (time.perf_counter() - started) * 1000.0


class Sparkline(QWidget):
    """A cached, non-overshooting inline trend chart."""

    def __init__(self, color: str = theme.ACCENT, parent=None):
        super().__init__(parent)
        self.color = color
        self.values: list[float] = []
        self._signature: tuple[float, ...] = ()
        self._path = QPainterPath()
        self._fill_path = QPainterPath()
        self._geometry_dirty = True
        self._layer_dirty = True
        self._layer: QPixmap | None = None
        self._cache_size = (-1, -1)
        self._cache_dpr = 0.0
        self._metrics: dict[str, int | float] = {
            "geometry_rebuilds": 0,
            "layer_rebuilds": 0,
            "paint_events": 0,
            "last_geometry_ms": 0.0,
            "last_layer_ms": 0.0,
            "last_paint_ms": 0.0,
        }
        self.setMinimumSize(60, 24)
        self.setAccessibleName("Recent trend")
        self.setAccessibleDescription("Recent trend. No samples yet.")

    def set_values(self, values: list[float]) -> None:
        clean: list[float] = []
        for value in values:
            number = _finite_number(value)
            if number is not None:
                clean.append(number)
        signature = tuple(clean)
        if signature == self._signature:
            return
        self._signature = signature
        self.values = list(signature)
        self._geometry_dirty = True
        self._layer_dirty = True
        self._update_accessibility()
        self.update()

    def set_color(self, color: str) -> None:
        if color == self.color:
            return
        self.color = color
        self._layer_dirty = True
        self.update()

    def performance_metrics(self) -> dict[str, int | float]:
        result = dict(self._metrics)
        result["geometry_cached"] = int(not self._geometry_dirty)
        result["layer_cached"] = int(not self._layer_dirty)
        return result

    def reset_performance_metrics(self) -> None:
        for key in tuple(self._metrics):
            self._metrics[key] = 0.0 if key.startswith("last_") else 0

    def _update_accessibility(self) -> None:
        if not self.values:
            description = "Recent trend. No samples yet."
        else:
            description = (f"Recent trend with {len(self.values)} samples; "
                           f"latest {self.values[-1]:.1f}; "
                           f"minimum {min(self.values):.1f}; maximum {max(self.values):.1f}.")
        self.setAccessibleDescription(description)

    def resizeEvent(self, event) -> None:
        self._geometry_dirty = True
        self._layer_dirty = True
        self._layer = None
        super().resizeEvent(event)

    def _ensure_cache(self) -> None:
        dpr = max(1.0, self.devicePixelRatioF())
        size = (self.width(), self.height())
        if abs(dpr - self._cache_dpr) > 1e-3 or size != self._cache_size:
            self._cache_dpr, self._cache_size = dpr, size
            self._geometry_dirty = True
            self._layer_dirty = True
            self._layer = None
        if self._geometry_dirty:
            self._rebuild_geometry()
        if self._layer_dirty or self._layer is None:
            self._rebuild_layer()

    def _rebuild_geometry(self) -> None:
        started = time.perf_counter()
        self._path = QPainterPath()
        self._fill_path = QPainterPath()
        if self.values:
            width, height = max(2.0, self.width() - 2.0), max(2.0, self.height() - 3.0)
            lo, hi = min(self.values), max(self.values)
            if hi - lo < 0.5:
                center = (hi + lo) / 2.0
                lo, hi = center - 0.25, center + 0.25
            count = len(self.values)
            xy = tuple(
                (1.0 if count == 1 else 1.0 + index / (count - 1) * width,
                 1.0 + (1.0 - (value - lo) / (hi - lo)) * height)
                for index, value in enumerate(self.values)
            )
            self._path = _monotone_path(xy)
            if len(xy) >= 2:
                self._fill_path = QPainterPath(self._path)
                self._fill_path.lineTo(xy[-1][0], self.height())
                self._fill_path.lineTo(xy[0][0], self.height())
                self._fill_path.closeSubpath()
        self._geometry_dirty = False
        self._layer_dirty = True
        self._metrics["geometry_rebuilds"] += 1
        self._metrics["last_geometry_ms"] = (time.perf_counter() - started) * 1000.0

    def _rebuild_layer(self) -> None:
        started = time.perf_counter()
        self._layer = _new_layer(self)
        painter = QPainter(self._layer)
        painter.setRenderHint(QPainter.Antialiasing)
        if self.values:
            gradient = QLinearGradient(0, 0, 0, self.height())
            gradient.setColorAt(0.0, theme.qcolor(self.color, 76))
            gradient.setColorAt(1.0, theme.qcolor(self.color, 0))
            if not self._fill_path.isEmpty():
                painter.fillPath(self._fill_path, gradient)
            if len(self.values) == 1:
                painter.setPen(Qt.NoPen)
                painter.setBrush(theme.qcolor(self.color))
                painter.drawEllipse(QPointF(self.width() / 2, self.height() / 2), 2.0, 2.0)
            else:
                glow = QPen(theme.qcolor(self.color, 44), 3.4)
                glow.setCapStyle(Qt.RoundCap)
                painter.setPen(glow)
                painter.drawPath(self._path)
                core = QPen(theme.qcolor(self.color), 1.35)
                core.setCapStyle(Qt.RoundCap)
                painter.setPen(core)
                painter.drawPath(self._path)
                last = self._path.currentPosition()
                painter.setPen(Qt.NoPen)
                painter.setBrush(theme.qcolor(self.color))
                painter.drawEllipse(last, 1.8, 1.8)
        painter.end()
        self._layer_dirty = False
        self._metrics["layer_rebuilds"] += 1
        self._metrics["last_layer_ms"] = (time.perf_counter() - started) * 1000.0

    def paintEvent(self, event) -> None:
        started = time.perf_counter()
        self._ensure_cache()
        painter = QPainter(self)
        painter.setClipRegion(event.region())
        if self._layer is not None:
            painter.drawPixmap(0, 0, self._layer)
        painter.end()
        self._metrics["paint_events"] += 1
        self._metrics["last_paint_ms"] = (time.perf_counter() - started) * 1000.0


class _StaticGraphic(QWidget):
    """DPR-aware cached base for visuals that do no work while idle."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._layer: QPixmap | None = None
        self._dirty = True
        self._cache_size = (-1, -1)
        self._cache_dpr = 0.0
        self._layer_rebuilds = 0
        self._last_layer_ms = 0.0

    def _invalidate(self) -> None:
        self._dirty = True
        self._layer = None
        self.update()

    def resizeEvent(self, event) -> None:
        self._dirty = True
        self._layer = None
        super().resizeEvent(event)

    def performance_metrics(self) -> dict[str, int | float]:
        return {
            "layer_rebuilds": self._layer_rebuilds,
            "last_layer_ms": self._last_layer_ms,
            "layer_cached": int(not self._dirty),
        }

    def _paint_static(self, painter: QPainter, bounds: QRectF) -> None:
        raise NotImplementedError

    def _ensure_layer(self) -> None:
        dpr = max(1.0, self.devicePixelRatioF())
        size = (self.width(), self.height())
        if abs(dpr - self._cache_dpr) > 1e-3 or size != self._cache_size:
            self._cache_dpr, self._cache_size = dpr, size
            self._dirty = True
            self._layer = None
        if not self._dirty and self._layer is not None:
            return
        started = time.perf_counter()
        self._layer = _new_layer(self)
        painter = QPainter(self._layer)
        painter.setRenderHint(QPainter.Antialiasing)
        self._paint_static(painter, QRectF(self.rect()))
        painter.end()
        self._dirty = False
        self._layer_rebuilds += 1
        self._last_layer_ms = (time.perf_counter() - started) * 1000.0

    def paintEvent(self, event) -> None:
        self._ensure_layer()
        painter = QPainter(self)
        painter.setClipRegion(event.region())
        if self._layer is not None:
            painter.drawPixmap(0, 0, self._layer)
        painter.end()


class ThermalFlow(_StaticGraphic):
    """Connected Load → Heat → Cooling lanes with measured headroom."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.load_percent: float | None = None
        self.temperature_c: float | None = None
        self.cooling_percent: float | None = None
        self.threshold_c = 85.0
        self.setMinimumSize(270, 126)
        self.setAccessibleName("Thermal flow")
        self._update_accessibility()

    def set_values(self, load_percent: float | None,
                   temperature_c: float | None,
                   cooling_percent: float | None,
                   threshold_c: float = 85.0) -> None:
        load = _valid_percent(load_percent)
        cooling = _valid_percent(cooling_percent)
        try:
            temperature = float(temperature_c) if temperature_c is not None else None
            if temperature is not None and not math.isfinite(temperature):
                temperature = None
        except (TypeError, ValueError):
            temperature = None
        threshold = float(threshold_c)
        values = (load, temperature, cooling, threshold)
        current = (self.load_percent, self.temperature_c,
                   self.cooling_percent, self.threshold_c)
        if values == current:
            return
        self.load_percent, self.temperature_c, self.cooling_percent, self.threshold_c = values
        self._update_accessibility()
        self._invalidate()

    def set_metrics(self, load_percent: float | None,
                    temperature_c: float | None,
                    cooling_percent: float | None,
                    threshold_c: float = 85.0) -> None:
        self.set_values(load_percent, temperature_c, cooling_percent, threshold_c)

    def _update_accessibility(self) -> None:
        load = "unavailable" if self.load_percent is None else f"{self.load_percent:.0f} percent"
        heat = "unavailable" if self.temperature_c is None else f"{self.temperature_c:.1f} degrees Celsius"
        cooling = ("unavailable" if self.cooling_percent is None
                   else f"{self.cooling_percent:.0f} percent")
        if self.temperature_c is None:
            headroom = "Thermal headroom unavailable"
        else:
            delta = self.threshold_c - self.temperature_c
            headroom = (f"{delta:.1f} degrees of headroom" if delta >= 0
                        else f"{abs(delta):.1f} degrees above threshold")
        self.setAccessibleDescription(
            f"Load {load}; heat {heat}; cooling effort {cooling}. {headroom}.")

    def _paint_static(self, painter: QPainter, bounds: QRectF) -> None:
        width, height = bounds.width(), bounds.height()
        radius = max(19.0, min(28.0, height * 0.20, (width - 76.0) / 8.0))
        center_y = max(radius + 27.0, height * 0.46)
        x_positions = (22.0 + radius, width / 2.0, width - 22.0 - radius)
        colors = (theme.ACCENT, temperature_color(self.temperature_c), theme.CYAN)
        labels = ("LOAD", "HEAT", "COOLING")
        values = (
            "—" if self.load_percent is None else f"{self.load_percent:.0f}%",
            "—" if self.temperature_c is None else f"{self.temperature_c:.0f}°",
            "—" if self.cooling_percent is None else f"{self.cooling_percent:.0f}%",
        )

        for left, right, start_color, end_color in (
                (x_positions[0] + radius, x_positions[1] - radius, colors[0], colors[1]),
                (x_positions[1] + radius, x_positions[2] - radius, colors[1], colors[2])):
            painter.setPen(QPen(theme.qcolor(theme.BORDER_2), 6, Qt.SolidLine, Qt.RoundCap))
            painter.drawLine(QPointF(left, center_y), QPointF(right, center_y))
            gradient = QLinearGradient(left, center_y, right, center_y)
            gradient.setColorAt(0.0, theme.qcolor(start_color, 190))
            gradient.setColorAt(1.0, theme.qcolor(end_color, 190))
            pen = QPen(gradient, 2.2)
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(left, center_y), QPointF(right, center_y))

        label_font = QFont("Segoe UI")
        label_font.setPointSizeF(6.8)
        label_font.setBold(True)
        value_font = QFont("Segoe UI Variable Display")
        value_font.setPointSizeF(max(9.0, min(13.0, radius * 0.43)))
        value_font.setBold(True)
        for x, color, title, value in zip(x_positions, colors, labels, values):
            painter.setFont(label_font)
            painter.setPen(QPen(theme.qcolor(theme.FAINT)))
            painter.drawText(QRectF(x - radius - 12, center_y - radius - 22,
                                    radius * 2 + 24, 15),
                             Qt.AlignCenter, title)
            glow = QRadialGradient(QPointF(x, center_y), radius * 1.25)
            glow.setColorAt(0.0, theme.qcolor(color, 52))
            glow.setColorAt(1.0, theme.qcolor(color, 0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(glow)
            painter.drawEllipse(QPointF(x, center_y), radius * 1.24, radius * 1.24)
            painter.setPen(QPen(theme.qcolor(color, 180), 1.2))
            painter.setBrush(theme.qcolor(theme.CARD_3, 230))
            painter.drawEllipse(QPointF(x, center_y), radius, radius)
            painter.setFont(value_font)
            painter.setPen(QPen(theme.qcolor(theme.TEXT)))
            painter.drawText(QRectF(x - radius, center_y - radius,
                                    radius * 2, radius * 2),
                             Qt.AlignCenter, value)

        # A measured headroom lane, centered beneath Heat.
        lane_width = min(146.0, max(88.0, width * 0.30))
        lane = QRectF(x_positions[1] - lane_width / 2,
                      min(height - 27.0, center_y + radius + 15.0),
                      lane_width, 4.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(theme.qcolor(theme.BORDER_2))
        painter.drawRoundedRect(lane, 2, 2)
        if self.temperature_c is not None:
            headroom = self.threshold_c - self.temperature_c
            fraction = _clamp01(max(0.0, headroom) / 40.0)
            fill = QRectF(lane.left(), lane.top(), lane.width() * fraction, lane.height())
            painter.setBrush(theme.qcolor(temperature_color(self.temperature_c)))
            painter.drawRoundedRect(fill, 2, 2)
            headroom_text = (f"{headroom:.0f}° headroom" if headroom >= 0
                             else f"{abs(headroom):.0f}° over threshold")
        else:
            headroom_text = "Headroom unavailable"
        painter.setFont(label_font)
        painter.setPen(QPen(theme.qcolor(theme.MUTED)))
        painter.drawText(QRectF(lane.left() - 30, lane.bottom() + 3,
                                lane.width() + 60, 15),
                         Qt.AlignCenter, headroom_text)


class PerformanceRadar(_StaticGraphic):
    """Five measured pressure dimensions; deliberately no composite score."""

    _ORDER = ("cpu", "gpu", "memory", "thermal", "storage")
    _LABELS = {
        "cpu": "CPU",
        "gpu": "GPU",
        "memory": "MEMORY",
        "thermal": "THERMAL",
        "storage": "STORAGE",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.values: dict[str, float | None] = {name: None for name in self._ORDER}
        self.setMinimumSize(250, 210)
        self.setAccessibleName("Performance pressure radar")
        self._update_accessibility()

    def set_values(self, cpu: float | None = None, gpu: float | None = None,
                   memory: float | None = None, thermal: float | None = None,
                   storage: float | None = None) -> None:
        values = {
            "cpu": _valid_percent(cpu),
            "gpu": _valid_percent(gpu),
            "memory": _valid_percent(memory),
            "thermal": _valid_percent(thermal),
            "storage": _valid_percent(storage),
        }
        if values == self.values:
            return
        self.values = values
        self._update_accessibility()
        self._invalidate()

    def set_metrics(self, metrics: Mapping[str, float | None] | None = None,
                    **values: float | None) -> None:
        merged = dict(metrics or {})
        merged.update(values)
        self.set_values(**{key: merged.get(key) for key in self._ORDER})

    def _update_accessibility(self) -> None:
        readings = []
        for name in self._ORDER:
            value = self.values[name]
            readings.append(f"{self._LABELS[name]} "
                            + ("unavailable" if value is None else f"{value:.0f} percent"))
        self.setAccessibleDescription(
            "; ".join(readings) + ". No combined performance score is calculated.")

    @staticmethod
    def _point(center: QPointF, radius: float, angle: float) -> QPointF:
        return QPointF(center.x() + math.cos(angle) * radius,
                       center.y() + math.sin(angle) * radius)

    def _paint_static(self, painter: QPainter, bounds: QRectF) -> None:
        width, height = bounds.width(), bounds.height()
        center = QPointF(width / 2.0, height / 2.0 + 5.0)
        radius = max(34.0, min(width * 0.265, height * 0.31))
        angles = tuple(-math.pi / 2 + index * math.tau / 5
                       for index in range(5))

        for fraction in (0.25, 0.50, 0.75, 1.0):
            polygon = QPolygonF([self._point(center, radius * fraction, angle)
                                 for angle in angles])
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(theme.qcolor(theme.BORDER, 150), 1,
                                Qt.DotLine if fraction < 1.0 else Qt.SolidLine))
            painter.drawPolygon(polygon)
        painter.setPen(QPen(theme.qcolor(theme.BORDER, 130), 1))
        for angle in angles:
            painter.drawLine(center, self._point(center, radius, angle))

        available = [self.values[name] for name in self._ORDER]
        if all(value is not None for value in available):
            data_points = [
                self._point(center, radius * float(value) / 100.0, angle)
                for value, angle in zip(available, angles)
            ]
            polygon = QPolygonF(data_points)
            painter.setPen(QPen(theme.qcolor(theme.ACCENT_HI), 1.7))
            painter.setBrush(theme.qcolor(theme.ACCENT, 38))
            painter.drawPolygon(polygon)
        else:
            # Missing dimensions remain missing; never substitute a false zero.
            painter.setPen(QPen(theme.qcolor(theme.ACCENT, 110), 1.2))
            for value, angle in zip(available, angles):
                if value is not None:
                    painter.drawLine(center,
                                     self._point(center, radius * value / 100.0, angle))

        label_font = QFont("Segoe UI")
        label_font.setPointSizeF(6.8)
        label_font.setBold(True)
        painter.setFont(label_font)
        for name, value, angle in zip(self._ORDER, available, angles):
            if value is not None:
                point = self._point(center, radius * value / 100.0, angle)
                color = pressure_color(value)
                painter.setPen(QPen(theme.qcolor(color), 1.2))
                painter.setBrush(theme.qcolor(theme.CARD_3))
                painter.drawEllipse(point, 3.3, 3.3)
            label_point = self._point(center, radius + 27.0, angle)
            text = self._LABELS[name] + ("  —" if value is None else f"  {value:.0f}%")
            painter.setPen(QPen(theme.qcolor(theme.MUTED if value is None else theme.TEXT)))
            painter.drawText(QRectF(label_point.x() - 48, label_point.y() - 9,
                                    96, 18), Qt.AlignCenter, text)


class BatteryGauge(_StaticGraphic):
    """Truthful battery percent/state gauge with no inferred charging state."""

    _STATE_LABELS = {
        "charging": "Charging",
        "discharging": "On battery",
        "connected": "Connected · direction unknown",
        "connected_idle": "Connected · idle",
        "full": "Fully charged",
        "unknown": "State unavailable",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.percent: float | None = None
        self.state = "unknown"
        self.detail = ""
        self.setMinimumSize(220, 126)
        self.setAccessibleName("Battery status")
        self._update_accessibility()

    @staticmethod
    def _normalise_state(state: str | None) -> str:
        if state is None:
            return "unknown"
        normalized = str(state).strip().lower().replace("-", "_").replace(" ", "_")
        aliases = {
            "connected_idle": "connected_idle",
            "plugged_idle": "connected_idle",
            "on_battery": "discharging",
            "charged": "full",
        }
        normalized = aliases.get(normalized, normalized)
        return normalized if normalized in BatteryGauge._STATE_LABELS else "unknown"

    def set_status(self, percent: float | None, state: str = "unknown",
                   detail: str = "") -> None:
        values = (_valid_percent(percent), self._normalise_state(state), str(detail or ""))
        if values == (self.percent, self.state, self.detail):
            return
        self.percent, self.state, self.detail = values
        self._update_accessibility()
        self._invalidate()

    def set_value(self, percent: float | None, state: str | None = None) -> None:
        self.set_status(percent, self.state if state is None else state, self.detail)

    def set_values(self, percent: float | None, state: str = "unknown",
                   detail: str = "") -> None:
        self.set_status(percent, state, detail)

    def _update_accessibility(self) -> None:
        percent = "Percentage unavailable" if self.percent is None else f"{self.percent:.0f} percent"
        state = self._STATE_LABELS[self.state]
        detail = f" {self.detail}." if self.detail else ""
        self.setAccessibleDescription(f"{percent}. {state}.{detail}")

    def _fill_color(self) -> str:
        if self.state in ("charging", "full"):
            return theme.GREEN
        if self.state == "connected":
            return theme.BLUE
        if self.state == "connected_idle":
            return theme.ACCENT_HI
        if self.state == "discharging":
            if self.percent is not None and self.percent <= 15:
                return theme.RED
            if self.percent is not None and self.percent <= 30:
                return theme.AMBER
            return theme.CYAN
        return theme.FAINT

    def _paint_static(self, painter: QPainter, bounds: QRectF) -> None:
        width, height = bounds.width(), bounds.height()
        body_width = min(width * 0.66, 220.0)
        body_height = min(max(48.0, height * 0.42), 70.0)
        body = QRectF((width - body_width) / 2 - 4,
                      max(13.0, height * 0.13), body_width, body_height)
        terminal = QRectF(body.right() + 4, body.center().y() - body_height * 0.17,
                          7, body_height * 0.34)
        painter.setPen(QPen(theme.qcolor(theme.BORDER_2), 2))
        painter.setBrush(theme.qcolor(theme.CARD_3, 210))
        painter.drawRoundedRect(body, 10, 10)
        painter.setPen(Qt.NoPen)
        painter.setBrush(theme.qcolor(theme.BORDER_2))
        painter.drawRoundedRect(terminal, 3, 3)

        inner = body.adjusted(5, 5, -5, -5)
        if self.percent is not None and self.percent > 0:
            clip = QPainterPath()
            clip.addRoundedRect(inner, 6, 6)
            fill = QRectF(inner.left(), inner.top(),
                          inner.width() * self.percent / 100.0, inner.height())
            gradient = QLinearGradient(fill.left(), fill.top(), fill.right(), fill.bottom())
            color = self._fill_color()
            gradient.setColorAt(0.0, theme.qcolor(color, 210))
            gradient.setColorAt(1.0, theme.qcolor(color, 125))
            painter.save()
            painter.setClipPath(clip)
            painter.fillRect(fill, gradient)
            painter.restore()

        value_font = QFont("Segoe UI Variable Display")
        value_font.setPointSizeF(max(12.0, min(18.0, body_height * 0.28)))
        value_font.setBold(True)
        painter.setFont(value_font)
        painter.setPen(QPen(theme.qcolor(theme.TEXT)))
        painter.drawText(body, Qt.AlignCenter,
                         "—" if self.percent is None else f"{self.percent:.0f}%")

        label_font = QFont("Segoe UI")
        label_font.setPointSizeF(8.0)
        label_font.setBold(True)
        painter.setFont(label_font)
        painter.setPen(QPen(theme.qcolor(self._fill_color())))
        state_y = body.bottom() + 8
        painter.drawText(QRectF(8, state_y, width - 16, 17),
                         Qt.AlignCenter, self._STATE_LABELS[self.state])
        if self.detail:
            detail_font = QFont("Segoe UI")
            detail_font.setPointSizeF(7.2)
            painter.setFont(detail_font)
            painter.setPen(QPen(theme.qcolor(theme.MUTED)))
            painter.drawText(QRectF(8, state_y + 18, width - 16,
                                    max(15.0, height - state_y - 18)),
                             Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap,
                             self.detail)
