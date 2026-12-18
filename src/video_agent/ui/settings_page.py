"""Settings page: provider & key management, appearance, defaults, binary paths and diagnostics."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .. import __version__
from ..config import AppConfig, get_paths
from ..llm.base import DEFAULT_MODELS, LOCAL_MODEL_ID, LOCAL_MODEL_LABEL
from ..secrets_store import SecretStore
from . import theme
from .backend import AsyncWorker
from .dialogs import ASPECT_META, FPS_CHOICES, confirm
from .icons import icon_pixmap, make_icon
from .widgets import (
    ElidedLabel,
    IconButton,
    SegmentedControl,
    Spinner,
    TextButton,
    ToggleSwitch,
    make_badge,
    repolish,
    set_prop,
    toast,
)

log = logging.getLogger(__name__)

_BASE_ENV = {
    "HYPERFRAMES_BIN": os.environ.get("HYPERFRAMES_BIN"),
    "AUTEUR_NODE": os.environ.get("AUTEUR_NODE"),
}

WHISPER_MODELS = [
    ("tiny", "Tiny · fastest, lowest accuracy"),
    ("base", "Base · balanced default"),
    ("small", "Small · better accuracy, slower on CPU"),
    ("medium", "Medium · high accuracy, needs patience on CPU"),
    ("large-v3", "Large v3 · best accuracy, GPU recommended"),
]


def apply_binary_overrides(config: AppConfig) -> None:
    """Apply configured binary overrides to the media runtime (env + FFmpeg globals)."""
    try:
        from ..media import ffmpeg as ff

        ff.set_binary_paths(config.ffmpeg_path or "", config.ffprobe_path or "")
    except Exception as exc:  # pragma: no cover
        log.warning("Could not apply ffmpeg overrides: %s", exc)
    for key, value in (("HYPERFRAMES_BIN", config.hyperframes_bin), ("AUTEUR_NODE", config.node_path)):
        base = _BASE_ENV.get(key)
        if value and value.strip():
            os.environ[key] = value.strip()
        elif base:
            os.environ[key] = base
        else:
            os.environ.pop(key, None)


def _mask_key(key: str | None) -> str:
    if not key:
        return ""
    return f"{key[:4]}…{key[-4:]}" if len(key) > 10 else "configured"


class SettingsPage(QWidget):
    provider_changed = Signal()
    glass_changed = Signal(bool)
    run_onboarding_requested = Signal()

    def __init__(
        self,
        config_store,
        worker: AsyncWorker,
        *,
        secrets: SecretStore | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config_store = config_store
        self.worker = worker
        self.paths = get_paths()
        self.secrets = secrets or SecretStore(self.paths)
        self._alive = True
        self._models: list[dict[str, str]] = list(DEFAULT_MODELS)
        self._testing = False
        self._diag_ran = False
        self._diag_running = False
        self._path_edits: list[QLineEdit] = []
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 24, 30, 20)
        root.setSpacing(0)

        header = QHBoxLayout()
        header.setSpacing(12)
        col = QVBoxLayout()
        col.setSpacing(0)
        eb = QLabel("SETTINGS")
        eb.setProperty("role", "eyebrow")
        col.addWidget(eb)
        col.addSpacing(5)
        title = QLabel("Settings")
        title.setProperty("role", "display")
        col.addWidget(title)
        col.addSpacing(2)
        sub = QLabel("Reasoning engine, secure credentials, appearance and environment. Changes are saved as you make them.")
        sub.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px;")
        col.addWidget(sub)
        header.addLayout(col, 1)
        wizard_btn = TextButton("Run setup wizard", icon_name="wand", variant="toolbar")
        wizard_btn.setToolTip("Re-run the seven-step first-run walkthrough")
        wizard_btn.clicked.connect(self.run_onboarding_requested.emit)
        header.addWidget(wizard_btn, 0, Qt.AlignBottom)
        root.addLayout(header)
        root.addSpacing(16)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        host = QWidget()
        host.setStyleSheet("background: transparent;")
        hl = QHBoxLayout(host)
        hl.setContentsMargins(0, 0, 6, 14)
        hl.setSpacing(0)
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        content.setMaximumWidth(1020)
        content.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(14)
        cl.addWidget(self._build_provider_card())
        cl.addWidget(self._build_appearance_card())
        cl.addWidget(self._build_defaults_card())
        cl.addWidget(self._build_paths_card())
        cl.addWidget(self._build_diagnostics_card())
        cl.addWidget(self._build_storage_card())
        cl.addStretch(1)
        hl.addWidget(content, 1)
        scroll.setWidget(host)
        root.addWidget(scroll, 1)

    def _card(self, title: str, subtitle: str = "") -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setProperty("card", "true")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(20, 17, 20, 18)
        lay.setSpacing(0)
        head = QLabel(title.upper())
        head.setProperty("role", "eyebrow")
        lay.addWidget(head)
        if subtitle:
            sub = QLabel(subtitle)
            sub.setWordWrap(True)
            sub.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12.5px; line-height: 1.45;")
            lay.addSpacing(5)
            lay.addWidget(sub)
        lay.addSpacing(13)
        return card, lay

    def _row(self, title: str, description: str, control: QWidget) -> QWidget:
        row = QWidget()
        row.setStyleSheet("background: transparent;")
        rl = QHBoxLayout(row)
        rl.setContentsMargins(0, 7, 0, 7)
        rl.setSpacing(14)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        t = QLabel(title)
        t.setStyleSheet("color: #E9EEF6; font-size: 13px; font-weight: 600;")
        col.addWidget(t)
        d = QLabel(description)
        d.setWordWrap(True)
        d.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px; line-height: 1.4;")
        col.addWidget(d)
        rl.addLayout(col, 1)
        rl.addWidget(control, 0, Qt.AlignVCenter)
        return row

    # ------------------------------------------------------------------
    # Provider card
    # ------------------------------------------------------------------
    def _build_provider_card(self) -> QFrame:
        card, lay = self._card(
            "Reasoning engine",
            "The director plans edits and calls tools through this provider. The Local Director runs fully offline with no key; Gemini unlocks open-ended creative reasoning.",
        )
        top = QHBoxLayout()
        top.setSpacing(10)
        plabel = QLabel("Provider")
        plabel.setStyleSheet("color: #E6ECF4; font-size: 13px; font-weight: 600;")
        top.addWidget(plabel)
        top.addStretch(1)
        self.provider_seg = SegmentedControl([("gemini", "Gemini"), ("local", "Local Director · offline")], current=0)
        self.provider_seg.changed.connect(self._on_provider_seg)
        top.addWidget(self.provider_seg)
        lay.addLayout(top)
        lay.addSpacing(12)

        # -- Gemini box ---------------------------------------------------
        self.gemini_box = QWidget()
        self.gemini_box.setStyleSheet("background: transparent;")
        gl = QVBoxLayout(self.gemini_box)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.setSpacing(10)

        key_panel = QFrame()
        key_panel.setObjectName("keyPanel")
        key_panel.setStyleSheet("QFrame#keyPanel { background: rgba(255,255,255,0.026); border: 1px solid rgba(255,255,255,0.06); border-radius: 10px; }")
        kl = QVBoxLayout(key_panel)
        kl.setContentsMargins(13, 11, 13, 11)
        kl.setSpacing(8)
        krow = QHBoxLayout()
        krow.setSpacing(8)
        self.key_dot = QLabel("●")
        self.key_dot.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 9px; background: transparent; border: none;")
        krow.addWidget(self.key_dot, 0, Qt.AlignTop)
        kcol = QVBoxLayout()
        kcol.setContentsMargins(0, 0, 0, 0)
        kcol.setSpacing(1)
        kcap = QLabel("GEMINI API KEY")
        kcap.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 9.5px; font-weight: 700; letter-spacing: 1.1px; background: transparent; border: none;")
        kcol.addWidget(kcap)
        self.key_status_label = QLabel("Checking…")
        self.key_status_label.setWordWrap(True)
        self.key_status_label.setStyleSheet("color: #E4EAF3; font-size: 12.5px; background: transparent; border: none;")
        kcol.addWidget(self.key_status_label)
        self.key_backend_label = QLabel("")
        self.key_backend_label.setWordWrap(True)
        self.key_backend_label.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px; background: transparent; border: none;")
        kcol.addWidget(self.key_backend_label)
        krow.addLayout(kcol, 1)
        self.change_key_btn = TextButton("Add key", variant="toolbar")
        self.change_key_btn.setStyleSheet("padding: 5px 9px; font-size: 11.5px;")
        self.change_key_btn.clicked.connect(lambda: self._show_key_editor(True))
        krow.addWidget(self.change_key_btn, 0, Qt.AlignTop)
        self.remove_key_btn = TextButton("Remove", variant="ghost")
        self.remove_key_btn.setStyleSheet("padding: 5px 9px; font-size: 11.5px;")
        self.remove_key_btn.clicked.connect(self._remove_key)
        krow.addWidget(self.remove_key_btn, 0, Qt.AlignTop)
        kl.addLayout(krow)

        self.key_editor = QWidget()
        self.key_editor.setStyleSheet("background: transparent; border: none;")
        kel = QVBoxLayout(self.key_editor)
        kel.setContentsMargins(0, 2, 0, 0)
        kel.setSpacing(6)
        erow = QHBoxLayout()
        erow.setSpacing(6)
        self.key_edit = QLineEdit()
        self.key_edit.setEchoMode(QLineEdit.Password)
        self.key_edit.setPlaceholderText("Paste Gemini API key (AIza…)")
        self.key_edit.setMinimumHeight(36)
        self.key_edit.returnPressed.connect(self._save_key)
        erow.addWidget(self.key_edit, 1)
        self.key_eye = IconButton("eye", "Show or hide key", size=36, icon_size=16)
        self.key_eye.clicked.connect(self._toggle_key_eye)
        erow.addWidget(self.key_eye)
        self.key_save_btn = TextButton("Save key", variant="primary")
        self.key_save_btn.setStyleSheet("padding: 7px 13px;")
        self.key_save_btn.clicked.connect(self._save_key)
        erow.addWidget(self.key_save_btn)
        self.key_cancel_btn = TextButton("Cancel", variant="ghost")
        self.key_cancel_btn.clicked.connect(lambda: self._show_key_editor(False))
        erow.addWidget(self.key_cancel_btn)
        kel.addLayout(erow)
        self.key_error = QLabel("")
        self.key_error.setWordWrap(True)
        self.key_error.setStyleSheet(f"color: {theme.DANGER}; font-size: 11.5px;")
        self.key_error.hide()
        kel.addWidget(self.key_error)
        hint = QLabel("Stored in the OS keychain when available, otherwise in a protected local file (mode 600). Never written into projects or logs.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        kel.addWidget(hint)
        self.key_editor.hide()
        kl.addWidget(self.key_editor)
        gl.addWidget(key_panel)

        # Model row
        mrow = QHBoxLayout()
        mrow.setSpacing(8)
        mlabel = QLabel("Model")
        mlabel.setStyleSheet("color: #E6ECF4; font-size: 12.5px; font-weight: 600;")
        mrow.addWidget(mlabel)
        self.model_combo = QComboBox()
        self.model_combo.setMinimumWidth(320)
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)
        mrow.addWidget(self.model_combo)
        self.refresh_models_btn = TextButton("Refresh from account", icon_name="refresh", variant="toolbar")
        self.refresh_models_btn.setStyleSheet("padding: 5px 9px; font-size: 11.5px;")
        self.refresh_models_btn.setToolTip("List the Gemini models available to your API key")
        self.refresh_models_btn.clicked.connect(self._refresh_models)
        mrow.addWidget(self.refresh_models_btn)
        self.models_spinner = Spinner(size=15)
        self.models_spinner.hide()
        mrow.addWidget(self.models_spinner)
        mrow.addStretch(1)
        gl.addLayout(mrow)
        self.model_hint = QLabel("")
        self.model_hint.setWordWrap(True)
        self.model_hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px; padding-left: 2px;")
        gl.addWidget(self.model_hint)
        gl.addSpacing(2)

        # Test row
        trow = QHBoxLayout()
        trow.setSpacing(8)
        self.test_btn = TextButton("Test connection", icon_name="bolt")
        self.test_btn.setToolTip("Send a tiny prompt to confirm the key and model respond")
        self.test_btn.clicked.connect(self._run_test)
        trow.addWidget(self.test_btn)
        self.test_spinner = Spinner(size=16)
        self.test_spinner.hide()
        trow.addWidget(self.test_spinner)
        self.test_box = QFrame()
        self.test_box.setObjectName("qaBox")
        tbl = QHBoxLayout(self.test_box)
        tbl.setContentsMargins(10, 6, 10, 6)
        tbl.setSpacing(7)
        self.test_icon = QLabel()
        self.test_icon.setFixedSize(15, 15)
        tbl.addWidget(self.test_icon)
        self.test_label = QLabel("")
        self.test_label.setWordWrap(True)
        self.test_label.setStyleSheet("font-size: 12px;")
        tbl.addWidget(self.test_label, 1)
        self.test_box.hide()
        trow.addWidget(self.test_box, 1)
        trow.addStretch(0)
        gl.addLayout(trow)

        lay.addWidget(self.gemini_box)

        # -- Local box ----------------------------------------------------
        self.local_box = QFrame()
        self.local_box.setObjectName("infoBox")
        ll = QVBoxLayout(self.local_box)
        ll.setContentsMargins(14, 11, 14, 11)
        ll.setSpacing(4)
        lhead = QLabel(LOCAL_MODEL_LABEL)
        lhead.setStyleSheet("color: #DCE9FF; font-size: 13px; font-weight: 620; background: transparent; border: none;")
        ll.addWidget(lhead)
        lbody = QLabel(
            "Runs the full agent loop — media inspection, planning, timeline edits, titles, captions, music beds, previews, final renders, QA and retries — "
            "with deterministic rules and zero network calls. Great for offline machines or a no-key first run. Switch to Gemini for open-ended requests and nuanced follow-ups."
        )
        lbody.setWordWrap(True)
        lbody.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12px; line-height: 1.45; background: transparent; border: none;")
        ll.addWidget(lbody)
        lay.addWidget(self.local_box)
        return card

    # -- provider actions ------------------------------------------------
    def _on_provider_seg(self, index: int) -> None:
        value = self.provider_seg.value()
        if value not in {"gemini", "local"}:
            return
        cfg = self.config_store.config
        if value == cfg.provider:
            return
        ui_state = dict(cfg.ui_state or {})
        if value == "local":
            if cfg.model and cfg.model != LOCAL_MODEL_ID:
                ui_state["gemini_model"] = cfg.model
            self.config_store.update(provider="local", model=LOCAL_MODEL_ID, ui_state=ui_state)
        else:
            restore = ui_state.get("gemini_model") or DEFAULT_MODELS[0]["id"]
            if cfg.model == LOCAL_MODEL_ID or not cfg.model:
                self.config_store.update(provider="gemini", model=restore)
            else:
                self.config_store.update(provider="gemini")
        self._refresh_provider_ui()
        self.provider_changed.emit()
        if value == "local":
            toast(self, "Local Director active — offline, no API key needed.", "success")
        else:
            toast(self, "Gemini selected as the reasoning engine.", "success")

    def _populate_models(self, models: list[dict[str, str]], selected: str | None) -> None:
        self._models = list(models)
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        selected_found = False
        for m in self._models:
            label = m.get("label") or m["id"]
            self.model_combo.addItem(label, m["id"])
            if selected and m["id"] == selected:
                selected_found = True
        if selected and not selected_found:
            self.model_combo.addItem(selected, selected)
        if selected:
            idx = self.model_combo.findData(selected)
            if idx >= 0:
                self.model_combo.setCurrentIndex(idx)
        self.model_combo.blockSignals(False)

    def _update_model_hint(self) -> None:
        mid = self.model_combo.currentData() or ""
        note = next((m.get("note", "") for m in self._models if m["id"] == mid), "")
        self.model_hint.setText(f"{mid}  ·  {note}" if note else str(mid))

    def _refresh_provider_ui(self) -> None:
        cfg = self.config_store.config
        provider = "local" if (cfg.provider or "").lower() == "local" else "gemini"
        self.provider_seg.blockSignals(True)
        self.provider_seg.set_value(provider)
        self.provider_seg.blockSignals(False)
        self.gemini_box.setVisible(provider == "gemini")
        self.local_box.setVisible(provider == "local")

        key = self.secrets.get_gemini_key()
        if key:
            self.key_dot.setStyleSheet(f"color: {theme.SUCCESS}; font-size: 9px; background: transparent; border: none;")
            self.key_status_label.setText(f"Key configured · {_mask_key(key)}")
            self.key_backend_label.setText(f"Stored via {self.secrets.describe_backend()}.")
            self.change_key_btn.setText("Replace key")
            self.remove_key_btn.show()
        else:
            self.key_dot.setStyleSheet(f"color: {theme.WARNING}; font-size: 9px; background: transparent; border: none;")
            self.key_status_label.setText("No API key configured")
            self.key_backend_label.setText("Add a Gemini API key to use Gemini, or switch to the Local Director above.")
            self.change_key_btn.setText("Add key")
            self.remove_key_btn.hide()
        selected = cfg.model if cfg.model not in {"", LOCAL_MODEL_ID} else None
        if selected is None:
            selected = (cfg.ui_state or {}).get("gemini_model") or DEFAULT_MODELS[0]["id"]
        self._populate_models(self._models, selected)
        self._update_model_hint()

    def _show_key_editor(self, show: bool) -> None:
        self.key_editor.setVisible(show)
        self.key_error.hide()
        if show:
            self.key_edit.clear()
            self.key_edit.setEchoMode(QLineEdit.Password)
            self.key_eye.set_icon("eye")
            self.key_edit.setFocus()

    def _toggle_key_eye(self) -> None:
        showing = self.key_edit.echoMode() == QLineEdit.Normal
        self.key_edit.setEchoMode(QLineEdit.Password if showing else QLineEdit.Normal)
        self.key_eye.set_icon("eye")

    def _save_key(self) -> None:
        typed = self.key_edit.text().strip()
        if not typed:
            self.key_error.setText("Paste a Gemini API key first.")
            self.key_error.show()
            return
        if len(typed) < 16 or any(ch.isspace() for ch in typed):
            self.key_error.setText("That doesn't look like a Gemini key. Keys are long strings such as AIzaSy… with no spaces.")
            self.key_error.show()
            return
        self.key_error.hide()
        self.key_save_btn.setEnabled(False)
        self.key_save_btn.setText("Saving…")
        secrets = self.secrets

        async def work():
            return await asyncio.to_thread(secrets.set_gemini_key, typed)

        def done(backend: str) -> None:
            if not self._alive:
                return
            self.key_save_btn.setEnabled(True)
            self.key_save_btn.setText("Save key")
            self.key_edit.clear()
            self._show_key_editor(False)
            self._refresh_provider_ui()
            self.provider_changed.emit()
            if self.config_store.config.provider != "gemini":
                self.config_store.update(provider="gemini")
                self._refresh_provider_ui()
            toast(self, f"Gemini key saved via {backend}.", "success", action_label="Test now", action=self._run_test)

        def failed(exc: Exception) -> None:
            if not self._alive:
                return
            self.key_save_btn.setEnabled(True)
            self.key_save_btn.setText("Save key")
            self.key_error.setText(f"Could not save the key: {exc}")
            self.key_error.show()

        self.worker.submit(work(), on_done=done, on_error=failed)

    def _remove_key(self) -> None:
        ok = confirm(
            self,
            "Remove Gemini API key?",
            "The stored key will be deleted from the OS keychain and the protected fallback file. Running projects are not affected; Gemini requests will fail until a key is added again.",
            confirm_label="Remove key",
            danger=True,
        )
        if not ok:
            return
        try:
            self.secrets.delete_gemini_key()
        except Exception as exc:
            toast(self, f"Could not remove the key: {exc}", "error")
            return
        self._show_key_editor(False)
        self._refresh_provider_ui()
        self.provider_changed.emit()
        toast(self, "Gemini API key removed.", "success")

    def _on_model_changed(self, index: int) -> None:
        mid = self.model_combo.itemData(index)
        if not mid:
            return
        cfg = self.config_store.config
        ui_state = dict(cfg.ui_state or {})
        if mid != LOCAL_MODEL_ID:
            ui_state["gemini_model"] = mid
        self.config_store.update(model=mid, ui_state=ui_state)
        self._update_model_hint()
        if (cfg.provider or "").lower() != "local":
            self.provider_changed.emit()

    def _refresh_models(self) -> None:
        key = self.secrets.get_gemini_key()
        if not key:
            toast(self, "Add a Gemini API key first to list the models on your account.", "warning")
            return
        mid = self.model_combo.currentData() or DEFAULT_MODELS[0]["id"]
        self.refresh_models_btn.setEnabled(False)
        self.models_spinner.show()
        self.models_spinner.start()
        from ..llm.gemini import GeminiProvider

        async def work():
            provider = GeminiProvider(api_key=key, model=mid)
            return await provider.list_models()

        def done(models: list[dict[str, str]]) -> None:
            if not self._alive:
                return
            self.refresh_models_btn.setEnabled(True)
            self.models_spinner.stop()
            self.models_spinner.hide()
            if models:
                self._populate_models(models, mid)
                self._update_model_hint()
                toast(self, f"Loaded {len(models)} Gemini model(s) for your key.", "success")
            else:
                toast(self, "No models returned — built-in options are kept.", "info")

        def failed(exc: Exception) -> None:
            if not self._alive:
                return
            self.refresh_models_btn.setEnabled(True)
            self.models_spinner.stop()
            self.models_spinner.hide()
            toast(self, f"Could not list models: {str(exc)[:140]}", "error")

        self.worker.submit(work(), on_done=done, on_error=failed)

    def _run_test(self) -> None:
        if self._testing:
            return
        key = self.secrets.get_gemini_key()
        if not key:
            toast(self, "Add a Gemini API key first, then test the connection.", "warning")
            return
        model = self.model_combo.currentData() or self.config_store.config.model or DEFAULT_MODELS[0]["id"]
        self._testing = True
        self.test_btn.setEnabled(False)
        self.test_spinner.show()
        self.test_spinner.start()
        self.test_box.hide()
        from ..llm.gemini import GeminiProvider

        async def work():
            provider = GeminiProvider(api_key=key, model=str(model))
            return await provider.test_connection()

        def show_result(result: dict[str, Any]) -> None:
            self._testing = False
            self.test_btn.setEnabled(True)
            self.test_spinner.stop()
            self.test_spinner.hide()
            ok = bool(result.get("ok"))
            set_prop(self.test_box, "state", "ok" if ok else "fail")
            if ok:
                self.test_icon.setPixmap(make_icon("check", theme.SUCCESS, 15, 2.2).pixmap(15, 15))
                self.test_label.setStyleSheet("color: #A9EBD2; font-size: 12px;")
                self.test_label.setText(f"Connected to {result.get('model') or model} in {result.get('latency_ms', '—')} ms.")
            else:
                self.test_icon.setPixmap(make_icon("alert", theme.DANGER, 15, 2.0).pixmap(15, 15))
                self.test_label.setStyleSheet("color: #FFB9B9; font-size: 12px;")
                self.test_label.setText(str(result.get("message") or "Connection failed."))
            self.test_box.show()

        def done(result: dict[str, Any]) -> None:
            if self._alive:
                show_result(result)

        def failed(exc: Exception) -> None:
            if self._alive:
                show_result({"ok": False, "message": str(exc)})

        self.worker.submit(work(), on_done=done, on_error=failed)

    # ------------------------------------------------------------------
    # Appearance card
    # ------------------------------------------------------------------
    def _build_appearance_card(self) -> QFrame:
        card, lay = self._card("Appearance & defaults")
        self.glass_toggle = ToggleSwitch(checked=bool(self.config_store.config.glass_effects))
        self.glass_toggle.toggled.connect(self._on_glass_toggled)
        lay.addWidget(
            self._row(
                "Frosted glass panels",
                "Translucent panels with a blurred backdrop. Turn off for solid surfaces on low-power machines, remote desktops or software rendering.",
                self.glass_toggle,
            )
        )
        div = QFrame()
        div.setObjectName("divider")
        div.setFixedHeight(1)
        lay.addSpacing(4)
        lay.addWidget(div)
        lay.addSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(10)
        ccol = QVBoxLayout()
        ccol.setContentsMargins(0, 0, 0, 0)
        ccol.setSpacing(2)
        ct = QLabel("New project canvas")
        ct.setStyleSheet("color: #E9EEF6; font-size: 13px; font-weight: 600;")
        ccol.addWidget(ct)
        cd = QLabel("The default aspect ratio and frame rate suggested when you create a new project.")
        cd.setWordWrap(True)
        cd.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px;")
        ccol.addWidget(cd)
        row.addLayout(ccol, 1)
        self.aspect_combo = QComboBox()
        for aspect, name, _note in ASPECT_META:
            self.aspect_combo.addItem(f"{aspect} · {name}", aspect)
        self.aspect_combo.currentIndexChanged.connect(self._on_aspect_changed)
        row.addWidget(self.aspect_combo)
        self.fps_combo = QComboBox()
        for fps in FPS_CHOICES:
            self.fps_combo.addItem(f"{fps} fps", fps)
        self.fps_combo.currentIndexChanged.connect(self._on_fps_changed)
        row.addWidget(self.fps_combo)
        lay.addSpacing(6)
        lay.addLayout(row)
        return card

    def _on_glass_toggled(self, checked: bool) -> None:
        self.config_store.update(glass_effects=bool(checked))
        self.glass_changed.emit(bool(checked))
        toast(self, "Glass effects on" if checked else "Glass effects off — using solid panels", "info")

    def _on_aspect_changed(self, index: int) -> None:
        value = self.aspect_combo.itemData(index)
        if value:
            self.config_store.update(default_aspect=str(value))

    def _on_fps_changed(self, index: int) -> None:
        value = self.fps_combo.itemData(index)
        if value:
            self.config_store.update(default_fps=int(value))

    # ------------------------------------------------------------------
    # Defaults card (transcription + agent)
    # ------------------------------------------------------------------
    def _build_defaults_card(self) -> QFrame:
        card, lay = self._card(
            "Transcription & agent",
            "Defaults used whenever the director transcribes footage or narration and when it plans multi-step work.",
        )
        self.whisper_combo = QComboBox()
        for value, label in WHISPER_MODELS:
            self.whisper_combo.addItem(label, value)
        self.whisper_combo.setMinimumWidth(300)
        self.whisper_combo.currentIndexChanged.connect(self._on_whisper_changed)
        lay.addWidget(
            self._row(
                "Whisper model",
                "Local speech-to-text model for captions and transcripts. Larger models are more accurate but noticeably slower without a GPU.",
                self.whisper_combo,
            )
        )
        div = QFrame()
        div.setObjectName("divider")
        div.setFixedHeight(1)
        lay.addSpacing(4)
        lay.addWidget(div)
        lay.addSpacing(6)
        self.iters_spin = QSpinBox()
        self.iters_spin.setRange(8, 64)
        self.iters_spin.setSuffix(" steps")
        self.iters_spin.setMinimumWidth(120)
        self.iters_spin.valueChanged.connect(self._on_iters_changed)
        lay.addWidget(
            self._row(
                "Agent step budget",
                "Maximum reasoning/tool steps per request before the director pauses and reports back. Raise it for very complex multi-stage edits.",
                self.iters_spin,
            )
        )
        return card

    def _on_whisper_changed(self, index: int) -> None:
        value = self.whisper_combo.itemData(index)
        if value:
            self.config_store.update(whisper_model=str(value))

    def _on_iters_changed(self, value: int) -> None:
        self.config_store.update(max_agent_iterations=int(value))

    # ------------------------------------------------------------------
    # Binary paths card
    # ------------------------------------------------------------------
    def _build_paths_card(self) -> QFrame:
        card, lay = self._card(
            "Tool paths",
            "Auteur auto-detects FFmpeg, FFprobe, Node.js and the HyperFrames CLI. Override any of them here if they live in a non-standard location — useful on Windows or with portable installs.",
        )
        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        specs = [
            ("ffmpeg_path", "FFmpeg", "Path to ffmpeg or ffmpeg.exe"),
            ("ffprobe_path", "FFprobe", "Path to ffprobe or ffprobe.exe"),
            ("hyperframes_bin", "HyperFrames CLI", "Path to hyperframes, hyperframes.cmd or hyperframes.mjs"),
            ("node_path", "Node.js", "Path to node or node.exe"),
        ]
        cfg = self.config_store.config
        for row_idx, (attr, label, placeholder) in enumerate(specs):
            lbl = QLabel(label)
            lbl.setProperty("role", "fieldLabel")
            lbl.setMinimumWidth(110)
            grid.addWidget(lbl, row_idx, 0)
            edit = QLineEdit()
            edit.setPlaceholderText(placeholder + "  (leave blank to auto-detect)")
            edit.setText(str(getattr(cfg, attr) or ""))
            edit.editingFinished.connect(lambda e=edit, a=attr: self._save_path(a, e))
            grid.addWidget(edit, row_idx, 1)
            self._path_edits.append(edit)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        lay.addSpacing(8)
        hint = QLabel("Changes apply immediately to diagnostics, renders and new agent runs. Leave a field blank to return to auto-detection.")
        hint.setWordWrap(True)
        hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        lay.addWidget(hint)
        return card

    def _save_path(self, attr: str, edit: QLineEdit) -> None:
        value = edit.text().strip()
        if value == str(getattr(self.config_store.config, attr) or ""):
            return
        self.config_store.update(**{attr: value})
        apply_binary_overrides(self.config_store.config)
        toast(self, "Tool path saved — it will be used from the next step.", "success")

    # ------------------------------------------------------------------
    # Diagnostics card
    # ------------------------------------------------------------------
    def _build_diagnostics_card(self) -> QFrame:
        card, lay = self._card(
            "System check",
            "Verify Python, FFmpeg, HyperFrames, the headless browser, Whisper and storage before you render. Run it yourself any time — nothing is uploaded.",
        )
        top = QHBoxLayout()
        top.setSpacing(8)
        self.diag_badge = make_badge("Not run", "neutral")
        top.addWidget(self.diag_badge)
        self.diag_summary = QLabel("Diagnostics have not been run in this session yet.")
        self.diag_summary.setWordWrap(True)
        self.diag_summary.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12px;")
        top.addWidget(self.diag_summary, 1)
        self.diag_spinner = Spinner(size=16)
        self.diag_spinner.hide()
        top.addWidget(self.diag_spinner)
        self.diag_btn = TextButton("Run diagnostics", icon_name="bolt", variant="primary")
        self.diag_btn.clicked.connect(self.run_diagnostics)
        top.addWidget(self.diag_btn)
        lay.addLayout(top)
        self.diag_list = QVBoxLayout()
        self.diag_list.setContentsMargins(0, 0, 0, 0)
        self.diag_list.setSpacing(5)
        lay.addSpacing(10)
        lay.addLayout(self.diag_list)
        return card

    def _clear_diag_rows(self) -> None:
        while self.diag_list.count():
            item = self.diag_list.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def run_diagnostics(self) -> None:
        if self._diag_running:
            return
        self._diag_running = True
        self.diag_btn.setEnabled(False)
        self.diag_btn.setText("Checking…")
        self.diag_spinner.show()
        self.diag_spinner.start()
        self.diag_badge.setText("Checking")
        set_prop(self.diag_badge, "badge", "accent")
        self.diag_summary.setText("Inspecting FFmpeg, HyperFrames and the headless browser — this can take a few seconds…")
        self._clear_diag_rows()
        from ..cli import gather_doctor_report

        async def work():
            return await gather_doctor_report()

        def done(report: dict[str, Any]) -> None:
            if not self._alive:
                return
            self._diag_running = False
            self._diag_ran = True
            self.diag_btn.setEnabled(True)
            self.diag_btn.setText("Run again")
            self.diag_spinner.stop()
            self.diag_spinner.hide()
            checks = report.get("checks") or []
            ok = bool(report.get("ok"))
            fails = [c for c in checks if c.get("status") == "fail"]
            warns = [c for c in checks if c.get("status") == "warn"]
            if ok:
                self.diag_badge.setText("Ready")
                set_prop(self.diag_badge, "badge", "success")
                self.diag_summary.setText(
                    "Core requirements are satisfied — Auteur is ready to direct and render."
                    + (f" {len(warns)} optional warning(s) below." if warns else "")
                )
            else:
                self.diag_badge.setText("Needs attention")
                set_prop(self.diag_badge, "badge", "danger")
                self.diag_summary.setText(f"{len(fails)} required component(s) missing or misconfigured — see the highlighted rows below.")
            self._clear_diag_rows()
            for check in checks:
                self.diag_list.addWidget(self._diag_row(check))

        def failed(exc: Exception) -> None:
            if not self._alive:
                return
            self._diag_running = False
            self.diag_btn.setEnabled(True)
            self.diag_btn.setText("Run diagnostics")
            self.diag_spinner.stop()
            self.diag_spinner.hide()
            self.diag_badge.setText("Error")
            set_prop(self.diag_badge, "badge", "danger")
            self.diag_summary.setText(f"Diagnostics failed to run: {exc}")

        self.worker.submit(work(), on_done=done, on_error=failed)

    def _diag_row(self, check: dict[str, Any]) -> QFrame:
        status = str(check.get("status") or "info")
        frame = QFrame()
        frame.setObjectName("diagRow")
        lay = QHBoxLayout(frame)
        lay.setContentsMargins(11, 7, 11, 7)
        lay.setSpacing(9)
        icon_name = {"ok": "check", "warn": "alert", "fail": "x"}.get(status, "dot")
        color = {"ok": theme.SUCCESS, "warn": theme.WARNING, "fail": theme.DANGER}.get(status, theme.TEXT_3)
        ic = QLabel()
        ic.setFixedSize(15, 15)
        ic.setPixmap(icon_pixmap(icon_name, color, 15, 2.1))
        lay.addWidget(ic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)
        name = QLabel(str(check.get("name") or ""))
        name.setStyleSheet("color: #E7EDF5; font-size: 12.5px; font-weight: 620; background: transparent; border: none;")
        col.addWidget(name)
        detail = QLabel(str(check.get("detail") or ""))
        detail.setWordWrap(True)
        detail.setTextInteractionFlags(Qt.TextSelectableByMouse)
        detail.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 11.5px; background: transparent; border: none;")
        col.addWidget(detail)
        hint = str(check.get("hint") or "").strip()
        if hint and status in {"warn", "fail"}:
            hint_lbl = QLabel(hint)
            hint_lbl.setWordWrap(True)
            hint_lbl.setStyleSheet(f"color: {'#F0CB8C' if status == 'warn' else '#FFB4B4'}; font-size: 11px; background: transparent; border: none;")
            col.addWidget(hint_lbl)
        lay.addLayout(col, 1)
        tag = {"ok": "OK", "warn": "Warn", "fail": "Fail"}.get(status, "Info")
        badge = make_badge(tag, {"ok": "success", "warn": "warning", "fail": "danger"}.get(status, "neutral"))
        lay.addWidget(badge, 0, Qt.AlignTop)
        return frame

    # ------------------------------------------------------------------
    # Storage card
    # ------------------------------------------------------------------
    def _build_storage_card(self) -> QFrame:
        card, lay = self._card("Storage & about")
        rows = [
            ("Config", self.paths.config_dir, "config.json and the protected fallback secret file"),
            ("Data", self.paths.data_dir, "installed skills and app data"),
            ("Cache", self.paths.cache_dir, "HyperFrames browser cache and Whisper models"),
        ]
        if self.paths.exports_dir is not None:
            rows.append(("Exports", str(self.paths.exports_dir), "copies of final exports from container / mounted runs"))
        for label, path, note in rows:
            row = QHBoxLayout()
            row.setSpacing(8)
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(1)
            t = QLabel(label)
            t.setStyleSheet("color: #E6ECF4; font-size: 12.5px; font-weight: 600;")
            col.addWidget(t)
            p = ElidedLabel(str(path))
            p.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 11.5px; font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace;")
            col.addWidget(p)
            n = QLabel(note)
            n.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 10.5px;")
            col.addWidget(n)
            row.addLayout(col, 1)
            open_btn = TextButton("Open", variant="toolbar")
            open_btn.setStyleSheet("padding: 4px 9px; font-size: 11.5px;")
            open_btn.clicked.connect(lambda _=False, pth=str(path): self._open_dir(pth))
            row.addWidget(open_btn, 0, Qt.AlignVCenter)
            wrap = QWidget()
            wrap.setStyleSheet("background: transparent;")
            wrap.setLayout(row)
            lay.addWidget(wrap)
            lay.addSpacing(8)
        div = QFrame()
        div.setObjectName("divider")
        div.setFixedHeight(1)
        lay.addWidget(div)
        lay.addSpacing(10)
        about = QLabel(
            f"Auteur {__version__}  ·  Local-first AI film studio  ·  Gemini tool-calling  ·  HyperFrames motion graphics  ·  FFmpeg  ·  Whisper"
        )
        about.setWordWrap(True)
        about.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px;")
        lay.addWidget(about)
        return card

    def _open_dir(self, path: str) -> None:
        p = Path(path)
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if p.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

    # ------------------------------------------------------------------
    # Refresh
    # ------------------------------------------------------------------
    def refresh(self) -> None:
        """Re-read config into every control (called when the page is shown)."""
        if not self._alive:
            return
        cfg = self.config_store.config
        self.glass_toggle.blockSignals(True)
        self.glass_toggle.setChecked(bool(cfg.glass_effects))
        self.glass_toggle.blockSignals(False)
        self.aspect_combo.blockSignals(True)
        idx = self.aspect_combo.findData(cfg.default_aspect or "16:9")
        if idx >= 0:
            self.aspect_combo.setCurrentIndex(idx)
        self.aspect_combo.blockSignals(False)
        self.fps_combo.blockSignals(True)
        idx = self.fps_combo.findData(int(cfg.default_fps or 30))
        if idx >= 0:
            self.fps_combo.setCurrentIndex(idx)
        self.fps_combo.blockSignals(False)
        self.whisper_combo.blockSignals(True)
        idx = self.whisper_combo.findData(cfg.whisper_model or "base")
        if idx >= 0:
            self.whisper_combo.setCurrentIndex(idx)
        self.whisper_combo.blockSignals(False)
        self.iters_spin.blockSignals(True)
        self.iters_spin.setValue(int(cfg.max_agent_iterations or 28))
        self.iters_spin.blockSignals(False)
        self._refresh_provider_ui()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._diag_ran and not self._diag_running:
            QTimer.singleShot(120, self.run_diagnostics)

    def dispose(self) -> None:
        self._alive = False
