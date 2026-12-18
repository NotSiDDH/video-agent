"""Application and per-project logging."""

from __future__ import annotations

import logging
import logging.handlers
from pathlib import Path

from .config import AppPaths, get_paths

_CONFIGURED = False


def setup_logging(paths: AppPaths | None = None, level: str = "INFO") -> None:
    global _CONFIGURED
    paths = paths or get_paths()
    root = logging.getLogger("video_agent")
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    if _CONFIGURED:
        return
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.handlers.RotatingFileHandler(
        paths.app_log, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.setLevel(logging.WARNING)
    root.addHandler(console)
    root.propagate = False
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"video_agent.{name}")


class ProjectLog:
    """Append structured lines to ``<project>/logs/agent.log``."""

    def __init__(self, project_dir: Path, name: str = "agent") -> None:
        self.log_path = Path(project_dir) / "logs" / f"{name}.log"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def write(self, message: str) -> None:
        try:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(message.rstrip("\n") + "\n")
        except OSError:  # pragma: no cover
            pass
