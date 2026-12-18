"""Workspaces page: choose where projects live and review recent folders."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..workspace import ProjectManager
from . import theme
from .backend import AsyncWorker
from .icons import icon_pixmap
from .widgets import ElidedLabel, FlowLayout, TextButton, toast

WORKSPACE_FOLDERS = [
    ("project.json", "timeline, settings, render state"),
    ("source/", "untouched copies of imported media"),
    ("assets/", "logos, fonts, overlays"),
    ("audio/", "music and voice tracks"),
    ("transcripts/", "Whisper and imported subtitles"),
    ("skills/", "synced skill reference files"),
    ("hyperframes/", "master motion-graphics composition"),
    ("renders/", "working files and render logs"),
    ("previews/", "draft preview cuts"),
    ("memory/", "brief, summaries, chat history, checkpoints"),
    ("logs/", "agent and render logs"),
    ("exports/", "final MP4, poster, QA and project bundle"),
]


def _fmt_size(size: int) -> str:
    if size >= 1_073_741_824:
        return f"{size / 1_073_741_824:.1f} GB"
    if size >= 1_048_576:
        return f"{size / 1_048_576:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


def _scan_workspace(path: Path) -> dict[str, Any]:
    projects = 0
    total_bytes = 0
    media_files = 0
    if path.exists() and path.is_dir():
        for root, dirs, files in os.walk(path):
            # Skip heavy/boring caches
            dirs[:] = [d for d in dirs if d not in {"node_modules", ".git", "__pycache__", "_work"}]
            for fname in files:
                fpath = os.path.join(root, fname)
                try:
                    total_bytes += os.path.getsize(fpath)
                except OSError:
                    pass
                if fname == "project.json" and os.path.basename(root) != "memory":
                    projects += 1
                if os.path.splitext(fname)[1].lower() in {".mp4", ".mov", ".mkv", ".webm", ".mp3", ".wav", ".m4a", ".png", ".jpg", ".jpeg"}:
                    media_files += 1
    return {"projects": projects, "bytes": total_bytes, "media": media_files}


class WorkspacesPage(QWidget):
    workspace_changed = Signal(str)

    def __init__(self, manager: ProjectManager, worker: AsyncWorker, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.manager = manager
        self.worker = worker
        self._alive = True
        self._scan_token = 0
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 24, 30, 20)
        root.setSpacing(0)

        eb = QLabel("WORKSPACES")
        eb.setProperty("role", "eyebrow")
        root.addWidget(eb)
        root.addSpacing(5)
        title = QLabel("Workspaces")
        title.setProperty("role", "display")
        root.addWidget(title)
        root.addSpacing(2)
        sub = QLabel("A workspace is a folder that holds your projects. Each project is fully self-contained, so you can keep client work, personal films or separate drives apart.")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; line-height: 1.5;")
        root.addWidget(sub)
        root.addSpacing(18)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        host = QWidget()
        host.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 6, 12)
        lay.setSpacing(14)

        # -- current workspace card ----------------------------------------
        current = QFrame()
        current.setProperty("card", "true")
        cl = QVBoxLayout(current)
        cl.setContentsMargins(20, 17, 20, 17)
        cl.setSpacing(0)
        top_row = QHBoxLayout()
        top_row.setSpacing(10)
        head_col = QVBoxLayout()
        head_col.setSpacing(2)
        label = QLabel("CURRENT WORKSPACE")
        label.setProperty("role", "eyebrow")
        head_col.addWidget(label)
        self.current_path = QLabel("")
        self.current_path.setProperty("role", "mono")
        self.current_path.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.current_path.setStyleSheet("color: #E8EDF5; font-size: 14px; font-weight: 560;")
        self.current_path.setWordWrap(True)
        head_col.addWidget(self.current_path)
        top_row.addLayout(head_col, 1)
        self.change_btn = TextButton("Change folder…", icon_name="folder-open")
        self.change_btn.clicked.connect(self._change_workspace)
        top_row.addWidget(self.change_btn, 0, Qt.AlignTop)
        self.open_btn = TextButton("Open folder", icon_name="external", variant="toolbar")
        self.open_btn.clicked.connect(self._open_current)
        top_row.addWidget(self.open_btn, 0, Qt.AlignTop)
        cl.addLayout(top_row)
        cl.addSpacing(12)

        stats = QHBoxLayout()
        stats.setSpacing(8)
        self.stat_projects = self._stat_tile("Projects", "—")
        self.stat_media = self._stat_tile("Media files", "—")
        self.stat_size = self._stat_tile("On disk", "—")
        for tile in (self.stat_projects, self.stat_media, self.stat_size):
            stats.addWidget(tile, 1)
        cl.addLayout(stats)
        lay.addWidget(current)

        # -- recent workspaces --------------------------------------------
        recent_card = QFrame()
        recent_card.setProperty("card", "true")
        rl = QVBoxLayout(recent_card)
        rl.setContentsMargins(20, 16, 20, 14)
        rl.setSpacing(8)
        rhead = QHBoxLayout()
        rlabel = QLabel("RECENT WORKSPACES")
        rlabel.setProperty("role", "eyebrow")
        rhead.addWidget(rlabel)
        rhead.addStretch(1)
        rl.addLayout(rhead)
        self.recent_host = QWidget()
        self.recent_host.setStyleSheet("background: transparent;")
        self.recent_layout = QVBoxLayout(self.recent_host)
        self.recent_layout.setContentsMargins(0, 0, 0, 0)
        self.recent_layout.setSpacing(6)
        rl.addWidget(self.recent_host)
        lay.addWidget(recent_card)

        # -- project folder anatomy ---------------------------------------
        anatomy = QFrame()
        anatomy.setProperty("card", "true")
        al = QVBoxLayout(anatomy)
        al.setContentsMargins(20, 16, 20, 16)
        al.setSpacing(8)
        alabel = QLabel("INSIDE EVERY PROJECT")
        alabel.setProperty("role", "eyebrow")
        al.addWidget(alabel)
        ahint = QLabel("Auteur keeps everything a project needs in one folder. Originals you import from elsewhere are copied into source/ and never modified.")
        ahint.setWordWrap(True)
        ahint.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12.5px;")
        al.addWidget(ahint)
        flow_host = QWidget()
        flow_host.setStyleSheet("background: transparent;")
        flow = FlowLayout(flow_host, margin=0, h_spacing=8, v_spacing=8)
        for name, note in WORKSPACE_FOLDERS:
            chip = QFrame()
            chip.setObjectName("anatomyChip")
            chip.setStyleSheet(
                "QFrame#anatomyChip { background: rgba(255,255,255,0.035); border: 1px solid rgba(255,255,255,0.07); border-radius: 8px; }"
            )
            chip.setToolTip(note)
            chl = QHBoxLayout(chip)
            chl.setContentsMargins(9, 5, 10, 5)
            chl.setSpacing(6)
            nm = QLabel(name)
            nm.setStyleSheet("color: #DCE3EE; font-size: 11.5px; font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace; background: transparent; border: none;")
            chl.addWidget(nm)
            flow.addWidget(chip)
        flow_host.setMinimumHeight(96)
        al.addWidget(flow_host)
        lay.addWidget(anatomy)
        lay.addStretch(1)

        scroll.setWidget(host)
        root.addWidget(scroll, 1)

    def _stat_tile(self, label: str, value: str) -> QFrame:
        tile = QFrame()
        tile.setObjectName("statTile")
        tile.setStyleSheet(
            "QFrame#statTile { background: rgba(255,255,255,0.03); border: 1px solid rgba(255,255,255,0.06); border-radius: 10px; }"
        )
        tl = QVBoxLayout(tile)
        tl.setContentsMargins(13, 10, 13, 10)
        tl.setSpacing(2)
        val = QLabel(value)
        val.setStyleSheet("color: #F2F5FA; font-size: 19px; font-weight: 650; background: transparent; border: none;")
        tl.addWidget(val)
        cap = QLabel(label)
        cap.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px; background: transparent; border: none;")
        tl.addWidget(cap)
        tile._value = val  # type: ignore[attr-defined]
        return tile

    # -- data ----------------------------------------------------------
    def refresh(self) -> None:
        if not self._alive:
            return
        path = self.manager.workspace_dir
        self.current_path.setText(str(path))
        self._render_recent()
        self._refresh_stats(path)

    def _refresh_stats(self, path: Path) -> None:
        self._scan_token += 1
        token = self._scan_token
        for tile in (self.stat_projects, self.stat_media, self.stat_size):
            tile._value.setText("…")  # type: ignore[attr-defined]

        async def work():
            return await asyncio.to_thread(_scan_workspace, path)

        def done(stats: dict[str, Any]) -> None:
            if not self._alive or token != self._scan_token:
                return
            self.stat_projects._value.setText(str(stats.get("projects", 0)))  # type: ignore[attr-defined]
            self.stat_media._value.setText(str(stats.get("media", 0)))  # type: ignore[attr-defined]
            self.stat_size._value.setText(_fmt_size(int(stats.get("bytes", 0))))  # type: ignore[attr-defined]

        def failed(exc: Exception) -> None:
            if token != self._scan_token:
                return
            for tile in (self.stat_projects, self.stat_media, self.stat_size):
                tile._value.setText("—")  # type: ignore[attr-defined]

        self.worker.submit(work(), on_done=done, on_error=failed)

    def _render_recent(self) -> None:
        while self.recent_layout.count():
            item = self.recent_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        current = str(self.manager.workspace_dir.resolve())
        recent: list[str] = list(self.manager.config.recent_workspaces or [])
        # Make sure the active workspace is represented at the top.
        ordered = [current] + [p for p in recent if str(Path(p).expanduser().resolve()) != current]
        ordered = ordered[:7]
        any_row = False
        for raw in ordered:
            p = Path(raw).expanduser()
            is_current = str(p.resolve()) == current if p.exists() else raw == current
            if is_current:
                continue
            row = self._recent_row(p)
            self.recent_layout.addWidget(row)
            any_row = True
        if not any_row:
            hint = QLabel("No other workspaces yet. Use “Change folder…” to keep projects in a different location — for example a dedicated drive or a client folder.")
            hint.setWordWrap(True)
            hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 12px; padding: 4px 0;")
            self.recent_layout.addWidget(hint)

    def _recent_row(self, path: Path) -> QWidget:
        exists = path.exists()
        count = 0
        if exists:
            try:
                for child in path.iterdir():
                    if child.is_dir() and (child / "project.json").exists():
                        count += 1
            except OSError:
                count = 0
        frame = QFrame()
        frame.setObjectName("recentRow")
        frame.setStyleSheet(
            "QFrame#recentRow { background: rgba(255,255,255,0.028); border: 1px solid rgba(255,255,255,0.06); border-radius: 9px; }"
            "QFrame#recentRow:hover { border-color: rgba(255,255,255,0.14); }"
        )
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(12, 8, 8, 8)
        lay.setSpacing(9)
        ic = QLabel()
        ic.setPixmap(icon_pixmap("workspace", theme.TEXT_2 if exists else theme.TEXT_3, 16, 1.8))
        lay.addWidget(ic, 0, Qt.AlignVCenter)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        name = ElidedLabel(path.name or str(path))
        name.setStyleSheet("color: #E6ECF4; font-size: 12.5px; font-weight: 580;")
        col.addWidget(name)
        if exists:
            detail = f"{count} project{'s' if count != 1 else ''}"
        else:
            detail = "Folder no longer exists"
        meta = ElidedLabel(f"{path}  ·  {detail}")
        meta.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        col.addWidget(meta)
        lay.addLayout(col, 1)
        if exists:
            use = TextButton("Use", variant="toolbar")
            use.setStyleSheet("padding: 4px 8px; font-size: 11.5px;")
            use.setToolTip("Make this the active workspace")
            use.clicked.connect(lambda _=False, p=path: self._use_workspace(p))
            lay.addWidget(use)
        else:
            forget = TextButton("Forget", variant="toolbar")
            forget.setStyleSheet("padding: 4px 8px; font-size: 11.5px;")
            forget.clicked.connect(lambda _=False, p=str(path): self._forget_workspace(p))
            lay.addWidget(forget)
        return frame

    # -- actions -------------------------------------------------------
    def _remember(self, path: str) -> None:
        recent = [p for p in (self.manager.config.recent_workspaces or []) if p != path]
        self.manager.config_store.update(recent_workspaces=([path] + recent)[:8])

    def _use_workspace(self, path: Path) -> None:
        try:
            resolved = self.manager.set_workspace(path)
        except Exception as exc:
            toast(self, f"Could not use that folder: {exc}", "error")
            return
        self._remember(str(resolved))
        self.refresh()
        self.workspace_changed.emit(str(resolved))
        toast(self, f"Workspace switched to {resolved.name or resolved}", "success")

    def _forget_workspace(self, path: str) -> None:
        recent = [p for p in (self.manager.config.recent_workspaces or []) if p != path]
        self.manager.config_store.update(recent_workspaces=recent)
        self.refresh()

    def _change_workspace(self) -> None:
        start = str(self.manager.workspace_dir) if self.manager.workspace_dir.exists() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose workspace folder", start)
        if chosen:
            self._use_workspace(Path(chosen))

    def _open_current(self) -> None:
        path = self.manager.workspace_dir
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def dispose(self) -> None:
        self._alive = False
