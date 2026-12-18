"""PySide6 Liquid Glass user interface for Auteur."""

from __future__ import annotations

__all__ = ["run_app"]


def run_app(argv=None) -> int:
    from .app import run_app as _run

    return _run(argv)
