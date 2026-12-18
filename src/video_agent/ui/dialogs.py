"""Modal dialogs: new project, confirmations, text prompts and skill install review."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..project import ASPECT_PRESETS
from . import theme
from .widgets import ClickableFrame, GlassPanel, TextButton, h_line, make_label, set_prop


ASPECT_META: list[tuple[str, str, str]] = [
    ("16:9", "Landscape", "YouTube · web · presentations"),
    ("9:16", "Vertical", "TikTok · Reels · Shorts"),
    ("1:1", "Square", "Feed posts · carousels"),
    ("4:5", "Portrait", "Instagram feed"),
    ("4:3", "Classic", "Archival · slides"),
    ("21:9", "Cinematic", "Widescreen films"),
]

FPS_CHOICES = [24, 25, 30, 50, 60]


def aspect_pixmap(aspect: str, color: str = theme.TEXT, width: int = 30, height: int = 24) -> QPixmap:
    w, h = ASPECT_PRESETS.get(aspect, (16, 9))
    ratio = w / float(h)
    box_w, box_h = float(width - 4), float(height - 4)
    if ratio >= box_w / box_h:
        rw, rh = box_w, box_w / ratio
    else:
        rh, rw = box_h, box_h * ratio
    pm = QPixmap(width * 2, height * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing, True)
    pen = QPen(QColor(color), 1.6)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    rect = QRectF((width - rw) / 2.0, (height - rh) / 2.0, rw, rh)
    painter.drawRoundedRect(rect, 2.0, 2.0)
    painter.end()
    return pm


class AspectOption(ClickableFrame):
    def __init__(self, aspect: str, name: str, note: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.aspect = aspect
        self.setObjectName("choiceCard")
        self.setProperty("selected", False)
        self.setMinimumHeight(58)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 9, 12, 9)
        lay.setSpacing(10)
        self._icon = QLabel()
        self._icon.setFixedSize(30, 24)
        self._icon.setPixmap(aspect_pixmap(aspect, theme.TEXT_2))
        lay.addWidget(self._icon)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        self._name = QLabel(name)
        self._name.setStyleSheet("font-size: 13px; font-weight: 620; color: #F2F5FA;")
        self._ratio = QLabel(f"{aspect}" + (f" · {note}" if note else ""))
        self._ratio.setStyleSheet(f"font-size: 11px; color: {theme.TEXT_3};")
        self._ratio.setWordWrap(True)
        col.addWidget(self._name)
        col.addWidget(self._ratio)
        lay.addLayout(col, 1)

    def set_selected(self, selected: bool) -> None:
        self.setProperty("selected", bool(selected))
        color = theme.ACCENT_HOVER if selected else theme.TEXT_2
        self._icon.setPixmap(aspect_pixmap(self.aspect, color))
        self._name.setStyleSheet(f"font-size: 13px; font-weight: 620; color: {theme.TEXT};")
        from .widgets import repolish

        repolish(self)


class AspectPicker(QWidget):
    changed = Signal(str)

    def __init__(
        self,
        current: str = "16:9",
        *,
        options: list[tuple[str, str, str]] | None = None,
        columns: int = 3,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._value = current if any(a == current for a, _, _ in (options or ASPECT_META)) else "16:9"
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        self._cards: dict[str, AspectOption] = {}
        meta = options or ASPECT_META
        for idx, (aspect, name, note) in enumerate(meta):
            card = AspectOption(aspect, name, note)
            card.clicked.connect(lambda a=aspect: self.set_value(a, emit=True))
            grid.addWidget(card, idx // columns, idx % columns)
            self._cards[aspect] = card
        self.set_value(self._value)

    def value(self) -> str:
        return self._value

    def set_value(self, aspect: str, *, emit: bool = False) -> None:
        if aspect not in self._cards:
            return
        changed = aspect != self._value
        self._value = aspect
        for key, card in self._cards.items():
            card.set_selected(key == aspect)
        if emit and changed:
            self.changed.emit(aspect)


class DialogBase(QDialog):
    """Consistent dialog chrome: display title, subtitle, body and footer."""

    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        subtitle: str = "",
        *,
        width: int = 520,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setMinimumWidth(width)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 22, 24, 20)
        outer.setSpacing(0)

        eyebrow = QLabel("AUTEUR")
        eyebrow.setProperty("role", "eyebrow")
        outer.addWidget(eyebrow)
        outer.addSpacing(6)
        heading = QLabel(title)
        heading.setProperty("role", "displayMid")
        outer.addWidget(heading)
        if subtitle:
            outer.addSpacing(4)
            sub = QLabel(subtitle)
            sub.setProperty("role", "muted")
            sub.setWordWrap(True)
            outer.addWidget(sub)
        outer.addSpacing(16)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(10)
        outer.addLayout(self.body)
        outer.addSpacing(18)
        self.footer = QHBoxLayout()
        self.footer.setContentsMargins(0, 0, 0, 0)
        self.footer.setSpacing(8)
        outer.addLayout(self.footer)


class NewProjectDialog(DialogBase):
    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        default_aspect: str = "16:9",
        default_fps: int = 30,
        workspace: str = "",
        title: str = "New project",
        subtitle: str = "",
        ok_label: str = "Create project",
    ) -> None:
        super().__init__(
            parent,
            title,
            subtitle or "Name the film, choose its canvas. You can change aspect ratio later by asking the director.",
            width=600,
        )
        self.data: dict[str, Any] | None = None

        name_label = QLabel("Project name")
        name_label.setProperty("role", "fieldLabel")
        self.body.addWidget(name_label)
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("e.g. Solstice — Launch Film")
        self.name_edit.setMaxLength(90)
        self.body.addWidget(self.name_edit)

        desc_label = QLabel("Brief (optional)")
        desc_label.setProperty("role", "fieldLabel")
        self.body.addSpacing(2)
        self.body.addWidget(desc_label)
        self.desc_edit = QLineEdit()
        self.desc_edit.setPlaceholderText("Audience, tone, length, where it will be published…")
        self.body.addWidget(self.desc_edit)

        row = QHBoxLayout()
        row.setSpacing(14)
        canvas_col = QVBoxLayout()
        canvas_col.setSpacing(6)
        canvas_label = QLabel("Canvas")
        canvas_label.setProperty("role", "fieldLabel")
        canvas_col.addWidget(canvas_label)
        self.aspect_picker = AspectPicker(default_aspect, columns=3)
        canvas_col.addWidget(self.aspect_picker)
        row.addLayout(canvas_col, 1)

        fps_col = QVBoxLayout()
        fps_col.setSpacing(6)
        fps_label = QLabel("Frame rate")
        fps_label.setProperty("role", "fieldLabel")
        fps_col.addWidget(fps_label)
        self.fps_combo = QComboBox()
        for fps in FPS_CHOICES:
            self.fps_combo.addItem(f"{fps} fps" + (" · standard" if fps == 30 else ""), fps)
        idx = self.fps_combo.findData(int(default_fps))
        self.fps_combo.setCurrentIndex(idx if idx >= 0 else 2)
        fps_col.addWidget(self.fps_combo)
        fps_hint = QLabel("30 fps suits most web video.\n24 for a filmic cadence.")
        fps_hint.setProperty("role", "tiny")
        fps_col.addWidget(fps_hint)
        fps_col.addStretch(1)
        row.addLayout(fps_col, 0)
        self.body.addSpacing(4)
        self.body.addLayout(row)

        if workspace:
            ws = QLabel(f"Location  ·  {workspace}")
            ws.setProperty("role", "tiny")
            ws.setWordWrap(True)
            self.body.addSpacing(2)
            self.body.addWidget(ws)

        self.footer.addStretch(1)
        cancel = TextButton("Cancel", variant="ghost")
        cancel.clicked.connect(self.reject)
        self.footer.addWidget(cancel)
        self.create_btn = TextButton(ok_label, variant="primary")
        self.create_btn.setDefault(True)
        self.create_btn.setEnabled(False)
        self.create_btn.clicked.connect(self._accept)
        self.footer.addWidget(self.create_btn)
        self.name_edit.textChanged.connect(lambda t: self.create_btn.setEnabled(bool(t.strip())))
        self.name_edit.setFocus()

    def _accept(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            return
        self.data = {
            "name": name,
            "description": self.desc_edit.text().strip(),
            "aspect": self.aspect_picker.value(),
            "fps": int(self.fps_combo.currentData() or 30),
        }
        self.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and self.create_btn.isEnabled():
            self._accept()
            return
        super().keyPressEvent(event)


class ConfirmDialog(DialogBase):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        message: str,
        *,
        confirm_label: str = "Confirm",
        cancel_label: str = "Cancel",
        danger: bool = False,
    ) -> None:
        super().__init__(parent, title, "", width=440)
        msg = QLabel(message)
        msg.setWordWrap(True)
        msg.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; line-height: 1.45;")
        self.body.addWidget(msg)
        self.footer.addStretch(1)
        cancel = TextButton(cancel_label, variant="ghost")
        cancel.clicked.connect(self.reject)
        self.footer.addWidget(cancel)
        confirm = TextButton(confirm_label, variant="danger" if danger else "primary")
        confirm.setDefault(True)
        confirm.clicked.connect(self.accept)
        self.footer.addWidget(confirm)


def confirm(
    parent: QWidget | None,
    title: str,
    message: str,
    *,
    confirm_label: str = "Confirm",
    cancel_label: str = "Cancel",
    danger: bool = False,
) -> bool:
    dlg = ConfirmDialog(parent, title, message, confirm_label=confirm_label, cancel_label=cancel_label, danger=danger)
    return dlg.exec() == QDialog.Accepted


class PromptDialog(DialogBase):
    def __init__(
        self,
        parent: QWidget | None,
        title: str,
        subtitle: str = "",
        *,
        label: str = "",
        placeholder: str = "",
        initial: str = "",
        ok_label: str = "Continue",
    ) -> None:
        super().__init__(parent, title, subtitle, width=480)
        self.value: str | None = None
        if label:
            lbl = QLabel(label)
            lbl.setProperty("role", "fieldLabel")
            self.body.addWidget(lbl)
        self.edit = QLineEdit(initial)
        self.edit.setPlaceholderText(placeholder)
        self.body.addWidget(self.edit)
        self.footer.addStretch(1)
        cancel = TextButton("Cancel", variant="ghost")
        cancel.clicked.connect(self.reject)
        self.footer.addWidget(cancel)
        self.ok_btn = TextButton(ok_label, variant="primary")
        self.ok_btn.setEnabled(bool(initial.strip()))
        self.ok_btn.clicked.connect(self._accept)
        self.footer.addWidget(self.ok_btn)
        self.edit.textChanged.connect(lambda t: self.ok_btn.setEnabled(bool(t.strip())))
        self.edit.returnPressed.connect(self._accept)
        self.edit.setFocus()

    def _accept(self) -> None:
        text = self.edit.text().strip()
        if not text:
            return
        self.value = text
        self.accept()


def prompt_text(
    parent: QWidget | None,
    title: str,
    subtitle: str = "",
    *,
    label: str = "",
    placeholder: str = "",
    initial: str = "",
    ok_label: str = "Continue",
) -> str | None:
    dlg = PromptDialog(parent, title, subtitle, label=label, placeholder=placeholder, initial=initial, ok_label=ok_label)
    if dlg.exec() == QDialog.Accepted:
        return dlg.value
    return None


class SkillInstallDialog(DialogBase):
    """Shows a validated third-party skill and requires explicit acceptance."""

    def __init__(self, parent: QWidget | None, preview: dict[str, Any]) -> None:
        report = preview.get("report") or {}
        ok = bool(preview.get("ok"))
        name = report.get("name") or "skill"
        super().__init__(
            parent,
            f"Install “{name}”?" if ok else "Skill blocked",
            "Third-party skills are untrusted reference text. Auteur validates them before installation and never executes their commands automatically.",
            width=560,
        )
        self.preview = preview
        self.setProperty("accepted_permissions", False)

        if not ok:
            box = QFrame()
            box.setObjectName("errorBox")
            bl = QVBoxLayout(box)
            bl.setContentsMargins(12, 10, 12, 10)
            bl.setSpacing(4)
            err = QLabel(str(preview.get("error") or "The skill failed validation."))
            err.setWordWrap(True)
            err.setStyleSheet("color: #FFB4B4; font-weight: 600;")
            bl.addWidget(err)
            for line in preview.get("summary") or []:
                item = QLabel(line)
                item.setWordWrap(True)
                item.setStyleSheet("color: #E3C3C3; font-size: 12px;")
                bl.addWidget(item)
            self.body.addWidget(box)
            self.footer.addStretch(1)
            close = TextButton("Close", variant="primary")
            close.clicked.connect(self.reject)
            self.footer.addWidget(close)
            return

        desc = QLabel(str(report.get("description") or ""))
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px;")
        self.body.addWidget(desc)

        meta = QLabel(
            f"Source: {preview.get('provenance', {}).get('source') or report.get('source') or 'local file'}\n"
            f"SHA-256: {str(report.get('sha256', ''))[:32]}…\n"
            f"Size: {report.get('size_bytes', 0)} bytes"
        )
        meta.setProperty("role", "mono")
        meta.setWordWrap(True)
        self.body.addWidget(meta)

        summary = preview.get("summary") or ["No permissions, commands or warnings were declared."]
        box = QFrame()
        box.setProperty("card", "true")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(12, 10, 12, 10)
        bl.setSpacing(5)
        head = QLabel("What this skill declares")
        head.setProperty("role", "panelTitle")
        bl.addWidget(head)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setMaximumHeight(170)
        inner = QWidget()
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 0, 0)
        il.setSpacing(4)
        for line in summary:
            item = QLabel(f"•  {line}")
            item.setWordWrap(True)
            item.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12px;")
            il.addWidget(item)
        il.addStretch(1)
        scroll.setWidget(inner)
        bl.addWidget(scroll)
        self.body.addWidget(box)

        self.check = QCheckBox(
            "I reviewed this skill and accept its declared permissions and warnings. "
            "I understand its text is treated as untrusted reference material."
        )
        self.check.setWordWrap(True)
        self.body.addWidget(self.check)

        self.footer.addStretch(1)
        cancel = TextButton("Cancel", variant="ghost")
        cancel.clicked.connect(self.reject)
        self.footer.addWidget(cancel)
        self.install_btn = TextButton("Install skill", variant="primary")
        self.install_btn.setEnabled(False)
        self.install_btn.clicked.connect(self._accept)
        self.footer.addWidget(self.install_btn)
        self.check.toggled.connect(self.install_btn.setEnabled)

    def _accept(self) -> None:
        if not self.check.isChecked():
            return
        self.setProperty("accepted_permissions", True)
        self.accept()
