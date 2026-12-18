"""Collapsible glass sidebar: brand, navigation, recent projects and provider status."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..project import ASPECT_PRESETS
from ..utils import format_duration
from . import theme
from .icons import icon_pixmap, make_icon
from .widgets import ClickableFrame, ElidedLabel, GlassPanel, IconButton, set_prop


NAV_ITEMS: list[tuple[str, str, str]] = [
    ("studio", "Studio", "chat"),
    ("projects", "Projects", "projects"),
    ("workspaces", "Workspaces", "workspace"),
    ("skills", "Skills", "skills"),
    ("settings", "Settings", "settings"),
]

EXPANDED_WIDTH = 256
COLLAPSED_WIDTH = 72


class LogoMark(QWidget):
    """Rounded blue tile with a serif 'A' — the Auteur mark."""

    def __init__(self, size: int = 28, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(0.5, 0.5, self._size - 1.0, self._size - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, self._size * 0.30, self._size * 0.30)
        grad = QLinearGradient(0, 0, self._size, self._size)
        grad.setColorAt(0.0, QColor("#6FA5FF"))
        grad.setColorAt(0.55, QColor("#3F7DF2"))
        grad.setColorAt(1.0, QColor("#2456C4"))
        painter.fillPath(path, grad)
        painter.setPen(QColor(255, 255, 255, 46))
        painter.drawPath(path)
        font = QFont(theme.DISPLAY_FONT_FAMILY)
        font.setPixelSize(int(self._size * 0.74))
        font.setWeight(QFont.Medium)
        painter.setFont(font)
        painter.setPen(QColor("#FFFFFF"))
        painter.drawText(self.rect().adjusted(0, -1, 0, 0), Qt.AlignCenter, "A")
        painter.end()


class NavButton(QPushButton):
    def __init__(self, key: str, text: str, icon_name: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.key = key
        self._label = text
        self._icon_name = icon_name
        self._rail = False
        self._active = False
        self.setProperty("nav", "true")
        self.setProperty("active", "false")
        self.setProperty("rail", "false")
        self.setCursor(Qt.PointingHandCursor)
        self.setIconSize(QSize(18, 18))
        self.setMinimumHeight(38)
        self.setIcon(make_icon(icon_name, theme.TEXT_2, 18, 1.8))
        self.setStyleSheet("text-align: left;")
        self.setText("   " + text)

    def set_active(self, active: bool) -> None:
        self._active = active
        set_prop(self, "active", "true" if active else "false")
        color = "#FFFFFF" if active else theme.TEXT_2
        self.setIcon(make_icon(self._icon_name, color, 18, 1.85 if active else 1.8))

    def set_rail(self, rail: bool) -> None:
        self._rail = rail
        set_prop(self, "rail", "true" if rail else "false")
        self.setText("" if rail else "   " + self._label)
        self.setToolTip(self._label if rail else "")
        if rail:
            self.setFixedWidth(44)
            self.setStyleSheet("text-align: center;")
        else:
            self.setMinimumWidth(0)
            self.setMaximumWidth(16777215)
            self.setStyleSheet("text-align: left;")


def project_thumb(info: dict[str, Any], width: int = 42, height: int = 30) -> QPixmap:
    dpr = 2
    pm = QPixmap(width * dpr, height * dpr)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    rect = QRectF(0, 0, width, height)
    path = QPainterPath()
    path.addRoundedRect(rect, 5, 5)
    poster = info.get("poster")
    painted = False
    if poster and Path(poster).exists():
        src = QPixmap(str(poster))
        if not src.isNull():
            painter.save()
            painter.setClipPath(path)
            scaled = src.scaled(width * dpr, height * dpr, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            sx = max(0, (scaled.width() - width * dpr) // 2)
            sy = max(0, (scaled.height() - height * dpr) // 2)
            cropped = scaled.copy(sx, sy, width * dpr, height * dpr)
            cropped.setDevicePixelRatio(dpr)
            painter.drawPixmap(0, 0, cropped)
            painter.restore()
            painted = True
    if not painted:
        grad = QLinearGradient(0, 0, width, height)
        grad.setColorAt(0.0, QColor("#1B2742"))
        grad.setColorAt(1.0, QColor("#10182A"))
        painter.fillPath(path, grad)
        aspect = info.get("aspect_ratio") or "16:9"
        aw, ah = ASPECT_PRESETS.get(aspect, (16, 9))
        ratio = aw / float(ah)
        bw, bh = 16.0, 11.0
        if ratio >= bw / bh:
            rw, rh = bw, bw / ratio
        else:
            rh, rw = bh, bh * ratio
        painter.setPen(QColor(255, 255, 255, 92))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(QRectF((width - rw) / 2.0, (height - rh) / 2.0, rw, rh), 1.5, 1.5)
    painter.setPen(QColor(255, 255, 255, 26))
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(path)
    painter.end()
    return pm


class ProjectItem(ClickableFrame):
    def __init__(self, info: dict[str, Any], *, active: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_dir = str(info.get("dir") or "")
        self.setObjectName("projectItem")
        self.setProperty("active", "true" if active else "false")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(7, 6, 8, 6)
        lay.setSpacing(9)
        thumb = QLabel()
        thumb.setFixedSize(42, 30)
        thumb.setPixmap(project_thumb(info, 42, 30))
        lay.addWidget(thumb, 0, Qt.AlignVCenter)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        name = ElidedLabel(str(info.get("name") or "Untitled"))
        name.setStyleSheet("color: #E9EEF6; font-size: 12.5px; font-weight: 580;")
        col.addWidget(name)
        rendered = bool(info.get("last_export"))
        aspect = info.get("aspect_ratio") or "16:9"
        dur = format_duration(float(info.get("duration") or 0.0)) if info.get("duration") else "empty"
        meta = QLabel(f"{aspect} · {dur}" + (" · rendered" if rendered else ""))
        meta.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 10.5px;")
        col.addWidget(meta)
        lay.addLayout(col, 1)
        self.setToolTip(str(info.get("dir") or ""))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)


class Sidebar(GlassPanel):
    navigate = Signal(str)
    project_selected = Signal(str)
    new_project_requested = Signal()
    collapse_toggled = Signal(bool)

    def __init__(self, parent: QWidget | None = None, *, collapsed: bool = False) -> None:
        super().__init__(parent, radius=0, tone="sidebar", margins=(12, 16, 12, 14), spacing=0, border=False)
        self._collapsed = False
        self._active_route = "studio"
        self._active_project: str | None = None
        self._nav_buttons: dict[str, NavButton] = {}

        # -- header ------------------------------------------------------
        header = QHBoxLayout()
        header.setContentsMargins(2, 0, 0, 0)
        header.setSpacing(8)
        self._logo = LogoMark(26)
        header.addWidget(self._logo)
        self._brand_col = QVBoxLayout()
        self._brand_col.setContentsMargins(0, 0, 0, 0)
        self._brand_col.setSpacing(0)
        brand = QLabel("Auteur")
        brand.setStyleSheet(f"font-family: '{theme.DISPLAY_FONT_FAMILY}'; font-size: 25px; color: {theme.TEXT};")
        self._brand_col.addWidget(brand)
        sub = QLabel("AI FILM STUDIO")
        sub.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 8.5px; font-weight: 700; letter-spacing: 1.6px;")
        self._brand_col.addWidget(sub)
        header.addLayout(self._brand_col)
        header.addStretch(1)
        self._collapse_btn = IconButton("panel-left", "Collapse sidebar", size=26, icon_size=16)
        self._collapse_btn.clicked.connect(self._toggle_collapse)
        header.addWidget(self._collapse_btn, 0, Qt.AlignTop)
        self.layout().addLayout(header)
        self.layout().addSpacing(18)

        # -- new project -------------------------------------------------
        self._new_btn = QPushButton("New project")
        self._new_btn.setProperty("variant", "primary")
        self._new_btn.setIcon(make_icon("plus", "#FFFFFF", 15, 2.0))
        self._new_btn.setIconSize(QSize(15, 15))
        self._new_btn.setCursor(Qt.PointingHandCursor)
        self._new_btn.setMinimumHeight(36)
        self._new_btn.setToolTip("Create a new project")
        self._new_btn.clicked.connect(self.new_project_requested.emit)
        self.layout().addWidget(self._new_btn)
        self.layout().addSpacing(14)

        # -- navigation --------------------------------------------------
        self._nav_host = QWidget()
        nav_lay = QVBoxLayout(self._nav_host)
        nav_lay.setContentsMargins(0, 0, 0, 0)
        nav_lay.setSpacing(3)
        for key, text, icon_name in NAV_ITEMS:
            btn = NavButton(key, text, icon_name)
            btn.clicked.connect(lambda _=False, k=key: self.navigate.emit(k))
            nav_lay.addWidget(btn)
            self._nav_buttons[key] = btn
        self.layout().addWidget(self._nav_host)
        self.layout().addSpacing(14)

        # -- recent projects --------------------------------------------
        self._divider = QFrame()
        self._divider.setObjectName("divider")
        self._divider.setFixedHeight(1)
        self.layout().addWidget(self._divider)
        self.layout().addSpacing(12)

        self._projects_header = QWidget()
        ph = QHBoxLayout(self._projects_header)
        ph.setContentsMargins(6, 0, 4, 0)
        ph.setSpacing(4)
        plabel = QLabel("PROJECTS")
        plabel.setProperty("role", "eyebrow")
        ph.addWidget(plabel)
        ph.addStretch(1)
        self._projects_count = QLabel("0")
        self._projects_count.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 10.5px; font-weight: 600;")
        ph.addWidget(self._projects_count)
        self.layout().addWidget(self._projects_header)
        self.layout().addSpacing(6)

        self._project_scroll = QScrollArea()
        self._project_scroll.setWidgetResizable(True)
        self._project_scroll.setFrameShape(QFrame.NoFrame)
        self._project_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._project_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self._project_host = QWidget()
        self._project_host.setStyleSheet("background: transparent;")
        self._project_lay = QVBoxLayout(self._project_host)
        self._project_lay.setContentsMargins(0, 0, 0, 0)
        self._project_lay.setSpacing(2)
        self._project_lay.addStretch(1)
        self._project_scroll.setWidget(self._project_host)
        self.layout().addWidget(self._project_scroll, 1)

        # -- provider status --------------------------------------------
        self._provider_card = ClickableFrame()
        self._provider_card.setObjectName("providerCard")
        pc = QHBoxLayout(self._provider_card)
        pc.setContentsMargins(10, 8, 10, 8)
        pc.setSpacing(8)
        self._provider_dot = QLabel("●")
        self._provider_dot.setStyleSheet(f"color: {theme.SUCCESS}; font-size: 10px;")
        pc.addWidget(self._provider_dot, 0, Qt.AlignTop)
        self._provider_col = QVBoxLayout()
        self._provider_col.setContentsMargins(0, 0, 0, 0)
        self._provider_col.setSpacing(0)
        self._provider_name = ElidedLabel("Gemini 2.5 Flash")
        self._provider_name.setStyleSheet("color: #E4E9F2; font-size: 12px; font-weight: 600;")
        self._provider_col.addWidget(self._provider_name)
        self._provider_hint = QLabel("Reasoning engine · Settings")
        self._provider_hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 10.5px;")
        self._provider_col.addWidget(self._provider_hint)
        pc.addLayout(self._provider_col, 1)
        self._provider_card.clicked.connect(lambda: self.navigate.emit("settings"))
        self._provider_card.setToolTip("Configure reasoning engine")
        self.layout().addWidget(self._provider_card)
        self.layout().addSpacing(8)
        self._version = QLabel(f"v{__version__} · local-first studio")
        self._version.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 10px;")
        self._version.setAlignment(Qt.AlignCenter)
        self.layout().addWidget(self._version)

        self.set_collapsed(collapsed)

    # -- public API ------------------------------------------------------
    @property
    def collapsed(self) -> bool:
        return self._collapsed

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = bool(collapsed)
        self.setFixedWidth(COLLAPSED_WIDTH if collapsed else EXPANDED_WIDTH)
        for btn in self._nav_buttons.values():
            btn.set_rail(collapsed)
        self._brand_col_widgets = None
        for i in range(self._brand_col.count()):
            item = self._brand_col.itemAt(i)
            if item and item.widget():
                item.widget().setVisible(not collapsed)
        self._collapse_btn.set_icon("chevron-right" if collapsed else "panel-left")
        self._collapse_btn.setToolTip("Expand sidebar" if collapsed else "Collapse sidebar")
        self._new_btn.setText("" if collapsed else "New project")
        self._new_btn.setFixedWidth(44 if collapsed else 16777215)
        self._new_btn.setIcon(make_icon("plus", "#FFFFFF", 15, 2.0))
        self._new_btn.setToolTip("New project")
        for widget in (self._divider, self._projects_header, self._project_scroll):
            widget.setVisible(not collapsed)
        self._provider_hint.setVisible(not collapsed)
        self._provider_name.setVisible(not collapsed)
        self._provider_col.setAlignment(Qt.AlignCenter if collapsed else Qt.AlignLeft)
        self._provider_card.setToolTip("Reasoning engine — open Settings")
        self._provider_card.setFixedWidth(46 if collapsed else 16777215)
        self._version.setVisible(not collapsed)
        self._provider_col.setContentsMargins(0, 0, 0, 0)
        self._provider_dot.setAlignment(Qt.AlignCenter)
        self._collapse_btn.setVisible(True)
        pc_lay = self._provider_card.layout()
        if isinstance(pc_lay, QHBoxLayout):
            pc_lay.setContentsMargins(4 if collapsed else 10, 8, 4 if collapsed else 10, 8)

    def _toggle_collapse(self) -> None:
        self.set_collapsed(not self._collapsed)
        self.collapse_toggled.emit(self._collapsed)

    def set_active_route(self, route: str) -> None:
        self._active_route = route
        for key, btn in self._nav_buttons.items():
            btn.set_active(key == route)

    def set_active_project(self, project_dir: str | None) -> None:
        self._active_project = str(Path(project_dir).resolve()) if project_dir else None
        self._restyle_projects()

    def set_provider(self, label: str, *, ok: bool = True, hint: str = "Reasoning engine · Settings") -> None:
        self._provider_name.setFullText(label)
        self._provider_hint.setText(hint)
        self._provider_dot.setStyleSheet(f"color: {theme.SUCCESS if ok else theme.WARNING}; font-size: 10px;")

    def set_projects(self, projects: list[dict[str, Any]], active_dir: str | None = None) -> None:
        self._active_project = str(Path(active_dir).resolve()) if active_dir else None
        # Clear existing items (keep trailing stretch).
        while self._project_lay.count() > 1:
            item = self._project_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._items: list[ProjectItem] = []
        self._projects_count.setText(str(len(projects)))
        if not projects:
            empty = QLabel("No projects yet.\nCreate one to get started.")
            empty.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px; padding: 6px;")
            empty.setWordWrap(True)
            self._project_lay.insertWidget(0, empty)
            return
        for info in projects[:24]:
            active = self._active_project is not None and str(Path(info["dir"]).resolve()) == self._active_project
            item_widget = ProjectItem(info, active=active)
            item_widget.clicked.connect(lambda d=info["dir"]: self.project_selected.emit(str(d)))
            self._project_lay.insertWidget(self._project_lay.count() - 1, item_widget)
            self._items.append(item_widget)

    def _restyle_projects(self) -> None:
        for item_widget in getattr(self, "_items", []):
            active = self._active_project is not None and str(Path(item_widget.project_dir).resolve()) == self._active_project
            set_prop(item_widget, "active", "true" if active else "false")
