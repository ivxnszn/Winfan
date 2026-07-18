"""Reusable building blocks: cards, badges, nav buttons, mode buttons,
fan-bank rows, ring gauges — the WinFan design system components.

Icons use Segoe Fluent Icons (native Windows 11 icon font; codepoints are
MDL2-compatible so Windows 10 renders them from Segoe MDL2 Assets).
"""

from __future__ import annotations

import math

from PySide6.QtCore import QEasingCurve, Qt, QRectF, Signal, QVariantAnimation
from PySide6.QtGui import (QColor, QConicalGradient, QFont, QIcon, QPainter,
                           QPen, QPixmap)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QProgressBar,
                               QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from . import theme


def fluent(name: str) -> str:
    return theme.ICONS.get(name, theme.ICONS["info"])


def fluent_qicon(name: str, color: str = theme.MUTED, px: int = 40) -> QIcon:
    """Render a Fluent glyph into a QIcon (for line-edit actions, trays…)."""
    pix = QPixmap(px, px)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.Antialiasing)
    f = QFont(theme.ICON_FONT)
    f.setPixelSize(int(px * 0.62))
    p.setFont(f)
    p.setPen(QColor(color))
    p.drawText(pix.rect(), Qt.AlignCenter, fluent(name))
    p.end()
    return QIcon(pix)


class FluentIcon(QLabel):
    """A single Segoe Fluent Icons glyph."""

    def __init__(self, name: str, size: float = 10.0,
                 color: str = theme.MUTED, parent=None):
        super().__init__(fluent(name), parent)
        self._size = size
        self._color: str | None = None
        self.set_color(color)

    def set_color(self, color: str) -> None:
        if color == self._color:
            return
        self._color = color
        self.setStyleSheet(
            f"font-family: '{theme.ICON_FONT}'; font-size: {self._size}pt;"
            f" color: {color}; background: transparent; border: none;")

    def set_glyph(self, name: str) -> None:
        self.setText(fluent(name))


class Card(QFrame):
    def __init__(self, parent=None, hover: bool = False):
        super().__init__(parent)
        self.setObjectName("Card")
        extra = (f"QFrame#Card:hover {{ background: {theme.CARD_2};"
                 f" border-color: {theme.BORDER_2}; }}" if hover else "")
        self.setStyleSheet(
            f"QFrame#Card {{"
            f" background: qlineargradient(x1:0, y1:0, x2:0, y2:1,"
            f"   stop:0 #15151f, stop:1 {theme.CARD});"
            f" border: 1px solid {theme.BORDER}; border-radius: 16px; }} {extra}")


class AnimatedNumberLabel(QLabel):
    """A stable-width telemetry label with one short, interruptible tween."""

    def __init__(self, value: float | None = None, suffix: str = "",
                 decimals: int = 0, size: float = 16,
                 color: str = theme.TEXT, parent=None):
        super().__init__(parent)
        self._value: float | None = None
        self._suffix = suffix
        self._decimals = decimals
        self._animation = QVariantAnimation(self)
        self._animation.setDuration(170 if theme.motion_allowed() else 0)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self._animation.valueChanged.connect(self._render)
        self.setStyleSheet(
            f"color: {color}; font-size: {size}pt; font-weight: 700;"
            " background: transparent; border: none;")
        font = self.font()
        font.setStyleHint(QFont.Monospace)
        font.setFixedPitch(True)
        self.setFont(font)
        self.setAccessibleName("Live value")
        self.set_value(value, animate=False)

    def _text_for(self, value: float | None) -> str:
        if value is None:
            return "—"
        return f"{value:,.{self._decimals}f}{self._suffix}"

    def _render(self, value) -> None:
        numeric = float(value)
        self.setText(self._text_for(numeric))
        self.setAccessibleDescription(self.text())

    def set_value(self, value: float | None, animate: bool = True) -> None:
        if value is None:
            self._animation.stop()
            self._value = None
            self.setText("—")
            self.setAccessibleDescription("Unavailable")
            return
        target = float(value)
        if self._value is None or not animate or not self.isVisible() \
                or not theme.motion_allowed():
            self._animation.stop()
            self._value = target
            self._render(target)
            return
        if abs(target - self._value) < 10 ** (-self._decimals) * 0.5:
            return
        self._animation.stop()
        self._animation.setStartValue(self._value)
        self._animation.setEndValue(target)
        self._value = target
        self._animation.start()


def label(text: str = "", size: float = 9.5, color: str = theme.TEXT,
          weight: int = 400, spacing: float = 0.0, parent=None) -> QLabel:
    lbl = QLabel(text, parent)
    lbl.setStyleSheet(
        f"color: {color}; font-size: {size}pt; font-weight: {weight};"
        f" background: transparent; border: none;")
    if spacing:
        f = lbl.font()
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
        lbl.setFont(f)
    return lbl


def section_label(text: str, parent=None) -> QLabel:
    return label(text.upper(), 7, theme.FAINT, 700, spacing=1.2, parent=parent)


def icon_title(name: str, text: str, size: float = 10.5,
               color: str = theme.TEXT, icon_color: str = theme.ACCENT_HI,
               parent=None) -> QWidget:
    """Fluent icon + title, used as card headers."""
    w = QWidget(parent)
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(8)
    lay.addWidget(FluentIcon(name, size - 0.5, icon_color))
    lay.addWidget(label(text, size, color, 600))
    lay.addStretch()
    return w


class Badge(QLabel):
    def __init__(self, text: str = "", color: str = theme.ACCENT, parent=None):
        super().__init__(text, parent)
        self._color: str | None = None
        self.set_color(color)

    def set_color(self, color: str) -> None:
        if color == self._color:
            return
        self._color = color
        c = QColor(color)
        rgb = f"{c.red()},{c.green()},{c.blue()}"
        self.setStyleSheet(
            f"background: rgba({rgb},0.14); color: {color};"
            f" border: 1px solid rgba({rgb},0.35);"
            f" border-radius: 9px; padding: 2px 10px;"
            f" font-size: 8pt; font-weight: 600;")


class LiveDot(QWidget):
    def __init__(self, color: str = theme.GREEN, parent=None):
        super().__init__(parent)
        self.color = color
        self.setFixedSize(9, 9)

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.qcolor(self.color, 60))
        p.drawEllipse(0, 0, 9, 9)
        p.setBrush(theme.qcolor(self.color))
        p.drawEllipse(2, 2, 5, 5)


class NavButton(QPushButton):
    """Sidebar navigation entry: Fluent icon + label in a pill."""

    def __init__(self, icon_name: str, text: str, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(text)
        self.setAccessibleDescription(f"Open the {text} workspace")
        self.setObjectName(f"nav_{text.lower().replace(' ', '_')}")
        self.setFixedHeight(38)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 0, 10, 0)
        lay.setSpacing(11)
        self._icon = FluentIcon(icon_name, 10.5, theme.FAINT)
        self._text = label(text, 10, theme.MUTED, 500)
        lay.addWidget(self._icon)
        lay.addWidget(self._text, 1)
        self._restyle(False)
        self.toggled.connect(self._restyle)

    def _restyle(self, checked: bool) -> None:
        if checked:
            self.setStyleSheet(
                "QPushButton { background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
                " stop:0 rgba(124,109,242,0.22), stop:1 rgba(124,109,242,0.10));"
                f" border: 1px solid rgba(124,109,242,0.35); border-radius: 10px; }}")
            self.setStyleSheet(self.styleSheet() +
                               f" QPushButton:focus {{ border: 2px solid {theme.ACCENT_HI}; }}")
            self._icon.set_color(theme.ACCENT_HI)
            self._text.setStyleSheet(
                f"color: {theme.TEXT}; font-size: 10pt; font-weight: 600;"
                " background: transparent; border: none;")
        else:
            self.setStyleSheet(
                "QPushButton { background: transparent; border: 1px solid"
                " transparent; border-radius: 10px; }"
                f"QPushButton:hover {{ background: {theme.CARD_2}; }}")
            self.setStyleSheet(self.styleSheet() +
                               f" QPushButton:focus {{ border: 2px solid {theme.ACCENT_HI}; }}")
            self._icon.set_color(theme.FAINT)
            self._text.setStyleSheet(
                f"color: {theme.MUTED}; font-size: 10pt; font-weight: 500;"
                " background: transparent; border: none;")


class ModeButton(QPushButton):
    """Cooling-mode selector row (Auto / Smart / Max / Manual)."""

    def __init__(self, icon_name: str, title: str, subtitle: str,
                 tint: str = theme.ACCENT, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(f"{title} cooling mode")
        self.setAccessibleDescription(subtitle)
        self.setObjectName(f"mode_{title.lower()}")
        self.setFixedHeight(54)
        self._locked = False
        self._tint = tint
        self._style_state: tuple[bool, bool] | None = None

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 8, 14, 8)
        lay.setSpacing(11)
        self._icon = FluentIcon(icon_name, 10.5, theme.MUTED)
        self._icon.setFixedSize(34, 34)
        self._icon.setAlignment(Qt.AlignCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        self._title = label(title, 9.5, theme.TEXT, 600)
        self._sub = label(subtitle, 8, theme.MUTED)
        col.addWidget(self._title)
        col.addWidget(self._sub)
        self._right = FluentIcon("check", 9, theme.FAINT)
        lay.addWidget(self._icon)
        lay.addLayout(col, 1)
        lay.addWidget(self._right)
        self._restyle()
        self.toggled.connect(lambda _: self._restyle())

    def set_locked(self, locked: bool) -> None:
        locked = bool(locked)
        if locked == self._locked and self.isEnabled() == (not locked):
            return
        self._locked = locked
        self.setEnabled(not locked)
        self._restyle()

    def _restyle(self) -> None:
        checked = self.isChecked()
        state = (checked, self._locked)
        if state == self._style_state:
            return
        self._style_state = state
        tint = QColor(self._tint)
        rgb = f"{tint.red()},{tint.green()},{tint.blue()}"

        if self._locked:
            self._right.set_glyph("lock")
            self._right.set_color(theme.FAINT)
        elif checked:
            self._right.set_glyph("checkcircle")
            self._right.set_color(self._tint)
        else:
            self._right.setText("")

        icon_bg = f"rgba({rgb},0.16)" if checked else theme.CARD_3
        self._icon.setStyleSheet(
            f"font-family: '{theme.ICON_FONT}'; font-size: 10.5pt;"
            f" color: {self._tint if checked else theme.MUTED};"
            f" background: {icon_bg}; border-radius: 9px; border: none;")

        if checked:
            self.setStyleSheet(
                f"QPushButton {{ background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
                f" stop:0 rgba({rgb},0.14), stop:1 rgba({rgb},0.05));"
                f" border: 1px solid rgba({rgb},0.45); border-radius: 13px; }}")
        else:
            self.setStyleSheet(
                f"QPushButton {{ background: {theme.CARD};"
                f" border: 1px solid {theme.BORDER}; border-radius: 13px; }}"
                f"QPushButton:hover {{ background: {theme.CARD_2};"
                f" border-color: {theme.BORDER_2}; }}"
                f"QPushButton:disabled {{ background: rgba(18,18,26,0.55); }}")
        self.setStyleSheet(self.styleSheet() +
                           f" QPushButton:focus {{ border: 2px solid {theme.ACCENT_HI}; }}")
        dim = self._locked
        self._title.setStyleSheet(
            f"color: {theme.FAINT if dim else theme.TEXT}; font-size: 9.5pt;"
            " font-weight: 600; background: transparent; border: none;")
        self._sub.setStyleSheet(
            f"color: {theme.FAINT if dim else theme.MUTED}; font-size: 8pt;"
            " background: transparent; border: none;")


class FanRow(Card):
    """Fan-bank entry: name, RPM, range bar."""

    def __init__(self, name: str, parent=None):
        super().__init__(parent)
        self.setFixedHeight(68)
        self.setAccessibleName(f"{name} status")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(13, 9, 13, 9)
        lay.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(7)
        top.addWidget(FluentIcon("fan", 9, theme.CYAN))
        self.name_lbl = label(name, 9, theme.TEXT, 600)
        self.name_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        top.addWidget(self.name_lbl, 1)
        self.rpm_lbl = label("—", 9.5, theme.TEXT, 700)
        top.addWidget(self.rpm_lbl)
        top.addWidget(label("RPM", 7, theme.FAINT, 600, spacing=0.5))
        lay.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 100)
        self.bar.setStyleSheet(
            f"QProgressBar {{ background: {theme.BORDER}; border: none;"
            " border-radius: 2px; }"
            "QProgressBar::chunk { background: qlineargradient(x1:0, y1:0, x2:1, y2:0,"
            f" stop:0 {theme.CYAN}, stop:1 {theme.ACCENT_HI}); border-radius: 2px; }}")
        lay.addWidget(self.bar)
        bottom = QHBoxLayout()
        self.pct_lbl = label("", 7.5, theme.FAINT)
        self.pct_lbl.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.right_lbl = label("", 7.5, theme.FAINT)
        bottom.addWidget(self.pct_lbl, 1)
        bottom.addWidget(self.right_lbl)
        lay.addLayout(bottom)

    def update_fan(self, rpm: float, max_rpm: float, target: float | None,
                   controllable: bool) -> None:
        self.rpm_lbl.setText(f"{rpm:,.0f}")
        pct = int(rpm / max_rpm * 100) if max_rpm > 0 else 0
        self.bar.setValue(pct)
        self.pct_lbl.setText(f"{pct}% of session peak")
        if target is not None:
            self.right_lbl.setText(f"target {target:.0f}%")
        else:
            self.right_lbl.setText("firmware" if controllable else "read-only")
        self.setAccessibleDescription(
            f"{self.name_lbl.text()}, {rpm:,.0f} RPM, {self.pct_lbl.text()}, "
            f"{self.right_lbl.text()}")


class RingGauge(QWidget):
    """Circular arc gauge with a gradient sweep — % of range."""

    def __init__(self, color: str = theme.CYAN, parent=None):
        super().__init__(parent)
        self.color = color
        self.value = 0.0        # 0..1
        self.setFixedSize(64, 64)
        self.setAccessibleName("Cooling effort")

    def set_value(self, v: float) -> None:
        self.value = max(0.0, min(1.0, v))
        self.setAccessibleDescription(f"{self.value * 100:.0f} percent")
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(5, 5, self.width() - 10, self.height() - 10)
        # track
        pen = QPen(theme.qcolor(theme.BORDER_2), 5)
        pen.setCapStyle(Qt.RoundCap)
        p.setPen(pen)
        p.drawArc(rect, 225 * 16, -270 * 16)
        # value arc with gradient sweep
        if self.value > 0.01:
            grad = QConicalGradient(rect.center(), 225)
            grad.setColorAt(0.0, theme.qcolor(self.color))
            grad.setColorAt(0.75, theme.qcolor(theme.ACCENT_HI))
            grad.setColorAt(1.0, theme.qcolor(self.color))
            pen = QPen(grad, 5)
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            p.drawArc(rect, 225 * 16, int(-270 * 16 * self.value))
        # center text
        p.setPen(QPen(theme.qcolor(theme.TEXT)))
        f = QFont("Segoe UI Variable Display", 11)
        f.setBold(True)
        p.setFont(f)
        p.drawText(self.rect().adjusted(0, -3, 0, -3), Qt.AlignCenter,
                   f"{self.value * 100:.0f}")
        p.setPen(QPen(theme.qcolor(theme.FAINT)))
        f2 = QFont("Segoe UI", 6)
        p.setFont(f2)
        p.drawText(self.rect().adjusted(0, 18, 0, 0), Qt.AlignCenter, "%")


class StatCell(QWidget):
    """Small labelled value used in header strips (Minimum / Average / ...)."""

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        lay.addWidget(section_label(title))
        self.value = label("—", 11.5, theme.TEXT, 700)
        self._last_state: tuple[str, str] | None = None
        self.setAccessibleName(title)
        lay.addWidget(self.value)

    def set(self, text: str, color: str = theme.TEXT) -> None:
        state = (str(text), color)
        if state == self._last_state:
            return
        self._last_state = state
        self.value.setText(text)
        self.setAccessibleDescription(text)
        self.value.setStyleSheet(
            f"color: {color}; font-size: 11.5pt; font-weight: 700;"
            " background: transparent; border: none;")


TONE_ICONS = {"good": "checkcircle", "warn": "warning", "info": "info"}


class InsightRow(Card):
    """Evidence row on the Insights page."""

    def __init__(self, parent=None):
        super().__init__(parent, hover=True)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 11, 16, 11)
        lay.setSpacing(13)
        self.icon = FluentIcon("info", 10, theme.ACCENT)
        self.icon.setFixedSize(32, 32)
        self.icon.setAlignment(Qt.AlignCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = label("", 9.8, theme.TEXT, 600)
        self.detail = label("", 8.5, theme.MUTED)
        self.detail.setWordWrap(True)
        col.addWidget(self.title)
        col.addWidget(self.detail)
        lay.addWidget(self.icon)
        lay.addLayout(col, 1)
        lay.addWidget(label("Evidence", 7.5, theme.FAINT, 500))

    def set_finding(self, f) -> None:
        color = {"warn": theme.AMBER, "good": theme.GREEN}.get(f.tone, theme.ACCENT_HI)
        c = QColor(color)
        glyph = f.icon if f.icon in theme.ICONS else TONE_ICONS.get(f.tone, "info")
        self.icon.setText(fluent(glyph))
        self.icon.setStyleSheet(
            f"font-family: '{theme.ICON_FONT}'; font-size: 10pt; color: {color};"
            f" background: rgba({c.red()},{c.green()},{c.blue()},0.12);"
            " border-radius: 9px; border: none;")
        self.title.setText(f.title)
        self.detail.setText(f.detail)


class Chip(QPushButton):
    """Filter chip (All / CPU / GPU / ...) and time-range selector segments."""

    def __init__(self, text: str, parent=None):
        super().__init__(text, parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName(text)
        self.setFixedHeight(26)
        self.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {theme.MUTED};
                border: none; border-radius: 8px; padding: 0 12px;
                font-size: 8.5pt; font-weight: 600;
            }}
            QPushButton:hover {{ color: {theme.TEXT}; }}
            QPushButton:focus {{ border: 2px solid {theme.ACCENT_HI}; }}
            QPushButton:checked {{
                background: {theme.CARD_3}; color: {theme.TEXT};
            }}
        """)


class ChipBar(QFrame):
    changed = Signal(str)

    def __init__(self, options: list[str], current: str | None = None, parent=None):
        super().__init__(parent)
        self.setStyleSheet(
            f"QFrame {{ background: {theme.CARD}; border: 1px solid {theme.BORDER};"
            " border-radius: 10px; }")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._chips: dict[str, Chip] = {}
        for opt in options:
            chip = Chip(opt)
            chip.clicked.connect(lambda _, o=opt: self._select(o))
            lay.addWidget(chip)
            self._chips[opt] = chip
        self._select(current or options[0], emit=False)

    def _select(self, option: str, emit: bool = True) -> None:
        for name, chip in self._chips.items():
            chip.setChecked(name == option)
        self.current = option
        if emit:
            self.changed.emit(option)
