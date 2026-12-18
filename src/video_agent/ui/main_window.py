"""Main window: backdrop, sidebar, stacked pages, onboarding and toasts."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QMainWindow,
    QStackedWidget,
    QWidget,
)

from .. import __version__
from ..config import ConfigStore, get_paths
from ..llm.base import DEFAULT_MODELS, LOCAL_MODEL_ID
from ..secrets_store import SecretStore
from ..workspace import ProjectManager
from . import theme
from .backend import AsyncWorker
from .dialogs import NewProjectDialog
from .onboarding import OnboardingWizard
from .projects_page import ProjectsPage
from .settings_page import SettingsPage, apply_binary_overrides
from .sidebar import Sidebar
from .skills_page import SkillsPage
from .studio import StudioPage
from .widgets import BackdropWidget, GlassPanel, Toast, toast
from .workspaces_page import WorkspacesPage

log = logging.getLogger(__name__)

ROUTES = ("studio", "projects", "workspaces", "skills", "settings")


class MainWindow(QMainWindow):
    """Top-level Auteur window.

    Exposes ``glass_pixmap`` / ``backdrop_dpr`` / ``glass_enabled`` because
    GlassPanel instances sample the blurred backdrop from their top-level
    window while painting.
    """

    def __init__(
        self,
        *,
        manager: ProjectManager | None = None,
        worker: AsyncWorker | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Auteur {__version__}")
        self.setMinimumSize(1080, 680)
        self.resize(1460, 920)

        self.manager = manager or ProjectManager()
        self.config_store: ConfigStore = self.manager.config_store
        self.secrets = SecretStore(get_paths())
        self.worker = worker or AsyncWorker(self)
        self._owns_worker = worker is None
        self._families = theme.load_fonts()
        self._wizard_open = False
        self._auto_onboard_scheduled = False
        self._closing = False
        self._toast: Toast | None = None
        self._pages: dict[str, QWidget] = {}

        cfg = self.config_store.config
        self.glass_enabled = bool(cfg.glass_effects)

        self._apply_binary_overrides()
        self._build_ui()
        self._wire()
        self._restore_ui_state()
        self._refresh_sidebar()
        self._update_provider_label()
        self._install_shortcuts()

        # Re-open the last project (or first available) so the studio is ready.
        self._open_initial_project()
        self._set_route("studio")

    # ------------------------------------------------------------------
    # Backdrop properties sampled by GlassPanel
    # ------------------------------------------------------------------
    @property
    def glass_pixmap(self):
        return self.backdrop.glass_pixmap

    @property
    def backdrop_dpr(self) -> float:
        return float(self.backdrop.backdrop_dpr or 1.0)

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------
    def _apply_binary_overrides(self) -> None:
        try:
            apply_binary_overrides(self.config_store.config)
        except Exception as exc:  # pragma: no cover - startup robustness
            log.warning("Could not apply binary overrides: %s", exc)

    def _build_ui(self) -> None:
        self.backdrop = BackdropWidget(self)
        self.setCentralWidget(self.backdrop)
        self.backdrop.setAcceptDrops(False)

        root = QHBoxLayout(self.backdrop)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        collapsed = bool((self.config_store.config.ui_state or {}).get("sidebar_collapsed", False))
        self.sidebar = Sidebar(collapsed=collapsed)
        root.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        self.stack.setStyleSheet("QStackedWidget { background: transparent; border: none; }")
        root.addWidget(self.stack, 1)

        self.studio = StudioPage(self.manager, self.config_store, self.worker, secrets=self.secrets)
        self.projects_page = ProjectsPage(self.manager)
        self.workspaces_page = WorkspacesPage(self.manager, self.worker)
        self.skills_page = SkillsPage(self.worker)
        self.settings_page = SettingsPage(self.config_store, self.worker, secrets=self.secrets)
        for key, page in (
            ("studio", self.studio),
            ("projects", self.projects_page),
            ("workspaces", self.workspaces_page),
            ("skills", self.skills_page),
            ("settings", self.settings_page),
        ):
            self._pages[key] = page
            self.stack.addWidget(page)

    def _wire(self) -> None:
        self.sidebar.navigate.connect(self.navigate)
        self.sidebar.project_selected.connect(self.open_project_dir)
        self.sidebar.new_project_requested.connect(self.new_project)
        self.sidebar.collapse_toggled.connect(self._on_sidebar_collapsed)

        self.studio.project_updated.connect(self._on_project_updated)
        self.studio.new_project_requested.connect(self.new_project)
        self.studio.open_settings.connect(lambda: self.navigate("settings"))
        self.studio.project_cleared.connect(self._on_project_cleared)

        self.projects_page.open_project_requested.connect(self.open_project_dir)
        self.projects_page.new_project_requested.connect(self.new_project)
        self.projects_page.project_deleted.connect(self._on_project_deleted)

        self.workspaces_page.workspace_changed.connect(self._on_workspace_changed)
        self.skills_page.skills_changed.connect(self._on_skills_changed)

        self.settings_page.provider_changed.connect(self._update_provider_label)
        self.settings_page.glass_changed.connect(self.apply_glass)
        self.settings_page.run_onboarding_requested.connect(self._on_run_wizard_requested)

    def _install_shortcuts(self) -> None:
        def sc(seq: str, fn) -> None:
            shortcut = QShortcut(QKeySequence(seq), self)
            shortcut.setContext(Qt.ApplicationShortcut)
            shortcut.activated.connect(fn)

        sc("Ctrl+N", self.new_project)
        sc("Ctrl+1", lambda: self.navigate("studio"))
        sc("Ctrl+2", lambda: self.navigate("projects"))
        sc("Ctrl+3", lambda: self.navigate("workspaces"))
        sc("Ctrl+4", lambda: self.navigate("skills"))
        sc("Ctrl+," , lambda: self.navigate("settings"))

    def _restore_ui_state(self) -> None:
        state = dict(self.config_store.config.ui_state or {})
        geom = state.get("window_geometry")
        if isinstance(geom, str) and geom:
            try:
                self.restoreGeometry(QByteArray.fromBase64(geom.encode("ascii")))
            except Exception:
                pass

    def _save_ui_state(self) -> None:
        try:
            state = dict(self.config_store.config.ui_state or {})
            state["window_geometry"] = bytes(self.saveGeometry().toBase64()).decode("ascii")
            state["route"] = self._current_route
            self.config_store.update(ui_state=state)
        except Exception as exc:  # pragma: no cover - never block closing
            log.debug("Could not save UI state: %s", exc)

    # ------------------------------------------------------------------
    # Glass / appearance
    # ------------------------------------------------------------------
    def _reapply_stylesheet(self) -> None:
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(theme.build_stylesheet(self.glass_enabled, self._families))

    def apply_glass(self, enabled: bool) -> None:
        """Live-toggle frosted glass while keeping config in sync."""
        self.glass_enabled = bool(enabled)
        self._reapply_stylesheet()
        self.backdrop.rebuild()
        for panel in self.findChildren(GlassPanel):
            panel.update()

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------
    @property
    def _current_route(self) -> str:
        for key, page in self._pages.items():
            if self.stack.currentWidget() is page:
                return key
        return "studio"

    def navigate(self, route: str) -> None:
        if route not in self._pages:
            route = "studio"
        self._set_route(route)

    def _set_route(self, route: str) -> None:
        page = self._pages.get(route)
        if page is None:
            return
        self.stack.setCurrentWidget(page)
        self.sidebar.set_active_route(route)
        # Refresh pages that read project data from disk every time they appear.
        if route == "projects":
            self.projects_page.refresh()
        elif route == "workspaces":
            self.workspaces_page.refresh()
        elif route == "skills":
            self.skills_page.refresh()
        elif route == "settings":
            self.settings_page.refresh()

    # ------------------------------------------------------------------
    # Sidebar / provider state
    # ------------------------------------------------------------------
    def _refresh_sidebar(self, active_dir: str | None = None) -> list[dict[str, Any]]:
        try:
            projects = self.manager.list_projects()
        except Exception as exc:
            log.warning("Could not list projects: %s", exc)
            projects = []
        if active_dir is None and self.studio.project is not None:
            active_dir = self.studio.project.get("_dir")
        self.sidebar.set_projects(projects, active_dir=active_dir)
        return projects

    def _update_provider_label(self) -> None:
        cfg = self.config_store.config
        if (cfg.provider or "gemini").lower() == "local":
            self.sidebar.set_provider("Local Director", ok=True, hint="Offline · no API key")
            return
        model_id = cfg.model if cfg.model and cfg.model != LOCAL_MODEL_ID else DEFAULT_MODELS[0]["id"]
        label = next((m["label"] for m in DEFAULT_MODELS if m["id"] == model_id), "")
        if not label:
            label = "Gemini"
        if self.secrets.get_gemini_key():
            self.sidebar.set_provider(label, ok=True, hint="Gemini · key saved")
        else:
            self.sidebar.set_provider(label, ok=False, hint="Gemini · API key needed")

    def _on_sidebar_collapsed(self, collapsed: bool) -> None:
        state = dict(self.config_store.config.ui_state or {})
        state["sidebar_collapsed"] = bool(collapsed)
        self.config_store.update(ui_state=state)
        QTimer.singleShot(0, self.backdrop.rebuild)
        if self._toast is not None and self._toast.isVisible():
            QTimer.singleShot(0, self._toast._reposition)

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------
    def _open_initial_project(self) -> None:
        try:
            project = self.manager.last_project()
        except Exception as exc:
            log.warning("Could not open last project: %s", exc)
            project = None
        if project is not None:
            try:
                self.studio.open_project(project)
            except Exception as exc:
                log.warning("Could not restore project into studio: %s", exc)

    def open_project_dir(self, project_dir: str) -> None:
        if self.studio.busy:
            toast(self, "Finish or stop the current run before switching projects.", "info")
            return
        try:
            project = self.manager.open_project(project_dir)
        except Exception as exc:
            toast(self, f"Could not open that project: {str(exc)[:150]}", "error")
            return
        self.studio.open_project(project)
        self._set_route("studio")

    def new_project(self) -> None:
        if self.studio.busy:
            toast(self, "Finish or stop the current run before creating another project.", "info")
            return
        cfg = self.config_store.config
        dialog = NewProjectDialog(
            self,
            default_aspect=str(cfg.default_aspect or "16:9"),
            default_fps=int(cfg.default_fps or 30),
            workspace=str(self.manager.workspace_dir),
        )
        if dialog.exec() != QDialog.Accepted or not dialog.data:
            return
        data = dialog.data
        try:
            project = self.manager.create_project(
                name=str(data.get("name") or "Untitled project"),
                description=str(data.get("description") or ""),
                aspect=str(data.get("aspect") or "16:9"),
                fps=int(data.get("fps") or 30),
            )
        except Exception as exc:
            toast(self, f"Could not create the project: {str(exc)[:160]}", "error")
            return
        self.studio.open_project(project)
        self._set_route("studio")
        self.sidebar.set_active_project(project["_dir"])
        toast(self, f"Created “{project.get('name')}”. Import media, then describe the film you want.", "success")

    def _on_project_updated(self, project: dict[str, Any]) -> None:
        active_dir = project.get("_dir") if project else None
        self._refresh_sidebar(active_dir=active_dir)
        self.sidebar.set_active_project(active_dir)
        if self._current_route == "projects":
            self.projects_page.refresh()
        if project:
            self.setWindowTitle(f"{project.get('name') or 'Untitled'} — Auteur")
        else:
            self.setWindowTitle(f"Auteur {__version__}")

    def _on_project_cleared(self) -> None:
        self._refresh_sidebar(active_dir=None)
        self.sidebar.set_active_project(None)
        self.setWindowTitle(f"Auteur {__version__}")

    def _on_project_deleted(self, project_dir: str) -> None:
        current = self.studio.project
        if current and Path(str(current.get("_dir"))).resolve() == Path(project_dir).resolve():
            self.studio.clear_project()
            if self.config_store.config.last_project and Path(self.config_store.config.last_project).resolve() == Path(project_dir).resolve():
                self.config_store.update(last_project=None)
        self._refresh_sidebar()

    def _on_workspace_changed(self, _workspace: str) -> None:
        # Different workspace: the currently open project (if any) stays open,
        # but the library and sidebar reflect the new workspace folder.
        self._refresh_sidebar()
        self.projects_page.refresh()

    def _on_skills_changed(self) -> None:
        project = self.studio.project
        if project is None:
            return

        async def work():
            return await asyncio.to_thread(self.manager.sync_skills, project)

        def done(_result: Any) -> None:
            if not self._closing:
                try:
                    self.studio.files.refresh()
                except Exception:
                    pass

        self.worker.submit(work(), on_done=done, on_error=lambda exc: log.debug("skill sync skipped: %s", exc))

    # ------------------------------------------------------------------
    # Onboarding wizard
    # ------------------------------------------------------------------
    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._auto_onboard_scheduled:
            self._auto_onboard_scheduled = True
            if not self.config_store.config.onboarding_complete:
                QTimer.singleShot(350, self._maybe_first_run_onboarding)

    def _maybe_first_run_onboarding(self) -> None:
        if self._closing or self._wizard_open:
            return
        if not self.config_store.config.onboarding_complete:
            self.run_onboarding()

    def _on_run_wizard_requested(self) -> None:
        self.config_store.update(onboarding_complete=False)
        self.run_onboarding()

    def run_onboarding(self) -> None:
        if self._wizard_open:
            return

        def completed(project: dict[str, Any] | None) -> None:
            self._wizard_open = False
            self._update_provider_label()
            self.settings_page.refresh()
            self.workspaces_page.refresh()
            if project is not None:
                current = self.studio.project
                same = current is not None and Path(str(current.get("_dir", ""))).resolve() == Path(str(project.get("_dir", ""))).resolve()
                if not same:
                    if self.studio.busy:
                        self._refresh_sidebar()
                        return
                    try:
                        loaded = self.manager.open_project(project["_dir"])
                    except Exception as exc:
                        log.warning("Could not open project from wizard: %s", exc)
                        self._refresh_sidebar()
                        return
                    self.studio.open_project(loaded)
                else:
                    self.studio.refresh_project()
            self._refresh_sidebar()
            self._set_route("studio")
            self.backdrop.rebuild()

        self._wizard_open = True
        wizard = OnboardingWizard(self, manager=self.manager, worker=self.worker, on_complete=completed)
        try:
            result = wizard.exec()
        finally:
            self._wizard_open = False
        if result != QDialog.Accepted:
            # Closing early leaves onboarding_complete false; the app stays usable.
            self._update_provider_label()
            self.settings_page.refresh()

    # ------------------------------------------------------------------
    # Toasts
    # ------------------------------------------------------------------
    def show_toast(self, text: str, kind: str = "info", *, action_label: str = "", action=None) -> None:
        if self._toast is None:
            self._toast = Toast(self)
        self._toast.show_message(text, kind, action_label=action_label, action=action)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._toast is not None and self._toast.isVisible():
            self._toast._reposition()

    # ------------------------------------------------------------------
    # Shutdown
    # ------------------------------------------------------------------
    def closeEvent(self, event) -> None:  # noqa: N802
        self._closing = True
        try:
            self._save_ui_state()
        except Exception:
            pass
        try:
            self.studio.shutdown()
        except Exception:
            pass
        for page in (self.workspaces_page, self.skills_page, self.settings_page):
            dispose = getattr(page, "dispose", None)
            if callable(dispose):
                try:
                    dispose()
                except Exception:
                    pass
        try:
            if self._owns_worker:
                self.worker.shutdown()
        except Exception:
            pass
        super().closeEvent(event)
