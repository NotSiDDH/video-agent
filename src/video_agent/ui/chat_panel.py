"""AI chat panel — the primary workspace of the studio."""

from __future__ import annotations

import time
from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QKeyEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from . import theme
from .icons import icon_pixmap, make_icon
from .markdown import markdown_to_html
from .widgets import ClickableFrame, ElidedLabel, GlassPanel, IconButton, Spinner, TextButton, make_badge, repolish, set_prop, toast


TOOL_ICONS: dict[str, str] = {
    "render_preview": "film",
    "render_final": "film",
    "check_quality": "shield",
    "list_renders": "film",
    "import_media": "upload",
    "download_media": "download",
    "list_media": "list",
    "inspect_media": "eye",
    "analyze_media": "eye",
    "transcribe_media": "captions",
    "import_subtitles": "captions",
    "set_captions": "captions",
    "add_clip": "scissors",
    "update_clip": "scissors",
    "remove_clip": "scissors",
    "split_clip": "scissors",
    "reorder_clips": "scissors",
    "set_transition": "wand",
    "add_audio": "music",
    "update_audio": "music",
    "remove_audio": "music",
    "add_graphic": "wand",
    "update_graphic": "wand",
    "remove_graphic": "wand",
    "add_overlay": "image",
    "remove_overlay": "image",
    "update_plan": "list",
    "update_project_settings": "sliders",
    "get_project": "info",
    "read_project_file": "file",
    "list_project_files": "file",
    "list_skills": "skills",
    "read_skill": "book",
    "create_checkpoint": "clock",
    "restore_checkpoint": "clock",
    "remember": "book",
    "get_history": "list",
    "get_agent_log": "terminal",
}


def tool_icon_name(name: str, arguments: dict[str, Any] | None = None) -> str:
    if name == "add_graphic" and arguments:
        return "wand"
    return TOOL_ICONS.get(name, "bolt")


SUGGESTIONS_EMPTY = [
    ("Assemble a first cut from my media and add a cinematic title", "Start from scratch"),
    ("Make a 20-second vertical teaser with captions and a music bed", "Short-form cut"),
    ("Analyze my footage, pick the strongest moments and tighten the pacing", "Director's pass"),
]


def project_suggestions(project: dict[str, Any] | None) -> list[tuple[str, str]]:
    if not project:
        return SUGGESTIONS_EMPTY
    clips = project.get("timeline", {}).get("clips") or []
    media = project.get("media") or []
    if not clips and not media:
        return SUGGESTIONS_EMPTY
    if not clips:
        return [
            ("Assemble my media into a first cut with a title and music", "First assembly"),
            ("Make a 20-second teaser with a cinematic title", "Teaser"),
            ("Turn it into a vertical 9:16 film with captions", "Vertical cut"),
        ]
    has_captions = bool((project.get("timeline", {}).get("captions") or {}).get("enabled"))
    has_music = bool(project.get("timeline", {}).get("audio"))
    out: list[tuple[str, str]] = []
    if not has_captions:
        out.append(("Add captions and tighten the pacing", "Polish"))
    if not has_music:
        out.append(("Add a ducked music bed at low volume", "Sound"))
    out.append(("Make it vertical (9:16) and re-render the final video", "Reframe"))
    out.append(("Render a fresh preview so I can review it", "Preview"))
    return out[:4]


class ComposerEdit(QPlainTextEdit):
    submitted = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText("Describe the edit…  e.g. “Make a 20-second teaser with captions and a music bed”")
        self.setFrameShape(QFrame.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet(
            "QPlainTextEdit { background: transparent; border: none; padding: 0px; color: #F2F5FA; font-size: 13.5px; }"
        )
        self.setFixedHeight(46)
        self.textChanged.connect(self._autosize)
        self.setTabChangesFocus(True)

    def _autosize(self) -> None:
        doc_h = self.document().size().height()
        target = int(min(132, max(46, doc_h * self.fontMetrics().lineSpacing() + 12)))
        if abs(target - self.height()) > 1:
            self.setFixedHeight(target)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if self.isReadOnly():
            super().keyPressEvent(event)
            return
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (event.modifiers() & Qt.ShiftModifier):
            self.submitted.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class Bubble(QFrame):
    """Chat message bubble with plain-text copy support."""

    def __init__(self, role: str, text: str, *, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.plain_text = text
        self.setProperty("bubble", role)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(13, 10, 13, 8)
        lay.setSpacing(4)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.RichText)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.label.setOpenExternalLinks(False)
        self.label.linkActivated.connect(lambda url: QDesktopServices.openUrl(QUrl(url)))
        if role == "user":
            from html import escape

            self.label.setTextFormat(Qt.PlainText)
            self.label.setText(text)
            self.label.setStyleSheet("color: #F4F7FC; font-size: 13.5px;")
        else:
            self.label.setText(markdown_to_html(text))
            self.label.setStyleSheet("color: #E8EDF5; font-size: 13.5px;")
        lay.addWidget(self.label)
        if role == "assistant":
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addStretch(1)
            self.copy_btn = IconButton("copy", "Copy message", size=22, icon_size=13)
            self.copy_btn.clicked.connect(self._copy)
            row.addWidget(self.copy_btn)
            lay.addLayout(row)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
        self._max_width = 520
        self.setMaximumWidth(self._max_width)

    def set_max_width(self, width: int) -> None:
        self._max_width = max(240, width)
        self.setMaximumWidth(self._max_width)
        self.label.setMaximumWidth(self._max_width - 28)

    def _copy(self) -> None:
        QApplication.clipboard().setText(self.plain_text)
        self.copy_btn.set_icon("check")
        QTimer.singleShot(1300, lambda: self.copy_btn.set_icon("copy"))


class ToolRow(QFrame):
    def __init__(self, name: str, label: str, *, ok: bool | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 6, 2)
        lay.setSpacing(7)
        self.icon = QLabel()
        self.icon.setFixedSize(15, 15)
        self.icon.setPixmap(make_icon(tool_icon_name(name), theme.TEXT_3, 14, 1.8).pixmap(14, 14))
        lay.addWidget(self.icon, 0, Qt.AlignVCenter)
        self.label = ElidedLabel(label)
        self.label.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 12px;")
        lay.addWidget(self.label, 1)
        self.meta = QLabel("")
        self.meta.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        lay.addWidget(self.meta, 0)
        self.set_result(ok, 0)

    def set_result(self, ok: bool | None, elapsed_ms: int) -> None:
        if ok is None:
            self.icon.setPixmap(make_icon(tool_icon_name(""), theme.ACCENT_HOVER, 14, 1.9).pixmap(14, 14))
            self.meta.setText("")
            return
        color = theme.SUCCESS if ok else theme.DANGER
        self.icon.setPixmap(make_icon("check" if ok else "x", color, 14, 2.0).pixmap(14, 14))
        text = f"{elapsed_ms / 1000:.1f}s" if elapsed_ms >= 100 else ""
        self.meta.setText(text)


class ChatPanel(GlassPanel):
    submitted = Signal(str)
    stop_requested = Signal()
    import_requested = Signal()
    clear_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, radius=16, tone="panel", margins=(0, 0, 0, 0), spacing=0)
        self._running = False
        self._project: dict[str, Any] | None = None
        self._bubbles: list[Bubble] = []
        self._tool_rows: dict[str, ToolRow] = {}
        self._started_at = 0.0
        self._welcome: QWidget | None = None
        self._live_row: QFrame | None = None
        self._live_label: ElidedLabel | None = None
        self._live_elapsed: QLabel | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self._tick)
        self._turn_has_content = False
        self._build_ui()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        # Header
        header = QWidget()
        hl = QHBoxLayout(header)
        hl.setContentsMargins(20, 15, 14, 13)
        hl.setSpacing(9)
        title = QLabel("Director")
        title.setProperty("role", "h1")
        hl.addWidget(title)
        self.status_chip = QFrame()
        self.status_chip.setProperty("pill", "true")
        sl = QHBoxLayout(self.status_chip)
        sl.setContentsMargins(8, 3, 10, 3)
        sl.setSpacing(6)
        self.status_dot = QLabel("●")
        self.status_dot.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 8px;")
        sl.addWidget(self.status_dot)
        self.status_text = QLabel("Ready")
        self.status_text.setProperty("pillText", "true")
        sl.addWidget(self.status_text)
        hl.addWidget(self.status_chip)
        hl.addStretch(1)
        self.clear_btn = IconButton("trash", "Clear conversation", size=28, icon_size=15)
        self.clear_btn.clicked.connect(self.clear_requested.emit)
        hl.addWidget(self.clear_btn)
        self.layout().addWidget(header)
        divider = QFrame()
        divider.setObjectName("divider")
        divider.setFixedHeight(1)
        self.layout().addWidget(divider)

        # Messages
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.messages_host = QWidget()
        self.messages_host.setStyleSheet("background: transparent;")
        self.messages = QVBoxLayout(self.messages_host)
        self.messages.setContentsMargins(18, 16, 18, 14)
        self.messages.setSpacing(10)
        self.messages.addStretch(1)
        self.scroll.setWidget(self.messages_host)
        self.layout().addWidget(self.scroll, 1)

        # Composer
        composer_wrap = QWidget()
        cl = QVBoxLayout(composer_wrap)
        cl.setContentsMargins(14, 8, 14, 14)
        cl.setSpacing(8)
        self.composer = QFrame()
        self.composer.setProperty("card", "true")
        cml = QVBoxLayout(self.composer)
        cml.setContentsMargins(13, 10, 10, 9)
        cml.setSpacing(6)
        self.edit = ComposerEdit()
        self.edit.submitted.connect(self._on_submit)
        cml.addWidget(self.edit)
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(6)
        self.attach_btn = IconButton("upload", "Import media…", size=28, icon_size=15)
        self.attach_btn.clicked.connect(self.import_requested.emit)
        footer.addWidget(self.attach_btn)
        hint = QLabel("Enter to send · Shift+Enter for a new line")
        hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        footer.addWidget(hint)
        footer.addStretch(1)
        self.send_btn = TextButton("Send", icon_name="send", variant="primary")
        self.send_btn.setIcon(make_icon("send", "#FFFFFF", 14, 2.0))
        self.send_btn.setIconSize(QSize(14, 14))
        self.send_btn.setMinimumWidth(92)
        self.send_btn.clicked.connect(self._on_submit)
        footer.addWidget(self.send_btn)
        cml.addLayout(footer)
        cl.addWidget(self.composer)
        self.layout().addWidget(composer_wrap)

    # -- welcome state ---------------------------------------------------
    def _clear_messages(self) -> None:
        while self.messages.count() > 1:
            item = self.messages.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._bubbles.clear()
        self._tool_rows.clear()
        self._welcome = None
        self._live_row = None

    def _insert(self, widget: QWidget) -> None:
        self.messages.insertWidget(self.messages.count() - 1, widget)

    def _show_welcome(self) -> None:
        if self._welcome is not None:
            return
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(4, 18, 4, 8)
        wl.setSpacing(0)
        eyebrow = QLabel("AUTEUR DIRECTOR")
        eyebrow.setProperty("role", "eyebrow")
        wl.addWidget(eyebrow)
        wl.addSpacing(8)
        head = QLabel("What are we making?")
        head.setProperty("role", "display")
        head.setWordWrap(True)
        wl.addWidget(head)
        wl.addSpacing(6)
        body = QLabel(
            "Describe the edit in your own words. The director inspects your media, plans the cut, "
            "calls real editing tools, renders a preview, checks the result and fixes what isn't right before delivering the final film."
        )
        body.setWordWrap(True)
        body.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; line-height: 1.5;")
        wl.addWidget(body)
        wl.addSpacing(18)
        for text, tag in project_suggestions(self._project):
            card = ClickableFrame()
            card.setObjectName("suggestCard")
            card.setCursor(Qt.PointingHandCursor)
            card.setStyleSheet(
                "QFrame#suggestCard { background: rgba(255,255,255,0.035); border: 1px solid rgba(255,255,255,0.085); border-radius: 11px; }"
                "QFrame#suggestCard:hover { border-color: rgba(76,141,255,0.5); background: rgba(76,141,255,0.10); }"
            )
            card.setToolTip(f"{tag} — click to send")
            cl = QHBoxLayout(card)
            cl.setContentsMargins(11, 9, 12, 9)
            cl.setSpacing(9)
            ic = QLabel()
            ic.setFixedSize(16, 16)
            ic.setPixmap(icon_pixmap("wand", theme.ACCENT_HOVER, 15, 1.8))
            ic.setStyleSheet("background: transparent; border: none;")
            cl.addWidget(ic, 0, Qt.AlignTop)
            lbl = QLabel(text)
            lbl.setWordWrap(True)
            lbl.setStyleSheet("color: #DCE3EE; font-size: 12.5px; font-weight: 500; background: transparent; border: none;")
            cl.addWidget(lbl, 1)
            card.clicked.connect(lambda t=text: self._send_text(t))
            wl.addWidget(card)
            wl.addSpacing(7)
        wl.addSpacing(6)
        foot = QLabel("The director checkpoints the project before every change, so ask for tweaks freely.")
        foot.setWordWrap(True)
        foot.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px;")
        wl.addWidget(foot)
        self._welcome = wrap
        self._insert(wrap)

    # -- public API ------------------------------------------------------
    def set_project(self, project: dict[str, Any] | None, history_entries: list[dict[str, Any]] | None = None) -> None:
        self._project = project
        self._clear_messages()
        self._running = False
        self._live_row = None
        self._set_composer_mode(False)
        self.status_text.setText("Ready")
        self.status_dot.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 8px;")
        entries = history_entries or []
        if not entries:
            self._show_welcome()
        else:
            for entry in entries:
                role = entry.get("role")
                if role == "user":
                    self._append_bubble("user", str(entry.get("text") or ""))
                elif role == "assistant":
                    self._append_bubble("assistant", str(entry.get("text") or ""))
                elif role == "tool":
                    self._append_tool_row_static(str(entry.get("name") or ""), str(entry.get("label") or ""), bool(entry.get("ok", True)))
        self.clear_btn.setEnabled(bool(entries))
        self._scroll_to_bottom()

    def set_running(self, running: bool) -> None:
        self._running = running
        self._set_composer_mode(running)
        if running:
            self._started_at = time.time()
            self._turn_has_content = False
            if self._welcome is not None:
                self._welcome.setVisible(False)
            self._ensure_live_row()
            self._timer.start()
            self._set_status("thinking", "Thinking", theme.ACCENT_HOVER)
            self.clear_btn.setEnabled(False)
        else:
            self._timer.stop()
            if self._live_row is not None:
                self._live_row.setVisible(False)
            self._set_composer_mode(False)
            self.clear_btn.setEnabled(bool(self._bubbles))

    def _set_composer_mode(self, running: bool) -> None:
        if running:
            self.send_btn.setText("Stop")
            self.send_btn.setProperty("variant", "danger")
            self.send_btn.setIcon(make_icon("stop", "#FFB1B1", 13, 1.5))
        else:
            self.send_btn.setText("Send")
            self.send_btn.setProperty("variant", "primary")
            self.send_btn.setIcon(make_icon("send", "#FFFFFF", 14, 2.0))
        repolish(self.send_btn)
        self.edit.setReadOnly(running)
        self.attach_btn.setEnabled(not running)
        self.send_btn.setEnabled(True)

    def set_status(self, status: str, label: str) -> None:
        color = {
            "thinking": theme.ACCENT_HOVER,
            "executing": theme.ACCENT_HOVER,
            "cancelled": theme.WARNING,
            "error": theme.DANGER,
            "done": theme.SUCCESS,
        }.get(status, theme.ACCENT_HOVER)
        self._set_status(status, label, color)

    def _set_status(self, status: str, label: str, color: str) -> None:
        self.status_dot.setStyleSheet(f"color: {color}; font-size: 8px;")
        short = label if len(label) <= 34 else label[:33] + "…"
        self.status_text.setText(short)
        self.status_chip.setToolTip(label)
        if self._live_label is not None and status in {"thinking", "executing"}:
            self._live_label.setFullText(label)

    def finish_run(self, result: dict[str, Any] | None = None) -> None:
        """Called after the run ends; ``result`` is the agent's run summary dict."""
        self._timer.stop()
        self._running = False
        self._set_composer_mode(False)
        if self._live_row is not None:
            self._live_row.setVisible(False)
        if result is None:
            return
        if result.get("cancelled"):
            self._set_status("cancelled", "Stopped", theme.WARNING)
            self._append_note("Stopped. Everything completed before stopping has been saved as a checkpoint-ready state.", "note")
        elif result.get("error"):
            self._set_status("error", "Error", theme.DANGER)
        else:
            self._set_status("done", f"Done · {result.get('tool_count', 0)} steps · {float(result.get('duration') or 0.0):.0f}s", theme.SUCCESS)
        self.clear_btn.setEnabled(bool(self._bubbles))
        self._scroll_to_bottom()

    def add_user_message(self, text: str) -> None:
        self._append_bubble("user", text)
        self._scroll_to_bottom()

    def add_assistant_message(self, text: str, *, final: bool = False) -> None:
        if not text.strip():
            return
        self._append_bubble("assistant", text.strip())
        self._scroll_to_bottom()

    def add_error(self, text: str) -> None:
        self._append_note(text, "error")
        self._set_status("error", "Error", theme.DANGER)
        self._scroll_to_bottom()

    def add_note(self, text: str, kind: str = "note") -> None:
        self._append_note(text, kind)
        self._scroll_to_bottom()

    def add_plan(self, steps: list[str]) -> None:
        if not steps:
            return
        card = QFrame()
        card.setProperty("card", "true")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(14, 11, 14, 12)
        cl.setSpacing(6)
        head = QLabel("PLAN")
        head.setProperty("role", "eyebrow")
        cl.addWidget(head)
        for idx, step in enumerate(steps, 1):
            row = QHBoxLayout()
            row.setSpacing(8)
            num = QLabel(f"{idx:02d}")
            num.setStyleSheet(f"color: {theme.ACCENT_HOVER}; font-size: 11px; font-weight: 700; font-family: 'JetBrains Mono', monospace;")
            num.setFixedWidth(22)
            row.addWidget(num, 0, Qt.AlignTop)
            text = QLabel(str(step))
            text.setWordWrap(True)
            text.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12.5px;")
            text.setTextInteractionFlags(Qt.TextSelectableByMouse)
            row.addWidget(text, 1)
            cl.addLayout(row)
        self._insert(card)
        self._scroll_to_bottom()

    def register_tool(self, call_id: str, name: str, label: str) -> None:
        row = ToolRow(name, label, ok=None)
        self._tool_rows[call_id] = row
        self._insert(row)
        self._scroll_to_bottom()

    def finish_tool(self, call_id: str, *, ok: bool, summary: str = "", elapsed_ms: int = 0) -> None:
        row = self._tool_rows.get(call_id)
        if row is not None:
            row.set_result(ok, elapsed_ms)
            if not ok and summary:
                row.label.setToolTip(summary)
                row.label.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")

    def set_tool_label(self, label: str) -> None:
        if self._live_label is not None:
            self._live_label.setFullText(label)

    # -- internals -------------------------------------------------------
    def _ensure_live_row(self) -> None:
        if self._live_row is not None:
            self._live_row.setVisible(True)
            return
        row = QFrame()
        row.setStyleSheet("background: transparent;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(6, 4, 6, 4)
        rl.setSpacing(8)
        spinner = Spinner(size=15)
        rl.addWidget(spinner, 0, Qt.AlignVCenter)
        self._live_label = ElidedLabel("Thinking")
        self._live_label.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12.5px;")
        rl.addWidget(self._live_label, 1)
        self._live_elapsed = QLabel("0:00")
        self._live_elapsed.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px; font-family: 'JetBrains Mono', monospace;")
        rl.addWidget(self._live_elapsed, 0)
        self._live_row = row
        self._insert(row)

    def _tick(self) -> None:
        if self._live_elapsed is not None and self._running:
            secs = int(time.time() - self._started_at)
            self._live_elapsed.setText(f"{secs // 60}:{secs % 60:02d}")

    def _append_bubble(self, role: str, text: str) -> Bubble:
        if not text.strip():
            text = "…"
        bubble = Bubble("user" if role == "user" else "assistant", text)
        bubble.set_max_width(self._bubble_width())
        self._bubbles.append(bubble)
        if role == "user":
            row = QWidget()
            row.setStyleSheet("background: transparent;")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(46, 0, 0, 0)
            rl.setSpacing(0)
            rl.addStretch(1)
            rl.addWidget(bubble)
            self._insert(row)
            bubble._row = row  # type: ignore[attr-defined]
        else:
            row = QWidget()
            row.setStyleSheet("background: transparent;")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(0, 0, 24, 0)
            rl.setSpacing(9)
            avatar = QFrame()
            avatar.setObjectName("avatar")
            avatar.setFixedSize(26, 26)
            al = QVBoxLayout(avatar)
            al.setContentsMargins(0, 0, 0, 0)
            letter = QLabel("A")
            letter.setObjectName("avatarLetter")
            letter.setAlignment(Qt.AlignCenter)
            al.addWidget(letter)
            rl.addWidget(avatar, 0, Qt.AlignTop)
            rl.addWidget(bubble, 0, Qt.AlignTop)
            rl.addStretch(1)
            self._insert(row)
            bubble._row = row  # type: ignore[attr-defined]
        self._turn_has_content = True
        return bubble

    def _append_tool_row_static(self, name: str, label: str, ok: bool) -> None:
        row = ToolRow(name, label, ok=ok)
        self._insert(row)

    def _append_note(self, text: str, kind: str) -> None:
        frame = QFrame()
        frame.setProperty("bubble", "error" if kind == "error" else "note")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(8)
        icon = QLabel()
        icon.setPixmap(make_icon("alert" if kind == "error" else "info", theme.DANGER if kind == "error" else theme.WARNING, 15, 2.0).pixmap(15, 15))
        lay.addWidget(icon, 0, Qt.AlignTop)
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setStyleSheet(f"color: {'#FFC0C0' if kind == 'error' else '#EBD3A6'}; font-size: 12.5px;")
        lay.addWidget(label, 1)
        self._insert(frame)

    def _bubble_width(self) -> int:
        vw = self.scroll.viewport().width() if self.scroll.viewport().width() > 50 else 520
        return int(max(260, min(680, vw * 0.88)))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        width = self._bubble_width()
        for bubble in self._bubbles:
            bubble.set_max_width(width)

    def _scroll_to_bottom(self) -> None:
        def do_scroll() -> None:
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())

        QTimer.singleShot(0, do_scroll)
        QTimer.singleShot(60, do_scroll)

    # -- submit ----------------------------------------------------------
    def _on_submit(self) -> None:
        if self._running:
            self.stop_requested.emit()
            return
        text = self.edit.toPlainText().strip()
        if not text:
            return
        self._send_text(text)

    def _send_text(self, text: str) -> None:
        if self._running:
            return
        self.edit.clear()
        self.submitted.emit(text)

    def focus_composer(self) -> None:
        self.edit.setFocus()
