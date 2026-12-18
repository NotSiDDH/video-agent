"""Seven-step first-run onboarding wizard."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..config import ConfigStore, get_paths
from ..llm.base import DEFAULT_MODELS, LOCAL_MODEL_ID, LOCAL_MODEL_LABEL, LLMError
from ..secrets_store import SecretStore
from ..utils import format_duration
from ..workspace import ProjectManager
from . import theme
from .backend import AsyncWorker
from .dialogs import ASPECT_META, FPS_CHOICES, AspectPicker
from .icons import icon_pixmap, make_icon
from .widgets import ClickableFrame, ElidedLabel, Spinner, TextButton, make_label, set_prop, toast


STEPS: list[tuple[str, str, str]] = [
    ("provider", "Reasoning engine", "Gemini or offline"),
    ("key", "Gemini API key", "Stored securely"),
    ("test", "Test connection", "Verify the model replies"),
    ("model", "Model", "Speed versus depth"),
    ("workspace", "Workspace", "Where projects live"),
    ("project", "First project", "Name and canvas"),
    ("import", "Import media", "Footage, audio, subtitles"),
]

WORKSPACE_FOLDERS = [
    "project.json",
    "source/",
    "assets/",
    "audio/",
    "transcripts/",
    "skills/",
    "hyperframes/",
    "renders/",
    "previews/",
    "memory/",
    "logs/",
    "exports/",
]


# ---------------------------------------------------------------------------
# Small building blocks
# ---------------------------------------------------------------------------

class StepRow(QWidget):
    def __init__(self, number: int, title: str, subtitle: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.number = number
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(11)
        self.bullet = QLabel(str(number))
        self.bullet.setAlignment(Qt.AlignCenter)
        self.bullet.setFixedSize(26, 26)
        lay.addWidget(self.bullet, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 1, 0, 0)
        col.setSpacing(0)
        self.title = QLabel(title)
        self.subtitle = QLabel(subtitle)
        col.addWidget(self.title)
        col.addWidget(self.subtitle)
        lay.addLayout(col, 1)
        self.set_state("todo")

    def set_state(self, state: str, number_text: str | None = None) -> None:
        if state == "current":
            self.bullet.setStyleSheet(
                f"background: {theme.ACCENT}; color: #FFFFFF; border-radius: 13px; font-size: 12px; font-weight: 700;"
            )
            self.title.setStyleSheet("color: #F2F5FA; font-size: 13px; font-weight: 620;")
            self.subtitle.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 11px;")
        elif state == "done":
            self.bullet.setText("✓")
            self.bullet.setStyleSheet(
                "background: rgba(76, 141, 255, 0.20); color: #9DC1FF; border: 1px solid rgba(76, 141, 255, 0.45); "
                "border-radius: 13px; font-size: 12px; font-weight: 700;"
            )
            self.title.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; font-weight: 560;")
            self.subtitle.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        elif state == "skipped":
            self.bullet.setText("–")
            self.bullet.setStyleSheet(
                "background: rgba(255, 255, 255, 0.04); color: #6E7789; border: 1px solid rgba(255, 255, 255, 0.10); "
                "border-radius: 13px; font-size: 12px; font-weight: 700;"
            )
            self.title.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 13px; font-weight: 520;")
            self.subtitle.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        else:
            self.bullet.setText(number_text or str(self.number))
            self.bullet.setStyleSheet(
                "background: rgba(255, 255, 255, 0.04); color: #6E7789; border: 1px solid rgba(255, 255, 255, 0.10); "
                "border-radius: 13px; font-size: 12px; font-weight: 650;"
            )
            self.title.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; font-weight: 540;")
            self.subtitle.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")


class ChoiceCard(ClickableFrame):
    """Selectable card with a title row, description and optional bullets."""

    def __init__(
        self,
        title: str,
        description: str,
        *,
        badge: str = "",
        bullets: list[str] | None = None,
        parent: QWidget | None = None,
        compact: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("choiceCard")
        self.setProperty("selected", False)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16 if not compact else 13, 14 if not compact else 11, 16 if not compact else 13, 14 if not compact else 11)
        lay.setSpacing(5)
        top = QHBoxLayout()
        top.setSpacing(8)
        self._title = QLabel(title)
        self._title.setStyleSheet("font-size: 14px; font-weight: 650; color: #F2F5FA;")
        top.addWidget(self._title)
        top.addStretch(1)
        if badge:
            badge_label = QLabel(badge)
            badge_label.setProperty("badge", "accent")
            top.addWidget(badge_label)
        self._check = QLabel()
        self._check.setFixedSize(18, 18)
        top.addWidget(self._check)
        lay.addLayout(top)
        self._desc = QLabel(description)
        self._desc.setWordWrap(True)
        self._desc.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12.5px; line-height: 1.45;")
        lay.addWidget(self._desc)
        for b in bullets or []:
            row = QLabel(f"•  {b}")
            row.setWordWrap(True)
            row.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 12px;")
            lay.addWidget(row)
        self._selected = False
        self.set_selected(False)

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self.setProperty("selected", self._selected)
        self._check.setPixmap(
            icon_pixmap("check", theme.ACCENT_HOVER if self._selected else "rgba(255,255,255,0.18)", 16, 2.3)
            if self._selected
            else icon_pixmap("dot", "rgba(255,255,255,0.16)", 16, 2.0)
        )
        from .widgets import repolish

        repolish(self)


class DropZone(QFrame):
    browse_requested = Signal()
    files_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("dropZone")
        self.setProperty("drag", False)
        self.setAcceptDrops(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setMinimumHeight(104)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 16, 16, 16)
        lay.setSpacing(4)
        lay.setAlignment(Qt.AlignCenter)
        icon = QLabel()
        icon.setPixmap(icon_pixmap("upload", theme.ACCENT_HOVER, 24, 1.7))
        icon.setAlignment(Qt.AlignCenter)
        lay.addWidget(icon)
        line = QLabel("Drop footage, audio or subtitles here — or click to browse")
        line.setAlignment(Qt.AlignCenter)
        line.setStyleSheet("color: #E7ECF5; font-size: 13px; font-weight: 580;")
        lay.addWidget(line)
        hint = QLabel("MP4, MOV, MKV, WebM, MP3, WAV, M4A, PNG, JPG, SRT, VTT  ·  originals are copied, never modified")
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        lay.addWidget(hint)

    def _set_drag(self, active: bool) -> None:
        self.setProperty("drag", active)
        from .widgets import repolish

        repolish(self)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            self._set_drag(True)
            event.acceptProposedAction()

    def dragLeaveEvent(self, event) -> None:  # noqa: N802
        self._set_drag(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._set_drag(False)
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.browse_requested.emit()
        super().mouseReleaseEvent(event)


class ImportRow(QWidget):
    def __init__(self, path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.path = path
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        lay.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedSize(18, 18)
        lay.addWidget(self.icon, 0, Qt.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(0)
        self.name = ElidedLabel(path.name)
        self.name.setStyleSheet("color: #EDF1F8; font-size: 12.5px; font-weight: 560;")
        col.addWidget(self.name)
        try:
            size = path.stat().st_size
            size_text = f"{size / 1_048_576:.1f} MB" if size > 1_048_576 else f"{max(1, size // 1024)} KB"
        except OSError:
            size_text = ""
        self.meta = QLabel(size_text)
        self.meta.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        col.addWidget(self.meta)
        lay.addLayout(col, 1)
        self.status = QLabel("Queued")
        self.status.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px; font-weight: 560;")
        lay.addWidget(self.status)
        self.set_status("queued", "Queued")

    def set_status(self, state: str, text: str) -> None:
        colors = {
            "queued": theme.TEXT_3,
            "working": theme.ACCENT_HOVER,
            "done": theme.SUCCESS,
            "warn": theme.WARNING,
            "error": theme.DANGER,
        }
        icons = {"queued": "clock", "working": "refresh", "done": "check", "warn": "alert", "error": "x"}
        self.icon.setPixmap(icon_pixmap(icons.get(state, "dot"), colors.get(state, theme.TEXT_3), 16, 2.0))
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {colors.get(state, theme.TEXT_3)}; font-size: 11.5px; font-weight: 580;")


# ---------------------------------------------------------------------------
# Wizard
# ---------------------------------------------------------------------------

class OnboardingWizard(QDialog):
    def __init__(
        self,
        parent: QWidget | None,
        *,
        manager: ProjectManager,
        worker: AsyncWorker,
        on_complete: Callable[[dict[str, Any] | None], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.manager = manager
        self.config_store = manager.config_store
        self.worker = worker
        self.secrets = SecretStore(get_paths())
        self.on_complete = on_complete
        self._alive = True

        self.setWindowTitle("Auteur — Setup")
        self.setModal(True)
        self.resize(940, 640)
        self.setMinimumSize(880, 600)

        self.provider_choice = (self.config_store.config.provider or "gemini").lower()
        self._model_choice = self.config_store.config.model or "gemini-2.5-flash"
        self._test_ok = False
        self._test_message = ""
        self._project: dict[str, Any] | None = None
        self._created_spec: tuple[str, str, str, int] | None = None
        self._import_queue: list[tuple[Path, ImportRow]] = []
        self._importing = False
        self._models: list[dict[str, str]] = list(DEFAULT_MODELS)
        self._model_cards: dict[str, ChoiceCard] = {}
        self._history: list[int] = []
        self._completed: set[int] = set()
        self._step = 0
        self._busy = False

        self._build_ui()
        self._populate_from_config()
        self._go(0, push=False)

    # -- layout ----------------------------------------------------------
    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Rail
        rail = QFrame()
        rail.setObjectName("wizardRail")
        rail.setFixedWidth(268)
        rl = QVBoxLayout(rail)
        rl.setContentsMargins(26, 28, 22, 24)
        rl.setSpacing(0)
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        mark = QLabel()
        mark.setPixmap(make_icon("film", theme.ACCENT_HOVER, 22, 1.8).pixmap(22, 22))
        brand_row.addWidget(mark)
        brand = QLabel("Auteur")
        brand.setStyleSheet(f"font-family: '{theme.DISPLAY_FONT_FAMILY}'; font-size: 30px; color: {theme.TEXT};")
        brand_row.addWidget(brand)
        brand_row.addStretch(1)
        rl.addLayout(brand_row)
        eyebrow = QLabel("FIRST-RUN SETUP")
        eyebrow.setProperty("role", "eyebrow")
        rl.addSpacing(2)
        rl.addWidget(eyebrow)
        rl.addSpacing(26)

        self._step_rows: list[StepRow] = []
        for idx, (_, title, sub) in enumerate(STEPS):
            row = StepRow(idx + 1, title, sub)
            rl.addWidget(row)
            rl.addSpacing(13)
            self._step_rows.append(row)
        rl.addStretch(1)
        later = QLabel("Everything here can be changed later in Settings.")
        later.setWordWrap(True)
        later.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px; line-height: 1.45;")
        rl.addWidget(later)
        root.addWidget(rail)

        # Right column
        right = QWidget()
        right_l = QVBoxLayout(right)
        right_l.setContentsMargins(0, 0, 0, 0)
        right_l.setSpacing(0)
        self.stack = QStackedWidget()
        right_l.addWidget(self.stack, 1)

        self._pages = [
            self._page_provider(),
            self._page_key(),
            self._page_test(),
            self._page_model(),
            self._page_workspace(),
            self._page_project(),
            self._page_import(),
        ]
        for page in self._pages:
            self.stack.addWidget(page)

        footer = QFrame()
        footer.setObjectName("wizardFooter")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(34, 14, 34, 14)
        fl.setSpacing(10)
        self.progress_label = QLabel("Step 1 of 7")
        self.progress_label.setProperty("role", "dim")
        fl.addWidget(self.progress_label)
        fl.addStretch(1)
        self.back_btn = TextButton("Back", variant="ghost")
        self.back_btn.clicked.connect(self._on_back)
        fl.addWidget(self.back_btn)
        self.next_btn = TextButton("Continue", variant="primary")
        self.next_btn.setMinimumWidth(132)
        self.next_btn.clicked.connect(self._on_next)
        fl.addWidget(self.next_btn)
        right_l.addWidget(footer)
        root.addWidget(right, 1)

    def _page_shell(self, eyebrow: str, title: str, subtitle: str) -> tuple[QWidget, QVBoxLayout]:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        lay = QVBoxLayout(inner)
        lay.setContentsMargins(38, 34, 38, 26)
        lay.setSpacing(0)
        eb = QLabel(eyebrow.upper())
        eb.setProperty("role", "eyebrow")
        lay.addWidget(eb)
        lay.addSpacing(8)
        head = QLabel(title)
        head.setProperty("role", "display")
        head.setWordWrap(True)
        lay.addWidget(head)
        lay.addSpacing(6)
        sub = QLabel(subtitle)
        sub.setProperty("role", "muted")
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; line-height: 1.5;")
        lay.addWidget(sub)
        lay.addSpacing(22)
        scroll.setWidget(inner)
        outer.addWidget(scroll)
        return page, lay

    # -- pages -----------------------------------------------------------
    def _page_provider(self) -> QWidget:
        page, lay = self._page_shell(
            "Step 1 · Reasoning engine",
            "Who directs the edit?",
            "Auteur drives a real editing toolset through a reasoning model. Pick the engine you want to use — you can switch at any time.",
        )
        self.gemini_card = ChoiceCard(
            "Gemini",
            "Google's Gemini models plan the edit, call editing tools, inspect results and iterate until the video passes quality checks.",
            badge="Recommended",
            bullets=["Needs a Gemini API key (free tier available)", "Best for open-ended creative requests and complex follow-ups"],
        )
        self.gemini_card.clicked.connect(lambda: self._select_provider("gemini"))
        lay.addWidget(self.gemini_card)
        lay.addSpacing(10)
        self.local_card = ChoiceCard(
            "Local Director (offline)",
            "A built-in rule-based director that runs the same agent loop with zero network calls and no API key.",
            bullets=["Assembles footage, adds titles, music beds, captions, previews and renders", "Handles common follow-ups like aspect changes, captions and music tweaks"],
        )
        self.local_card.clicked.connect(lambda: self._select_provider("local"))
        lay.addWidget(self.local_card)
        lay.addStretch(1)
        return page

    def _page_key(self) -> QWidget:
        page, lay = self._page_shell(
            "Step 2 · Credentials",
            "Add your Gemini API key",
            "The key is stored in your operating system's keychain when available, otherwise in a protected local file (mode 600). It is never written into projects or logs.",
        )
        self.key_existing = QLabel("")
        self.key_existing.setWordWrap(True)
        self.key_existing.setStyleSheet(
            "background: rgba(63, 208, 154, 0.08); border: 1px solid rgba(63, 208, 154, 0.28); color: #9FE6CB; "
            "border-radius: 10px; padding: 10px 12px; font-size: 12.5px;"
        )
        self.key_existing.hide()
        lay.addWidget(self.key_existing)
        self.key_existing_gap = QWidget()
        self.key_existing_gap.setFixedHeight(10)
        self.key_existing_gap.hide()
        lay.addWidget(self.key_existing_gap)

        field_label = QLabel("API key")
        field_label.setProperty("role", "fieldLabel")
        lay.addWidget(field_label)
        lay.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("AIza…")
        self.key_edit.setMinimumHeight(38)
        row.addWidget(self.key_edit, 1)
        self.key_eye = QPushButton()
        self.key_eye.setProperty("variant", "ghost")
        self.key_eye.setFixedSize(38, 38)
        self.key_eye.setIcon(make_icon("eye", theme.TEXT_2, 17, 1.8))
        self.key_eye.setCursor(Qt.PointingHandCursor)
        self.key_eye.setToolTip("Show or hide the key")
        self.key_eye.clicked.connect(self._toggle_key_visibility)
        row.addWidget(self.key_eye)
        lay.addLayout(row)
        lay.addSpacing(8)
        self.key_error = QLabel("")
        self.key_error.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        self.key_error.setWordWrap(True)
        self.key_error.hide()
        lay.addWidget(self.key_error)
        link_row = QHBoxLayout()
        get_key = TextButton("Get a free Gemini API key  ↗", variant="link")
        get_key.clicked.connect(lambda: QDesktopServices.openUrl(QUrl("https://aistudio.google.com/app/apikey")))
        link_row.addWidget(get_key)
        link_row.addStretch(1)
        lay.addLayout(link_row)
        lay.addSpacing(10)
        self.key_backend = QLabel("")
        self.key_backend.setProperty("role", "dim")
        self.key_backend.setWordWrap(True)
        lay.addWidget(self.key_backend)
        lay.addStretch(1)
        return page

    def _page_test(self) -> QWidget:
        page, lay = self._page_shell(
            "Step 3 · Verification",
            "Test the connection",
            "Send a tiny prompt to confirm the key works and the selected model responds before you start editing.",
        )
        card = QFrame()
        card.setProperty("card", "true")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18, 16, 18, 16)
        cl.setSpacing(10)
        self.test_target = QLabel("")
        self.test_target.setProperty("role", "mono")
        self.test_target.setWordWrap(True)
        cl.addWidget(self.test_target)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.test_btn = TextButton("Test connection", icon_name="bolt", variant="primary")
        self.test_btn.clicked.connect(self._run_test)
        row.addWidget(self.test_btn)
        self.test_spinner = Spinner(size=16)
        self.test_spinner.hide()
        row.addWidget(self.test_spinner)
        row.addStretch(1)
        cl.addLayout(row)
        lay.addWidget(card)
        lay.addSpacing(12)
        self.test_result_box = QFrame()
        self.test_result_box.setObjectName("qaBox")
        tl = QHBoxLayout(self.test_result_box)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(10)
        self.test_result_icon = QLabel()
        self.test_result_icon.setFixedSize(18, 18)
        tl.addWidget(self.test_result_icon, 0, Qt.AlignTop)
        self.test_result_label = QLabel("")
        self.test_result_label.setWordWrap(True)
        self.test_result_label.setStyleSheet("font-size: 12.5px;")
        tl.addWidget(self.test_result_label, 1)
        self.test_result_box.hide()
        lay.addWidget(self.test_result_box)
        lay.addStretch(1)
        return page

    def _page_model(self) -> QWidget:
        page, lay = self._page_shell(
            "Step 4 · Model",
            "Choose a model",
            "Flash balances quality and speed for most edits. Pro reasons more deeply about complex, multi-step requests.",
        )
        self.model_list = QVBoxLayout()
        self.model_list.setSpacing(9)
        lay.addLayout(self.model_list)
        self.model_note = QLabel("")
        self.model_note.setProperty("role", "dim")
        self.model_note.setWordWrap(True)
        lay.addSpacing(10)
        lay.addWidget(self.model_note)
        lay.addStretch(1)
        self._render_model_cards()
        return page

    def _page_workspace(self) -> QWidget:
        page, lay = self._page_shell(
            "Step 5 · Workspace",
            "Where should projects live?",
            "Every project is a self-contained folder. Media is copied into the project so your originals are never touched.",
        )
        label = QLabel("Workspace folder")
        label.setProperty("role", "fieldLabel")
        lay.addWidget(label)
        lay.addSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(6)
        self.workspace_edit = QLineEdit()
        self.workspace_edit.setMinimumHeight(38)
        self.workspace_edit.setPlaceholderText("~/AuteurProjects")
        row.addWidget(self.workspace_edit, 1)
        browse = TextButton("Browse…", icon_name="folder-open")
        browse.clicked.connect(self._browse_workspace)
        row.addWidget(browse)
        lay.addLayout(row)
        lay.addSpacing(8)
        self.workspace_error = QLabel("")
        self.workspace_error.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        self.workspace_error.setWordWrap(True)
        self.workspace_error.hide()
        lay.addWidget(self.workspace_error)
        lay.addSpacing(14)
        card = QFrame()
        card.setProperty("card", "true")
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(8)
        head = QLabel("Inside every project")
        head.setProperty("role", "panelTitle")
        cl.addWidget(head)
        from .widgets import FlowLayout

        flow_host = QWidget()
        flow = FlowLayout(flow_host, h_spacing=6, v_spacing=6)
        for item in WORKSPACE_FOLDERS:
            chip = QLabel(item)
            chip.setStyleSheet(
                "background: rgba(255, 255, 255, 0.045); border: 1px solid rgba(255, 255, 255, 0.08); "
                "border-radius: 7px; padding: 4px 8px; color: #B9C3D4; font-size: 11.5px; "
                "font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace;"
            )
            flow.addWidget(chip)
        flow_host.setMinimumHeight(70)
        cl.addWidget(flow_host)
        lay.addWidget(card)
        lay.addStretch(1)
        return page

    def _page_project(self) -> QWidget:
        page, lay = self._page_shell(
            "Step 6 · First project",
            "Start your first project",
            "Give the film a name. You can refine the brief later in the conversation with the director.",
        )
        name_label = QLabel("Project name")
        name_label.setProperty("role", "fieldLabel")
        lay.addWidget(name_label)
        lay.addSpacing(6)
        self.project_name = QLineEdit()
        self.project_name.setPlaceholderText("e.g. Solstice — Launch Film")
        self.project_name.setMaxLength(90)
        self.project_name.setMinimumHeight(38)
        lay.addWidget(self.project_name)
        lay.addSpacing(10)
        desc_label = QLabel("Brief (optional)")
        desc_label.setProperty("role", "fieldLabel")
        lay.addWidget(desc_label)
        lay.addSpacing(6)
        self.project_desc = QLineEdit()
        self.project_desc.setPlaceholderText("Audience, tone, length, where it will be published…")
        lay.addWidget(self.project_desc)
        lay.addSpacing(14)
        canvas_label = QLabel("Canvas")
        canvas_label.setProperty("role", "fieldLabel")
        lay.addWidget(canvas_label)
        lay.addSpacing(6)
        self.aspect_picker = AspectPicker("16:9", columns=3)
        lay.addWidget(self.aspect_picker)
        fps_row = QHBoxLayout()
        fps_row.setSpacing(10)
        fps_label = QLabel("Frame rate")
        fps_label.setProperty("role", "fieldLabel")
        fps_row.addWidget(fps_label)
        self.fps_combo = QComboBox()
        for fps in FPS_CHOICES:
            self.fps_combo.addItem(f"{fps} fps · standard" if fps == 30 else f"{fps} fps", fps)
        idx = self.fps_combo.findData(30)
        self.fps_combo.setCurrentIndex(idx if idx >= 0 else 0)
        fps_row.addWidget(self.fps_combo)
        fps_row.addStretch(1)
        lay.addSpacing(12)
        lay.addLayout(fps_row)
        lay.addSpacing(8)
        self.project_error = QLabel("")
        self.project_error.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        self.project_error.setWordWrap(True)
        self.project_error.hide()
        lay.addWidget(self.project_error)
        lay.addStretch(1)
        return page

    def _page_import(self) -> QWidget:
        page, lay = self._page_shell(
            "Step 7 · Media",
            "Bring in your footage",
            "Pick the video clips, images, music or subtitles you want to work with. Auteur copies them into the project and starts analysing scenes and audio right away.",
        )
        self.import_project_label = QLabel("")
        self.import_project_label.setProperty("role", "dim")
        lay.addWidget(self.import_project_label)
        lay.addSpacing(10)
        self.drop_zone = DropZone()
        self.drop_zone.browse_requested.connect(self._browse_media)
        self.drop_zone.files_dropped.connect(self._queue_imports)
        lay.addWidget(self.drop_zone)
        lay.addSpacing(12)
        self.import_empty = QLabel("Nothing imported yet — that's fine, you can add media any time from the studio.")
        self.import_empty.setProperty("role", "dim")
        self.import_empty.setWordWrap(True)
        lay.addWidget(self.import_empty)
        self.import_list = QVBoxLayout()
        self.import_list.setSpacing(0)
        lay.addLayout(self.import_list)
        lay.addStretch(1)
        return page

    # -- state helpers ---------------------------------------------------
    def _populate_from_config(self) -> None:
        cfg = self.config_store.config
        self._select_provider(self.provider_choice)
        self.workspace_edit.setText(str(cfg.workspace_dir or ""))
        self.aspect_picker.set_value(cfg.default_aspect or "16:9")
        idx = self.fps_combo.findData(int(cfg.default_fps or 30))
        if idx >= 0:
            self.fps_combo.setCurrentIndex(idx)
        self.project_name.setText("My First Film")

    def _select_provider(self, provider: str) -> None:
        choice = "local" if provider == "local" else "gemini"
        changed = choice != self.provider_choice
        self.provider_choice = choice
        self.gemini_card.set_selected(choice == "gemini")
        self.local_card.set_selected(choice == "local")
        self._test_ok = False
        if changed:
            self._completed = {0} if 0 in self._completed else set()
        self._refresh_model_cards()

    def _toggle_key_visibility(self) -> None:
        showing = self.key_edit.echoMode() == QLineEdit.Normal
        self.key_edit.setEchoMode(QLineEdit.Password if showing else QLineEdit.Normal)
        self.key_eye.setIcon(make_icon("eye", theme.TEXT_3 if showing else theme.ACCENT_HOVER, 17, 1.8))

    def _render_model_cards(self) -> None:
        while self.model_list.count():
            item = self.model_list.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._model_cards.clear()
        if self.provider_choice == "local":
            card = ChoiceCard(
                LOCAL_MODEL_LABEL,
                "Deterministic, offline director built into Auteur. Handles assembly, titles, captions, music beds, previews, renders and common follow-up tweaks.",
                badge="Offline",
                compact=False,
            )
            card.clicked.connect(lambda: self._select_model(LOCAL_MODEL_ID))
            self.model_list.addWidget(card)
            self._model_cards[LOCAL_MODEL_ID] = card
            self._select_model(LOCAL_MODEL_ID)
            self.model_note.setText("No API key, no network calls. Switch to Gemini in Settings whenever you want open-ended reasoning.")
            return
        if self._model_choice == LOCAL_MODEL_ID:
            self._model_choice = "gemini-2.5-flash"
        for model in self._models:
            card = ChoiceCard(model.get("label") or model["id"], model.get("note", ""), badge="", compact=True)
            card._title.setText(model.get("label") or model["id"])
            sub = QLabel(model["id"])
            sub.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px; font-family: 'JetBrains Mono', monospace;")
            card.layout().insertWidget(1, sub)
            card.clicked.connect(lambda mid=model["id"]: self._select_model(mid))
            self.model_list.addWidget(card)
            self._model_cards[model["id"]] = card
        if self._model_choice not in self._model_cards:
            self._model_choice = self._models[0]["id"]
        self._select_model(self._model_choice)
        self.model_note.setText("Model list is refreshed from your Gemini account when a key is configured; built-in options are shown meanwhile.")

    def _refresh_model_cards(self) -> None:
        self._render_model_cards()

    def _select_model(self, model_id: str) -> None:
        self._model_choice = model_id
        for mid, card in self._model_cards.items():
            card.set_selected(mid == model_id)

    def _workspace_path(self) -> Path:
        raw = self.workspace_edit.text().strip() or str(Path.home() / "AuteurProjects")
        return Path(raw).expanduser().resolve()

    def _browse_workspace(self) -> None:
        start = str(self._workspace_path()) if self._workspace_path().exists() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, "Choose workspace folder", start)
        if chosen:
            self.workspace_edit.setText(str(Path(chosen).resolve()))
            self.workspace_error.hide()

    # -- navigation ------------------------------------------------------
    def _local(self) -> bool:
        return self.provider_choice == "local"

    def _go(self, step: int, *, push: bool = True, complete: int | None = None) -> None:
        if complete is not None:
            self._completed.add(complete)
        if push and step != self._step:
            self._history.append(self._step)
        self._step = step
        self.stack.setCurrentIndex(step)
        self._refresh_rail()
        self._refresh_footer()
        self._on_enter_step(step)

    def _skipped(self) -> set[int]:
        return {1, 2} if self._local() else set()

    def _refresh_rail(self) -> None:
        skipped = self._skipped()
        for idx, row in enumerate(self._step_rows):
            if idx == self._step:
                row.set_state("current")
            elif idx in skipped:
                row.set_state("skipped")
            elif idx in self._completed:
                row.set_state("done")
            else:
                row.set_state("todo")

    def _refresh_footer(self) -> None:
        self.progress_label.setText(f"Step {self._step + 1} of {len(STEPS)}")
        self.back_btn.setVisible(bool(self._history))
        self.back_btn.setEnabled(bool(self._history) and not self._busy)
        labels = {0: "Continue", 1: "Save & continue", 2: "Continue", 3: "Continue", 4: "Continue", 5: "Create project", 6: "Enter the studio"}
        self.next_btn.setText(labels.get(self._step, "Continue"))
        self.next_btn.setIcon(make_icon("check" if self._step == 6 else "chevron-right", "#FFFFFF", 15, 1.9))
        if self._step == 2 and not self._test_ok:
            self.next_btn.setEnabled(False)
        elif self._step == 6:
            self.next_btn.setEnabled(not self._busy and not self._importing)
        else:
            self.next_btn.setEnabled(not self._busy)

    def _on_enter_step(self, step: int) -> None:
        if step == 1:
            existing = self.secrets.get_gemini_key()
            self.key_error.hide()
            self.key_edit.clear()
            if existing:
                masked = f"{existing[:4]}…{existing[-4:]}" if len(existing) > 10 else "configured"
                self.key_existing.setText(
                    f"A Gemini key is already available ({masked}) via {self.secrets.describe_backend()}. "
                    "Leave the field blank to keep using it, or paste a new key to replace it."
                )
                self.key_existing.show()
                self.key_existing_gap.show()
                self.key_edit.setPlaceholderText("Leave blank to keep the existing key")
            else:
                self.key_existing.hide()
                self.key_existing_gap.hide()
                self.key_edit.setPlaceholderText("AIza…")
        elif step == 2:
            self.test_target.setText(f"Provider  gemini   ·   Model  {self._model_choice or 'gemini-2.5-flash'}   ·   Key  {self._masked_key()}")
            if not self._test_ok:
                self.test_result_box.hide()
        elif step == 3:
            self._render_model_cards()
            if not self._local():
                self._fetch_remote_models()
        elif step == 4:
            self.workspace_error.hide()
        elif step == 6:
            if self._project:
                self.import_project_label.setText(f"Project  ·  {self._project['name']}  ·  {Path(self._project['_dir'])}")

    def _masked_key(self) -> str:
        key = self.secrets.get_gemini_key() or ""
        if not key:
            return "not set"
        return f"{key[:4]}…{key[-4:]}" if len(key) > 10 else "configured"

    def _on_back(self) -> None:
        if self._busy or not self._history:
            return
        target = self._history.pop()
        self._step = target
        self.stack.setCurrentIndex(target)
        self._refresh_rail()
        self._refresh_footer()
        self._on_enter_step(target)

    # -- step actions ----------------------------------------------------
    def _set_busy(self, busy: bool, label: str | None = None) -> None:
        self._busy = busy
        self.next_btn.setEnabled(not busy and not (self._step == 2 and not self._test_ok) and not (self._step == 6 and self._importing))
        self.back_btn.setEnabled(not busy and bool(self._history))
        if busy and label:
            self.next_btn.setText(label)
        elif not busy:
            self._refresh_footer()

    def _on_next(self) -> None:
        if self._busy:
            return
        step = self._step
        if step == 0:
            self._after_provider()
        elif step == 1:
            self._save_key_and_continue()
        elif step == 2:
            self._after_test()
        elif step == 3:
            self._save_model_and_continue()
        elif step == 4:
            self._save_workspace_and_continue()
        elif step == 5:
            self._create_project_and_continue()
        elif step == 6:
            self._finish()

    def _after_provider(self) -> None:
        provider = "local" if self._local() else "gemini"
        self.config_store.update(provider=provider)
        if provider == "local":
            self._model_choice = LOCAL_MODEL_ID
            self._render_model_cards()
            self._go(3, complete=0)
        else:
            self._go(1, complete=0)

    def _save_key_and_continue(self) -> None:
        typed = self.key_edit.text().strip()
        existing = self.secrets.get_gemini_key()
        if not typed and not existing:
            self.key_error.setText("Paste your Gemini API key to continue, or go back and choose the Local Director.")
            self.key_error.show()
            return
        if typed and (len(typed) < 16 or any(ch.isspace() for ch in typed)):
            self.key_error.setText("That doesn't look like a Gemini API key. Keys are long strings such as AIzaSy… with no spaces.")
            self.key_error.show()
            return
        self.key_error.hide()
        if not typed:
            self.config_store.update(provider="gemini")
            self._go(2, complete=1)
            return

        def work():
            backend = self.secrets.set_gemini_key(typed)
            return backend

        self._set_busy(True, "Saving securely…")

        def done(backend: str) -> None:
            self._set_busy(False)
            self._test_ok = False
            self.config_store.update(provider="gemini")
            self.key_backend.setText(f"Key saved via {backend}. It will never be written into projects or logs.")
            self._go(2, complete=1)

        def failed(exc: Exception) -> None:
            self._set_busy(False)
            self.key_error.setText(f"Could not save the key: {exc}")
            self.key_error.show()

        self.worker.submit(self._to_thread(work), on_done=done, on_error=failed)

    async def _to_thread(self, fn, *args):
        import asyncio

        return await asyncio.to_thread(fn, *args)

    def _make_provider(self):
        from ..llm.gemini import GeminiProvider

        key = self.secrets.get_gemini_key()
        if not key:
            raise LLMError("No Gemini API key configured.", code="missing_api_key")
        return GeminiProvider(api_key=key, model=self._model_choice or "gemini-2.5-flash")

    def _run_test(self) -> None:
        if self._busy:
            return
        self._set_busy(True, "Testing…")
        self.test_btn.setEnabled(False)
        self.test_spinner.show()
        self.test_spinner.start()
        self.test_result_box.hide()

        async def work():
            provider = self._make_provider()
            return await provider.test_connection()

        def done(result: dict[str, Any]) -> None:
            self._set_busy(False)
            self.test_btn.setEnabled(True)
            self.test_btn.setText("Test again")
            self.test_spinner.stop()
            self.test_spinner.hide()
            ok = bool(result.get("ok"))
            self._test_ok = ok
            self._test_message = str(result.get("message") or "")
            if ok:
                set_prop(self.test_result_box, "state", "ok")
                self.test_result_icon.setPixmap(make_icon("check", theme.SUCCESS, 18, 2.2).pixmap(18, 18))
                self.test_result_label.setStyleSheet("color: #A9EBD2; font-size: 12.5px;")
            else:
                set_prop(self.test_result_box, "state", "fail")
                self.test_result_icon.setPixmap(make_icon("alert", theme.DANGER, 18, 2.0).pixmap(18, 18))
                self.test_result_label.setStyleSheet("color: #FFB9B9; font-size: 12.5px;")
            self.test_result_label.setText(self._test_message or ("Connection works." if ok else "Connection failed."))
            self.test_result_box.show()
            self._refresh_footer()

        def failed(exc: Exception) -> None:
            self._set_busy(False)
            self.test_btn.setEnabled(True)
            self.test_spinner.stop()
            self.test_spinner.hide()
            self._test_ok = False
            set_prop(self.test_result_box, "state", "fail")
            self.test_result_icon.setPixmap(make_icon("alert", theme.DANGER, 18, 2.0).pixmap(18, 18))
            self.test_result_label.setStyleSheet("color: #FFB9B9; font-size: 12.5px;")
            self.test_result_label.setText(str(exc))
            self.test_result_box.show()
            self._refresh_footer()

        self.worker.submit(work(), on_done=done, on_error=failed)

    def _after_test(self) -> None:
        if not self._test_ok:
            return
        self._go(3, complete=2)

    def _fetch_remote_models(self) -> None:
        async def work():
            provider = self._make_provider()
            return await provider.list_models()

        def done(models: list[dict[str, str]]) -> None:
            if not self._alive or not models:
                return
            self._models = models
            if self._step == 3:
                self._render_model_cards()

        self.worker.submit(work(), on_done=done, on_error=lambda exc: None)

    def _save_model_and_continue(self) -> None:
        model = LOCAL_MODEL_ID if self._local() else (self._model_choice or "gemini-2.5-flash")
        self.config_store.update(model=model)
        self._go(4, complete=3)

    def _save_workspace_and_continue(self) -> None:
        path = self._workspace_path()
        try:
            path.mkdir(parents=True, exist_ok=True)
            probe = path / ".auteur-write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except Exception as exc:
            self.workspace_error.setText(f"That folder can't be used: {exc}")
            self.workspace_error.show()
            return
        self.workspace_error.hide()
        self.manager.set_workspace(path)
        recent = [p for p in self.config_store.config.recent_workspaces if p != str(path)]
        self.config_store.update(recent_workspaces=([str(path)] + recent)[:8])
        self._go(5, complete=4)

    def _create_project_and_continue(self) -> None:
        name = self.project_name.text().strip()
        if not name:
            self.project_error.setText("Give the project a name to continue.")
            self.project_error.show()
            return
        desc = self.project_desc.text().strip()
        aspect = self.aspect_picker.value()
        fps = int(self.fps_combo.currentData() or 30)
        spec = (name, desc, aspect, fps)
        if self._project is not None and self._created_spec == spec:
            self._go(6)
            return
        self.project_error.hide()
        self._set_busy(True, "Creating…")

        async def work():
            return self.manager.create_project(name, desc, aspect, fps)

        def done(project: dict[str, Any]) -> None:
            self._set_busy(False)
            self._project = project
            self._created_spec = spec
            self._go(6, complete=5)

        def failed(exc: Exception) -> None:
            self._set_busy(False)
            self.project_error.setText(f"Could not create the project: {exc}")
            self.project_error.show()

        self.worker.submit(work(), on_done=done, on_error=failed)

    # -- import step -----------------------------------------------------
    def _browse_media(self) -> None:
        patterns = (
            "Media files (*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.mts *.mp3 *.wav *.m4a *.aac *.flac *.ogg "
            "*.png *.jpg *.jpeg *.webp *.srt *.vtt);;All files (*)"
        )
        files, _ = QFileDialog.getOpenFileNames(self, "Choose media to import", str(Path.home()), patterns)
        if files:
            self._queue_imports(files)

    def _queue_imports(self, files: list[str]) -> None:
        if self._project is None:
            return
        self.import_empty.hide()
        for raw in files:
            path = Path(raw).expanduser()
            row = ImportRow(path)
            self.import_list.addWidget(row)
            self._import_queue.append((path, row))
        self._importing = True
        self._refresh_footer()
        self._pump_imports()

    def _pump_imports(self) -> None:
        if not self._import_queue:
            self._importing = False
            self._refresh_footer()
            return
        if self._project is None:
            return
        path, row = self._import_queue.pop(0)
        row.set_status("working", "Copying & analysing…")
        project = self._project

        async def work():
            return await self.manager.import_media(project, path)

        def done(result: dict[str, Any]) -> None:
            if not self._alive:
                return
            status = result.get("status")
            if status == "duplicate":
                row.set_status("warn", "Already imported")
            elif status == "imported":
                media = result.get("media") or {}
                dur = float(media.get("duration") or 0.0)
                detail = f"{media.get('kind', 'media')}"
                if dur > 0:
                    detail += f" · {format_duration(dur)}"
                row.meta.setText(f"{detail}  ·  {media.get('path', '')}")
                row.set_status("done", "Imported")
            elif result.get("transcript"):
                row.meta.setText(f"Subtitles · {result.get('segments', 0)} cues")
                row.set_status("done", "Imported")
            else:
                row.set_status("done", "Imported")
            self._pump_imports()

        def failed(exc: Exception) -> None:
            if not self._alive:
                return
            row.meta.setText(str(exc)[:140])
            row.set_status("error", "Failed")
            self._pump_imports()

        self.worker.submit(work(), on_done=done, on_error=failed)

    # -- finish ----------------------------------------------------------
    def _finish(self) -> None:
        if self._busy or self._importing:
            return
        self.config_store.update(onboarding_complete=True)
        project = self._project
        self.accept()
        if self.on_complete:
            self.on_complete(project)

    def reject(self) -> None:  # noqa: D401 - closing early simply leaves onboarding incomplete
        self._alive = False
        super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        self._alive = False
        super().closeEvent(event)
