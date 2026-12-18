"""Studio page: chat-first editing workspace with preview, activity and project files."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..agent import AuteurAgent, describe_tool_call, history_for_ui, load_history, save_history
from ..cancellation import CancellationToken
from ..config import ConfigStore
from ..llm import create_provider
from ..llm.base import LLMError
from ..media.renderer import RenderManager
from ..project import reflow_timeline, timeline_duration
from ..secrets_store import SecretStore
from ..utils import format_duration
from ..workspace import ProjectManager
from . import theme
from .activity_panel import ActivityPanel
from .backend import AsyncWorker
from .chat_panel import ChatPanel
from .dialogs import confirm
from .files_panel import FilesPanel
from .icons import make_icon
from .preview_panel import PreviewPanel
from .widgets import ElidedLabel, IconButton, TextButton, make_badge, set_prop, toast

log = logging.getLogger(__name__)

MEDIA_PATTERNS = (
    "Media files (*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.mts *.mp3 *.wav *.m4a *.aac *.flac *.ogg "
    "*.png *.jpg *.jpeg *.webp *.srt *.vtt);;All files (*)"
)

PANEL_KEYS = ("chat", "preview", "activity", "files")


class StudioPage(QWidget):
    project_updated = Signal(dict)
    new_project_requested = Signal()
    open_settings = Signal()
    project_cleared = Signal()

    def __init__(
        self,
        manager: ProjectManager,
        config_store: ConfigStore,
        worker: AsyncWorker,
        *,
        secrets: SecretStore | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.config_store = config_store
        self.worker = worker
        self.secrets = secrets or SecretStore(manager.config_store.paths)
        self.renderer = RenderManager(manager.store)
        self.project: dict[str, Any] | None = None

        self._agent_running = False
        self._token: CancellationToken | None = None
        self._render_kind: str | None = None
        self._rendering = False
        self._importing = False
        self._active_tool: dict[str, str] | None = None
        self._pending_prefer: str | None = None
        self._session_id = 0

        self.setAcceptDrops(True)
        self._build_ui()
        self._restore_layout()
        self._update_topbar()
        self._apply_panel_visibility()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 12, 12)
        root.setSpacing(8)

        # -- top bar ------------------------------------------------------
        top = QWidget()
        top.setFixedHeight(46)
        tl = QHBoxLayout(top)
        tl.setContentsMargins(8, 0, 4, 0)
        tl.setSpacing(8)
        self.title_label = ElidedLabel("Studio")
        self.title_label.setStyleSheet("color: #F2F5FA; font-size: 16.5px; font-weight: 660; letter-spacing: -0.2px;")
        self.title_label.setMinimumWidth(84)
        self.title_label.setMaximumWidth(250)
        tl.addWidget(self.title_label, 0)
        self.meta_row = QWidget()
        self.meta_row.setStyleSheet("background: transparent;")
        ml = QHBoxLayout(self.meta_row)
        ml.setContentsMargins(0, 0, 0, 0)
        ml.setSpacing(6)
        self.meta_aspect = make_badge("16:9 · 30 fps", "neutral")
        self.meta_duration = make_badge("0:00 · 0 clips", "neutral")
        self.meta_qa = make_badge("Not rendered", "neutral")
        for badge in (self.meta_aspect, self.meta_duration, self.meta_qa):
            ml.addWidget(badge)
        tl.addWidget(self.meta_row, 0, Qt.AlignVCenter)
        tl.addStretch(1)

        self.new_btn = TextButton("New project", icon_name="plus", variant="primary")
        self.new_btn.clicked.connect(self.new_project_requested.emit)
        tl.addWidget(self.new_btn)

        self.import_btn = TextButton("Import", icon_name="upload", variant="toolbar")
        self.import_btn.setToolTip("Copy footage, audio, images or subtitles into this project")
        self.import_btn.setStyleSheet("padding: 6px 10px;")
        self.import_btn.clicked.connect(self.import_media_dialog)
        tl.addWidget(self.import_btn)

        self.render_btn = TextButton("Render", icon_name="film", variant="primary")
        self.render_btn.setStyleSheet("padding: 6px 12px;")
        self.render_btn.setToolTip("Render the delivery video, run quality checks and build the editable project bundle")
        self.render_btn.clicked.connect(lambda: self._start_render("final"))
        tl.addWidget(self.render_btn)

        self.folder_btn = IconButton("folder-open", "Open project folder", size=30, icon_size=15)
        self.folder_btn.clicked.connect(self._open_project_folder)
        tl.addWidget(self.folder_btn)

        sep = QFrame()
        sep.setObjectName("vDivider")
        sep.setFixedHeight(20)
        tl.addSpacing(2)
        tl.addWidget(sep)

        self._toggles: dict[str, IconButton] = {}
        toggle_specs = [
            ("chat", "Chat panel", "chat", "Show or hide the director chat"),
            ("preview", "Preview panel", "eye", "Show or hide the preview player"),
            ("activity", "Activity panel", "bolt", "Show or hide agent activity"),
            ("files", "Files panel", "file", "Show or hide project files and history"),
        ]
        for key, label, icon_name, tip in toggle_specs:
            btn = IconButton(icon_name, tip, size=30, icon_size=16, color=theme.TEXT_3, checked_color=theme.ACCENT_HOVER, variant="toolbar", checkable=True)
            btn.setChecked(True)
            btn.toggled.connect(lambda checked, k=key: self._on_toggle(k, checked))
            self._toggles[key] = btn
            tl.addWidget(btn)

        root.addWidget(top)

        # -- panels -------------------------------------------------------
        self.main_split = QSplitter(Qt.Horizontal)
        self.main_split.setChildrenCollapsible(False)
        self.main_split.setHandleWidth(6)

        self.chat = ChatPanel()
        self.chat.setMinimumWidth(340)
        self.main_split.addWidget(self.chat)

        self.mid_split = QSplitter(Qt.Vertical)
        self.mid_split.setChildrenCollapsible(False)
        self.mid_split.setHandleWidth(6)
        self.preview = PreviewPanel()
        self.preview.setMinimumHeight(300)
        self.activity = ActivityPanel()
        self.activity.setMinimumHeight(130)
        self.mid_split.addWidget(self.preview)
        self.mid_split.addWidget(self.activity)
        self.mid_split.setStretchFactor(0, 3)
        self.mid_split.setStretchFactor(1, 2)
        self.mid = self.mid_split
        self.mid.setMinimumWidth(360)
        self.main_split.addWidget(self.mid_split)

        self.files = FilesPanel(self.manager)
        self.files.setMinimumWidth(250)
        self.main_split.addWidget(self.files)

        self.main_split.setStretchFactor(0, 5)
        self.main_split.setStretchFactor(1, 5)
        self.main_split.setStretchFactor(2, 3)
        root.addWidget(self.main_split, 1)

        # -- wiring -------------------------------------------------------
        self.chat.submitted.connect(self._on_chat_submitted)
        self.chat.stop_requested.connect(self.cancel_current)
        self.chat.import_requested.connect(self.import_media_dialog)
        self.chat.clear_requested.connect(self._clear_conversation)
        self.preview.render_preview_requested.connect(lambda: self._start_render("preview"))
        self.preview.render_final_requested.connect(lambda: self._start_render("final"))
        self.preview.cancel_requested.connect(self.cancel_current)
        self.files.file_open_requested.connect(self._on_open_project_file)
        self.files.project_restored.connect(self._on_checkpoint_restored)
        self.main_split.splitterMoved.connect(self._schedule_layout_save)
        self.mid_split.splitterMoved.connect(self._schedule_layout_save)

        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(350)
        self._layout_timer.timeout.connect(self._save_layout)

        self._visible = {key: True for key in PANEL_KEYS}
        self.main_split.setSizes([500, 620, 320])
        self.mid_split.setSizes([430, 250])

    # ------------------------------------------------------------------
    # Layout persistence & panel visibility
    # ------------------------------------------------------------------
    def _studio_state(self) -> dict[str, Any]:
        state = dict(self.config_store.config.ui_state or {})
        studio = dict(state.get("studio") or {})
        return studio

    def _restore_layout(self) -> None:
        studio = self._studio_state()
        visible = studio.get("visible") or {}
        for key in PANEL_KEYS:
            self._visible[key] = bool(visible.get(key, True))
        for key, btn in self._toggles.items():
            btn.blockSignals(True)
            btn.setChecked(self._visible[key])
            btn.blockSignals(False)
        self._apply_panel_visibility()
        main_sizes = studio.get("main_sizes")
        mid_sizes = studio.get("mid_sizes")

        def apply_sizes() -> None:
            if isinstance(main_sizes, list) and len(main_sizes) == 3 and all(isinstance(v, int) and v > 0 for v in main_sizes):
                self.main_split.setSizes(main_sizes)
            if isinstance(mid_sizes, list) and len(mid_sizes) == 2 and all(isinstance(v, int) and v > 0 for v in mid_sizes):
                self.mid_split.setSizes(mid_sizes)

        QTimer.singleShot(0, apply_sizes)

    def _schedule_layout_save(self) -> None:
        if hasattr(self, "_layout_timer"):
            self._layout_timer.start()

    def _save_layout(self) -> None:
        state = dict(self.config_store.config.ui_state or {})
        studio = dict(state.get("studio") or {})
        studio["visible"] = dict(self._visible)
        studio["main_sizes"] = [int(v) for v in self.main_split.sizes()]
        studio["mid_sizes"] = [int(v) for v in self.mid_split.sizes()]
        state["studio"] = studio
        try:
            self.config_store.update(ui_state=state)
        except Exception as exc:  # pragma: no cover - persistence must never break the UI
            log.warning("Could not save studio layout: %s", exc)

    def _on_toggle(self, key: str, checked: bool) -> None:
        self._visible[key] = bool(checked)
        self._apply_panel_visibility()
        self._schedule_layout_save()

    def _apply_panel_visibility(self) -> None:
        show_chat = self._visible.get("chat", True)
        show_preview = self._visible.get("preview", True)
        show_activity = self._visible.get("activity", True)
        show_files = self._visible.get("files", True)
        self.chat.setVisible(show_chat)
        self.preview.setVisible(show_preview)
        self.activity.setVisible(show_activity)
        self.mid_split.setVisible(show_preview or show_activity)
        self.files.setVisible(show_files)

    # ------------------------------------------------------------------
    # Project lifecycle
    # ------------------------------------------------------------------
    @property
    def has_project(self) -> bool:
        return self.project is not None

    @property
    def busy(self) -> bool:
        return self._agent_running or self._rendering or self._importing

    def open_project(self, project: dict[str, Any]) -> None:
        """Load a project into the studio, restoring the conversation from memory."""
        self._session_id += 1
        self.project = project
        try:
            history = load_history(project)
            entries = history_for_ui(history)
        except Exception as exc:  # pragma: no cover - corrupt history should not block opening
            log.warning("Could not load chat history: %s", exc)
            entries = []
        self._pending_prefer = None
        self._active_tool = None
        self.chat.set_project(project, entries)
        self.activity.clear()
        self.preview.set_project(project)
        self.preview.set_locked(False)
        self.files.set_project(project)
        self._update_topbar()
        # Repopulate activity with the most recent tool calls from history so the
        # panel reflects the last session without replaying everything.
        self._seed_activity(history)
        self.project_updated.emit(project)

    def _seed_activity(self, history: list[dict[str, Any]]) -> None:
        """Rebuild the activity log for the most recent run from saved history."""
        if not history:
            return
        start = 0
        for idx in range(len(history) - 1, -1, -1):
            if history[idx].get("role") == "user":
                start = idx
                break
        last_user = str(history[start].get("content") or "") if history[start].get("role") == "user" else ""
        calls: list[tuple[str, str, dict[str, Any]]] = []
        results: dict[str, tuple[bool, str]] = {}
        for msg in history[start:]:
            role = msg.get("role")
            if role == "assistant":
                for call in msg.get("tool_calls") or []:
                    calls.append(
                        (
                            str(call.get("id") or f"seed_{len(calls)}"),
                            str(call.get("name") or "tool"),
                            call.get("arguments") or {},
                        )
                    )
            elif role == "tool":
                for res in msg.get("results") or []:
                    if isinstance(res, dict):
                        cid = str(res.get("call_id") or "")
                        ok, content = bool(res.get("ok", True)), str(res.get("content") or "")
                    else:
                        cid = str(getattr(res, "call_id", "") or "")
                        ok, content = bool(getattr(res, "ok", True)), str(getattr(res, "content", "") or "")
                    if cid:
                        results[cid] = (ok, content)
        if not calls:
            return
        self.activity.begin_run(last_user or "Previous run")
        for cid, name, arguments in calls:
            label = describe_tool_call(name, arguments)
            self.activity.tool_started(cid, name, label, arguments)
            ok, content = results.get(cid, (True, ""))
            self.activity.tool_finished(
                cid,
                name=name,
                ok=ok,
                label=label,
                summary="",
                elapsed_ms=0,
                result_preview=content[:600],
            )
        self.activity.finish_run({"ok": True, "duration": 0})

    def refresh_project(self, *, prefer: str | None = None, emit: bool = True) -> None:
        """Reload the current project from disk and refresh every panel except chat."""
        if self.project is None:
            return
        try:
            project = self.manager.store.load(self.project["_dir"])
        except Exception as exc:
            log.warning("Could not reload project: %s", exc)
            project = self.project
        self.project = project
        self.chat._project = project  # keep welcome suggestions in sync
        self.preview.set_project(project, prefer=prefer)
        self.files.set_project(project)
        self._update_topbar()
        if emit:
            self.project_updated.emit(project)

    def clear_project(self) -> None:
        self._session_id += 1
        self.project = None
        self.chat.set_project(None, [])
        self.activity.clear()
        self.preview.set_project(None)
        self.files.set_project(None)
        self._update_topbar()
        self.project_cleared.emit()

    def _update_topbar(self) -> None:
        project = self.project
        has_project = project is not None
        self.new_btn.setVisible(not has_project)
        for widget in (self.import_btn, self.render_btn, self.folder_btn):
            widget.setVisible(has_project)
        self.meta_row.setVisible(has_project)
        if not has_project:
            self.title_label.setFullText("Studio")
            self.title_label.setMaximumWidth(250)
            self.import_btn.setEnabled(False)
            self.render_btn.setEnabled(False)
            self.folder_btn.setEnabled(False)
            return
        self.title_label.setFullText(str(project.get("name") or "Untitled project"))
        settings = project.get("settings", {}) or {}
        timeline = project.get("timeline", {}) or {}
        clips = timeline.get("clips") or []
        duration = timeline_duration(project)
        aspect = str(settings.get("aspect_ratio") or "16:9")
        fps = int(settings.get("fps") or 30)
        self.meta_aspect.setText(f"{aspect} · {fps} fps")
        self.meta_duration.setText(
            (format_duration(duration) if duration > 0 else "0:00") + f" · {len(clips)} clip" + ("" if len(clips) == 1 else "s")
        )
        qa = (project.get("render") or {}).get("last_qa")
        if qa:
            ok = bool(qa.get("ok"))
            self.meta_qa.setText("QA passed" if ok else "QA issues")
            set_prop(self.meta_qa, "badge", "success" if ok else "danger")
        elif (project.get("render") or {}).get("last_export"):
            self.meta_qa.setText("Rendered")
            set_prop(self.meta_qa, "badge", "neutral")
        else:
            self.meta_qa.setText("Not rendered")
            set_prop(self.meta_qa, "badge", "neutral")
        self.meta_row.setVisible(True)
        busy = self.busy
        self.import_btn.setEnabled(not busy)
        self.render_btn.setEnabled(bool(clips) and not busy)
        self.render_btn.setToolTip(
            "Add clips to the timeline first" if not clips else "Render the delivery video, run quality checks and build the editable project bundle"
        )
        self.folder_btn.setEnabled(True)

    def _open_project_folder(self) -> None:
        if self.project:
            folder = Path(self.project["_dir"])
            if folder.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _on_open_project_file(self, path: str) -> None:
        target = Path(path)
        if target.exists():
            self.preview.show_external(target)

    def _on_checkpoint_restored(self) -> None:
        self.refresh_project()
        toast(self, "Checkpoint restored", "success")

    # ------------------------------------------------------------------
    # Chat / agent run
    # ------------------------------------------------------------------
    def _on_chat_submitted(self, text: str) -> None:
        if not text.strip():
            return
        if self.project is None:
            toast(self, "Create or open a project first, then describe the edit.", "info")
            self.new_project_requested.emit()
            return
        if self._agent_running:
            return
        if self._rendering:
            toast(self, "A render is running — wait for it to finish or cancel it first.", "info")
            return
        self._start_agent_run(self.project, text.strip())

    def _start_agent_run(self, project: dict[str, Any], request: str) -> None:
        self._agent_running = True
        self._token = CancellationToken()
        token = self._token
        session = self._session_id
        try:
            history = load_history(project)
        except Exception:
            history = []
        self._pending_prefer = None
        self._active_tool = None

        self.chat.add_user_message(request)
        self.chat.set_running(True)
        self.chat.set_status("thinking", "Thinking")
        self.preview.set_locked(True)
        self.activity.begin_run(request)
        self._update_topbar()

        def event_sink(event_type: str, payload: dict[str, Any]) -> None:
            def deliver(et: str = event_type, p: dict[str, Any] = payload) -> None:
                if session != self._session_id:
                    return
                self._handle_agent_event(et, p)

            self.worker.post(deliver)

        async def work():
            provider = create_provider(self.config_store.config, self.secrets)
            agent = AuteurAgent(self.manager, provider, config_store=self.config_store)
            return await agent.run(project, request, token=token, event_sink=event_sink, history=history)

        def done(result: Any) -> None:
            if session != self._session_id:
                return
            self._finish_agent_run(result)

        def failed(exc: Exception) -> None:
            if session != self._session_id:
                return
            self._fail_agent_run(exc)

        self.worker.submit(work(), on_done=done, on_error=failed)

    def _handle_agent_event(self, event_type: str, payload: dict[str, Any]) -> None:
        if not self._agent_running:
            return
        if event_type == "status":
            status = str(payload.get("status") or "thinking")
            label = str(payload.get("label") or "Thinking")
            self.chat.set_status(status, label)
            self.activity.set_status(status, label)
        elif event_type == "assistant_message":
            text = str(payload.get("text") or "")
            if text.strip():
                self.chat.add_assistant_message(text, final=bool(payload.get("final")))
        elif event_type == "plan":
            steps = [str(s) for s in (payload.get("steps") or []) if str(s).strip()]
            if steps:
                self.chat.add_plan(steps)
                self.activity.add_plan(steps)
        elif event_type == "tool_started":
            call_id = str(payload.get("call_id") or "")
            name = str(payload.get("name") or "tool")
            label = str(payload.get("label") or name)
            arguments = payload.get("arguments") or {}
            self._active_tool = {"call_id": call_id, "name": name, "label": label}
            self.chat.register_tool(call_id, name, label)
            self.chat.set_tool_label(label)
            self.activity.tool_started(call_id, name, label, arguments)
            self.activity.set_status("executing", label)
            if name in {"render_preview", "render_final"}:
                kind = "final" if name == "render_final" else "preview"
                self.preview.set_progress(0.0, "Starting " + ("final render" if kind == "final" else "preview") + "…")
                self.preview.set_rendering(True, kind)
        elif event_type == "tool_progress":
            tool = self._active_tool
            if tool and tool["name"] in {"render_preview", "render_final"}:
                self.preview.set_progress(float(payload.get("percent") or 0.0), str(payload.get("label") or "Rendering…"))
        elif event_type == "tool_finished":
            call_id = str(payload.get("call_id") or "")
            name = str(payload.get("name") or "")
            ok = bool(payload.get("ok"))
            summary = str(payload.get("summary") or "")
            elapsed_ms = int(payload.get("elapsed_ms") or 0)
            preview_text = str(payload.get("result_preview") or "")
            self.chat.finish_tool(call_id, ok=ok, summary=summary, elapsed_ms=elapsed_ms)
            self.activity.tool_finished(
                call_id,
                name=name,
                ok=ok,
                label=str(payload.get("label") or ""),
                summary=summary,
                elapsed_ms=elapsed_ms,
                result_preview=preview_text,
            )
            tool = self._active_tool
            if tool and tool["call_id"] == call_id:
                self._active_tool = None
            if name in {"render_preview", "render_final"}:
                self.preview.set_rendering(False)
                if ok:
                    self._pending_prefer = "final" if name == "render_final" else "preview"
            elif name in {"import_media", "download_media", "transcribe_media", "import_subtitles", "set_captions"} and ok:
                pass
        elif event_type == "project_updated":
            # The project dict is being mutated on the worker thread; defer any
            # UI reload until the run completes to avoid reading a moving target.
            pass
        elif event_type == "run_finished":
            pass

    def _finish_agent_run(self, result: Any) -> None:
        self._agent_running = False
        self._token = None
        self._active_tool = None
        payload = result.to_dict() if hasattr(result, "to_dict") else dict(result or {})
        payload["tool_count"] = len(getattr(result, "tool_calls", []) or [])
        self.preview.set_rendering(False)
        self.preview.set_locked(False)
        self.chat.finish_run(payload)
        self.activity.finish_run(payload)
        prefer = self._pending_prefer
        self._pending_prefer = None
        self.refresh_project(prefer=prefer)
        if payload.get("cancelled"):
            toast(self, "Stopped. Work completed so far has been saved.", "warning")
        elif payload.get("error"):
            toast(self, f"The run ended with an error: {str(payload.get('error'))[:140]}", "error")
        else:
            secs = float(payload.get("duration") or 0.0)
            steps = payload.get("tool_count", 0)
            toast(self, f"Director finished — {steps} step{'s' if steps != 1 else ''} in {secs:.0f}s", "success")

    def _fail_agent_run(self, exc: Exception) -> None:
        self._agent_running = False
        self._token = None
        self._active_tool = None
        self.preview.set_rendering(False)
        self.preview.set_locked(False)
        self.activity.set_status("error", "Error")
        message = self._friendly_error(exc)
        self.chat.finish_run({"error": message, "tool_count": 0, "duration": 0})
        self.chat.add_error(message)
        self.activity.add_error(message)
        self.activity.finish_run({"error": message})
        try:
            self.refresh_project()
        except Exception:
            self._update_topbar()
        code = getattr(exc, "code", "")
        if code in {"missing_api_key", "invalid_api_key"}:
            toast(self, "Gemini needs a valid API key.", "error", action_label="Open Settings", action=self.open_settings.emit)
        else:
            toast(self, message[:160], "error")

    def _friendly_error(self, exc: Exception) -> str:
        if isinstance(exc, LLMError):
            code = exc.code
            if code == "missing_api_key":
                return "No Gemini API key is configured. Add one in Settings → Provider, or switch to the Local Director."
            if code == "invalid_api_key":
                return "Gemini rejected the API key. Check it in Settings → Provider."
            if code == "rate_limited":
                return "Gemini rate limit reached. Wait a moment and try again."
            if code == "timeout":
                return "The model request timed out. Check your connection and try again."
            return str(exc)
        return f"Something went wrong: {exc}"

    def cancel_current(self) -> None:
        if self._token is not None:
            self._token.cancel()
            if self._agent_running:
                self.chat.set_status("cancelled", "Stopping…")
                self.preview.set_progress(0.0, "Cancelling…")
            if self._rendering:
                self.preview.progress_label.setFullText("Cancelling…")
                self.preview.cancel_btn.setEnabled(False)

    def _clear_conversation(self) -> None:
        if self.project is None or self._agent_running:
            return
        ok = confirm(
            self,
            "Clear conversation?",
            "The chat transcript and saved model context for this project will be deleted. "
            "Timeline edits, checkpoints, renders and files are not affected.",
            confirm_label="Clear conversation",
            danger=True,
        )
        if not ok:
            return
        try:
            save_history(self.project, [])
        except Exception as exc:
            toast(self, f"Could not clear conversation: {exc}", "error")
            return
        self.chat.set_project(self.project, [])
        toast(self, "Conversation cleared", "success")

    # ------------------------------------------------------------------
    # Rendering
    # ------------------------------------------------------------------
    def _start_render(self, kind: str) -> None:
        if self.project is None:
            return
        if self._agent_running:
            toast(self, "The director is working — wait for the run to finish before rendering.", "info")
            return
        if self._rendering:
            return
        if not (self.project.get("timeline", {}).get("clips") or []):
            toast(self, "There are no clips on the timeline yet. Ask the director to assemble a cut first.", "info")
            return
        self._rendering = True
        self._render_kind = kind
        self._token = CancellationToken()
        token = self._token
        self.preview.set_rendering(True, kind)
        self._update_topbar()
        project = self.project

        def on_progress(percent: float, label: str) -> None:
            def deliver(pct: float = percent, text: str = label) -> None:
                if self._rendering and self._render_kind == kind:
                    self.preview.set_progress(pct, text)

            self.worker.post(deliver)

        if kind == "final":
            coro = self.renderer.render_final(project, token=token, on_progress=on_progress)
        else:
            coro = self.renderer.render_preview(project, token=token, on_progress=on_progress)

        def done(result: dict[str, Any]) -> None:
            self._rendering = False
            self._render_kind = None
            self._token = None
            self.preview.set_rendering(False)
            self.refresh_project(prefer=kind)
            if kind == "final":
                qa_ok = bool(result.get("qa_ok"))
                elapsed = float(result.get("elapsed") or 0.0)
                if qa_ok:
                    toast(
                        self,
                        f"Final render complete in {elapsed:.0f}s — QA passed",
                        "success",
                        action_label="Show in folder",
                        action=self._reveal_exports,
                    )
                else:
                    failed = len([c for c in (result.get("qa") or {}).get("checks", []) if c.get("status") == "fail"])
                    toast(
                        self,
                        f"Render finished, but QA flagged {failed} issue(s). Ask the director to fix and re-render.",
                        "warning",
                    )
            else:
                toast(self, "Preview ready", "success")

        def cancelled() -> None:
            self._rendering = False
            self._render_kind = None
            self._token = None
            self.preview.set_rendering(False)
            self.refresh_project()
            toast(self, "Render cancelled", "info")

        def failed(exc: Exception) -> None:
            log.exception("Render failed: %s", exc)
            self._rendering = False
            self._render_kind = None
            self._token = None
            self.preview.set_rendering(False)
            try:
                self.refresh_project()
            except Exception:
                self._update_topbar()
            message = str(exc) or type(exc).__name__
            toast(self, f"{'Final render' if kind == 'final' else 'Preview render'} failed: {message[:150]}", "error")

        self.worker.submit(coro, on_done=done, on_error=failed, on_cancelled=cancelled)

    def _reveal_exports(self) -> None:
        if self.project:
            folder = Path(self.project["_dir"]) / "exports"
            if folder.exists():
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    # ------------------------------------------------------------------
    # Media import
    # ------------------------------------------------------------------
    def import_media_dialog(self) -> None:
        if self.project is None:
            toast(self, "Create or open a project first.", "info")
            self.new_project_requested.emit()
            return
        if self._agent_running:
            toast(self, "Wait for the director to finish before importing media.", "info")
            return
        start_dir = str(Path(self.project["_dir"]) / "source")
        if not Path(start_dir).exists():
            start_dir = str(Path.home())
        paths, _ = QFileDialog.getOpenFileNames(self, "Import media into project", start_dir, MEDIA_PATTERNS)
        if paths:
            self.import_paths(paths)

    def import_paths(self, paths: list[str]) -> None:
        if self.project is None or not paths:
            return
        if self._importing:
            toast(self, "An import is already in progress.", "info")
            return
        project = self.project
        self._importing = True
        self._update_topbar()
        toast(self, f"Importing {len(paths)} file{'s' if len(paths) != 1 else ''}…", "info")

        async def work():
            results = []
            for raw in paths:
                try:
                    res = await self.manager.import_media(project, raw)
                    results.append({"path": raw, "status": res.get("status"), "message": res.get("message", ""), "error": ""})
                except Exception as exc:  # noqa: BLE001 - report per-file failures
                    results.append({"path": raw, "status": "failed", "message": "", "error": str(exc)})
            return results

        def done(results: list[dict[str, Any]]) -> None:
            self._importing = False
            imported = len([r for r in results if r.get("status") == "imported"])
            dupes = len([r for r in results if r.get("status") == "duplicate"])
            failed = [r for r in results if r.get("status") == "failed"]
            self.refresh_project()
            if failed and not imported:
                toast(self, f"Import failed: {failed[0].get('error', 'unknown error')[:140]}", "error")
            elif failed:
                toast(self, f"Imported {imported} file(s); {len(failed)} failed: {failed[0].get('error', '')[:100]}", "warning")
            elif imported:
                extra = f" ({dupes} already present)" if dupes else ""
                toast(self, f"Imported {imported} file{'s' if imported != 1 else ''}{extra}", "success")
            else:
                toast(self, "Those files are already in the project.", "info")

        def failed(exc: Exception) -> None:
            self._importing = False
            self.refresh_project()
            toast(self, f"Import failed: {str(exc)[:150]}", "error")

        self.worker.submit(work(), on_done=done, on_error=failed)

    # ------------------------------------------------------------------
    # Drag & drop
    # ------------------------------------------------------------------
    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls() and any(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.import_paths(paths)

    # ------------------------------------------------------------------
    # Shutdown helpers
    # ------------------------------------------------------------------
    def shutdown(self) -> None:
        self._session_id += 1
        if self._token is not None:
            self._token.cancel()
        self.preview.stop_playback()
