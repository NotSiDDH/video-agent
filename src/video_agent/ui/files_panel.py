"""Project Files panel: lazy file browser for the project folder plus history & checkpoints."""

from __future__ import annotations

import os
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..workspace import ProjectManager, WorkspaceError
from . import theme
from .dialogs import confirm, prompt_text
from .icons import icon_pixmap, make_icon
from .widgets import (
    ElidedLabel,
    GlassPanel,
    IconButton,
    SegmentedControl,
    TextButton,
    set_prop,
    toast,
)

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mts"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
SUB_EXT = {".srt", ".vtt", ".ass"}

HISTORY_ICONS: dict[str, str] = {
    "media_imported": "upload",
    "preview_rendered": "eye",
    "render_final": "film",
    "agent_run": "wand",
    "checkpoint_restored": "clock",
    "project_created": "plus",
    "settings_changed": "sliders",
    "subtitles_imported": "captions",
    "media_downloaded": "download",
    "skill_installed": "skills",
}


def fmt_size(size: int) -> str:
    if size >= 1_073_741_824:
        return f"{size / 1_073_741_824:.1f} GB"
    if size >= 1_048_576:
        return f"{size / 1_048_576:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


def fmt_ts(value: str | None) -> str:
    if not value:
        return ""
    try:
        text = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%b %d · %H:%M")
    except Exception:
        return str(value)[:16]


def icon_for_file(name: str, is_dir: bool) -> str:
    if is_dir:
        return "folder-open"
    ext = Path(name).suffix.lower()
    if ext in VIDEO_EXT:
        return "film"
    if ext in AUDIO_EXT:
        return "music"
    if ext in IMAGE_EXT:
        return "image"
    if ext in SUB_EXT:
        return "captions"
    if ext == ".zip":
        return "download"
    if ext in {".json", ".jsonl", ".log", ".txt", ".md"}:
        return "file"
    return "file"


class FilesPanel(GlassPanel):
    file_open_requested = Signal(str)
    project_restored = Signal()

    def __init__(self, manager: ProjectManager, parent: QWidget | None = None) -> None:
        super().__init__(parent, radius=16, tone="panel", margins=(0, 0, 0, 0), spacing=0)
        self.manager = manager
        self.project: dict[str, Any] | None = None
        self._selected_path: Path | None = None
        self._populated: set[str] = set()
        self._build_ui()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        header = QWidget()
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 13, 10, 11)
        hl.setSpacing(6)
        title = QLabel("Project Files")
        title.setProperty("role", "h1")
        hl.addWidget(title)
        hl.addStretch(1)
        self.refresh_btn = IconButton("refresh", "Refresh files", size=28, icon_size=15)
        self.refresh_btn.clicked.connect(self.refresh)
        hl.addWidget(self.refresh_btn)
        self.folder_btn = IconButton("folder-open", "Open project folder", size=28, icon_size=15)
        self.folder_btn.clicked.connect(self._open_root)
        hl.addWidget(self.folder_btn)
        self.layout().addWidget(header)

        tab_row = QWidget()
        tl = QHBoxLayout(tab_row)
        tl.setContentsMargins(14, 0, 14, 10)
        self.tabs = SegmentedControl([("files", "Files"), ("history", "History")], current=0)
        self.tabs.changed.connect(self._on_tab)
        tl.addWidget(self.tabs)
        tl.addStretch(1)
        self.layout().addWidget(tab_row)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_files_page())
        self.stack.addWidget(self._build_history_page())
        self.layout().addWidget(self.stack, 1)

    def _build_files_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(8, 0, 8, 10)
        lay.setSpacing(8)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        self.tree.setAnimated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setIconSize(QSize(15, 15))
        self.tree.setFrameShape(QFrame.NoFrame)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.setSelectionMode(QTreeWidget.SingleSelection)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.Fixed)
        self.tree.setColumnWidth(1, 62)
        self.tree.itemExpanded.connect(self._on_expanded)
        self.tree.itemDoubleClicked.connect(self._on_double_click)
        self.tree.itemSelectionChanged.connect(self._on_selection)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.tree.setStyleSheet(
            "QTreeWidget { background: transparent; border: none; }"
            "QTreeWidget::item { padding: 3px 2px; }"
            "QTreeWidget::item:selected { background: rgba(76, 141, 255, 0.16); border-radius: 6px; }"
        )
        lay.addWidget(self.tree, 1)

        self.info_bar = QFrame()
        self.info_bar.setObjectName("fileInfoBar")
        il = QVBoxLayout(self.info_bar)
        il.setContentsMargins(10, 8, 8, 8)
        il.setSpacing(5)
        self.info_label = ElidedLabel("Select a file to inspect it")
        self.info_label.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 11px;")
        il.addWidget(self.info_label)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.info_reveal = TextButton("Reveal", variant="toolbar")
        self.info_reveal.clicked.connect(self._reveal_selected)
        row.addWidget(self.info_reveal)
        self.info_copy = TextButton("Copy path", variant="toolbar")
        self.info_copy.clicked.connect(self._copy_selected)
        row.addWidget(self.info_copy)
        row.addStretch(1)
        self.info_open = TextButton("Open", variant="toolbar")
        self.info_open.clicked.connect(self._open_selected)
        row.addWidget(self.info_open)
        il.addLayout(row)
        lay.addWidget(self.info_bar)
        self._set_info_enabled(False)
        return page

    def _build_history_page(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(12, 0, 12, 10)
        lay.setSpacing(8)
        bar = QHBoxLayout()
        bar.setContentsMargins(2, 0, 2, 0)
        bar.addStretch(1)
        self.checkpoint_btn = TextButton("Save checkpoint", icon_name="plus")
        self.checkpoint_btn.setToolTip("Snapshot the current timeline and memory so you can return to it later")
        self.checkpoint_btn.clicked.connect(self._create_checkpoint)
        self.checkpoint_btn.setStyleSheet("padding: 4px 10px; font-size: 11.5px;")
        bar.addWidget(self.checkpoint_btn)
        lay.addLayout(bar)
        self.history_scroll = QScrollArea()
        self.history_scroll.setWidgetResizable(True)
        self.history_scroll.setFrameShape(QFrame.NoFrame)
        self.history_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.history_host = QWidget()
        self.history_layout = QVBoxLayout(self.history_host)
        self.history_layout.setContentsMargins(2, 2, 4, 4)
        self.history_layout.setSpacing(6)
        self.history_layout.addStretch(1)
        self.history_scroll.setWidget(self.history_host)
        lay.addWidget(self.history_scroll, 1)
        return page

    # -- public API ------------------------------------------------------
    def set_project(self, project: dict[str, Any] | None) -> None:
        self.project = project
        self._selected_path = None
        self.tabs.set_current(0)
        self.stack.setCurrentIndex(0)
        self.refresh()

    def refresh(self) -> None:
        self._populate_tree()
        self._populate_history()
        self.folder_btn.setEnabled(bool(self.project))
        self.refresh_btn.setEnabled(bool(self.project))

    def _on_tab(self, index: int) -> None:
        self.stack.setCurrentIndex(1 if index == 1 else 0)

    # -- file tree -------------------------------------------------------
    def _project_dir(self) -> Path | None:
        if not self.project:
            return None
        return Path(self.project["_dir"])

    def _populate_tree(self) -> None:
        self.tree.clear()
        self._populated.clear()
        root = self._project_dir()
        self._set_info_enabled(False)
        if root is None or not root.exists():
            return
        for item in self._make_items(root, root):
            self.tree.addTopLevelItem(item)

    def _make_items(self, directory: Path, root: Path) -> list[QTreeWidgetItem]:
        items: list[QTreeWidgetItem] = []
        try:
            entries = list(directory.iterdir())
        except OSError:
            return items
        dirs = []
        files = []
        for entry in entries:
            name = entry.name
            if name.startswith(".") or name.startswith("_work"):
                continue
            if entry.is_dir():
                dirs.append(entry)
            elif entry.is_file():
                files.append(entry)
        dirs.sort(key=lambda p: p.name.lower())
        files.sort(key=lambda p: p.name.lower())
        for entry in dirs:
            rel = entry.relative_to(root).as_posix()
            item = QTreeWidgetItem([entry.name, ""])
            item.setIcon(0, make_icon("folder-open", "#8DA2C4", 15, 1.7))
            item.setData(0, Qt.UserRole, str(entry))
            item.setData(0, Qt.UserRole + 1, True)
            item.setData(0, Qt.UserRole + 2, rel)
            item.setChildIndicatorPolicy(QTreeWidgetItem.ShowIndicator)
            dummy = QTreeWidgetItem(["", ""])
            dummy.setFlags(Qt.ItemIsEnabled)
            item.addChild(dummy)
            item.setToolTip(0, rel)
            items.append(item)
        for entry in files:
            rel = entry.relative_to(root).as_posix()
            try:
                size = entry.stat().st_size
            except OSError:
                size = 0
            item = QTreeWidgetItem([entry.name, fmt_size(size)])
            icon_name = icon_for_file(entry.name, False)
            color = {
                "film": "#8FB7FF",
                "music": "#E2B88A",
                "image": "#9AD8B8",
                "captions": "#C9B3F5",
            }.get(icon_name, "#8290A6")
            item.setIcon(0, make_icon(icon_name, color, 15, 1.7))
            item.setTextAlignment(1, Qt.AlignRight | Qt.AlignVCenter)
            item.setForeground(1, QApplication.palette().placeholderText())
            item.setData(0, Qt.UserRole, str(entry))
            item.setData(0, Qt.UserRole + 1, False)
            item.setData(0, Qt.UserRole + 2, rel)
            item.setToolTip(0, rel)
            item.setSizeHint(0, QSize(0, 24))
            items.append(item)
        return items

    def _on_expanded(self, item: QTreeWidgetItem) -> None:
        path_str = item.data(0, Qt.UserRole)
        if not path_str:
            return
        path = Path(path_str)
        if not item.data(0, Qt.UserRole + 1):
            return
        # Replace dummy child with real children once.
        if path_str in self._populated:
            return
        self._populated.add(path_str)
        root = self._project_dir()
        if root is None:
            return
        item.takeChildren()
        for child in self._make_items(path, root):
            item.addChild(child)

    def _on_double_click(self, item: QTreeWidgetItem, column: int) -> None:
        path_str = item.data(0, Qt.UserRole)
        if not path_str:
            return
        if item.data(0, Qt.UserRole + 1):
            item.setExpanded(not item.isExpanded())
            return
        self._open_path(Path(path_str))

    def _on_selection(self) -> None:
        items = self.tree.selectedItems()
        if not items:
            self._selected_path = None
            self._set_info_enabled(False)
            return
        item = items[0]
        path_str = item.data(0, Qt.UserRole)
        if not path_str:
            return
        path = Path(path_str)
        is_dir = bool(item.data(0, Qt.UserRole + 1))
        self._selected_path = path
        rel = item.data(0, Qt.UserRole + 2) or path.name
        if is_dir:
            try:
                count = len(list(path.iterdir()))
                detail = f"{count} item(s)" + ("  ·  double-click to open in preview" if False else "")
            except OSError:
                detail = "folder"
        else:
            try:
                detail = fmt_size(path.stat().st_size)
            except OSError:
                detail = ""
            if path.suffix.lower() in VIDEO_EXT | IMAGE_EXT:
                detail += "  ·  double-click to preview"
        self.info_label.setFullText(f"{rel}  ·  {detail}" if detail else rel)
        self._selected_is_dir = is_dir
        self._set_info_enabled(True)

    def _set_info_enabled(self, enabled: bool) -> None:
        self.info_reveal.setEnabled(enabled)
        self.info_copy.setEnabled(enabled)
        self.info_open.setEnabled(enabled)
        if not enabled:
            self.info_label.setFullText("Select a file to inspect it")

    def _open_path(self, path: Path) -> None:
        if not path.exists():
            toast(self, "That file no longer exists.", "warning")
            self.refresh()
            return
        if path.suffix.lower() in VIDEO_EXT | IMAGE_EXT:
            self.file_open_requested.emit(str(path))
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    # -- info bar / context menu ----------------------------------------
    def _open_selected(self) -> None:
        if self._selected_path:
            if getattr(self, "_selected_is_dir", False):
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(self._selected_path)))
            else:
                self._open_path(self._selected_path)

    def _reveal_selected(self) -> None:
        if self._selected_path:
            target = self._selected_path if self._selected_path.is_dir() else self._selected_path.parent
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _copy_selected(self) -> None:
        if self._selected_path:
            QGuiApplication.clipboard().setText(str(self._selected_path))
            toast(self, "Path copied to clipboard", "success")

    def _context_menu(self, pos: QPoint) -> None:
        item = self.tree.itemAt(pos)
        if item is None:
            return
        path_str = item.data(0, Qt.UserRole)
        if not path_str:
            return
        path = Path(path_str)
        is_dir = bool(item.data(0, Qt.UserRole + 1))
        menu = QMenu(self)
        act_open = menu.addAction("Open")
        act_preview = menu.addAction("Open in preview") if (not is_dir and path.suffix.lower() in VIDEO_EXT | IMAGE_EXT) else None
        menu.addSeparator()
        act_reveal = menu.addAction("Show in folder")
        act_copy = menu.addAction("Copy path")
        chosen = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen is act_open:
            if is_dir:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
            else:
                self._open_path(path)
        elif act_preview is not None and chosen is act_preview:
            self.file_open_requested.emit(str(path))
        elif chosen is act_reveal:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path if is_dir else path.parent)))
        elif chosen is act_copy:
            QGuiApplication.clipboard().setText(str(path))
            toast(self, "Path copied to clipboard", "success")

    def _open_root(self) -> None:
        root = self._project_dir()
        if root and root.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(root)))

    # -- history & checkpoints ------------------------------------------
    def _populate_history(self) -> None:
        while self.history_layout.count() > 1:
            item = self.history_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if not self.project:
            return

        def add(widget: QWidget) -> None:
            self.history_layout.insertWidget(self.history_layout.count() - 1, widget)

        # Checkpoints
        cp_head = QLabel("CHECKPOINTS")
        cp_head.setProperty("role", "eyebrow")
        add(cp_head)
        try:
            checkpoints = self.manager.store.list_checkpoints(self.project)
        except Exception:
            checkpoints = []
        if not checkpoints:
            hint = QLabel("No checkpoints yet. One is saved automatically before each agent run.")
            hint.setWordWrap(True)
            hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px; padding: 2px 2px 6px 2px;")
            add(hint)
        else:
            for cp in reversed(checkpoints[-14:]):
                add(self._checkpoint_row(cp))
        spacer = QWidget()
        spacer.setFixedHeight(6)
        add(spacer)

        # History
        hist_head = QLabel("HISTORY")
        hist_head.setProperty("role", "eyebrow")
        add(hist_head)
        history = list(self.project.get("history") or [])
        if not history:
            hint = QLabel("Nothing has happened in this project yet.")
            hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px; padding: 2px 2px;")
            add(hint)
            return
        for entry in reversed(history[-80:]):
            add(self._history_row(entry))

    def _checkpoint_row(self, cp: dict[str, Any]) -> QWidget:
        frame = QFrame()
        frame.setObjectName("checkpointRow")
        frame.setStyleSheet(
            "QFrame#checkpointRow { background: rgba(255,255,255,0.035); border: 1px solid rgba(255,255,255,0.07); border-radius: 9px; }"
        )
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(10, 7, 7, 7)
        lay.setSpacing(7)
        ic = QLabel()
        ic.setPixmap(icon_pixmap("clock", theme.ACCENT_HOVER, 15, 1.8))
        lay.addWidget(ic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        label = ElidedLabel(str(cp.get("label") or "Checkpoint"))
        label.setStyleSheet("color: #E4EAF3; font-size: 12px; font-weight: 580;")
        col.addWidget(label)
        meta = QLabel(
            f"{fmt_ts(cp.get('created_at'))} · {cp.get('clip_count', 0)} clips · {cp.get('media_count', 0)} media"
        )
        meta.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 10.5px;")
        col.addWidget(meta)
        lay.addLayout(col, 1)
        restore = TextButton("Restore", variant="toolbar")
        restore.setStyleSheet("padding: 4px 8px; font-size: 11px;")
        restore.setToolTip("Restore timeline and memory from this checkpoint")
        restore.clicked.connect(lambda _=False, cid=str(cp.get("id")): self._restore_checkpoint(cid, str(cp.get("label") or "")))
        lay.addWidget(restore, 0, Qt.AlignVCenter)
        return frame

    def _history_row(self, entry: dict[str, Any]) -> QWidget:
        frame = QWidget()
        frame.setStyleSheet("background: transparent;")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(2, 3, 2, 3)
        lay.setSpacing(8)
        kind = str(entry.get("type") or "")
        icon_name = HISTORY_ICONS.get(kind, "dot")
        color = {
            "render_final": theme.SUCCESS,
            "preview_rendered": theme.ACCENT_HOVER,
            "agent_run": "#C9B3F5",
            "checkpoint_restored": theme.WARNING,
        }.get(kind, theme.TEXT_3)
        ic = QLabel()
        ic.setFixedSize(15, 15)
        ic.setPixmap(icon_pixmap(icon_name, color, 14, 1.8))
        lay.addWidget(ic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        summary = QLabel(str(entry.get("summary") or kind))
        summary.setWordWrap(True)
        summary.setStyleSheet("color: #CFD7E3; font-size: 11.5px;")
        col.addWidget(summary)
        ts = QLabel(fmt_ts(entry.get("timestamp")))
        ts.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 10px;")
        col.addWidget(ts)
        lay.addLayout(col, 1)
        return frame

    def _create_checkpoint(self) -> None:
        if not self.project:
            return
        label = prompt_text(
            self,
            "Save checkpoint",
            "Snapshot the current timeline and project memory. You can restore it at any time from History.",
            label="Checkpoint label",
            placeholder="e.g. Before color pass",
            initial="Manual checkpoint",
            ok_label="Save checkpoint",
        )
        if not label:
            return
        try:
            entry = self.manager.store.create_checkpoint(self.project, label)
        except Exception as exc:
            toast(self, f"Could not save checkpoint: {exc}", "error")
            return
        self.refresh()
        toast(self, f"Checkpoint saved — {entry.get('label')}", "success")

    def _restore_checkpoint(self, cp_id: str, label: str) -> None:
        if not self.project:
            return
        ok = confirm(
            self,
            "Restore checkpoint?",
            f"The timeline and memory will be replaced with “{label}”. Your files and history stay intact, and the current state is recorded in history.",
            confirm_label="Restore",
        )
        if not ok:
            return
        try:
            self.manager.store.restore_checkpoint(self.project, cp_id)
        except Exception as exc:
            toast(self, f"Could not restore checkpoint: {exc}", "error")
            return
        self.project_restored.emit()
        self.refresh()
        toast(self, f"Restored “{label}”", "success")
