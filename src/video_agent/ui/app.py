"""Qt application entry point for ``auteur ui``."""

from __future__ import annotations

import logging
import sys
from typing import Sequence

from ..logging_setup import setup_logging

log = logging.getLogger(__name__)


def run_app(argv: Sequence[str] | None = None) -> int:
    """Create the QApplication, show the main window and enter the Qt loop."""
    setup_logging()
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont, QIcon
    from PySide6.QtWidgets import QApplication

    from .. import APP_NAME, __version__
    from ..config import get_paths
    from . import theme
    from .icons import make_icon
    from .main_window import MainWindow

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance()
    if app is None:
        app = QApplication(list(argv) if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName("Auteur")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName("auteur")
    try:
        app.setStyle("Fusion")
    except Exception:
        pass

    families = theme.load_fonts()
    font = QFont(families.get("ui") or "Inter")
    font.setPixelSize(13)
    app.setFont(font)
    try:
        app.setWindowIcon(QIcon(make_icon("film", theme.ACCENT_HOVER, 64, 1.9).pixmap(64, 64)))
    except Exception:
        pass

    # Make sure app directories exist before the window writes logs/config.
    get_paths()

    window = MainWindow()
    app.setStyleSheet(theme.build_stylesheet(window.glass_enabled, families))
    window.show()
    log.info("Auteur UI started (glass=%s)", window.glass_enabled)
    code = app.exec()
    log.info("Auteur UI exited with code %s", code)
    return int(code)


def main(argv: Sequence[str] | None = None) -> int:
    return run_app(argv)
