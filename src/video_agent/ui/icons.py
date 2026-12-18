"""Crisp vector line icons drawn with QPainter (no external icon assets)."""

from __future__ import annotations

import math
import re
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap

_TOKEN_RE = re.compile(r"[MmLlHhVvCcSsQqTtZz]|-?\d*\.?\d+(?:[eE][-+]?\d+)?")


def _parse_path(d: str) -> QPainterPath:
    tokens = _TOKEN_RE.findall(d)
    path = QPainterPath()
    i = 0
    cmd = ""
    x = y = 0.0
    sx = sy = 0.0
    last_c: tuple[float, float] | None = None

    def num() -> float:
        nonlocal i
        value = float(tokens[i])
        i += 1
        return value

    while i < len(tokens):
        token = tokens[i]
        if token.isalpha():
            cmd = token
            i += 1
            if cmd in "Zz":
                path.closeSubpath()
                x, y = sx, sy
                last_c = None
                continue
        rel = cmd.islower()
        c = cmd.upper()
        if c == "M":
            nx, ny = num(), num()
            if rel:
                nx += x
                ny += y
            path.moveTo(nx, ny)
            x, y = nx, ny
            sx, sy = nx, ny
            cmd = "l" if rel else "L"
            last_c = None
        elif c == "L":
            nx, ny = num(), num()
            if rel:
                nx += x
                ny += y
            path.lineTo(nx, ny)
            x, y = nx, ny
            last_c = None
        elif c == "H":
            nx = num() + (x if rel else 0)
            path.lineTo(nx, y)
            x = nx
            last_c = None
        elif c == "V":
            ny = num() + (y if rel else 0)
            path.lineTo(x, ny)
            y = ny
            last_c = None
        elif c == "C":
            x1, y1, x2, y2, nx, ny = num(), num(), num(), num(), num(), num()
            if rel:
                x1 += x
                y1 += y
                x2 += x
                y2 += y
                nx += x
                ny += y
            path.cubicTo(x1, y1, x2, y2, nx, ny)
            last_c = (x2, y2)
            x, y = nx, ny
        elif c == "S":
            x2, y2, nx, ny = num(), num(), num(), num()
            if rel:
                x2 += x
                y2 += y
                nx += x
                ny += y
            if last_c is not None:
                x1, y1 = 2 * x - last_c[0], 2 * y - last_c[1]
            else:
                x1, y1 = x, y
            path.cubicTo(x1, y1, x2, y2, nx, ny)
            last_c = (x2, y2)
            x, y = nx, ny
        elif c == "Q":
            x1, y1, nx, ny = num(), num(), num(), num()
            if rel:
                x1 += x
                y1 += y
                nx += x
                ny += y
            path.quadTo(x1, y1, nx, ny)
            last_c = (x1, y1)
            x, y = nx, ny
        elif c == "T":
            nx, ny = num(), num()
            if rel:
                nx += x
                ny += y
            if last_c is not None:
                x1, y1 = 2 * x - last_c[0], 2 * y - last_c[1]
            else:
                x1, y1 = x, y
            path.quadTo(x1, y1, nx, ny)
            last_c = (x1, y1)
            x, y = nx, ny
        else:
            i += 1
    return path


def _gear_path() -> QPainterPath:
    path = QPainterPath()
    teeth = 8
    points: list[tuple[float, float]] = []
    for k in range(teeth):
        base = k * (360.0 / teeth) - 90.0
        for delta, radius in ((-17, 6.2), (-10, 9.0), (10, 9.0), (17, 6.2)):
            angle = math.radians(base + delta)
            points.append((12 + radius * math.cos(angle), 12 + radius * math.sin(angle)))
    path.moveTo(*points[0])
    for px, py in points[1:]:
        path.lineTo(px, py)
    path.closeSubpath()
    return path


_GEAR = _gear_path()

ICONS: dict[str, list[tuple[Any, ...]]] = {
    "chat": [
        ("p", "M4.5 6.6 C4.5 5.0 5.8 3.8 7.4 3.8 H16.6 C18.2 3.8 19.5 5.0 19.5 6.6 V13.6 C19.5 15.2 18.2 16.4 16.6 16.4 H11.2 L7.4 19.8 V16.4 C5.8 16.4 4.5 15.2 4.5 13.6 Z"),
        ("p", "M8.4 8.5 H15.6"),
        ("p", "M8.4 11.7 H13.0"),
    ],
    "projects": [
        ("rr", 4.0, 4.0, 6.8, 6.8, 1.8),
        ("rr", 13.2, 4.0, 6.8, 6.8, 1.8),
        ("rr", 4.0, 13.2, 6.8, 6.8, 1.8),
        ("rr", 13.2, 13.2, 6.8, 6.8, 1.8),
    ],
    "workspace": [
        ("p", "M3.5 7.2 C3.5 6.2 4.3 5.4 5.3 5.4 H9.2 L11.2 7.8 H18.7 C19.7 7.8 20.5 8.6 20.5 9.6 V16.8 C20.5 17.8 19.7 18.6 18.7 18.6 H5.3 C4.3 18.6 3.5 17.8 3.5 16.8 Z"),
    ],
    "skills": [
        ("p", "M11 3.6 L12.9 8.6 L17.9 10.5 L12.9 12.4 L11 17.4 L9.1 12.4 L4.1 10.5 L9.1 8.6 Z"),
        ("p", "M18.2 14.6 V19.4"),
        ("p", "M15.8 17 H20.6"),
    ],
    "settings": [
        ("gear",),
        ("e", 12, 12, 2.8),
    ],
    "play": [("f", "M8 5.2 L19 12 L8 18.8 Z")],
    "pause": [("frr", 6.4, 5.2, 3.8, 13.6, 1.3), ("frr", 13.8, 5.2, 3.8, 13.6, 1.3)],
    "stop": [("frr", 6.2, 6.2, 11.6, 11.6, 2.2)],
    "send": [("p", "M12 19.5 V5.2"), ("p", "M6.2 10.8 L12 5 L17.8 10.8")],
    "plus": [("l", 12, 5, 12, 19), ("l", 5, 12, 19, 12)],
    "image": [
        ("rr", 3.5, 4.5, 17, 15, 2.8),
        ("e", 8.6, 9.6, 1.5),
        ("p", "M20.5 15 L15.5 10.2 L6 19.5"),
    ],
    "refresh": [
        ("arc", 12, 12, 7.4, 40, 290),
        ("p", "M19.9 6.4 L19.3 10.3 L15.5 9.4"),
    ],
    "trash": [
        ("p", "M4.5 7 H19.5"),
        ("p", "M9.5 7 V4.8 H14.5 V7"),
        ("p", "M6.6 7 L7.6 19.2 C7.7 19.9 8.2 20.4 8.9 20.4 H15.1 C15.8 20.4 16.3 19.9 16.4 19.2 L17.4 7"),
        ("l", 10.2, 10.8, 10.6, 16.6),
        ("l", 13.8, 10.8, 13.4, 16.6),
    ],
    "check": [("p", "M5 12.6 L9.6 17.2 L19.2 7.2")],
    "x": [("l", 6.5, 6.5, 17.5, 17.5), ("l", 17.5, 6.5, 6.5, 17.5)],
    "alert": [
        ("p", "M12 4.2 L21.2 19.6 H2.8 Z"),
        ("l", 12, 10, 12, 14.6),
        ("fe", 12, 17.1, 0.85),
    ],
    "chevron-down": [("p", "M6.5 9.2 L12 14.8 L17.5 9.2")],
    "chevron-up": [("p", "M6.5 14.8 L12 9.2 L17.5 14.8")],
    "chevron-right": [("p", "M9.2 6.5 L14.8 12 L9.2 17.5")],
    "chevron-left": [("p", "M14.8 6.5 L9.2 12 L14.8 17.5")],
    "external": [
        ("p", "M14 4.8 H19.2 V10"),
        ("l", 19.2, 4.8, 11, 13),
        ("p", "M10.5 6 H7 C5.9 6 5 6.9 5 8 V17 C5 18.1 5.9 19 7 19 H16 C17.1 19 18 18.1 18 17 V13.5"),
    ],
    "copy": [
        ("rr", 8.5, 8.5, 11, 11, 2.2),
        ("p", "M15.5 8.5 V6.7 C15.5 5.6 14.6 4.7 13.5 4.7 H6.7 C5.6 4.7 4.7 5.6 4.7 6.7 V13.5 C4.7 14.6 5.6 15.5 6.7 15.5 H8.5"),
    ],
    "clock": [("e", 12, 12, 8), ("p", "M12 7.2 V12.4 L15.6 14.4")],
    "music": [
        ("p", "M9.2 17.4 V6.2 L19.2 4.2 V15.2"),
        ("e", 6.6, 17.6, 2.6),
        ("e", 16.6, 15.4, 2.6),
    ],
    "captions": [
        ("rr", 3.5, 5, 17, 14, 3),
        ("p", "M7 10.4 H11"),
        ("p", "M13.2 10.4 H17"),
        ("p", "M7 13.8 H10.2"),
        ("p", "M12.4 13.8 H17"),
    ],
    "scissors": [
        ("e", 6.4, 7.2, 2.4),
        ("e", 6.4, 16.8, 2.4),
        ("p", "M8.4 8.4 L19.5 17.8"),
        ("p", "M8.4 15.6 L19.5 6.2"),
    ],
    "volume": [
        ("p", "M4 9.6 H7.2 L11.6 5.8 V18.2 L7.2 14.4 H4 Z"),
        ("p", "M15.2 9.2 C16.5 10.5 16.5 13.5 15.2 14.8"),
        ("p", "M17.8 6.8 C20.4 9.4 20.4 14.6 17.8 17.2"),
    ],
    "download": [
        ("p", "M12 4.2 V15"),
        ("p", "M7.2 10.6 L12 15.4 L16.8 10.6"),
        ("p", "M4.8 19.2 H19.2"),
    ],
    "upload": [
        ("p", "M12 15.4 V4.6"),
        ("p", "M7.2 9 L12 4.2 L16.8 9"),
        ("p", "M4.8 19.2 H19.2"),
    ],
    "key": [
        ("e", 8.2, 15.8, 3.6),
        ("p", "M10.8 13.3 L19.0 5.0"),
        ("p", "M15.4 8.6 L17.9 11.1"),
        ("p", "M18.2 5.8 L20.3 7.9"),
    ],
    "monitor": [
        ("rr", 3.2, 4.6, 17.6, 11.6, 2.2),
        ("p", "M9 20 H15"),
        ("p", "M12 16.2 V20"),
    ],
    "list": [
        ("l", 8.4, 7, 19.5, 7),
        ("l", 8.4, 12, 19.5, 12),
        ("l", 8.4, 17, 19.5, 17),
        ("fe", 4.8, 7, 1.0),
        ("fe", 4.8, 12, 1.0),
        ("fe", 4.8, 17, 1.0),
    ],
    "file": [
        ("p", "M6 3.8 H14 L18.5 8.3 V19 C18.5 19.8 17.8 20.5 17 20.5 H6 C5.2 20.5 4.5 19.8 4.5 19 V5.3 C4.5 4.5 5.2 3.8 6 3.8 Z"),
        ("p", "M14 3.8 V8.3 H18.5"),
    ],
    "eye": [
        ("p", "M2.8 12 C5.2 7.6 8.5 5.6 12 5.6 C15.5 5.6 18.8 7.6 21.2 12 C18.8 16.4 15.5 18.4 12 18.4 C8.5 18.4 5.2 16.4 2.8 12 Z"),
        ("e", 12, 12, 2.8),
    ],
    "globe": [
        ("e", 12, 12, 8.2),
        ("p", "M3.8 12 H20.2"),
        ("p", "M12 3.8 C14.8 6.6 14.8 17.4 12 20.2"),
        ("p", "M12 3.8 C9.2 6.6 9.2 17.4 12 20.2"),
    ],
    "bolt": [("p", "M13.2 3.2 L5.2 13.6 H10.8 L10 20.8 L18.8 10 H13.2 Z")],
    "info": [("e", 12, 12, 8.4), ("l", 12, 11, 12, 16.2), ("fe", 12, 7.9, 0.9)],
    "film": [
        ("rr", 3.5, 4.5, 17, 15, 2.6),
        ("p", "M8 4.5 V19.5"),
        ("p", "M16 4.5 V19.5"),
        ("p", "M3.5 9.5 H8"),
        ("p", "M3.5 14.5 H8"),
        ("p", "M16 9.5 H20.5"),
        ("p", "M16 14.5 H20.5"),
    ],
    "panel-left": [("rr", 3.2, 4.5, 17.6, 15, 2.6), ("p", "M9.4 4.5 V19.5")],
    "folder-open": [
        ("p", "M3.2 8.2 V6.2 C3.2 5.3 3.9 4.6 4.8 4.6 H8.6 L10.5 6.8 H17.2 C18.1 6.8 18.8 7.5 18.8 8.4 V9.2"),
        ("p", "M4.6 19 H18.6 C19.4 19 20.1 18.5 20.3 17.7 L21.6 11.8 C21.8 11 21.2 10.4 20.4 10.4 H6.4 C5.6 10.4 4.9 10.9 4.7 11.7 L3.4 17.6 C3.2 18.4 3.8 19 4.6 19 Z"),
    ],
    "shield": [
        ("p", "M12 3.5 L19.5 6.3 V11.8 C19.5 16.2 16.4 19.4 12 20.8 C7.6 19.4 4.5 16.2 4.5 11.8 V6.3 Z"),
        ("p", "M8.8 12 L11.2 14.4 L15.4 9.8"),
    ],
    "wand": [
        ("p", "M5 19 L15.2 8.8"),
        ("p", "M13.4 6.8 L17.2 10.6"),
        ("p", "M18.5 3.5 V7.5"),
        ("p", "M16.5 5.5 H20.5"),
        ("p", "M7 3.8 V6.4"),
        ("p", "M5.7 5.1 H8.3"),
    ],
    "terminal": [
        ("rr", 3.2, 4.5, 17.6, 15, 2.6),
        ("p", "M7.2 9.2 L10.6 12.2 L7.2 15.2"),
        ("p", "M12.4 15.4 H16.6"),
    ],
    "sliders": [
        ("l", 4, 7, 20, 7),
        ("l", 4, 12, 20, 12),
        ("l", 4, 17, 20, 17),
        ("e", 9, 7, 2.2),
        ("e", 15, 12, 2.2),
        ("e", 8, 17, 2.2),
    ],
    "book": [
        ("p", "M4.5 5.2 C6.5 4.2 9 4.2 12 5.8 C15 4.2 17.5 4.2 19.5 5.2 V18.6 C17.5 17.6 15 17.6 12 19.2 C9 17.6 6.5 17.6 4.5 18.6 Z"),
        ("p", "M12 5.8 V19.2"),
    ],
    "dot": [("fe", 12, 12, 3.2)],
}


def paint_icon(painter: QPainter, name: str, rect: QRectF, color: str | QColor = "#A3ACBB", stroke: float = 1.75, opacity: float = 1.0) -> None:
    ops = ICONS.get(name)
    if not ops:
        return
    color = QColor(color)
    side = min(rect.width(), rect.height())
    scale = side / 24.0
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.translate(rect.center().x() - side / 2.0, rect.center().y() - side / 2.0)
    painter.scale(scale, scale)
    if opacity < 1.0:
        painter.setOpacity(painter.opacity() * opacity)
    pen = QPen(color)
    pen.setWidthF(stroke)
    pen.setCapStyle(Qt.RoundCap)
    pen.setJoinStyle(Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    for op in ops:
        kind = op[0]
        if kind == "p":
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(_parse_path(op[1]))
        elif kind == "f":
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawPath(_parse_path(op[1]))
        elif kind == "l":
            _, x1, y1, x2, y2 = op
            painter.setPen(pen)
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        elif kind == "e":
            _, cx, cy, r = op
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QPointF(cx, cy), r, r)
        elif kind == "fe":
            _, cx, cy, r = op
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(cx, cy), r, r)
        elif kind == "rr":
            _, x, y, w, h, r = op
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(QRectF(x, y, w, h), r, r)
        elif kind == "frr":
            _, x, y, w, h, r = op
            painter.setPen(Qt.NoPen)
            painter.setBrush(color)
            painter.drawRoundedRect(QRectF(x, y, w, h), r, r)
        elif kind == "arc":
            _, cx, cy, r, start_deg, span_deg = op
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            rectf = QRectF(cx - r, cy - r, 2 * r, 2 * r)
            painter.drawArc(rectf, int(start_deg * 16), int(span_deg * 16))
        elif kind == "gear":
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(_GEAR)
    painter.restore()


def icon_pixmap(name: str, color: str | QColor = "#A3ACBB", size: int = 18, stroke: float = 1.75, dpr: int = 2) -> QPixmap:
    pm = QPixmap(size * dpr, size * dpr)
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(dpr)
    painter = QPainter(pm)
    paint_icon(painter, name, QRectF(0, 0, size, size), color, stroke)
    painter.end()
    return pm


def make_icon(name: str, color: str | QColor = "#A3ACBB", size: int = 18, stroke: float = 1.75) -> QIcon:
    return QIcon(icon_pixmap(name, color, size, stroke))


def color_for_icon(color: str) -> str:
    """QIcon cannot be recoloured on state changes easily; return the hex used."""
    return str(color)
