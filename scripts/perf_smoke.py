"""Small deterministic GUI-thread budget check for cached chart hover."""

from __future__ import annotations

import math
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QPoint
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from winfan.ui import theme
from winfan.ui.charts import Series, TimeSeriesChart


def percentile(samples: list[float], value: float) -> float:
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, round((len(ordered) - 1) * value)))
    return ordered[index]


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyleSheet(theme.GLOBAL_QSS)
    now = time.time()
    points = 500
    timeline = [now - (points - index) * 2 for index in range(points)]
    chart = TimeSeriesChart(unit="°", y_min=35, y_max=105)
    chart.resize(1040, 310)
    chart.show()
    chart.set_chart_data([
        Series([(ts, 64 + math.sin(i / 17) * 8) for i, ts in enumerate(timeline)],
               theme.ACCENT, name="CPU"),
        Series([(ts, 56 + math.sin(i / 23) * 7) for i, ts in enumerate(timeline)],
               theme.CYAN, fill=False, name="GPU"),
        Series([(ts, 48 + math.sin(i / 11) * 9) for i, ts in enumerate(timeline)],
               theme.AMBER, fill=False, name="Load context"),
    ], threshold=85, threshold_label="Smart")
    app.processEvents()
    chart.grab()  # force one full cache build
    app.processEvents()

    before = chart.performance_metrics()
    frame_ms: list[float] = []
    for index in range(360):
        x = 44 + (index % 180) / 179 * (chart.width() - 62)
        started = time.perf_counter()
        QTest.mouseMove(chart, QPoint(int(x), 150))
        app.processEvents()
        frame_ms.append((time.perf_counter() - started) * 1000)
    after = chart.performance_metrics()

    screen = chart.screen()
    refresh = screen.refreshRate() if screen is not None else 0.0
    p95 = percentile(frame_ms, 0.95)
    p99 = percentile(frame_ms, 0.99)
    median = statistics.median(frame_ms)
    print(f"display_refresh_hz={refresh:.3f}")
    print(f"hover_ms_median={median:.3f}")
    print(f"hover_ms_p95={p95:.3f}")
    print(f"hover_ms_p99={p99:.3f}")
    print(f"geometry_rebuilds={after['geometry_rebuilds']}")
    print(f"static_layer_rebuilds={after['series_layer_rebuilds']}")

    geometry_stable = after["geometry_rebuilds"] == before["geometry_rebuilds"]
    layers_stable = after["series_layer_rebuilds"] == before["series_layer_rebuilds"]
    # A 144 Hz refresh interval is 6.94 ms. Keep p95 hover dispatch below it.
    return 0 if geometry_stable and layers_stable and p95 <= 6.94 else 1


if __name__ == "__main__":
    raise SystemExit(main())

