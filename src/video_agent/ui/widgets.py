"""Shared UI primitives: glass panels, backdrop, buttons, toggles, toasts, layout helpers."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Property,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLayoutItem,
    QPushButton,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .icons import make_icon, paint_icon


# ---------------------------------------------------------------------------
# Style helpers
# ---------------------------------------------------------------------------

def repolish(widget: QWidget) -> None:
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_prop(widget: QWidget, name: str, value) -> None:
    widget.setProperty(name, value)
    repolish(widget)


def h_line() -> QFrame:
    line = QFrame()
    line.setObjectName("divider")
    line.setFixedHeight(1)
    return line


def v_line() -> QFrame:
    line = QFrame()
    line.setObjectName("vDivider")
    line.setFixedWidth(1)
    return line


def make_label(
    text: str = "",
    role: str | None = None,
    *,
    wrap: bool = False,
    selectable: bool = False,
    parent: QWidget | None = None,
) -> QLabel:
    label = QLabel(text, parent)
    if role:
        label.setProperty("role", role)
    label.setWordWrap(wrap)
    if selectable:
        label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
    return label


def make_badge(text: str, kind: str = "neutral") -> QLabel:
    label = QLabel(text)
    label.setProperty("badge", kind)
    label.setAlignment(Qt.AlignCenter)
    label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
    return label


def info_pill(icon_name: str, text: str) -> QFrame:
    frame = QFrame()
    frame.setProperty("pill", "true")
    lay = QHBoxLayout(frame)
    lay.setContentsMargins(8, 3, 10, 3)
    lay.setSpacing(5)
    icon = QLabel()
    icon.setPixmap(icon_pixmap(icon_name, theme.TEXT_2, 13, 1.9))
    icon.setFixedSize(14, 14)
    lay.addWidget(icon)
    label = QLabel(text)
    label.setProperty("pillText", "true")
    lay.addWidget(label)
    return frame


# ---------------------------------------------------------------------------
# Backdrop + glass panel
# ---------------------------------------------------------------------------

class BackdropWidget(QWidget):
    """Root surface: deep graphite gradient with restrained colour glows.

    Two renders are cached on resize: a sharp one for direct painting and a
    heavily blurred one that frosted glass panels sample from in their
    ``paintEvent`` — real backdrop blur without per-panel graphics effects.
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.glass_pixmap: QPixmap | None = None
        self.backdrop_dpr: float = 1.0
        self._sharp: QPixmap | None = None
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setAutoFillBackground(False)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self.rebuild()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._sharp is None or self._sharp.isNull():
            self.rebuild()

    def rebuild(self) -> None:
        w, h = max(1, self.width()), max(1, self.height())
        dpr = float(self.devicePixelRatioF() or 1.0)
        pw, ph = max(1, int(round(w * dpr))), max(1, int(round(h * dpr)))
        pm = QPixmap(pw, ph)
        pm.fill(QColor("#05060A"))
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.scale(dpr, dpr)

        base = QLinearGradient(0, 0, w * 0.35, h)
        base.setColorAt(0.0, QColor("#080A10"))
        base.setColorAt(0.42, QColor("#0A0D15"))
        base.setColorAt(1.0, QColor("#050609"))
        p.fillRect(QRectF(0, 0, w, h), base)

        span = max(w, h)

        def glow(cx: float, cy: float, radius: float, color: str, alpha: int) -> None:
            c = QColor(color)
            grad = QRadialGradient(QPointF(cx, cy), radius)
            c0 = QColor(c)
            c0.setAlpha(alpha)
            c1 = QColor(c)
            c1.setAlpha(int(alpha * 0.38))
            c2 = QColor(c)
            c2.setAlpha(0)
            grad.setColorAt(0.0, c0)
            grad.setColorAt(0.5, c1)
            grad.setColorAt(1.0, c2)
            p.fillRect(QRectF(0, 0, w, h), grad)

        # Cool blue key light upper-left, quieter slate light right, faint warm
        # ember lower-right for depth. Kept low-alpha so text stays dominant.
        glow(w * 0.13, h * 0.03, span * 0.62, "#1E4CB4", 74)
        glow(w * 0.88, h * 0.20, span * 0.46, "#2B3F7C", 40)
        glow(w * 0.74, h * 1.02, span * 0.52, "#7A4A24", 28)
        glow(w * 0.40, h * 0.72, span * 0.44, "#0E3557", 34)

        # Vignette toward the bottom edge.
        edge = QLinearGradient(0, h * 0.72, 0, h)
        edge.setColorAt(0.0, QColor(0, 0, 0, 0))
        edge.setColorAt(1.0, QColor(0, 0, 0, 90))
        p.fillRect(QRectF(0, h * 0.72, w, h * 0.28), edge)
        p.end()

        self._sharp = pm
        small = pm.scaled(max(6, pw // 16), max(6, ph // 16), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        mid = small.scaled(max(12, pw // 4), max(12, ph // 4), Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.glass_pixmap = mid.scaled(pw, ph, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        self.backdrop_dpr = dpr
        self.update()
        for panel in self.findChildren(GlassPanel):
            panel.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        if self._sharp is not None and not self._sharp.isNull():
            painter.drawPixmap(self.rect(), self._sharp)
        else:
            painter.fillRect(self.rect(), QColor("#06070A"))
        painter.end()


class GlassPanel(QFrame):
    """Frosted translucent panel. Falls back to an opaque surface when glass is off."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        radius: int = 16,
        tone: str = "panel",
        margins: tuple[int, int, int, int] = (0, 0, 0, 0),
        spacing: int = 0,
        border: bool = True,
    ) -> None:
        super().__init__(parent)
        self._radius = radius
        self._tone = tone
        self._border = border
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(*margins)
        self._layout.setSpacing(spacing)

    def layout(self) -> QVBoxLayout:  # type: ignore[override]
        return self._layout

    def set_radius(self, radius: int) -> None:
        self._radius = radius
        self.update()

    @property
    def glass_enabled(self) -> bool:
        root = self.window()
        return bool(getattr(root, "glass_enabled", True))

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        root = self.window()
        pm = getattr(root, "glass_pixmap", None)
        dpr = float(getattr(root, "backdrop_dpr", 1.0) or 1.0)
        glass = self.glass_enabled

        painter.save()
        painter.setClipPath(path)
        if glass and pm is not None and not pm.isNull():
            origin = self.mapTo(root, QPoint(0, 0))
            src = QRectF(origin.x() * dpr, origin.y() * dpr, self.width() * dpr, self.height() * dpr)
            painter.drawPixmap(QRectF(self.rect()), pm, src)
            alpha = {"panel": 168, "raised": 186, "sidebar": 150, "overlay": 198, "bar": 158}.get(self._tone, 168)
            tint = QLinearGradient(0, 0, 0, self.height())
            tint.setColorAt(0.0, QColor(18, 22, 32, min(235, alpha - 18)))
            tint.setColorAt(0.30, QColor(12, 15, 22, alpha))
            tint.setColorAt(1.0, QColor(9, 11, 17, min(235, alpha - 4)))
            painter.fillPath(path, tint)
        else:
            solid = {
                "panel": "#0F1219",
                "raised": "#12161F",
                "sidebar": "#0C0F15",
                "overlay": "#151A24",
                "bar": "#0D1017",
            }.get(self._tone, "#0F1219")
            painter.fillPath(path, QColor(solid))

        # Soft sheen over the upper portion for the "lit glass edge" feel.
        sheen_h = min(float(self.height()), 260.0)
        sheen = QLinearGradient(0, 0, 0, sheen_h)
        sheen.setColorAt(0.0, QColor(255, 255, 255, 22 if glass else 10))
        sheen.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.fillPath(path, sheen)
        painter.restore()

        if self._border:
            painter.setBrush(Qt.NoBrush)
            pen = QPen(QColor(255, 255, 255, 32 if glass else 22))
            pen.setWidthF(1.0)
            painter.setPen(pen)
            painter.drawPath(path)
            if glass and self._radius > 0 and self.width() > self._radius * 2 + 16:
                hl = QPainterPath()
                y = rect.top() + 1.0
                hl.moveTo(rect.left() + self._radius + 2, y)
                hl.lineTo(rect.right() - self._radius - 2, y)
                pen2 = QPen(QColor(255, 255, 255, 38))
                pen2.setWidthF(1.0)
                painter.setPen(pen2)
                painter.drawPath(hl)
        painter.end()


class ClickableFrame(QFrame):
    """A QFrame that emits ``clicked`` on left mouse release inside its bounds."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


# ---------------------------------------------------------------------------
# Buttons
# ---------------------------------------------------------------------------

class IconButton(QPushButton):
    def __init__(
        self,
        icon_name: str,
        tooltip: str = "",
        *,
        size: int = 30,
        icon_size: int = 17,
        color: str = theme.TEXT_2,
        checked_color: str = theme.ACCENT_HOVER,
        variant: str = "ghost",
        checkable: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self._color = color
        self._checked_color = checked_color
        self._icon_size = icon_size
        self.setProperty("variant", variant)
        self.setFixedSize(size, size)
        self.setIconSize(QSize(icon_size, icon_size))
        self.setCursor(Qt.PointingHandCursor)
        self.setCheckable(checkable)
        if tooltip:
            self.setToolTip(tooltip)
        self._refresh_icon()
        if checkable:
            self.toggled.connect(self._refresh_icon)

    def set_icon(self, name: str) -> None:
        self._icon_name = name
        self._refresh_icon()

    def _refresh_icon(self) -> None:
        color = self._checked_color if (self.isCheckable() and self.isChecked()) else self._color
        self.setIcon(make_icon(self._icon_name, color, self._icon_size, 1.8))


class TextButton(QPushButton):
    def __init__(
        self,
        text: str,
        *,
        icon_name: str | None = None,
        variant: str = "",
        tooltip: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        if variant:
            self.setProperty("variant", variant)
        if icon_name:
            self.setIcon(make_icon(icon_name, "#FFFFFF" if variant == "primary" else theme.TEXT_2, 15, 1.8))
            self.setIconSize(QSize(15, 15))
        if tooltip:
            self.setToolTip(tooltip)
        self.setCursor(Qt.PointingHandCursor)


class ToggleSwitch(QAbstractButton):
    """Minimal animated on/off switch (real checkable button)."""

    def __init__(self, parent: QWidget | None = None, *, checked: bool = False) -> None:
        super().__init__(parent)
        self.setCheckable(True)
        self.setFixedSize(40, 22)
        self.setCursor(Qt.PointingHandCursor)
        self._offset = 1.0 if checked else 0.0
        self.setChecked(checked)
        self._anim = QPropertyAnimation(self, b"offset", self)
        self._anim.setDuration(130)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self.toggled.connect(self._animate)

    def _get_offset(self) -> float:
        return self._offset

    def _set_offset(self, value: float) -> None:
        self._offset = float(value)
        self.update()

    offset = Property(float, _get_offset, _set_offset)

    def _animate(self, checked: bool) -> None:
        target = 1.0 if checked else 0.0
        if not self.isVisible():
            self._anim.stop()
            self._offset = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(target)
        self._anim.start()

    def setChecked(self, checked: bool) -> None:  # noqa: N802
        super().setChecked(checked)
        if not self.isVisible():
            self._offset = 1.0 if checked else 0.0

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        track = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        radius = track.height() / 2.0
        t = self._offset
        off = QColor(255, 255, 255, 30)
        on = QColor(theme.ACCENT)
        col = QColor(
            int(off.red() + (on.red() - off.red()) * t),
            int(off.green() + (on.green() - off.green()) * t),
            int(off.blue() + (on.blue() - off.blue()) * t),
            int(off.alpha() + (on.alpha() - off.alpha()) * t),
        )
        painter.setPen(QPen(QColor(255, 255, 255, 34), 1.0))
        painter.setBrush(col)
        painter.drawRoundedRect(track, radius, radius)
        knob_r = radius - 3.0
        x0 = 3.0 + knob_r
        x1 = self.width() - 3.0 - knob_r
        cx = x0 + (x1 - x0) * t
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#FFFFFF"))
        painter.drawEllipse(QPointF(cx, self.height() / 2.0), knob_r, knob_r)
        painter.end()


class Spinner(QWidget):
    """Small indeterminate rotating arc."""

    def __init__(self, parent: QWidget | None = None, size: int = 16, color: str = theme.ACCENT_HOVER) -> None:
        super().__init__(parent)
        self._angle = 0
        self._color = color
        self._size = size
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.setInterval(45)
        self._timer.timeout.connect(self._tick)

    def _tick(self) -> None:
        self._angle = (self._angle + 24) % 360
        self.update()

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        if not self._timer.isActive():
            self._timer.start()
        super().showEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor(self._color), 1.9)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        m = 2.0
        rect = QRectF(m, m, self._size - 2 * m, self._size - 2 * m)
        painter.drawArc(rect, int(-self._angle * 16), int(250 * 16))
        painter.end()


class ElidedLabel(QLabel):
    """Single-line label that elides its full text to the available width."""

    def __init__(
        self,
        text: str = "",
        mode: Qt.TextElideMode = Qt.ElideRight,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._full = text
        self._mode = mode
        self._applying = False
        # The size hint is stabilised below so that re-eliding the text never
        # feeds back into the layout (which could otherwise oscillate during
        # resize). Horizontally the label expands into the space it is given.
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMinimumWidth(0)
        self._apply()

    def sizeHint(self) -> QSize:  # noqa: N802
        base = super().sizeHint()
        return QSize(max(self._hint_width, self.maximumWidth() if self.maximumWidth() < 100000 else 0), base.height())

    @property
    def _hint_width(self) -> int:
        return 180

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        base = super().minimumSizeHint()
        return QSize(0, base.height())

    def setFullText(self, text: str) -> None:  # noqa: N802
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply()

    def fullText(self) -> str:  # noqa: N802
        return self._full

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply()

    def _apply(self) -> None:
        if self._applying:
            return
        width = max(16, self.width())
        elided = self.fontMetrics().elidedText(self._full, self._mode, width)
        if elided == self.text():
            return
        self._applying = True
        try:
            self.setText(elided)
        finally:
            self._applying = False


# ---------------------------------------------------------------------------
# Segmented control
# ---------------------------------------------------------------------------

class SegmentedControl(QFrame):
    changed = Signal(int)

    def __init__(
        self,
        options: list[tuple[str, str]],
        *,
        current: int = 0,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("segmented")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(3, 3, 3, 3)
        lay.setSpacing(2)
        self._buttons: list[QPushButton] = []
        for idx, (value, label) in enumerate(options):
            btn = QPushButton(label)
            btn.setProperty("variant", "segment")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setProperty("segValue", value)
            btn.clicked.connect(lambda _=False, i=idx: self.set_current(i, emit=True))
            lay.addWidget(btn)
            self._buttons.append(btn)
        self._current = -1
        self.set_current(current)

    def set_current(self, index: int, *, emit: bool = False) -> None:
        if not (0 <= index < len(self._buttons)):
            return
        for i, btn in enumerate(self._buttons):
            btn.setChecked(i == index)
        changed = index != self._current
        self._current = index
        if emit and changed:
            self.changed.emit(index)

    def current(self) -> int:
        return self._current

    def value(self) -> str:
        return str(self._buttons[self._current].property("segValue")) if 0 <= self._current < len(self._buttons) else ""

    def set_value(self, value: str, *, emit: bool = False) -> None:
        for i, btn in enumerate(self._buttons):
            if btn.property("segValue") == value:
                self.set_current(i, emit=emit)
                return

    def set_enabled(self, value: str, enabled: bool) -> None:
        for btn in self._buttons:
            if btn.property("segValue") == value:
                btn.setEnabled(bool(enabled))
                if not enabled and btn.isChecked():
                    btn.setChecked(False)

    def set_option_visible(self, value: str, visible: bool) -> None:
        for btn in self._buttons:
            if btn.property("segValue") == value:
                btn.setVisible(bool(visible))


# ---------------------------------------------------------------------------
# Flow layout (responsive wrapping)
# ---------------------------------------------------------------------------

class FlowLayout(QLayout):
    def __init__(self, parent: QWidget | None = None, margin: int = 0, h_spacing: int = 8, v_spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h = h_spacing
        self._v = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item: QLayoutItem) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y = effective.x(), effective.y()
        line_height = 0
        for item in self._items:
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h
            if next_x - self._h > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y = y + line_height + self._v
                next_x = x + hint.width() + self._h
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_height = max(line_height, hint.height())
        return y + line_height - rect.y() + m.bottom()


# ---------------------------------------------------------------------------
# Toast notifications
# ---------------------------------------------------------------------------

class Toast(QFrame):
    """Floating transient message anchored to the bottom of the main window."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("toast")
        self.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 10, 12, 10)
        lay.setSpacing(10)
        self._icon = QLabel()
        self._icon.setFixedSize(16, 16)
        lay.addWidget(self._icon)
        self._label = QLabel("")
        self._label.setStyleSheet("color: #ECF1F8; font-size: 12.5px; font-weight: 500;")
        self._label.setWordWrap(False)
        lay.addWidget(self._label, 1)
        self._action = QPushButton("")
        self._action.setProperty("variant", "link")
        self._action.setCursor(Qt.PointingHandCursor)
        self._action.clicked.connect(self._run_action)
        self._action.hide()
        lay.addWidget(self._action)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(0.0)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setDuration(160)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fade_out)
        self._callback: Callable[[], None] | None = None
        self.hide()

    def show_message(
        self,
        text: str,
        kind: str = "info",
        *,
        action_label: str = "",
        action: Callable[[], None] | None = None,
        duration: int = 3600,
    ) -> None:
        icon_name, color = {
            "success": ("check", theme.SUCCESS),
            "error": ("alert", theme.DANGER),
            "warning": ("alert", theme.WARNING),
            "info": ("info", theme.ACCENT_HOVER),
        }.get(kind, ("info", theme.ACCENT_HOVER))
        self._icon.setPixmap(make_icon(icon_name, color, 16, 2.0).pixmap(16, 16))
        # Elide very long messages so the toast never spans the whole window.
        shown = text if len(text) <= 150 else text[:149] + "…"
        self._label.setText(shown)
        self._label.setToolTip(text)
        self._callback = action
        if action is not None and action_label:
            self._action.setText(action_label)
            self._action.show()
        else:
            self._action.hide()
        self.adjustSize()
        self._reposition()
        self.show()
        self.raise_()
        self._anim.stop()
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._timer.start(duration)

    def _run_action(self) -> None:
        cb = self._callback
        self._fade_out()
        if cb:
            cb()

    def _fade_out(self) -> None:
        self._timer.stop()
        self._anim.stop()
        self._anim.setStartValue(self._effect.opacity())
        self._anim.setEndValue(0.0)
        try:
            self._anim.finished.disconnect(self._after_fade)
        except (RuntimeError, TypeError):
            pass
        self._anim.finished.connect(self._after_fade)
        self._anim.start()

    def _after_fade(self) -> None:
        if self._effect.opacity() <= 0.02:
            self.hide()

    def _reposition(self) -> None:
        parent = self.parentWidget()
        if not parent:
            return
        width = min(self.sizeHint().width(), max(320, parent.width() - 80))
        self.setFixedWidth(width)
        self.adjustSize()
        self.move(max(16, (parent.width() - self.width()) // 2), max(16, parent.height() - self.height() - 26))


def toast(widget: QWidget, text: str, kind: str = "info", *, action_label: str = "", action: Callable[[], None] | None = None) -> None:
    """Show a toast on the top-level window that owns ``widget``."""
    win = widget.window() if widget is not None else None
    show = getattr(win, "show_toast", None)
    if callable(show):
        show(text, kind, action_label=action_label, action=action)
