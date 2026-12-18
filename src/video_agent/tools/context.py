"""Execution context handed to every agent tool."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ..cancellation import CancellationToken
from ..media.hyperframes import HyperFramesEngine
from ..media.renderer import RenderManager
from ..skills.manager import SkillManager
from ..workspace import ProjectManager


@dataclass
class ToolContext:
    manager: ProjectManager
    project: dict[str, Any]
    skills: SkillManager
    renderer: RenderManager
    token: CancellationToken | None = None
    event_sink: Callable[[str, dict[str, Any]], None] | None = None
    progress_sink: Callable[[float, str], None] | None = None
    current_call_id: str = ""
    extras: dict[str, Any] = field(default_factory=dict)

    def emit(self, event_type: str, **payload: Any) -> None:
        if self.event_sink:
            try:
                self.event_sink(event_type, payload)
            except Exception:
                pass

    def progress(self, percent: float, label: str = "") -> None:
        pct = max(0.0, min(100.0, float(percent)))
        if self.progress_sink:
            try:
                self.progress_sink(pct, label)
            except Exception:
                pass
        self.emit("tool_progress", percent=round(pct, 1), label=label, call_id=self.current_call_id)


__all__ = ["ToolContext", "ProjectManager", "SkillManager", "RenderManager", "HyperFramesEngine"]
