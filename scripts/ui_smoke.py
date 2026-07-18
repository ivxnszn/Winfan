"""Deterministic visual smoke: capture every page at desktop and compact sizes."""

from __future__ import annotations

import math
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else (ROOT / "ui-smoke")
OUT.mkdir(parents=True, exist_ok=True)
RUNTIME = OUT / "runtime"
RUNTIME.mkdir(parents=True, exist_ok=True)
os.environ["LOCALAPPDATA"] = str(RUNTIME)

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from winfan.core.telemetry import Telemetry
from winfan.ui import theme
from winfan.ui.main_window import MainWindow


def seed_history() -> None:
    """One hour of repeatable samples makes chart QA useful immediately."""
    telemetry = Telemetry()
    now = time.time()
    for index in range(181):
        ts = now - (180 - index) * 20
        wave = math.sin(index / 12) * 5.5 + math.sin(index / 31) * 3.5
        spike = max(0.0, 14.0 - abs(index - 126) * 1.25)
        temp = 61.0 + wave + spike
        cpu = 36.0 + math.sin(index / 9) * 22 + spike * 2.2
        gpu = 48.0 + math.sin(index / 15) * 16 + spike * 1.3
        fan = 1450.0 + max(0.0, temp - 52) * 74
        values = {
            "cpu_temp": temp,
            "gpu_temp": 54 + math.sin(index / 17) * 6 + spike * 0.45,
            "fan_rpm:demo/fan/0": fan,
            "metric:cpu_load_percent": max(0.0, min(100.0, cpu)),
            "metric:gpu_load_percent": max(0.0, min(100.0, gpu)),
            "metric:memory_percent": 43 + math.sin(index / 27) * 4,
            "metric:network_recv_bps": 2_000_000 + max(0.0, math.sin(index / 8)) * 8_000_000,
            "metric:network_sent_bps": 350_000 + max(0.0, math.cos(index / 11)) * 1_800_000,
            "metric:disk_read_bps": max(0.0, math.sin(index / 6)) * 55_000_000,
            "metric:disk_write_bps": max(0.0, math.cos(index / 13)) * 18_000_000,
        }
        telemetry.record(ts, values)
    telemetry.close()


def main() -> int:
    seed_history()
    app = QApplication(sys.argv)
    app.setApplicationName("WinFan Visual QA")
    app.setStyleSheet(theme.GLOBAL_QSS)
    window = MainWindow()
    window.resize(1360, 860)
    window.show()

    page_keys = list(window.page_keys)
    state = {"index": 0, "compact_index": 0}

    def step_compact() -> None:
        index = state["compact_index"]
        if index >= len(page_keys):
            window.quit_app()
            return
        key = page_keys[index]
        window.show_page(key)
        window.slow_refresh()

        def grab_compact() -> None:
            window.grab().save(str(OUT / f"winfan_{key}_compact.png"))
            state["compact_index"] += 1
            QTimer.singleShot(250, step_compact)

        QTimer.singleShot(650, grab_compact)

    def begin_compact() -> None:
        window.resize(960, 640)
        QTimer.singleShot(400, step_compact)

    def step() -> None:
        index = state["index"]
        if index >= len(page_keys):
            begin_compact()
            return
        key = page_keys[index]
        window.show_page(key)
        window.slow_refresh()

        def grab() -> None:
            window.grab().save(str(OUT / f"winfan_{key}.png"))
            state["index"] += 1
            QTimer.singleShot(250, step)

        QTimer.singleShot(650, grab)

    QTimer.singleShot(2200, step)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
