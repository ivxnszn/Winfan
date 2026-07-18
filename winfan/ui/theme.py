"""WinFan design tokens and Windows accessibility preferences.

The palette intentionally keeps status colors quiet, while every text token
used for meaningful copy meets a readable contrast on the graphite surfaces.
"""

from __future__ import annotations

import ctypes

from PySide6.QtGui import QColor

# ---------------------------------------------------------------- palette
BG        = "#090a10"   # window background
SIDEBAR   = "#0c0d14"   # sidebar background
TOPBAR    = "#08080c"
CARD      = "#13151e"   # card surface
CARD_2    = "#191c27"   # raised / hovered surface
CARD_3    = "#222635"
BORDER    = "#323647"
BORDER_2  = "#454b61"

TEXT      = "#f5f6fb"
MUTED     = "#a7acbd"
FAINT     = "#7f8599"

ACCENT    = "#7c6df2"   # indigo — primary accent / CPU line
ACCENT_2  = "#5b4bd6"   # deep indigo — gradient partner
ACCENT_HI = "#a598fa"
CYAN      = "#56c8f5"   # fan / RPM line
BLUE      = "#5aa7ff"
GREEN     = "#3ecf8e"
AMBER     = "#e8a33d"
RED       = "#f06a62"
CORAL     = "#ff806f"

FONT      = "Segoe UI Variable Display, Segoe UI, sans-serif"
MONO      = "Cascadia Code, Consolas, monospace"

# ------------------------------------------------- Segoe Fluent Icons
# Native Windows 11 icon font (verified present at runtime; MDL2-compatible
# codepoints, so Windows 10 falls back cleanly to Segoe MDL2 Assets).
ICON_FONT = "Segoe Fluent Icons"

ICONS = {
    "overview":  "",  # ViewDashboard
    "insights":  "",  # Lightbulb
    "sensors":   "",  # Diagnostic
    "system":    "",  # PC1
    "performance": "",  # Game
    "settings":  "",
    "moon":      "",  # QuietHours — Auto mode
    "lightning": "",  # LightningBolt — Smart mode
    "speed":     "",  # SpeedHigh — Max mode
    "equalizer": "",  # Equalizer — Manual mode
    "lock":      "",
    "check":     "",
    "checkcircle": "",
    "search":    "",
    "warning":   "",
    "flame":     "",  # CaloriesAdd base flame
    "fan":       "",  # Sync — rotation
    "trend":     "",  # Market — trending chart
    "history":   "",
    "clock":     "",
    "shield":    "",
    "info":      "",
    "chip":      "",  # IoT chip
    "memory":    "",
    "hdd":       "",
    "battery":   "",
    "power":     "",
    "chart":     "",  # AreaChart
    "gauge":     "",  # Speedometer
    "grid":      "",
    "bullseye":  "",
    "arrow_up":  "",
    "health":    "",
    "globe":     "",
    "network":   "",
    "disk":      "",
    "temperature": "",
    "rocket":    "",
    "chevron_right": "",
    "chevron_left": "",
    "close":     "",
    "restore":   "",
}


def qcolor(hex_: str, alpha: int = 255) -> QColor:
    c = QColor(hex_)
    c.setAlpha(alpha)
    return c


def temp_badge(celsius: float) -> tuple[str, str]:
    """Label + color for a CPU temperature, like MacFan's Warm/Elevated chips."""
    if celsius >= 90:
        return "Critical", RED
    if celsius >= 80:
        return "Elevated", AMBER
    if celsius >= 65:
        return "Warm", ACCENT_HI
    if celsius > 0:
        return "Nominal", GREEN
    return "—", FAINT


def thermal_color(celsius: float) -> str:
    """Continuous-state token used by charts and thermal-flow widgets."""
    if celsius >= 90:
        return RED
    if celsius >= 80:
        return AMBER
    if celsius >= 65:
        return ACCENT_HI
    if celsius > 0:
        return CYAN
    return FAINT


def motion_allowed() -> bool:
    """Follow Windows' client-area animation preference.

    The fallback is deliberately conservative on unsupported platforms: short
    transitions are allowed, but no WinFan animation is continuous.
    """
    try:
        enabled = ctypes.c_int(1)
        # SPI_GETCLIENTAREAANIMATION
        ok = ctypes.windll.user32.SystemParametersInfoW(
            0x1042, 0, ctypes.byref(enabled), 0)
        return bool(ok and enabled.value)
    except Exception:
        return True


GLOBAL_QSS = f"""
* {{
    font-family: {FONT};
}}
QMainWindow, QWidget#Root {{
    background: {BG};
}}
QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 10px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {BORDER_2};
    border-radius: 4px;
    min-height: 30px;
}}
QScrollBar::handle:vertical:hover {{
    background: {FAINT};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
    height: 0;
}}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
}}
QToolTip {{
    background: {CARD_3};
    color: {TEXT};
    border: 1px solid {BORDER_2};
    padding: 6px 8px;
    border-radius: 6px;
}}
QPushButton:focus, QLineEdit:focus, QSlider:focus {{
    border: 2px solid {ACCENT_HI};
}}
QPushButton:disabled {{
    color: {FAINT};
}}
QLineEdit {{
    background: {CARD};
    border: 1px solid {BORDER};
    border-radius: 8px;
    padding: 7px 12px;
    color: {TEXT};
    selection-background-color: {ACCENT};
}}
QLineEdit:focus {{
    border-color: {ACCENT};
}}
QMenu {{
    background: {CARD_2};
    border: 1px solid {BORDER_2};
    border-radius: 10px;
    padding: 6px;
    color: {TEXT};
}}
QMenu::item {{
    padding: 7px 24px 7px 12px;
    border-radius: 6px;
}}
QMenu::item:selected {{
    background: {CARD_3};
}}
QMenu::separator {{
    height: 1px;
    background: {BORDER};
    margin: 5px 8px;
}}
QSlider::groove:horizontal {{
    height: 4px;
    background: {BORDER_2};
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    background: {ACCENT_HI};
    border: 1px solid {TEXT};
}}
QSlider::sub-page:horizontal {{
    background: {ACCENT};
    border-radius: 2px;
}}
"""
