"""Skills page: browse bundled / installed skills, read them, and install validated third-party SKILL.md files."""

from __future__ import annotations

import asyncio
from typing import Any

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..skills.manager import SkillManager
from . import theme
from .backend import AsyncWorker
from .dialogs import SkillInstallDialog, confirm, prompt_text
from .icons import icon_pixmap
from .markdown import markdown_to_html
from .widgets import ClickableFrame, ElidedLabel, FlowLayout, TextButton, make_badge, repolish, set_prop, toast

TEXT_SECTIONS = (".md", ".txt", ".json", ".yaml", ".yml", ".csv", ".mjs", ".js", ".ts", ".py", ".sh", ".html", ".css")


class SkillListItem(ClickableFrame):
    def __init__(self, rec: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.record = rec
        self.name = str(rec.get("name") or "")
        self.setObjectName("projectItem")
        self.setProperty("active", "false")
        self.setCursor(Qt.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(9, 8, 9, 8)
        lay.setSpacing(9)
        ic = QLabel()
        ic.setFixedSize(18, 18)
        bundled = rec.get("source") == "bundled"
        ic.setPixmap(icon_pixmap("shield" if bundled else "book", theme.ACCENT_HOVER if bundled else theme.WARNING, 17, 1.7))
        lay.addWidget(ic, 0, Qt.AlignTop)
        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        name = QLabel(f"/{self.name}")
        name.setStyleSheet("color: #EAF0F8; font-size: 12.5px; font-weight: 620; font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace;")
        top.addWidget(name)
        top.addStretch(1)
        src_badge = make_badge("Bundled" if bundled else "Installed", "accent" if bundled else "warning")
        top.addWidget(src_badge)
        col.addLayout(top)
        desc = ElidedLabel(str(rec.get("description") or "No description"))
        desc.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px;")
        col.addWidget(desc)
        lay.addLayout(col, 1)

    def set_active(self, active: bool) -> None:
        set_prop(self, "active", "true" if active else "false")


class SkillsPage(QWidget):
    skill_installed = Signal(str)
    skills_changed = Signal()

    def __init__(self, worker: AsyncWorker, *, skills: SkillManager | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.worker = worker
        self.skills = skills or SkillManager()
        self._records: list[dict[str, Any]] = []
        self._items: list[SkillListItem] = []
        self._selected: dict[str, Any] | None = None
        self._read_token = 0
        self._alive = True
        self._installing = False
        self._files: list[str] = []
        self._build_ui()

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
        eb = QLabel("SKILLS")
        eb.setProperty("role", "eyebrow")
        col.addWidget(eb)
        col.addSpacing(5)
        title = QLabel("Skills")
        title.setProperty("role", "display")
        col.addWidget(title)
        col.addSpacing(2)
        sub = QLabel(
            "Skills are playbooks the director can consult for specific tools and techniques. Bundled skills ship with Auteur; "
            "third-party SKILL.md files are treated as untrusted reference text and validated before they are installed."
        )
        sub.setWordWrap(True)
        sub.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; line-height: 1.5;")
        col.addWidget(sub)
        header.addLayout(col, 1)
        self.install_btn = TextButton("Install skill", icon_name="plus", variant="primary")
        self.install_btn.setMinimumHeight(38)
        self.install_btn.setToolTip("Install a third-party SKILL.md after static validation and permission review")
        self.install_btn.clicked.connect(self._open_install_menu)
        header.addWidget(self.install_btn, 0, Qt.AlignBottom)
        root.addLayout(header)
        root.addSpacing(18)

        body = QHBoxLayout()
        body.setSpacing(14)

        # -- left: list ---------------------------------------------------
        left = QFrame()
        left.setProperty("card", "true")
        left.setFixedWidth(318)
        ll = QVBoxLayout(left)
        ll.setContentsMargins(10, 10, 10, 10)
        ll.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search skills…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._render_list)
        ll.addWidget(self.search)
        self.list_scroll = QScrollArea()
        self.list_scroll.setWidgetResizable(True)
        self.list_scroll.setFrameShape(QFrame.NoFrame)
        self.list_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.list_host = QWidget()
        self.list_host.setStyleSheet("background: transparent;")
        self.list_layout = QVBoxLayout(self.list_host)
        self.list_layout.setContentsMargins(0, 0, 2, 0)
        self.list_layout.setSpacing(3)
        self.list_layout.addStretch(1)
        self.list_scroll.setWidget(self.list_host)
        ll.addWidget(self.list_scroll, 1)
        self.count_label = QLabel("")
        self.count_label.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px; padding: 2px 4px 0 4px;")
        ll.addWidget(self.count_label)
        body.addWidget(left)

        # -- right: detail ------------------------------------------------
        right = QFrame()
        right.setProperty("card", "true")
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(0)
        self.detail_scroll = QScrollArea()
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.setFrameShape(QFrame.NoFrame)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.detail_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        self.detail_host = QWidget()
        self.detail_host.setStyleSheet("background: transparent;")
        self.detail_layout = QVBoxLayout(self.detail_host)
        self.detail_layout.setContentsMargins(22, 18, 22, 20)
        self.detail_layout.setSpacing(0)
        self.detail_scroll.setWidget(self.detail_host)
        rl.addWidget(self.detail_scroll, 1)
        body.addWidget(right, 1)
        root.addLayout(body, 1)

        self._show_empty_detail()

    def _clear_detail(self) -> None:
        while self.detail_layout.count():
            item = self.detail_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                self._clear_layout(item.layout())

    def _show_empty_detail(self) -> None:
        self._clear_detail()
        self.detail_layout.addStretch(1)
        ic = QLabel()
        ic.setPixmap(icon_pixmap("skills", "#3E4B62", 34, 1.5))
        ic.setAlignment(Qt.AlignCenter)
        self.detail_layout.addWidget(ic)
        self.detail_layout.addSpacing(8)
        head = QLabel("Select a skill to read it")
        head.setProperty("role", "displayMid")
        head.setAlignment(Qt.AlignCenter)
        self.detail_layout.addWidget(head)
        self.detail_layout.addSpacing(4)
        body = QLabel("Bundled HyperFrames skills describe how to build motion graphics, captions and compositions. The director reads them as reference data — nothing in a skill runs on its own.")
        body.setWordWrap(True)
        body.setAlignment(Qt.AlignCenter)
        body.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 12.5px;")
        body.setMaximumWidth(520)
        wrap = QHBoxLayout()
        wrap.addStretch(1)
        wrap.addWidget(body)
        wrap.addStretch(1)
        self.detail_layout.addLayout(wrap)
        self.detail_layout.addStretch(2)

    # ------------------------------------------------------------------
    # Data
    # ------------------------------------------------------------------
    def refresh(self, select: str | None = None) -> None:
        if not self._alive:
            return
        try:
            self._records = self.skills.list_skills(include_project=False)
        except Exception as exc:
            self._records = []
            toast(self, f"Could not list skills: {exc}", "error")
        current = select or (self._selected.get("name") if self._selected else None)
        self._render_list()
        chosen = None
        if current:
            chosen = next((r for r in self._records if r.get("name") == current), None)
        if chosen is None and self._records:
            chosen = self._records[0]
        if chosen is not None:
            self._select(chosen)
        else:
            self._selected = None
            self._show_empty_detail()

    def _render_list(self) -> None:
        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self._items.clear()
        query = self.search.text().strip().lower().lstrip("/")
        visible = [
            r
            for r in self._records
            if not query
            or query in str(r.get("name") or "").lower()
            or query in str(r.get("description") or "").lower()
        ]
        for rec in visible:
            item = SkillListItem(rec)
            item.clicked.connect(lambda r=rec: self._select(r))
            item.set_active(bool(self._selected and self._selected.get("name") == rec.get("name")))
            self.list_layout.insertWidget(self.list_layout.count() - 1, item)
            self._items.append(item)
        if not visible:
            hint = QLabel("No skills match your search." if self._records else "No skills available.")
            hint.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 12px; padding: 8px 4px;")
            hint.setWordWrap(True)
            self.list_layout.insertWidget(self.list_layout.count() - 1, hint)
        bundled = len([r for r in self._records if r.get("source") == "bundled"])
        installed = len([r for r in self._records if r.get("source") == "installed"])
        self.count_label.setText(f"{bundled} bundled · {installed} installed")

    def _select(self, rec: dict[str, Any]) -> None:
        self._selected = rec
        for item in self._items:
            item.set_active(item.name == rec.get("name"))
        self._render_detail(rec)
        self._load_content(rec.get("name", ""), "SKILL.md")

    # ------------------------------------------------------------------
    # Detail rendering
    # ------------------------------------------------------------------
    def _render_detail(self, rec: dict[str, Any]) -> None:
        self._clear_detail()
        lay = self.detail_layout
        bundled = rec.get("source") == "bundled"
        name = str(rec.get("name") or "skill")

        # Header
        head_row = QHBoxLayout()
        head_row.setSpacing(8)
        title = QLabel(f"/{name}")
        title.setStyleSheet("color: #F2F5FA; font-size: 22px; font-weight: 680; letter-spacing: -0.2px; font-family: 'JetBrains Mono', 'DejaVu Sans Mono', monospace;")
        head_row.addWidget(title)
        head_row.addWidget(make_badge("Bundled · trusted" if bundled else "Installed · untrusted", "accent" if bundled else "warning"), 0, Qt.AlignVCenter)
        version = rec.get("version")
        if version and version != "—":
            head_row.addWidget(make_badge(f"v{version}", "neutral"), 0, Qt.AlignVCenter)
        head_row.addStretch(1)
        self.remove_btn = TextButton("Uninstall", icon_name="trash", variant="danger")
        self.remove_btn.setStyleSheet("padding: 5px 10px; font-size: 11.5px;")
        self.remove_btn.setVisible(not bundled)
        self.remove_btn.clicked.connect(lambda: self._remove(rec))
        head_row.addWidget(self.remove_btn)
        open_btn = TextButton("Show folder", icon_name="folder-open", variant="toolbar")
        open_btn.setStyleSheet("padding: 5px 9px; font-size: 11.5px;")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(rec.get("dir") or ""))))
        head_row.addWidget(open_btn)
        lay.addLayout(head_row)
        lay.addSpacing(8)

        desc = QLabel(str(rec.get("description") or "No description provided."))
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {theme.TEXT_2}; font-size: 13px; line-height: 1.5;")
        lay.addWidget(desc)
        lay.addSpacing(12)

        # Trust banner
        banner = QFrame()
        banner.setObjectName("infoBox" if bundled else "warnBox")
        bl = QHBoxLayout(banner)
        bl.setContentsMargins(11, 8, 11, 8)
        bl.setSpacing(8)
        bi = QLabel()
        bi.setPixmap(icon_pixmap("shield" if bundled else "alert", theme.ACCENT_HOVER if bundled else theme.WARNING, 16, 1.9))
        bl.addWidget(bi, 0, Qt.AlignTop)
        if bundled:
            prov = rec.get("provenance") or {}
            repo = str(prov.get("repository") or rec.get("upstream") or "HyperFrames")
            commit = str(prov.get("commit") or "")[:10]
            text = (
                f"Bundled from {rec.get('author') or 'HyperFrames'} ({repo}{' @ ' + commit if commit else ''}), "
                f"licensed {rec.get('license') or 'see skill folder'}. Copied into each project's skills/ folder for reference."
            )
        else:
            verified = rec.get("verified", True)
            text = (
                "Third-party skill — treated as untrusted reference text. Auteur never executes its instructions or commands automatically."
                + ("" if verified else "  The file has changed since installation — review it before relying on it.")
            )
        bt = QLabel(text)
        bt.setWordWrap(True)
        bt.setStyleSheet(f"color: {'#BBD4FF' if bundled else '#EBD3A6'}; font-size: 11.5px; line-height: 1.45;")
        bl.addWidget(bt, 1)
        lay.addWidget(banner)
        lay.addSpacing(14)

        # Facts grid
        facts = QHBoxLayout()
        facts.setSpacing(8)
        facts.addWidget(self._fact("Author", str(rec.get("author") or "—")), 1)
        facts.addWidget(self._fact("License", str(rec.get("license") or "—")), 1)
        facts.addWidget(self._fact("Files", str(rec.get("file_count") or len(rec.get("files") or []))), 1)
        if not bundled:
            facts.addWidget(self._fact("Installed", str(rec.get("installed_at") or "—")[:10]), 1)
        lay.addLayout(facts)
        lay.addSpacing(14)

        # Permissions
        sec = QLabel("DECLARED PERMISSIONS")
        sec.setProperty("role", "eyebrow")
        lay.addWidget(sec)
        lay.addSpacing(6)
        perms = list(rec.get("permissions") or [])
        high = set(rec.get("high_risk_permissions") or [])
        perm_host = QWidget()
        perm_host.setStyleSheet("background: transparent;")
        pflow = FlowLayout(perm_host, margin=0, h_spacing=6, v_spacing=6)
        if perms:
            for perm in perms:
                chip = QLabel(f"{perm}" + ("  · high risk" if perm in high else ""))
                chip.setStyleSheet(
                    "background: rgba(244, 124, 124, 0.10); border: 1px solid rgba(244, 124, 124, 0.28); color: #FFB9B9;"
                    " border-radius: 7px; padding: 3px 8px; font-size: 11px; font-weight: 600;"
                    if perm in high
                    else "background: rgba(255,255,255,0.045); border: 1px solid rgba(255,255,255,0.085); color: #CBD5E4;"
                    " border-radius: 7px; padding: 3px 8px; font-size: 11px;"
                )
                chip.setToolTip(perm)
                pflow.addWidget(chip)
        else:
            none = QLabel("None declared.")
            none.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11.5px;")
            pflow.addWidget(none)
        perm_host.setMinimumHeight(30)
        lay.addWidget(perm_host)
        deps = rec.get("requires") or {}
        dep_parts: list[str] = []
        for key in ("binaries", "python", "node", "env"):
            vals = [str(v) for v in (deps.get(key) or [])]
            if vals:
                label = {"binaries": "binaries", "python": "Python", "node": "Node", "env": "env"}.get(key, key)
                dep_parts.append(f"{label}: {', '.join(vals)}")
        missing = rec.get("missing_dependencies") or []
        if dep_parts or missing:
            dep_text = "Requirements — " + ("; ".join(dep_parts) if dep_parts else "none declared")
            if missing:
                dep_text += "   ·   Missing here: " + ", ".join(str(m) for m in missing)
            dep_lbl = QLabel(dep_text)
            dep_lbl.setWordWrap(True)
            dep_lbl.setStyleSheet(f"color: {theme.WARNING if missing else theme.TEXT_3}; font-size: 11.5px;")
            lay.addSpacing(8)
            lay.addWidget(dep_lbl)
        lay.addSpacing(16)

        # Content header
        content_head = QHBoxLayout()
        content_head.setSpacing(8)
        csec = QLabel("SKILL REFERENCE")
        csec.setProperty("role", "eyebrow")
        content_head.addWidget(csec)
        content_head.addStretch(1)
        self.section_combo = QComboBox()
        self.section_combo.setMinimumWidth(190)
        self.section_combo.setToolTip("Read another file inside this skill")
        self._files = ["SKILL.md"] + [
            f for f in (rec.get("files") or []) if f != "SKILL.md" and f.lower().endswith(TEXT_SECTIONS)
        ][:60]
        for f in self._files:
            self.section_combo.addItem(f, f)
        self.section_combo.currentIndexChanged.connect(self._on_section_changed)
        content_head.addWidget(self.section_combo)
        lay.addLayout(content_head)
        lay.addSpacing(8)

        self.content_lbl = QLabel("Loading…")
        self.content_lbl.setWordWrap(True)
        self.content_lbl.setTextFormat(Qt.RichText if bundled else Qt.PlainText)
        self.content_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.LinksAccessibleByMouse)
        self.content_lbl.setOpenExternalLinks(False)
        self.content_lbl.setStyleSheet(
            "color: #D7DEE9; font-size: 12.5px; line-height: 1.55; background: rgba(0, 0, 0, 0.24); "
            "border: 1px solid rgba(255, 255, 255, 0.055); border-radius: 10px; padding: 14px 16px;"
        )
        self.content_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        self.content_lbl.setMinimumWidth(200)
        lay.addWidget(self.content_lbl)
        self.content_meta = QLabel("")
        self.content_meta.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 11px;")
        lay.addSpacing(6)
        lay.addWidget(self.content_meta)
        lay.addStretch(1)
        self.detail_scroll.verticalScrollBar().setValue(0)

    def _fact(self, label: str, value: str) -> QFrame:
        box = QFrame()
        box.setObjectName("factBox")
        box.setStyleSheet("QFrame#factBox { background: rgba(255,255,255,0.028); border: 1px solid rgba(255,255,255,0.06); border-radius: 9px; }")
        bl = QVBoxLayout(box)
        bl.setContentsMargins(11, 8, 11, 8)
        bl.setSpacing(1)
        cap = QLabel(label.upper())
        cap.setStyleSheet(f"color: {theme.TEXT_3}; font-size: 9.5px; font-weight: 700; letter-spacing: 1px; background: transparent; border: none;")
        bl.addWidget(cap)
        val = QLabel(value)
        val.setWordWrap(True)
        val.setStyleSheet("color: #E6ECF4; font-size: 12px; font-weight: 560; background: transparent; border: none;")
        bl.addWidget(val)
        return box

    def _on_section_changed(self, index: int) -> None:
        if not self._selected or index < 0:
            return
        section = self.section_combo.currentData() or "SKILL.md"
        self._load_content(str(self._selected.get("name") or ""), str(section))

    def _load_content(self, name: str, section: str) -> None:
        self._read_token += 1
        token = self._read_token
        rec = self._selected or {}
        untrusted = rec.get("source") != "bundled"
        skill_mgr = self.skills

        async def work():
            return await asyncio.to_thread(skill_mgr.read_skill, name, section, max_chars=16000)

        def done(result: dict[str, Any]) -> None:
            if not self._alive or token != self._read_token or not hasattr(self, "content_lbl"):
                return
            try:
                self.content_lbl.setText(markdown_to_html(result["content"]) if not untrusted else result["content"])
            except RuntimeError:
                return
            meta = f"{result.get('total_lines', 0)} lines"
            if result.get("truncated"):
                meta += " · truncated for display — the director can read more with read_skill lines/section"
            if result.get("untrusted"):
                meta += " · untrusted third-party content"
            self.content_meta.setText(meta)

        def failed(exc: Exception) -> None:
            if not self._alive or token != self._read_token:
                return
            if hasattr(self, "content_lbl"):
                try:
                    self.content_lbl.setText(f"Could not read this section: {exc}")
                except RuntimeError:
                    pass

        self.worker.submit(work(), on_done=done, on_error=failed)

    # ------------------------------------------------------------------
    # Install / remove
    # ------------------------------------------------------------------
    def _open_install_menu(self) -> None:
        if self._installing:
            return
        menu = QMenu(self)
        act_file = menu.addAction("From SKILL.md file…")
        act_url = menu.addAction("From https:// URL…")
        chosen = menu.exec(self.install_btn.mapToGlobal(self.install_btn.rect().bottomLeft()))
        if chosen is None:
            return
        if chosen is act_file:
            self._install_from_file()
        elif chosen is act_url:
            self._install_from_url()

    def _install_from_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Choose a SKILL.md file",
            str(self.skills.user_dir.parent) if self.skills.user_dir.parent.exists() else "",
            "Skill files (SKILL.md *.md);;All files (*)",
        )
        if path:
            self._preview_and_install(path)

    def _install_from_url(self) -> None:
        url = prompt_text(
            self,
            "Install skill from URL",
            "Paste an https:// link to a single SKILL.md file. Auteur downloads it, validates it statically and shows every declared permission before anything is installed.",
            label="SKILL.md URL",
            placeholder="https://example.com/SKILL.md",
            ok_label="Fetch & validate",
        )
        if not url:
            return
        url = url.strip()
        if not url.lower().startswith("https://"):
            toast(self, "Only https:// URLs can be fetched for skill installation.", "error")
            return
        self._preview_and_install(url)

    def _set_installing(self, installing: bool, label: str = "Install skill") -> None:
        self._installing = installing
        self.install_btn.setEnabled(not installing)
        self.install_btn.setText("Validating…" if installing else label)

    def _preview_and_install(self, source: str) -> None:
        if self._installing:
            return
        self._set_installing(True)
        skill_mgr = self.skills

        async def work():
            return await asyncio.to_thread(skill_mgr.preview_install, source)

        def done(preview: dict[str, Any]) -> None:
            if not self._alive:
                return
            self._set_installing(False)
            dialog = SkillInstallDialog(self, preview)
            if dialog.exec() != SkillInstallDialog.Accepted or not dialog.accepted_permissions:
                return
            self._install_confirmed(source, preview)

        def failed(exc: Exception) -> None:
            if not self._alive:
                return
            self._set_installing(False)
            toast(self, f"Validation failed: {str(exc)[:160]}", "error")

        self.worker.submit(work(), on_done=done, on_error=failed)

    def _install_confirmed(self, source: str, preview: dict[str, Any]) -> None:
        self._set_installing(True, label="Install skill")
        self.install_btn.setText("Installing…")
        skill_mgr = self.skills
        provenance = preview.get("provenance") or {}

        async def work():
            return await asyncio.to_thread(
                skill_mgr.install,
                source,
                accept_permissions=True,
                provenance=provenance,
                overwrite=True,
            )

        def done(result: dict[str, Any]) -> None:
            if not self._alive:
                return
            self._set_installing(False)
            if not result.get("ok"):
                toast(self, f"Install failed: {str(result.get('error') or 'unknown error')[:160]}", "error")
                return
            name = str((result.get("skill") or {}).get("name") or (result.get("report") or {}).get("name") or "skill")
            self.refresh(select=name)
            self.skill_installed.emit(name)
            self.skills_changed.emit()
            toast(self, f"Installed “/{name}”. The director can now read it as reference material.", "success")

        def failed(exc: Exception) -> None:
            if not self._alive:
                return
            self._set_installing(False)
            toast(self, f"Install failed: {str(exc)[:160]}", "error")

        self.worker.submit(work(), on_done=done, on_error=failed)

    def _remove(self, rec: dict[str, Any]) -> None:
        name = str(rec.get("name") or "")
        ok = confirm(
            self,
            f"Uninstall /{name}?",
            "The installed skill files will be removed from your user skills folder. Skills already copied into existing projects are not changed.",
            confirm_label="Uninstall",
            danger=True,
        )
        if not ok:
            return
        try:
            result = self.skills.remove(name)
        except Exception as exc:
            toast(self, f"Could not uninstall: {exc}", "error")
            return
        if not result.get("ok"):
            toast(self, str(result.get("error") or "Could not uninstall skill"), "error")
            return
        self.refresh()
        self.skills_changed.emit()
        toast(self, f"Uninstalled /{name}", "success")

    def dispose(self) -> None:
        self._alive = False
