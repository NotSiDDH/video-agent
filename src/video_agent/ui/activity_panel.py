"""Agent Activity panel: chronological, inspectable record of every step the agent takes."""

from __future__ import annotations

import json
import time
from html import escape
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .chat_panel import tool_icon_name
from .icons import icon_pixmap
from .widgets import ElidedLabel, GlassPanel, IconButton, Spinner, make_badge, set_prop


def _pretty(text: str, limit: int = 1600) -> str:
    if not text:
        return ""
    try:
        data = json.loads(text)
        out = json.dumps(data, ensure_ascii=False, indent=2)
    except Exception:
        out = text
    if len(out) > limit:
        out = out[: limit - 1] + "…"
    return out


class ToolActivityItem(QFrame):
    """One tool call: summary row + expandable arguments / result details."""

    def __init__(self, name: str, label: str, arguments: dict[str, Any] | None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.name = name
        self.setObjectName("activityItem")
        self.setStyleSheet(
            "QFrame#activityItem { background: rgba(255, 255, 255, 0.028); border: 1px solid rgba(255, 255, 255, 0.055); border-radius: 9px; }"
        )
        self._expanded = False
        self._outer = QVBoxLayout(self)
        self._outer.setContentsMargins(10, 7, 10, 7)
        self._outer.setSpacing(5)

        self._head = QHBoxLayout()
        self._head.setContentsMargins(0, 0, 0, 0)
        self._head.setSpacing(7)
        self._spinner = Spinner(size=14)
        self._icon = QLabel()
        self._icon.setFixedSize(15, 15)
        self._icon.setPixmap(icon_pixmap(tool_icon_name(name, arguments), theme.TEXT_2, 15, 1.8))
        self._head.addWidget(self._spinner, 0, Qt.AlignVCenter)
        self._head.addWidget(self._icon, 0, Qt.AlignVCenter)
        self._spinner.hide()
        self._label = ElidedLabel(label)
        self._label.setStyleSheet("color: #E2E8F2; font-size: 12.25px; font-weight: 560;")
        self._head.addWidget(self._label, 1)
        self._elapsed = QLabel("")
        self._elapsed.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 10.5px; font-family: 'JetBrains Mono', monospace;")
        self._head.addWidget(self._elapsed)
        self._result_icon = QLabel()
        self._result_icon.setFixedSize(15, 15)
        self._head.addWidget(self._result_icon)
        self._outer.addLayout(self._head)

        self._summary = QLabel("")
        self._summary.setWordWrap(False)
        self._summary.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px; padding-left: 22px;")
        self._summary.hide()
        self._outer.addWidget(self._summary)

        self._detail_host = QWidget()
        self._detail_host.setStyleSheet("background: transparent; border: none;")
        self._detail_layout = QVBoxLayout(self._detail_host)
        self._detail_layout.setContentsMargins(22, 2, 0, 2)
        self._detail_layout.setSpacing(4)
        arg_text = _pretty(json.dumps(arguments or {}, ensure_ascii=False))
        self._args_label = self._make_detail("Arguments", arg_text)
        self._result_label = self._make_detail("Result", "")
        self._result_label[1].hide()
        self._detail_host.hide()
        self._outer.addWidget(self._detail_host)
        self.setCursor(Qt.PointingHandCursor)
        self._has_result = False

    def _make_detail(self, title: str, body: str) -> tuple[QLabel, QLabel]:
        head = QLabel(title.upper())
        head.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 9.5px; font-weight: 700; letter-spacing: 1.1px;")
        body_label = QLabel(body)
        body_label.setWordWrap(True)
        body_label.setTextFormat(Qt.PlainText)
        body_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        body_label.setStyleSheet(
            "color: #B9C4D6; font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace; font-size: 10.5px; "
            "background: rgba(0, 0, 0, 0.28); border-radius: 6px; padding: 6px 7px;"
        )
        self._detail_layout.addWidget(head)
        self._detail_layout.addWidget(body_label)
        return head, body_label

    # -- updates ---------------------------------------------------------
    def set_running(self) -> None:
        self._spinner.show()
        self._spinner.start()
        self._icon.hide()
        self._result_icon.setPixmap(icon_pixmap("clock", theme.ACCENT_HOVER, 14, 1.9))

    def set_result(self, *, ok: bool, summary: str = "", elapsed_ms: int = 0, result_preview: str = "") -> None:
        self._spinner.stop()
        self._spinner.hide()
        self._icon.show()
        color = theme.SUCCESS if ok else theme.DANGER
        self._result_icon.setPixmap(icon_pixmap("check" if ok else "x", color, 15, 2.2))
        self._elapsed.setText(f"{elapsed_ms / 1000:.1f}s" if elapsed_ms >= 100 else f"{elapsed_ms}ms")
        if summary:
            text = summary.strip().splitlines()[0]
            if len(text) > 92:
                text = text[:91] + "…"
            self._summary.setText(text)
            self._summary.setStyleSheet(f"color: {theme.TEXT_3 if ok else theme.DANGER}; font-size: 11px; padding-left: 22px;")
            self._summary.show()
        if result_preview:
            self._result_label[0].show()
            self._result_label[1].setText(_pretty(result_preview))
            self._result_label[1].show()
            self._has_result = True
        if not ok:
            self.setStyleSheet(
                "QFrame#activityItem { background: rgba(244, 124, 124, 0.06); border: 1px solid rgba(244, 124, 124, 0.22); border-radius: 9px; }"
            )

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._expanded = not self._expanded
            self._detail_host.setVisible(self._expanded)
        super().mouseReleaseEvent(event)


class PlanActivity(QFrame):
    def __init__(self, steps: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("planActivity")
        self.setStyleSheet(
            "QFrame#planActivity { background: rgba(76, 141, 255, 0.055); border: 1px solid rgba(76, 141, 255, 0.20); border-radius: 10px; }"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(11, 9, 11, 9)
        lay.setSpacing(4)
        head = QLabel("PLAN")
        head.setStyleSheet("color: #9DBFFF; font-size: 9.5px; font-weight: 700; letter-spacing: 1.2px;")
        lay.addWidget(head)
        for idx, step in enumerate(steps, 1):
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(6)
            num = QLabel(f"{idx}.")
            num.setFixedWidth(16)
            num.setStyleSheet("color: #8FB3F5; font-size: 11px; font-weight: 650;")
            num.setAlignment(Qt.AlignRight | Qt.AlignTop)
            row.addWidget(num, 0, Qt.AlignTop)
            text = QLabel(str(step))
            text.setWordWrap(True)
            text.setStyleSheet("color: #D4DDEB; font-size: 11.5px;")
            row.addWidget(text, 1)
            lay.addLayout(row)


class ActivityPanel(GlassPanel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, radius=16, tone="panel", margins=(0, 0, 0, 0), spacing=0)
        self._items: list[QWidget] = []
        self._tools: dict[str, ToolActivityItem] = {}
        self._running = False
        self._started_at = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick)
        self._build_ui()
        self._show_empty()

    def _build_ui(self) -> None:
        header = QWidget()
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 13, 12, 11)
        hl.setSpacing(8)
        title = QLabel("Agent Activity")
        title.setProperty("role", "h1")
        hl.addWidget(title)
        hl.addStretch(1)
        self.elapsed_label = QLabel("")
        self.elapsed_label.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px; font-family: 'JetBrains Mono', monospace;")
        hl.addWidget(self.elapsed_label)
        self.status_badge = make_badge("Idle", "neutral")
        hl.addWidget(self.status_badge)
        self.layout().addWidget(header)
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        self.layout().addWidget(divider)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.host = QWidget()
        self.host.setStyleSheet("background: transparent;")
        self.list_layout = QVBoxLayout(self.host)
        self.list_layout.setContentsMargins(12, 12, 12, 12)
        self.list_layout.setSpacing(6)
        self.list_layout.addStretch(1)
        self.scroll.setWidget(self.host)
        self.layout().addWidget(self.scroll, 1)

    # -- helpers ---------------------------------------------------------
    def _show_empty(self) -> None:
        self._empty = QLabel(
            "No activity yet.\nEvery plan, tool call and result from your conversation with the director will be recorded here — click any step to inspect its arguments and output."
        )
        self._empty.setWordWrap(True)
        self._empty.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self._empty.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 12px; line-height: 1.55; padding: 8px 6px;")
        self.list_layout.insertWidget(0, self._empty)

    def _hide_empty(self) -> None:
        if getattr(self, "_empty", None) is not None:
            self._empty.hide()

    def _append(self, widget: QWidget) -> None:
        self._hide_empty()
        self.list_layout.insertWidget(self.list_layout.count() - 1, widget)
        self._items.append(widget)
        # Cap the visual log to keep the widget tree light.
        while len(self._items) > 220:
            old = self._items.pop(0)
            old.setParent(None)
            old.deleteLater()
        self._scroll_bottom()

    def _scroll_bottom(self) -> None:
        def do_scroll() -> None:
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())

        QTimer.singleShot(0, do_scroll)
        QTimer.singleShot(60, do_scroll)

    def _set_badge(self, text: str, kind: str) -> None:
        self.status_badge.setText(text)
        set_prop(self.status_badge, "badge", kind)

    def _tick(self) -> None:
        if self._running:
            secs = int(time.time() - self._started_at)
            self.elapsed_label.setText(f"{secs // 60}:{secs % 60:02d}")

    # -- lifecycle -------------------------------------------------------
    def clear(self) -> None:
        for widget in self._items:
            widget.setParent(None)
            widget.deleteLater()
        self._items.clear()
        self._tools.clear()
        self._running = False
        self._timer.stop()
        self.elapsed_label.setText("")
        self._set_badge("Idle", "neutral")
        if getattr(self, "_empty", None) is None:
            self._show_empty()
        else:
            self._empty.show()

    def begin_run(self, request: str) -> None:
        self._hide_empty()
        self._running = True
        self._started_at = time.time()
        self.elapsed_label.setText("0:00")
        self._timer.start()
        self._set_badge("Thinking", "accent")
        # Run separator
        sep = QFrame()
        sep.setStyleSheet("background: transparent;")
        sl = QHBoxLayout(sep)
        sl.setContentsMargins(2, 8, 2, 2)
        sl.setSpacing(8)
        stamp = time.strftime("%H:%M")
        tag = QLabel(f"RUN · {stamp}")
        tag.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 9.5px; font-weight: 700; letter-spacing: 1.2px;")
        sl.addWidget(tag)
        req = ElidedLabel(request)
        req.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 11.5px;")
        sl.addWidget(req, 1)
        self._append(sep)

    def finish_run(self, result: dict[str, Any]) -> None:
        self._running = False
        self._timer.stop()
        secs = int(round(float(result.get("duration") or (time.time() - self._started_at))))
        self.elapsed_label.setText(f"{secs // 60}:{secs % 60:02d}")
        if result.get("cancelled"):
            self._set_badge("Stopped", "warning")
        elif result.get("error"):
            self._set_badge("Error", "danger")
        else:
            self._set_badge("Done", "success")

    def set_status(self, status: str, label: str) -> None:
        if status == "thinking":
            self._set_badge("Thinking", "accent")
        elif status == "executing":
            short = label if len(label) <= 30 else label[:29] + "…"
            self._set_badge(short, "accent")
        elif status == "cancelled":
            self._set_badge("Stopped", "warning")
        elif status == "error":
            self._set_badge("Error", "danger")

    def add_plan(self, steps: list[str]) -> None:
        if not steps:
            return
        self._append(PlanActivity([str(s) for s in steps]))

    def tool_started(self, call_id: str, name: str, label: str, arguments: dict[str, Any] | None = None) -> None:
        item = ToolActivityItem(name, label, arguments or {})
        self._tools[call_id] = item
        self._append(item)
        item.set_running()

    def tool_finished(
        self,
        call_id: str,
        *,
        name: str = "",
        ok: bool = True,
        label: str = "",
        summary: str = "",
        elapsed_ms: int = 0,
        result_preview: str = "",
    ) -> None:
        item = self._tools.get(call_id)
        if item is None:
            item = ToolActivityItem(name, label or name, {})
            self._tools[call_id] = item
            self._append(item)
        item.set_result(ok=ok, summary=summary, elapsed_ms=elapsed_ms, result_preview=result_preview)

    def add_error(self, text: str) -> None:
        frame = QFrame()
        frame.setObjectName("errorBox")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(7)
        ic = QLabel()
        ic.setPixmap(icon_pixmap("alert", theme.DANGER, 15, 2.0))
        lay.addWidget(ic, 0, Qt.AlignTop)
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: #FFC1C1; font-size: 12px;")
        lay.addWidget(lbl, 1)
        self._append(frame)
