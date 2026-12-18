"""Design tokens, typography and the global Qt stylesheet for Auteur.

Visual direction: deep black/graphite surfaces, frosted glass panels with a
pre-blurred backdrop, restrained blue accent (#4C8DFF), editorial serif display
type paired with Inter for UI text, and restrained corner radii.
"""

from __future__ import annotations

from pathlib import Path

from ..config import bundled_fonts_dir

# ---------------------------------------------------------------------------
# Palette
# ---------------------------------------------------------------------------

BG = "#06070A"
BG_2 = "#0B0E14"
TEXT = "#F2F5FA"
TEXT_2 = "#A3ACBB"
TEXT_3 = "#6E7789"
ACCENT = "#4C8DFF"
ACCENT_HOVER = "#6EA5FF"
ACCENT_PRESSED = "#3A77E8"
ACCENT_SOFT = "rgba(76, 141, 255, 0.14)"
SUCCESS = "#3FD09A"
WARNING = "#E9B65B"
DANGER = "#F47C7C"
BORDER = "rgba(255, 255, 255, 0.085)"
BORDER_STRONG = "rgba(255, 255, 255, 0.16)"
SURFACE = "rgba(20, 23, 31, 0.62)"
SURFACE_SOLID = "#14171F"
SURFACE_2 = "rgba(255, 255, 255, 0.045)"
SURFACE_2_SOLID = "#1B1F29"
SURFACE_3 = "rgba(255, 255, 255, 0.075)"
SURFACE_3_SOLID = "#232836"

UI_FONT_FAMILY = "Inter"
DISPLAY_FONT_FAMILY = "Instrument Serif"

_fonts_loaded = False


def load_fonts() -> dict[str, str]:
    """Register the bundled fonts (once) and return the resolved family names."""
    global _fonts_loaded
    families = {"ui": "Inter", "display": "Instrument Serif"}
    if _fonts_loaded:
        return families
    try:
        from PySide6.QtGui import QFontDatabase

        fonts_dir = bundled_fonts_dir()
        resolved: dict[str, str] = {}
        for key, filename in (
            ("ui", "InterVariable.ttf"),
            ("display", "InstrumentSerif-Regular.ttf"),
            ("display_italic", "InstrumentSerif-Italic.ttf"),
        ):
            path = Path(fonts_dir) / filename
            if path.exists():
                fid = QFontDatabase.addApplicationFont(str(path))
                if fid >= 0:
                    fams = QFontDatabase.applicationFontFamilies(fid)
                    if fams:
                        resolved[key] = fams[0]
        families["ui"] = resolved.get("ui", "Inter")
        families["display"] = resolved.get("display", "Instrument Serif")
        _fonts_loaded = True
    except Exception:  # pragma: no cover - fall back to system fonts
        pass
    return families


def build_stylesheet(glass: bool = True, families: dict[str, str] | None = None) -> str:
    """Return the application-wide QSS. Re-apply when glass effects are toggled."""
    families = families or load_fonts()
    ui = f'"{families["ui"]}", "Segoe UI", "Cantarell", "Noto Sans", sans-serif'
    display = f'"{families["display"]}", Georgia, "Times New Roman", serif'

    return f"""
* {{
    font-family: {ui};
    font-size: 13px;
    color: {TEXT};
    outline: none;
}}
QMainWindow {{
    background: transparent;
}}
QDialog {{
    background: #0B0E15;
}}
QMessageBox {{
    background: #0E1219;
}}
QWidget#rootSurface {{
    background: transparent;
}}
QToolTip {{
    background: #1B1F29;
    color: {TEXT};
    border: 1px solid {BORDER_STRONG};
    border-radius: 6px;
    padding: 5px 8px;
    font-size: 12px;
}}

/* ---------- Typography helpers ---------- */
QLabel[role="display"] {{
    font-family: {display};
    font-size: 30px;
    font-weight: 400;
    color: {TEXT};
}}
QLabel[role="displayBig"] {{
    font-family: {display};
    font-size: 46px;
    font-weight: 400;
    color: {TEXT};
}}
QLabel[role="displayMid"] {{
    font-family: {display};
    font-size: 24px;
    font-weight: 400;
    color: {TEXT};
}}
QLabel[role="body"] {{
    font-size: 13px;
    color: {TEXT_2};
}}
QLabel[role="bodyStrong"] {{
    font-size: 13px;
    font-weight: 600;
    color: {TEXT};
}}
QLabel[role="tiny"] {{
    font-size: 11px;
    color: {TEXT_3};
}}
QFrame#avatar {{
    background: rgba(76, 141, 255, 0.20);
    border: 1px solid rgba(76, 141, 255, 0.42);
    border-radius: 13px;
}}
QLabel#avatarLetter {{
    font-family: {display};
    font-size: 15px;
    color: #DCE8FF;
}}
QFrame#videoShell {{
    background: #030406;
    border: 1px solid rgba(255, 255, 255, 0.07);
    border-radius: 12px;
}}
QFrame#posterCard {{
    background: rgba(255, 255, 255, 0.03);
    border: 1px solid rgba(255, 255, 255, 0.07);
    border-radius: 10px;
}}
QFrame#qaBox {{
    background: rgba(255, 255, 255, 0.035);
    border: 1px solid {BORDER};
    border-radius: 10px;
}}
QFrame#qaBox[state="ok"] {{
    background: rgba(63, 208, 154, 0.07);
    border: 1px solid rgba(63, 208, 154, 0.26);
}}
QFrame#qaBox[state="fail"] {{
    background: rgba(244, 124, 124, 0.08);
    border: 1px solid rgba(244, 124, 124, 0.30);
}}
QFrame#warnBox {{
    background: rgba(233, 182, 91, 0.08);
    border: 1px solid rgba(233, 182, 91, 0.28);
    border-radius: 10px;
}}
QFrame#infoBox {{
    background: rgba(76, 141, 255, 0.08);
    border: 1px solid rgba(76, 141, 255, 0.26);
    border-radius: 10px;
}}
QFrame#errorBox {{
    background: rgba(244, 124, 124, 0.08);
    border: 1px solid rgba(244, 124, 124, 0.30);
    border-radius: 10px;
}}
QFrame#okBox {{
    background: rgba(63, 208, 154, 0.08);
    border: 1px solid rgba(63, 208, 154, 0.28);
    border-radius: 10px;
}}
QLabel[role="h1"] {{
    font-size: 19px;
    font-weight: 650;
    color: {TEXT};
    letter-spacing: -0.2px;
}}
QLabel[role="h2"] {{
    font-size: 15px;
    font-weight: 620;
    color: {TEXT};
    letter-spacing: -0.1px;
}}
QLabel[role="h3"] {{
    font-size: 13px;
    font-weight: 600;
    color: {TEXT};
}}
QLabel[role="panelTitle"] {{
    font-size: 11px;
    font-weight: 650;
    color: {TEXT_2};
    letter-spacing: 1.1px;
}}
QLabel[role="muted"] {{
    color: {TEXT_2};
    font-size: 12px;
}}
QLabel[role="dim"] {{
    color: {TEXT_3};
    font-size: 12px;
}}
QLabel[role="eyebrow"] {{
    color: {TEXT_3};
    font-size: 10px;
    font-weight: 650;
    letter-spacing: 1.4px;
}}
QLabel[role="brand"] {{
    font-family: {display};
    font-size: 27px;
    color: {TEXT};
}}
QLabel[role="brandSub"] {{
    color: {TEXT_3};
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 1.8px;
}}
QLabel[role="mono"], QLabel[role="code"] {{
    font-family: "JetBrains Mono", "DejaVu Sans Mono", "Cascadia Mono", monospace;
    font-size: 11.5px;
    color: #C7D0DE;
}}
QLabel[role="fieldLabel"] {{
    color: {TEXT_2};
    font-size: 12px;
    font-weight: 550;
}}
QLabel[role="danger"] {{ color: {DANGER}; }}
QLabel[role="success"] {{ color: {SUCCESS}; }}
QLabel[role="warning"] {{ color: {WARNING}; }}
QLabel[role="accent"] {{ color: {ACCENT_HOVER}; }}

/* ---------- Sidebar ---------- */
QFrame#sidebar {{
    background: rgba(10, 12, 17, {0.72 if glass else 1.0});
    border-right: 1px solid {BORDER};
}}
QPushButton[nav="true"] {{
    text-align: left;
    padding: 9px 12px;
    border: 1px solid transparent;
    border-radius: 9px;
    background: transparent;
    color: {TEXT_2};
    font-size: 13px;
    font-weight: 550;
}}
QPushButton[nav="true"]:hover {{
    background: {SURFACE_2};
    color: {TEXT};
}}
QPushButton[nav="true"][active="true"] {{
    background: {ACCENT_SOFT};
    border: 1px solid rgba(76, 141, 255, 0.26);
    color: {TEXT};
}}
QPushButton[nav="true"][rail="true"] {{
    padding: 9px 0px;
    qproperty-iconSize: 20px;
}}

/* ---------- Buttons ---------- */
QPushButton {{
    background: {SURFACE_2};
    border: 1px solid {BORDER};
    border-radius: 9px;
    padding: 7px 14px;
    color: {TEXT};
    font-weight: 550;
    font-size: 12.5px;
}}
QPushButton:hover {{
    background: {SURFACE_3};
    border-color: {BORDER_STRONG};
}}
QPushButton:pressed {{
    background: rgba(255, 255, 255, 0.04);
}}
QPushButton:disabled {{
    color: {TEXT_3};
    background: rgba(255, 255, 255, 0.025);
    border-color: rgba(255, 255, 255, 0.05);
}}
QPushButton[variant="primary"] {{
    background: {ACCENT};
    border: 1px solid rgba(255, 255, 255, 0.14);
    color: #FFFFFF;
    font-weight: 650;
}}
QPushButton[variant="primary"]:hover {{
    background: {ACCENT_HOVER};
}}
QPushButton[variant="primary"]:pressed {{
    background: {ACCENT_PRESSED};
}}
QPushButton[variant="primary"]:disabled {{
    background: rgba(76, 141, 255, 0.25);
    border-color: transparent;
    color: rgba(255, 255, 255, 0.45);
}}
QPushButton[variant="ghost"] {{
    background: transparent;
    border: 1px solid transparent;
    color: {TEXT_2};
}}
QPushButton[variant="ghost"]:hover {{
    background: {SURFACE_2};
    color: {TEXT};
}}
QPushButton[variant="danger"] {{
    background: rgba(244, 124, 124, 0.10);
    border: 1px solid rgba(244, 124, 124, 0.28);
    color: #FFB1B1;
}}
QPushButton[variant="danger"]:hover {{
    background: rgba(244, 124, 124, 0.18);
}}
QPushButton[variant="toolbar"] {{
    background: transparent;
    border: 1px solid transparent;
    color: {TEXT_2};
    padding: 6px 10px;
    font-size: 12px;
    font-weight: 550;
}}
QPushButton[variant="toolbar"]:hover {{
    background: {SURFACE_2};
    color: {TEXT};
}}
QPushButton[variant="toolbar"]:checked {{
    background: {SURFACE_3};
    color: {TEXT};
}}
QPushButton[variant="chip"] {{
    background: {SURFACE_2};
    border: 1px solid {BORDER};
    border-radius: 15px;
    padding: 6px 12px;
    font-size: 12px;
    font-weight: 500;
    color: {TEXT_2};
}}
QPushButton[variant="chip"]:hover {{
    border-color: rgba(76, 141, 255, 0.42);
    color: {TEXT};
    background: rgba(76, 141, 255, 0.10);
}}
QPushButton[variant="link"] {{
    background: transparent;
    border: none;
    color: {ACCENT_HOVER};
    padding: 2px 0px;
    font-weight: 550;
    text-align: left;
}}
QPushButton[variant="link"]:hover {{
    color: #9DC1FF;
}}

/* ---------- Inputs ---------- */
QLineEdit, QPlainTextEdit, QTextEdit, QSpinBox, QDoubleSpinBox {{
    background: rgba(9, 11, 16, {0.62 if glass else 1.0});
    border: 1px solid {BORDER};
    border-radius: 9px;
    padding: 8px 11px;
    selection-background-color: rgba(76, 141, 255, 0.45);
    selection-color: #FFFFFF;
    color: {TEXT};
    font-size: 13px;
}}
QLineEdit:hover, QPlainTextEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover {{
    border-color: {BORDER_STRONG};
}}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {{
    border-color: rgba(76, 141, 255, 0.65);
    background: rgba(10, 13, 19, {0.82 if glass else 1.0});
}}
QLineEdit:disabled, QPlainTextEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{
    color: {TEXT_3};
    background: rgba(255, 255, 255, 0.025);
}}
QLineEdit[invalid="true"] {{
    border-color: rgba(244, 124, 124, 0.7);
}}
QComboBox {{
    background: rgba(9, 11, 16, {0.62 if glass else 1.0});
    border: 1px solid {BORDER};
    border-radius: 9px;
    padding: 7px 28px 7px 11px;
    min-height: 20px;
    color: {TEXT};
}}
QComboBox:hover {{
    border-color: {BORDER_STRONG};
}}
QComboBox:focus {{
    border-color: rgba(76, 141, 255, 0.65);
}}
QComboBox::drop-down {{
    border: none;
    width: 26px;
}}
QComboBox QAbstractItemView {{
    background: #171B24;
    border: 1px solid {BORDER_STRONG};
    border-radius: 8px;
    padding: 4px;
    selection-background-color: rgba(76, 141, 255, 0.22);
    selection-color: {TEXT};
    outline: none;
}}
QCheckBox {{
    color: {TEXT};
    spacing: 8px;
    font-size: 12.5px;
}}
QCheckBox::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid {BORDER_STRONG};
    background: rgba(9, 11, 16, 0.7);
}}
QCheckBox::indicator:hover {{
    border-color: rgba(76, 141, 255, 0.65);
}}
QCheckBox::indicator:checked {{
    background: {ACCENT};
    border-color: {ACCENT};
    image: none;
}}
QRadioButton {{
    color: {TEXT};
    spacing: 8px;
    font-size: 13px;
}}
QRadioButton::indicator {{
    width: 16px;
    height: 16px;
    border-radius: 8px;
    border: 1px solid {BORDER_STRONG};
    background: rgba(9, 11, 16, 0.7);
}}
QRadioButton::indicator:hover {{
    border-color: rgba(76, 141, 255, 0.65);
}}
QRadioButton::indicator:checked {{
    border: 5px solid {ACCENT};
    background: #FFFFFF;
}}

/* ---------- Scroll areas ---------- */
QScrollArea {{
    background: transparent;
    border: none;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 4px 1px 4px 0px;
}}
QScrollBar::handle:vertical {{
    background: rgba(255, 255, 255, 0.13);
    border-radius: 3px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: rgba(255, 255, 255, 0.24);
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical, QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    background: transparent;
    height: 0px;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 0px 4px 1px 4px;
}}
QScrollBar::handle:horizontal {{
    background: rgba(255, 255, 255, 0.13);
    border-radius: 3px;
    min-width: 28px;
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal, QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    background: transparent;
    width: 0px;
}}

/* ---------- Splitters ---------- */
QSplitter::handle {{
    background: transparent;
}}
QSplitter::handle:horizontal {{
    width: 6px;
}}
QSplitter::handle:vertical {{
    height: 6px;
}}
QSplitter::handle:hover {{
    background: rgba(76, 141, 255, 0.22);
    border-radius: 3px;
}}

/* ---------- Lists & trees ---------- */
QListWidget, QTreeWidget {{
    background: transparent;
    border: none;
    outline: none;
    color: {TEXT};
}}
QListWidget::item {{
    padding: 8px 10px;
    border-radius: 8px;
    color: {TEXT_2};
}}
QListWidget::item:hover {{
    background: {SURFACE_2};
    color: {TEXT};
}}
QListWidget::item:selected {{
    background: {ACCENT_SOFT};
    color: {TEXT};
}}
QTreeWidget::item {{
    padding: 4px 2px;
    border-radius: 6px;
    color: {TEXT_2};
}}
QTreeWidget::item:hover {{
    background: {SURFACE_2};
    color: {TEXT};
}}
QTreeWidget::item:selected {{
    background: {ACCENT_SOFT};
    color: {TEXT};
}}
QTreeWidget::branch {{
    background: transparent;
}}
QHeaderView::section {{
    background: transparent;
    border: none;
    color: {TEXT_3};
    font-size: 11px;
    font-weight: 600;
    padding: 4px;
}}

/* ---------- Segmented controls ---------- */
QFrame#segmented {{
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid {BORDER};
    border-radius: 10px;
}}
QPushButton[variant="segment"] {{
    background: transparent;
    border: none;
    border-radius: 7px;
    padding: 5px 12px;
    color: {TEXT_2};
    font-size: 12px;
    font-weight: 600;
}}
QPushButton[variant="segment"]:hover {{
    color: {TEXT};
    background: rgba(255, 255, 255, 0.04);
}}
QPushButton[variant="segment"]:checked {{
    background: rgba(255, 255, 255, 0.10);
    color: {TEXT};
}}

/* ---------- Sliders ---------- */
QSlider::groove:horizontal {{
    height: 4px;
    background: rgba(255, 255, 255, 0.13);
    border-radius: 2px;
}}
QSlider::sub-page:horizontal {{
    background: {ACCENT};
    border-radius: 2px;
}}
QSlider::add-page:horizontal {{
    background: rgba(255, 255, 255, 0.13);
    border-radius: 2px;
}}
QSlider::handle:horizontal {{
    width: 12px;
    height: 12px;
    margin: -5px 0px;
    border-radius: 6px;
    background: #FFFFFF;
    border: 1px solid rgba(0, 0, 0, 0.25);
}}
QSlider::handle:horizontal:hover {{
    background: #EAF2FF;
}}
QSlider::sub-page:horizontal:disabled {{
    background: rgba(255, 255, 255, 0.22);
}}
QSlider::groove:horizontal:disabled {{
    background: rgba(255, 255, 255, 0.07);
}}

/* ---------- Progress ---------- */
QProgressBar {{
    background: rgba(255, 255, 255, 0.07);
    border: none;
    border-radius: 3px;
    height: 6px;
    text-align: center;
    color: transparent;
}}
QProgressBar::chunk {{
    background: {ACCENT};
    border-radius: 3px;
}}

/* ---------- Share / semantic bits ---------- */
QFrame#divider {{
    background: {BORDER};
    max-height: 1px;
    min-height: 1px;
    border: none;
}}
QFrame#vDivider {{
    background: {BORDER};
    max-width: 1px;
    min-width: 1px;
    border: none;
}}
QFrame[pill="true"] {{
    background: {SURFACE_2};
    border: 1px solid {BORDER};
    border-radius: 13px;
}}
QLabel[pillText="true"] {{
    color: {TEXT_2};
    font-size: 11px;
    font-weight: 600;
}}
QFrame[bubble="user"] {{
    background: rgba(76, 141, 255, 0.16);
    border: 1px solid rgba(76, 141, 255, 0.28);
    border-radius: 14px;
}}
QFrame[bubble="assistant"] {{
    background: rgba(255, 255, 255, 0.04);
    border: 1px solid {BORDER};
    border-radius: 14px;
}}
QFrame[bubble="note"] {{
    background: rgba(233, 182, 91, 0.08);
    border: 1px solid rgba(233, 182, 91, 0.24);
    border-radius: 10px;
}}
QFrame[bubble="error"] {{
    background: rgba(244, 124, 124, 0.09);
    border: 1px solid rgba(244, 124, 124, 0.28);
    border-radius: 10px;
}}
QFrame[card="true"] {{
    background: rgba(255, 255, 255, 0.035);
    border: 1px solid {BORDER};
    border-radius: 12px;
}}
QFrame[card="true"]:hover {{
    border-color: rgba(255, 255, 255, 0.15);
}}
QLabel[badge="accent"] {{
    background: {ACCENT_SOFT};
    color: #A9C8FF;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 650;
}}
QLabel[badge="neutral"] {{
    background: {SURFACE_2};
    color: {TEXT_2};
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 600;
}}
QLabel[badge="success"] {{
    background: rgba(63, 208, 154, 0.13);
    color: #7BE3BC;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 650;
}}
QLabel[badge="warning"] {{
    background: rgba(233, 182, 91, 0.13);
    color: #F0CB8C;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 650;
}}
QLabel[badge="danger"] {{
    background: rgba(244, 124, 124, 0.13);
    color: #FFABAB;
    border-radius: 9px;
    padding: 2px 8px;
    font-size: 10.5px;
    font-weight: 650;
}}
QFrame#toast {{
    background: #1C212C;
    border: 1px solid {BORDER_STRONG};
    border-radius: 11px;
}}
QFrame#wizardHeader {{
    background: rgba(255, 255, 255, 0.025);
    border-bottom: 1px solid {BORDER};
}}
QFrame#wizardRail {{
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #0E121B, stop:0.55 #0B0E15, stop:1 #090B11);
    border-right: 1px solid {BORDER};
}}
QFrame#wizardFooter {{
    background: rgba(255, 255, 255, 0.022);
    border-top: 1px solid {BORDER};
}}
QFrame#projectItem {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 9px;
}}
QFrame#projectItem:hover {{
    background: rgba(255, 255, 255, 0.045);
}}
QFrame#projectItem[active="true"] {{
    background: rgba(76, 141, 255, 0.13);
    border: 1px solid rgba(76, 141, 255, 0.26);
}}
QFrame#providerCard {{
    background: rgba(255, 255, 255, 0.035);
    border: 1px solid {BORDER};
    border-radius: 10px;
}}
QFrame#providerCard:hover {{
    border-color: {BORDER_STRONG};
    background: rgba(255, 255, 255, 0.055);
}}
QFrame#fileInfoBar {{
    background: rgba(255, 255, 255, 0.035);
    border: 1px solid {BORDER};
    border-radius: 10px;
}}
QFrame#diagRow {{
    background: rgba(255, 255, 255, 0.028);
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 10px;
}}
QFrame#dropZone {{
    background: rgba(255, 255, 255, 0.028);
    border: 1px dashed rgba(255, 255, 255, 0.20);
    border-radius: 12px;
}}
QFrame#dropZone[drag="true"] {{
    background: rgba(76, 141, 255, 0.09);
    border: 1px dashed rgba(76, 141, 255, 0.85);
}}
QFrame#stepDot {{
    background: rgba(255, 255, 255, 0.08);
    border-radius: 4px;
}}
QFrame#stepDot[done="true"] {{
    background: rgba(76, 141, 255, 0.55);
}}
QFrame#stepDot[current="true"] {{
    background: {ACCENT};
}}
QFrame#choiceCard {{
    background: rgba(255, 255, 255, 0.035);
    border: 1px solid {BORDER};
    border-radius: 13px;
}}
QFrame#choiceCard:hover {{
    border-color: {BORDER_STRONG};
    background: rgba(255, 255, 255, 0.05);
}}
QFrame#choiceCard[selected="true"] {{
    border: 1px solid rgba(76, 141, 255, 0.72);
    background: rgba(76, 141, 255, 0.10);
}}

/* ---------- Menus ---------- */
QMenu {{
    background: #171B24;
    border: 1px solid {BORDER_STRONG};
    border-radius: 9px;
    padding: 5px;
}}
QMenu::item {{
    padding: 6px 18px 6px 10px;
    border-radius: 6px;
    color: {TEXT};
}}
QMenu::item:selected {{
    background: rgba(76, 141, 255, 0.20);
}}
QMenu::separator {{
    height: 1px;
    background: {BORDER};
    margin: 4px 6px;
}}
"""
