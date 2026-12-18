"""Preview panel: in-app video player, render controls, progress and QA summary."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QVideoFrame, QVideoSink
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..utils import format_duration
from . import theme
from .icons import icon_pixmap, make_icon
from .widgets import (
    ElidedLabel,
    GlassPanel,
    IconButton,
    SegmentedControl,
    TextButton,
    make_badge,
    set_prop,
    toast,
)

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


def format_ms(ms: int) -> str:
    secs = max(0, int(ms // 1000))
    return f"{secs // 60}:{secs % 60:02d}"


class VideoSurface(QWidget):
    """Paints video frames delivered by QVideoSink, with a poster fallback.

    Using a QVideoSink + custom painting keeps playback working across
    platforms and rendering backends (including software/offscreen contexts
    where QVideoWidget's GPU path is unavailable).
    """

    position_changed = Signal(int)
    duration_changed = Signal(int)
    playback_changed = Signal(bool)
    loaded = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setMinimumHeight(168)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(0.8)
        self.player.setAudioOutput(self.audio)
        self.sink = QVideoSink(self)
        self.player.setVideoSink(self.sink)
        self.sink.videoFrameChanged.connect(self._on_frame)
        self.player.positionChanged.connect(self.position_changed.emit)
        self.player.durationChanged.connect(self.duration_changed.emit)
        self.player.playbackStateChanged.connect(
            lambda state: self.playback_changed.emit(state == QMediaPlayer.PlayingState)
        )
        self.player.mediaStatusChanged.connect(self._on_status)
        self._frame: QImage | None = None
        self._poster: QPixmap | None = None
        self._kind = "none"
        self._path: Path | None = None
        self._muted = False

    # -- media -----------------------------------------------------------
    def load(self, path: Path, poster: Path | None = None, *, kind: str = "video") -> None:
        self._path = Path(path)
        self._kind = kind
        self._frame = None
        self._poster = QPixmap(str(poster)) if poster and Path(poster).exists() else None
        if self._poster is not None and self._poster.isNull():
            self._poster = None
        if kind == "image":
            self.player.stop()
            self.player.setSource(QUrl())
            self.position_changed.emit(0)
            self.duration_changed.emit(0)
        else:
            self.player.stop()
            self.player.setSource(QUrl.fromLocalFile(str(self._path)))
            self.player.setPosition(0)
            self.position_changed.emit(0)
        self.update()

    def clear_media(self) -> None:
        self.player.stop()
        self.player.setSource(QUrl())
        self._frame = None
        self._poster = None
        self._kind = "none"
        self._path = None
        self.position_changed.emit(0)
        self.duration_changed.emit(0)
        self.playback_changed.emit(False)
        self.update()

    def play(self) -> None:
        if self._kind == "video" and self._path is not None:
            self.player.play()

    def pause(self) -> None:
        self.player.pause()

    def toggle(self) -> None:
        if self._kind != "video":
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def seek(self, ms: int) -> None:
        if self._kind == "video":
            self.player.setPosition(max(0, int(ms)))

    def set_volume(self, volume: float) -> None:
        self.audio.setVolume(max(0.0, min(1.0, volume)))

    def set_muted(self, muted: bool) -> None:
        self._muted = muted
        self.audio.setMuted(muted)

    @property
    def kind(self) -> str:
        return self._kind

    @property
    def playing(self) -> bool:
        return self.player.playbackState() == QMediaPlayer.PlayingState

    @property
    def duration(self) -> int:
        if self._kind != "video":
            return 0
        return max(0, int(self.player.duration()))

    @property
    def position(self) -> int:
        if self._kind != "video":
            return 0
        return max(0, int(self.player.position()))

    # -- events ----------------------------------------------------------
    def _on_frame(self, frame: QVideoFrame) -> None:
        if not frame.isValid():
            return
        image = frame.toImage()
        if image.isNull():
            return
        self._frame = image
        self.update()

    def _on_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if self._kind != "video":
            return
        if status == QMediaPlayer.MediaStatus.LoadedMedia:
            self.loaded.emit(True)
        elif status == QMediaPlayer.MediaStatus.InvalidMedia:
            self.loaded.emit(False)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = QRectF(self.rect())
        path = QPainterPath()
        path.addRoundedRect(rect, 10, 10)
        painter.fillPath(path, QColor("#030406"))
        painter.setClipPath(path)

        image = self._frame if (self._kind == "video" and self._frame is not None and not self._frame.isNull()) else None
        if image is not None:
            sw, sh = image.width(), image.height()
            if sw > 0 and sh > 0:
                scale = min(rect.width() / sw, rect.height() / sh)
                tw, th = sw * scale, sh * scale
                target = QRectF(rect.center().x() - tw / 2.0, rect.center().y() - th / 2.0, tw, th)
                painter.drawImage(target, image)
        elif self._poster is not None and not self._poster.isNull():
            pm = self._poster
            sw, sh = pm.width(), pm.height()
            if sw > 0 and sh > 0:
                scale = min(rect.width() / sw, rect.height() / sh)
                tw, th = sw * scale, sh * scale
                target = QRectF(rect.center().x() - tw / 2.0, rect.center().y() - th / 2.0, tw, th)
                painter.drawPixmap(target, pm, QRectF(0, 0, sw, sh))
        painter.end()


class PreviewPanel(GlassPanel):
    render_preview_requested = Signal()
    render_final_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, radius=16, tone="panel", margins=(0, 0, 0, 0), spacing=0)
        self.project: dict[str, Any] | None = None
        self._files: dict[str, Path | None] = {"final": None, "preview": None, "external": None}
        self._posters: dict[str, Path | None] = {"final": None, "preview": None, "external": None}
        self._engines: dict[str, str] = {"final": "", "preview": "", "external": ""}
        self._source: str | None = None
        self._rendering = False
        self._locked = False
        self._dragging = False
        self._qa_expanded = False
        self._qa_ok = True
        self._build_ui()

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        header = QWidget()
        hl = QHBoxLayout(header)
        hl.setContentsMargins(18, 13, 12, 11)
        hl.setSpacing(8)
        title = QLabel("Preview")
        title.setProperty("role", "h1")
        hl.addWidget(title)
        self.engine_badge = make_badge("HyperFrames", "neutral")
        self.engine_badge.hide()
        hl.addWidget(self.engine_badge)
        hl.addStretch(1)
        self.qa_badge = make_badge("QA passed", "success")
        self.qa_badge.hide()
        hl.addWidget(self.qa_badge)
        self.frame_info = QLabel("")
        self.frame_info.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px; font-family: 'JetBrains Mono', monospace;")
        hl.addWidget(self.frame_info)
        self.layout().addWidget(header)

        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setContentsMargins(16, 2, 16, 14)
        bl.setSpacing(10)

        # Video shell
        shell_wrap = QWidget()
        sl = QVBoxLayout(shell_wrap)
        sl.setContentsMargins(0, 0, 0, 0)
        self.shell = QFrame()
        self.shell.setObjectName("videoShell")
        self.shell.setMinimumHeight(190)
        self.shell.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        shell_l = QVBoxLayout(self.shell)
        shell_l.setContentsMargins(1, 1, 1, 1)
        self.stack = QStackedWidget()
        self.stack.setStyleSheet("background: transparent;")
        self.placeholder = self._build_placeholder()
        self.surface = VideoSurface()
        self.stack.addWidget(self.placeholder)
        self.stack.addWidget(self.surface)
        shell_l.addWidget(self.stack)
        sl.addWidget(self.shell)
        bl.addWidget(shell_wrap, 1)

        # Playback controls
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.play_btn = IconButton("play", "Play / pause", size=32, icon_size=16, color=theme.TEXT)
        self.play_btn.clicked.connect(self.surface.toggle)
        controls.addWidget(self.play_btn)
        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 11.5px; font-family: 'JetBrains Mono', monospace;")
        self.time_label.setMinimumWidth(78)
        controls.addWidget(self.time_label)
        self.scrub = QSlider(Qt.Horizontal)
        self.scrub.setRange(0, 1000)
        self.scrub.setCursor(Qt.PointingHandCursor)
        self.scrub.sliderPressed.connect(self._scrub_start)
        self.scrub.sliderReleased.connect(self._scrub_end)
        self.scrub.valueChanged.connect(self._scrub_changed)
        self.scrub.sliderMoved.connect(self._scrub_changed)
        controls.addWidget(self.scrub, 1)
        self.volume_btn = IconButton("volume", "Mute / unmute", size=28, icon_size=16)
        self.volume_btn.clicked.connect(self._toggle_mute)
        controls.addWidget(self.volume_btn)
        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(80)
        self.volume_slider.setFixedWidth(64)
        self.volume_slider.setCursor(Qt.PointingHandCursor)
        self.volume_slider.valueChanged.connect(self._on_volume)
        controls.addWidget(self.volume_slider)
        bl.addLayout(controls)

        # Source row
        source_row = QHBoxLayout()
        source_row.setSpacing(6)
        self.source_seg = SegmentedControl(
            [("final", "Final export"), ("preview", "Draft preview"), ("external", "Project file")], current=0
        )
        self.source_seg.set_option_visible("external", False)
        self.source_seg.changed.connect(self._on_segment)
        source_row.addWidget(self.source_seg)
        source_row.addStretch(1)
        self.open_btn = IconButton("external", "Open in default player", size=28, icon_size=15)
        self.open_btn.clicked.connect(self._open_current)
        source_row.addWidget(self.open_btn)
        self.reveal_btn = IconButton("folder-open", "Show in folder", size=28, icon_size=15)
        self.reveal_btn.clicked.connect(self._reveal_current)
        source_row.addWidget(self.reveal_btn)
        bl.addLayout(source_row)

        # Render actions
        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.preview_btn = TextButton("Render preview", icon_name="eye")
        self.preview_btn.setToolTip("Render a fast half-resolution draft (HyperFrames draft quality)")
        self.preview_btn.clicked.connect(self.render_preview_requested.emit)
        actions.addWidget(self.preview_btn)
        actions.addStretch(1)
        self.final_btn = TextButton("Render final", icon_name="film", variant="primary")
        self.final_btn.setToolTip("Render the delivery video, run quality checks and build the editable project bundle")
        self.final_btn.clicked.connect(self.render_final_requested.emit)
        actions.addWidget(self.final_btn)
        self.cancel_btn = TextButton("Cancel", icon_name="x", variant="danger")
        self.cancel_btn.clicked.connect(self.cancel_requested.emit)
        self.cancel_btn.hide()
        actions.addWidget(self.cancel_btn)
        bl.addLayout(actions)

        # Progress
        self.progress_box = QWidget()
        pl = QVBoxLayout(self.progress_box)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(5)
        prow = QHBoxLayout()
        prow.setContentsMargins(0, 0, 0, 0)
        self.progress_label = ElidedLabel("Preparing…")
        self.progress_label.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 11.5px;")
        prow.addWidget(self.progress_label, 1)
        self.progress_pct = QLabel("0%")
        self.progress_pct.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 11.5px; font-family: 'JetBrains Mono', monospace;")
        prow.addWidget(self.progress_pct)
        pl.addLayout(prow)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1000)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(6)
        pl.addWidget(self.progress_bar)
        self.progress_box.hide()
        bl.addWidget(self.progress_box)

        # QA box
        self.qa_box = QFrame()
        self.qa_box.setObjectName("qaBox")
        ql = QVBoxLayout(self.qa_box)
        ql.setContentsMargins(12, 9, 12, 9)
        ql.setSpacing(6)
        qtop = QHBoxLayout()
        qtop.setSpacing(8)
        self.qa_icon = QLabel()
        self.qa_icon.setFixedSize(16, 16)
        qtop.addWidget(self.qa_icon)
        self.qa_title = QLabel("")
        self.qa_title.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #E9EEF6;")
        self.qa_title.setWordWrap(True)
        qtop.addWidget(self.qa_title, 1)
        self.qa_toggle = TextButton("Details", variant="link")
        self.qa_toggle.clicked.connect(self._toggle_qa)
        qtop.addWidget(self.qa_toggle)
        ql.addLayout(qtop)
        self.qa_checks_host = QWidget()
        self.qa_checks = QVBoxLayout(self.qa_checks_host)
        self.qa_checks.setContentsMargins(0, 2, 0, 0)
        self.qa_checks.setSpacing(3)
        self.qa_checks_host.hide()
        ql.addWidget(self.qa_checks_host)
        self.qa_box.hide()
        bl.addWidget(self.qa_box)

        self.layout().addWidget(body, 1)

        # Signals
        self.surface.position_changed.connect(self._on_position)
        self.surface.duration_changed.connect(self._on_duration)
        self.surface.playback_changed.connect(self._on_playback)
        self.surface.loaded.connect(self._on_loaded)
        self._set_transport_enabled(False)

    def _build_placeholder(self) -> QWidget:
        page = QWidget()
        page.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(6)
        lay.setAlignment(Qt.AlignCenter)
        icon = QLabel()
        icon.setPixmap(icon_pixmap("film", "#3A4457", 34, 1.5))
        icon.setAlignment(Qt.AlignCenter)
        lay.addWidget(icon)
        self.placeholder_title = QLabel("Nothing to preview yet")
        self.placeholder_title.setAlignment(Qt.AlignCenter)
        self.placeholder_title.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; font-weight: 600;")
        lay.addWidget(self.placeholder_title)
        self.placeholder_sub = QLabel("Ask the director for a cut, or use Render preview to build a draft.")
        self.placeholder_sub.setAlignment(Qt.AlignCenter)
        self.placeholder_sub.setWordWrap(True)
        self.placeholder_sub.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px;")
        lay.addWidget(self.placeholder_sub)
        return page

    # -- project binding -------------------------------------------------
    def set_project(self, project: dict[str, Any] | None, *, prefer: str | None = None) -> None:
        previous_dir = str(self.project.get("_dir")) if self.project else None
        self.project = project
        if project is None:
            self._files = {"final": None, "preview": None, "external": None}
            self._source = None
            self.source_seg.set_option_visible("external", False)
            self.source_seg.set_current(0)
            self.surface.clear_media()
            self.stack.setCurrentIndex(0)
            self._set_transport_enabled(False)
            self.engine_badge.hide()
            self.qa_badge.hide()
            self.qa_box.hide()
            self.frame_info.setText("")
            self._update_action_buttons()
            return
        project_dir = Path(project["_dir"])
        render = project.get("render", {}) or {}

        def resolve(rel: Any) -> Path | None:
            if not rel:
                return None
            candidate = project_dir / str(rel)
            return candidate if candidate.exists() else None

        same_project = previous_dir is not None and previous_dir == str(project.get("_dir"))
        self._files["final"] = resolve(render.get("last_export"))
        self._files["preview"] = resolve(render.get("last_preview"))
        had_external = self._files.get("external") if same_project else None
        self._files["external"] = had_external if (had_external is not None and Path(had_external).exists()) else None
        self._posters["external"] = self._posters.get("external") if self._files["external"] is not None else None
        self.source_seg.set_option_visible("external", self._files["external"] is not None)
        for kind in ("final", "preview"):
            poster = resolve(render.get(f"last_{'export' if kind == 'final' else 'preview'}_poster"))
            if poster is None and self._files[kind] is not None:
                candidate = self._files[kind].with_suffix(".jpg")  # type: ignore[union-attr]
                poster = candidate if candidate.exists() else None
            self._posters[kind] = poster
        self._engines["final"] = str(render.get("last_export_engine") or "")
        self._engines["preview"] = str(render.get("last_preview_engine") or "")

        self.qa_badge.setVisible(bool(render.get("last_qa")))
        if render.get("last_qa"):
            ok = bool(render["last_qa"].get("ok"))
            self.qa_badge.setText("QA passed" if ok else "QA needs attention")
            set_prop(self.qa_badge, "badge", "success" if ok else "danger")
        self._render_qa(render.get("last_qa"))

        if prefer and self._files.get(prefer) is not None:
            target = prefer
        elif prefer is None and same_project and self._source and self._files.get(self._source) is not None:
            target = self._source
        elif self._files.get("final") is not None:
            target = "final"
        elif self._files.get("preview") is not None:
            target = "preview"
        elif self._files.get("external") is not None:
            target = "external"
        else:
            target = None
        if target is not None:
            self._load_source(target)
        else:
            self._source = None
            self.source_seg.set_option_visible("external", False)
            self.surface.clear_media()
            self.stack.setCurrentIndex(0)
            self._set_transport_enabled(False)
            self.engine_badge.hide()
            self.frame_info.setText("")
            self._update_action_buttons()

    def show_external(self, path: Path, poster: Path | None = None) -> None:
        """Preview an arbitrary project file (media from source/, assets/, renders/…)."""
        path = Path(path)
        if not path.exists():
            return
        if poster is None:
            candidate = path.with_suffix(".jpg")
            poster = candidate if candidate.exists() else None
        self._files["external"] = path
        self._posters["external"] = poster
        self._engines["external"] = ""
        self.source_seg.set_option_visible("external", True)
        self._load_source("external", autoplay=False)

    def play_source(self) -> None:
        if self._source and self._files.get(self._source) is not None:
            if self.surface.kind == "image":
                return
            self.surface.play()

    def current_source(self) -> str | None:
        return self._source

    def current_path(self) -> Path | None:
        if self._source:
            return self._files.get(self._source)
        return None

    # -- loading / transport --------------------------------------------
    def _on_segment(self, index: int) -> None:
        value = self.source_seg.value()
        if value and self._files.get(value) is not None and value != self._source:
            self._load_source(value)
        elif value and self._files.get(value) is None and self._source is not None:
            self.source_seg.set_value(self._source)

    def _load_source(self, kind: str, *, autoplay: bool = False) -> None:
        path = self._files.get(kind)
        if path is None or not path.exists():
            return
        self._source = kind
        self.source_seg.set_enabled("final", self._files.get("final") is not None)
        self.source_seg.set_enabled("preview", self._files.get("preview") is not None)
        self.source_seg.set_enabled("external", self._files.get("external") is not None)
        self.source_seg.set_value(kind)
        media_kind = "image" if path.suffix.lower() in IMAGE_EXTENSIONS else "video"
        self.surface.load(path, self._posters.get(kind), kind=media_kind)
        self.stack.setCurrentIndex(1)
        self._set_transport_enabled(True, video=media_kind == "video")
        engine = self._engines.get(kind) or ""
        if engine:
            self.engine_badge.setText("HyperFrames" if engine == "hyperframes" else "FFmpeg fallback")
            set_prop(self.engine_badge, "badge", "accent" if engine == "hyperframes" else "warning")
            self.engine_badge.show()
        else:
            self.engine_badge.hide()
        self.scrub.setValue(0)
        info = self.project.get("settings", {}) if self.project else {}
        if kind == "final" and info:
            self.frame_info.setText(f"{info.get('width', '')}×{info.get('height', '')} · {info.get('fps', '')}fps")
        elif kind == "external":
            self.frame_info.setText(path.name if len(path.name) <= 28 else path.name[:27] + "…")
        else:
            self.frame_info.setText("")
        self._update_time_label(0, 0)
        self._update_action_buttons()
        if autoplay and media_kind == "video":
            QTimer.singleShot(150, self.surface.play)

    def _set_transport_enabled(self, enabled: bool, *, video: bool = True) -> None:
        self.play_btn.setEnabled(enabled and video)
        self.scrub.setEnabled(enabled and video)
        self.volume_btn.setEnabled(enabled and video)
        self.volume_slider.setEnabled(enabled and video)
        self.open_btn.setEnabled(enabled)
        self.reveal_btn.setEnabled(enabled)
        if not enabled:
            self.play_btn.set_icon("play")
            self.time_label.setText("0:00 / 0:00")
            self.scrub.setValue(0)

    def _update_action_buttons(self) -> None:
        has_clips = bool(self.project and (self.project.get("timeline", {}).get("clips") or []))
        enabled = has_clips and not self._rendering and not self._locked
        self.preview_btn.setEnabled(enabled)
        self.final_btn.setEnabled(enabled)
        if not has_clips:
            tip = "Add clips to the timeline first — ask the director or import media."
        elif self._locked:
            tip = "The director is working — wait for this run to finish."
        else:
            tip = ""
        self.preview_btn.setToolTip(tip or "Render a fast half-resolution draft (HyperFrames draft quality)")
        self.final_btn.setToolTip(tip or "Render the delivery video, run quality checks and build the editable project bundle")

    def set_locked(self, locked: bool) -> None:
        self._locked = bool(locked)
        self._update_action_buttons()

    def _on_position(self, pos: int) -> None:
        dur = self.surface.duration
        if not self._dragging and dur > 0:
            self.scrub.blockSignals(True)
            self.scrub.setValue(int(1000 * pos / dur))
            self.scrub.blockSignals(False)
            self._update_time_label(pos, dur)

    def _on_duration(self, dur: int) -> None:
        self._update_time_label(self.surface.position, dur)

    def _on_playback(self, playing: bool) -> None:
        self.play_btn.set_icon("pause" if playing else "play")

    def _on_loaded(self, ok: bool) -> None:
        if not ok and self._source is not None:
            toast(self, "The built-in player couldn't open this file. Use the open button to play it externally.", "warning")

    def _update_time_label(self, pos: int, dur: int) -> None:
        self.time_label.setText(f"{format_ms(pos)} / {format_ms(dur)}")

    def _scrub_start(self) -> None:
        self._dragging = True

    def _scrub_changed(self, value: int) -> None:
        dur = self.surface.duration
        if self._dragging and dur > 0:
            self._update_time_label(int(dur * value / 1000), dur)

    def _scrub_end(self) -> None:
        dur = self.surface.duration
        self._dragging = False
        if dur > 0:
            self.surface.seek(int(dur * self.scrub.value() / 1000))

    def _on_volume(self, value: int) -> None:
        self.surface.set_volume(value / 100.0)
        if value > 0:
            self.surface.set_muted(False)
            self.volume_btn.set_icon("volume")
            self.volume_btn.setToolTip("Mute")

    def _toggle_mute(self) -> None:
        muted = not self.surface._muted  # noqa: SLF001 - simple internal state toggle
        self.surface.set_muted(muted)
        self.volume_btn.set_icon("volume" if not muted else "x")
        self.volume_btn.setToolTip("Unmute" if muted else "Mute")

    def _open_current(self) -> None:
        path = self.current_path()
        if path and path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _reveal_current(self) -> None:
        path = self.current_path()
        if path and path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def stop_playback(self) -> None:
        try:
            self.surface.player.stop()
        except Exception:
            pass

    # -- render progress -------------------------------------------------
    def set_rendering(self, active: bool, kind: str = "") -> None:
        self._rendering = active
        if active:
            self.progress_box.show()
            self.progress_bar.setValue(0)
            self.progress_pct.setText("0%")
            self.progress_label.setFullText("Preparing " + ("final render" if kind == "final" else "preview") + "…")
            self.cancel_btn.show()
            self.cancel_btn.setEnabled(True)
            self.source_seg.setEnabled(False)
        else:
            self.progress_box.hide()
            self.cancel_btn.hide()
            self.source_seg.setEnabled(True)
        self._update_action_buttons()

    def set_progress(self, percent: float, label: str) -> None:
        pct = max(0.0, min(100.0, float(percent)))
        self.progress_bar.setValue(int(pct * 10))
        self.progress_pct.setText(f"{pct:.0f}%")
        self.progress_label.setFullText(label or "Working…")

    # -- QA summary ------------------------------------------------------
    def _render_qa(self, qa: dict[str, Any] | None) -> None:
        if not qa:
            self.qa_box.hide()
            return
        checks = qa.get("checks") or []
        fails = [c for c in checks if c.get("status") == "fail"]
        warns = [c for c in checks if c.get("status") == "warn"]
        passed = len([c for c in checks if c.get("status") == "pass"])
        ok = bool(qa.get("ok"))
        self._qa_ok = ok
        set_prop(self.qa_box, "state", "ok" if ok else "fail")
        if ok:
            text = f"Quality checks passed — {passed} of {len(checks)} checks" + (f", {len(warns)} warning(s)" if warns else "")
            self.qa_icon.setPixmap(icon_pixmap("shield", theme.SUCCESS, 16, 2.0))
        else:
            text = f"Quality checks failed — {len(fails)} issue(s) to fix" + (f", {len(warns)} warning(s)" if warns else "")
            self.qa_icon.setPixmap(icon_pixmap("alert", theme.DANGER, 16, 2.0))
        self.qa_title.setText(text)
        # Rebuild check rows
        while self.qa_checks.count():
            item = self.qa_checks.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        for check in checks:
            status = check.get("status", "pass")
            color = {"pass": theme.SUCCESS, "warn": theme.WARNING, "fail": theme.DANGER}.get(status, theme.TEXT_3)
            icon_name = {"pass": "check", "warn": "alert", "fail": "x"}.get(status, "dot")
            row_widget = QWidget()
            rl = QHBoxLayout(row_widget)
            rl.setContentsMargins(0, 1, 0, 1)
            rl.setSpacing(7)
            ic = QLabel()
            ic.setFixedSize(14, 14)
            ic.setPixmap(icon_pixmap(icon_name, color, 13, 2.1))
            rl.addWidget(ic, 0, Qt.AlignTop)
            txt = QLabel(f"<b style='color:#DCE3EE'>{check.get('label', check.get('id', ''))}</b> — <span style='color:{theme.TEXT_2}'>{check.get('detail', '')}</span>")
            txt.setWordWrap(True)
            txt.setTextFormat(Qt.RichText)
            txt.setStyleSheet("font-size: 11.5px;")
            rl.addWidget(txt, 1)
            self.qa_checks.addWidget(row_widget)
        self._qa_expanded = not ok
        self.qa_checks_host.setVisible(self._qa_expanded)
        self.qa_toggle.setText("Hide details" if self._qa_expanded else "Details")
        self.qa_box.show()

    def _toggle_qa(self) -> None:
        self._qa_expanded = not self._qa_expanded
        self.qa_checks_host.setVisible(self._qa_expanded)
        self.qa_toggle.setText("Hide details" if self._qa_expanded else "Details")
