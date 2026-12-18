"""Projects library page: visual grid of every project in the current workspace."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QLinearGradient, QPainter, QPainterPath, QPixmap, QRadialGradient
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..project import ASPECT_PRESETS
from ..utils import format_duration
from ..workspace import ProjectManager
from . import theme
from .dialogs import confirm
from .icons import icon_pixmap, make_icon
from .widgets import ClickableFrame, ElidedLabel, FlowLayout, IconButton, TextButton, make_badge, set_prop, toast


def _fmt_mtime(value: Any) -> str:
    if not value:
        return ""
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        now = datetime.now(dt.tzinfo)
        delta = now - dt
        if delta.total_seconds() < 90:
            return "just now"
        if delta.total_seconds() < 3600:
            return f"{int(delta.total_seconds() // 60)} min ago"
        if delta.total_seconds() < 86400:
            return f"{int(delta.total_seconds() // 3600)} h ago"
        if delta.days < 7:
            return f"{delta.days} day{'s' if delta.days != 1 else ''} ago"
        return dt.strftime("%b %d, %Y")
    except Exception:
        return str(value)[:10]


def project_poster(info: dict[str, Any], width: int = 284, height: int = 150) -> QPixmap:
    dpr = 2
    pm = QPixmap(width * dpr, height * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    path = QPainterPath()
    path.addRoundedRect(QRectF(0, 0, width, height), 9, 9)
    p.setClipPath(path)

    painted = False
    poster = info.get("poster")
    if poster and Path(str(poster)).exists():
        src = QPixmap(str(poster))
        if not src.isNull():
            sw, sh = src.width(), src.height()
            target_ratio = width / float(height)
            src_ratio = sw / float(sh) if sh else target_ratio
            if src_ratio > target_ratio:
                crop_w = int(sh * target_ratio)
                crop = src.copy((sw - crop_w) // 2, 0, crop_w, sh)
            else:
                crop_h = int(sw / target_ratio)
                crop = src.copy(0, (sh - crop_h) // 2, sw, crop_h)
            p.drawPixmap(QRectF(0, 0, width, height), crop, QRectF(crop.rect()))
            painted = True
    if not painted:
        base = QLinearGradient(0, 0, width, height)
        base.setColorAt(0.0, QColor("#1A2946"))
        base.setColorAt(0.55, QColor("#111A2C"))
        base.setColorAt(1.0, QColor("#0A0F1B"))
        p.fillPath(path, base)
        glow = QRadialGradient(QPointF(width * 0.26, height * 0.12), width * 0.6)
        glow.setColorAt(0.0, QColor(76, 141, 255, 64))
        glow.setColorAt(1.0, QColor(76, 141, 255, 0))
        p.fillRect(QRectF(0, 0, width, height), glow)
        ember = QRadialGradient(QPointF(width * 0.86, height * 1.05), width * 0.45)
        ember.setColorAt(0.0, QColor(160, 104, 56, 42))
        ember.setColorAt(1.0, QColor(160, 104, 56, 0))
        p.fillRect(QRectF(0, 0, width, height), ember)
        # Outline of the project's canvas aspect
        aw, ah = ASPECT_PRESETS.get(str(info.get("aspect_ratio") or "16:9"), (16, 9))
        ratio = aw / float(ah)
        box_w, box_h = 84.0, 58.0
        if ratio >= box_w / box_h:
            rw, rh = box_w, box_w / ratio
        else:
            rh, rw = box_h, box_h * ratio
        rect = QRectF((width - rw) / 2.0, (height - rh) / 2.0 - 4, rw, rh)
        p.setPen(QColor(255, 255, 255, 46))
        p.setBrush(QColor(255, 255, 255, 10))
        p.drawRoundedRect(rect, 5, 5)
        p.setPen(QColor(255, 255, 255, 26))
        p.setBrush(Qt.NoBrush)
        p.drawLine(QPointF(rect.left() + 8, rect.center().y()), QPointF(rect.right() - 8, rect.center().y()))
        p.setBrush(QColor(255, 255, 255, 44))
        p.setPen(Qt.NoPen)
        tri = QPainterPath()
        tri.moveTo(rect.center().x() - 5, rect.center().y() - 7)
        tri.lineTo(rect.center().x() + 8, rect.center().y())
        tri.lineTo(rect.center().x() - 5, rect.center().y() + 7)
        tri.closeSubpath()
        p.drawPath(tri)
        font = QFont("Inter")
        font.setPixelSize(10)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255, 84))
        p.drawText(QRectF(0, height - 24, width, 18), Qt.AlignCenter, "No preview yet")

    # Bottom shade for overlaid text
    shade = QLinearGradient(0, height * 0.55, 0, height)
    shade.setColorAt(0.0, QColor(0, 0, 0, 0))
    shade.setColorAt(1.0, QColor(0, 0, 0, 150))
    p.fillRect(QRectF(0, height * 0.55, width, height * 0.45), shade)

    # Aspect pill (top-left)
    aspect = str(info.get("aspect_ratio") or "16:9")
    font = QFont("Inter")
    font.setPixelSize(9)
    font.setWeight(QFont.DemiBold)
    p.setFont(font)
    pill_w = p.fontMetrics().horizontalAdvance(aspect) + 14
    pill = QRectF(9, 9, pill_w, 19)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(8, 10, 15, 168))
    p.drawRoundedRect(pill, 6, 6)
    p.setPen(QColor(226, 234, 247, 226))
    p.drawText(pill, Qt.AlignCenter, aspect)

    # Duration (bottom-right)
    duration = float(info.get("duration") or 0.0)
    if duration > 0:
        p.setPen(QColor(245, 248, 253, 235))
        font.setPixelSize(10)
        font.setWeight(QFont.DemiBold)
        p.setFont(font)
        p.drawText(QRectF(0, height - 23, width - 10, 17), Qt.AlignRight | Qt.AlignVCenter, format_duration(duration))

    # Rendered indicator dot (top-right)
    if info.get("last_export"):
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(63, 208, 154, 235))
        p.drawEllipse(QPointF(width - 15, 18.5), 3.2, 3.2)
        ring = QColor(63, 208, 154, 70)
        p.setBrush(ring)
        p.drawEllipse(QPointF(width - 15, 18.5), 6.0, 6.0)

    p.setClipping(False)
    p.setPen(QColor(255, 255, 255, 28))
    p.setBrush(Qt.NoBrush)
    p.drawPath(path)
    p.end()
    return pm


class ProjectCard(ClickableFrame):
    open_requested = Signal(str)
    reveal_requested = Signal(str)
    delete_requested = Signal(str)

    WIDTH = 304

    def __init__(self, info: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.info = info
        self.project_dir = str(info.get("dir") or "")
        self.setFixedWidth(self.WIDTH)
        self.setProperty("card", "true")
        self.setCursor(Qt.PointingHandCursor)
        self.setObjectName("projectCard")
        self.setStyleSheet("QFrame#projectCard { background: rgba(255, 255, 255, 0.035); border: 1px solid rgba(255,255,255,0.085); border-radius: 14px; }"
                           "QFrame#projectCard:hover { border-color: rgba(110, 165, 255, 0.42); background: rgba(255, 255, 255, 0.05); }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 10, 10, 10)
        lay.setSpacing(0)

        poster = QLabel()
        poster.setFixedSize(self.WIDTH - 20, 150)
        poster.setPixmap(project_poster(info, self.WIDTH - 20, 150))
        poster.setStyleSheet("background: transparent; border: none;")
        lay.addWidget(poster)
        lay.addSpacing(10)

        body = QVBoxLayout()
        body.setContentsMargins(4, 0, 4, 0)
        body.setSpacing(0)
        title = ElidedLabel(str(info.get("name") or "Untitled project"))
        title.setStyleSheet("color: #F2F5FA; font-size: 14.5px; font-weight: 650;")
        body.addWidget(title)
        desc_text = str(info.get("description") or "").strip()
        desc = ElidedLabel(desc_text or "No brief yet — open and describe what you want to make.")
        desc.setStyleSheet(f"color: {theme.TEXT_2 if desc_text else theme.TEXT_3}; font-size: 12px;")
        body.addSpacing(3)
        body.addWidget(desc)
        body.addSpacing(9)

        meta = QHBoxLayout()
        meta.setContentsMargins(0, 0, 0, 0)
        meta.setSpacing(6)
        clips = int(info.get("clip_count") or 0)
        media = int(info.get("media_count") or 0)
        fps = int(info.get("fps") or 30)
        stat = QLabel(f"{clips} clip{'s' if clips != 1 else ''} · {media} media · {fps} fps")
        stat.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        meta.addWidget(stat)
        meta.addStretch(1)
        edited = _fmt_mtime(info.get("modified_at"))
        if edited:
            when = QLabel(edited)
            when.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
            meta.addWidget(when)
        body.addLayout(meta)
        body.addSpacing(9)

        actions = QHBoxLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(4)
        if info.get("last_export"):
            qa_badge = make_badge("QA passed" if info.get("qa_ok") else "Needs QA", "success" if info.get("qa_ok") else "warning")
            actions.addWidget(qa_badge)
        else:
            actions.addWidget(make_badge("Draft", "neutral"))
        actions.addStretch(1)
        self.open_btn = TextButton("Open", icon_name="play", variant="primary")
        self.open_btn.setStyleSheet("padding: 5px 12px; font-size: 12px;")
        self.open_btn.clicked.connect(lambda: self.open_requested.emit(self.project_dir))
        actions.addWidget(self.open_btn)
        self.reveal_btn = IconButton("folder-open", "Show project folder", size=28, icon_size=14)
        self.reveal_btn.clicked.connect(lambda: self.reveal_requested.emit(self.project_dir))
        actions.addWidget(self.reveal_btn)
        self.delete_btn = IconButton("trash", "Delete project", size=28, icon_size=14)
        self.delete_btn.clicked.connect(lambda: self.delete_requested.emit(self.project_dir))
        actions.addWidget(self.delete_btn)
        body.addLayout(actions)
        lay.addLayout(body)
        self.setToolTip(self.project_dir)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.open_requested.emit(self.project_dir)
            event.accept()
            return
        super().mouseReleaseEvent(event)


class ProjectsPage(QWidget):
    open_project_requested = Signal(str)
    new_project_requested = Signal()
    project_deleted = Signal(str)

    def __init__(self, manager: ProjectManager, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self._projects: list[dict[str, Any]] = []
        self._query = ""
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 24, 30, 20)
        root.setSpacing(0)

        header = QHBoxLayout()
        header.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(0)
        eb = QLabel("LIBRARY")
        eb.setProperty("role", "eyebrow")
        col.addWidget(eb)
        col.addSpacing(5)
        title = QLabel("Projects")
        title.setProperty("role", "display")
        col.addWidget(title)
        col.addSpacing(2)
        self.subtitle = QLabel("")
        self.subtitle.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px;")
        col.addWidget(self.subtitle)
        header.addLayout(col, 1)
        self.new_btn = TextButton("New project", icon_name="plus", variant="primary")
        self.new_btn.setMinimumHeight(38)
        self.new_btn.clicked.connect(self.new_project_requested.emit)
        header.addWidget(self.new_btn, 0, Qt.AlignBottom)
        root.addLayout(header)
        root.addSpacing(20)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search projects…")
        self.search.setClearButtonEnabled(True)
        self.search.setFixedWidth(280)
        self.search.textChanged.connect(self._on_search)
        bar.addWidget(self.search)
        bar.addStretch(1)
        self.workspace_label = QLabel("")
        self.workspace_label.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px;")
        bar.addWidget(self.workspace_label)
        self.refresh_btn = IconButton("refresh", "Refresh projects", size=30, icon_size=15)
        self.refresh_btn.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_btn)
        root.addLayout(bar)
        root.addSpacing(12)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.host = QWidget()
        self.host.setStyleSheet("background: transparent;")
        self.grid_host = QWidget()
        self.grid_host.setStyleSheet("background: transparent;")
        self.grid = FlowLayout(self.grid_host, margin=0, h_spacing=14, v_spacing=14)
        self.empty = self._build_empty()
        outer = QVBoxLayout(self.host)
        outer.setContentsMargins(0, 2, 6, 8)
        outer.setSpacing(0)
        outer.addWidget(self.empty)
        outer.addWidget(self.grid_host)
        outer.addStretch(1)
        self.scroll.setWidget(self.host)
        root.addWidget(self.scroll, 1)

    def _build_empty(self) -> QWidget:
        wrap = QWidget()
        wl = QVBoxLayout(wrap)
        wl.setContentsMargins(0, 40, 0, 20)
        wl.setAlignment(Qt.AlignHCenter | Qt.AlignTop)
        card = QFrame()
        card.setProperty("card", "true")
        card.setFixedWidth(480)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(30, 28, 30, 28)
        cl.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(icon_pixmap("film", "#50617F", 34, 1.5))
        ic.setAlignment(Qt.AlignCenter)
        cl.addWidget(ic)
        head = QLabel("Your first film starts here")
        head.setProperty("role", "displayMid")
        head.setAlignment(Qt.AlignCenter)
        cl.addWidget(head)
        body = QLabel(
            "Create a project, bring in your footage and tell the director what you want to make. "
            "Auteur plans the edit, calls real editing tools, previews the cut, checks quality and delivers a final MP4 with an editable project."
        )
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignCenter)
        body.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12.5px; line-height: 1.5;")
        cl.addWidget(body)
        cl.addSpacing(8)
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn = TextButton("Create your first project", icon_name="plus", variant="primary")
        btn.clicked.connect(self.new_project_requested.emit)
        btn_row.addWidget(btn)
        btn_row.addStretch(1)
        cl.addLayout(btn_row)
        wl.addWidget(card, 0, Qt.AlignHCenter)
        return wrap

    def refresh(self) -> None:
        try:
            self._projects = self.manager.list_projects()
        except Exception as exc:
            self._projects = []
            toast(self, f"Could not list projects: {exc}", "error")
        self.workspace_label.setText(f"Workspace  ·  {self.manager.workspace_dir}")
        self._render_grid()

    def _on_search(self, text: str) -> None:
        self._query = text.strip().lower()
        self._render_grid()

    def _render_grid(self) -> None:
        # Clear existing cards
        while self.grid.count():
            item = self.grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        active = [
            p
            for p in self._projects
            if not self._query
            or self._query in str(p.get("name") or "").lower()
            or self._query in str(p.get("description") or "").lower()
        ]
        total = len(self._projects)
        if total == 0:
            self.subtitle.setText("Every film you direct lives in your workspace. Nothing here yet.")
            self.empty.show()
            self.grid_host.hide()
            return
        if active:
            self.subtitle.setText(
                f"{total} project{'s' if total != 1 else ''} in this workspace — select one to continue directing, or start something new."
            )
        else:
            self.subtitle.setText(f"No projects match “{self.search.text().strip()}”.")
        self.empty.hide()
        self.grid_host.show()
        for info in active:
            card = ProjectCard(info)
            card.open_requested.connect(self.open_project_requested.emit)
            card.reveal_requested.connect(self._reveal)
            card.delete_requested.connect(self._delete)
            self.grid.addWidget(card)
        self.grid_host.setMinimumHeight(max(260, self.grid.heightForWidth(max(600, self.scroll.viewport().width()))))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.grid_host.isVisible():
            width = max(600, self.scroll.viewport().width())
            self.grid_host.setMinimumHeight(max(260, self.grid.heightForWidth(width)))

    def _reveal(self, project_dir: str) -> None:
        path = Path(project_dir)
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _delete(self, project_dir: str) -> None:
        info = next((p for p in self._projects if str(Path(str(p.get("dir"))).resolve()) == str(Path(project_dir).resolve())), None)
        name = str((info or {}).get("name") or Path(project_dir).name)
        ok = confirm(
            self,
            "Delete project?",
            f"“{name}” and everything inside its folder — imported media copies, renders, exports, transcripts and checkpoints — "
            "will be permanently deleted. Files outside the project folder are never touched.",
            confirm_label="Delete project",
            danger=True,
        )
        if not ok:
            return
        try:
            self.manager.delete_project(project_dir)
        except Exception as exc:
            toast(self, f"Could not delete project: {exc}", "error")
            return
        self.refresh()
        self.project_deleted.emit(project_dir)
        toast(self, f"Deleted “{name}”", "success")
