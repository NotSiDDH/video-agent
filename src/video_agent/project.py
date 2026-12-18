"""Project model, persistent store, timeline layout math and checkpoints."""

from __future__ import annotations

import copy
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

from .utils import (
    atomic_write_json,
    clamp,
    new_id,
    read_json,
    slugify,
    timestamp_slug,
    utc_now,
)

SCHEMA_VERSION = 1
PROJECT_FILE = "project.json"
PROJECT_DIRS = [
    "source",
    "assets",
    "audio",
    "transcripts",
    "skills",
    "hyperframes",
    "renders",
    "previews",
    "memory",
    "logs",
    "exports",
]

ASPECT_PRESETS: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "4:3": (1440, 1080),
    "21:9": (2520, 1080),
}
ASPECT_ALIASES = {
    "landscape": "16:9",
    "youtube": "16:9",
    "horizontal": "16:9",
    "vertical": "9:16",
    "portrait": "9:16",
    "tiktok": "9:16",
    "reels": "9:16",
    "shorts": "9:16",
    "square": "1:1",
    "cinematic": "21:9",
}
TRANSITION_TYPES = {
    "none",
    "fade",
    "fadeblack",
    "fadewhite",
    "dissolve",
    "slideleft",
    "slideright",
    "slideup",
    "slidedown",
    "wipeleft",
    "wiperight",
    "wipeup",
    "wipedown",
    "circleopen",
    "circleclose",
    "radial",
    "smoothleft",
    "smoothright",
    "pixelize",
    "hblur",
}
CAPTION_STYLES = ["glass", "minimal", "bold", "editorial"]
GRAPHIC_TYPES = ["title", "lower_third", "stat", "quote", "outro"]


def default_settings(aspect: str = "16:9", fps: int = 30) -> dict[str, Any]:
    aspect = normalize_aspect(aspect)
    width, height = ASPECT_PRESETS[aspect]
    return {
        "aspect_ratio": aspect,
        "width": width,
        "height": height,
        "fps": int(fps),
        "render_engine": "hyperframes",
        "allow_ffmpeg_fallback": True,
        "render_quality": "delivery",
        "audio_target_lufs": -16.0,
    }


def normalize_aspect(value: str | None, current: str = "16:9") -> str:
    if not value:
        return current
    value = str(value).strip().lower()
    value = ASPECT_ALIASES.get(value, value)
    return value if value in ASPECT_PRESETS else current


def default_timeline() -> dict[str, Any]:
    return {
        "clips": [],
        "audio": [],
        "overlays": [],
        "graphics": [],
        "captions": {
            "enabled": False,
            "style": "glass",
            "position": "bottom",
            "max_words": 5,
            "uppercase": True,
            "accent": "#4C8DFF",
            "transcript": None,
        },
        "duration": 0.0,
    }


def default_memory() -> dict[str, Any]:
    return {
        "preferences": [],
        "facts": [],
        "summaries": [],
        "created_at": utc_now(),
        "updated_at": utc_now(),
    }


def new_project_dict(name: str, description: str = "", aspect: str = "16:9", fps: int = 30) -> dict[str, Any]:
    now = utc_now()
    return {
        "schema_version": SCHEMA_VERSION,
        "id": uuid.uuid4().hex[:12],
        "name": name.strip() or "Untitled Project",
        "description": description.strip(),
        "created_at": now,
        "updated_at": now,
        "settings": default_settings(aspect, fps),
        "media": [],
        "timeline": default_timeline(),
        "render": {
            "last_preview": None,
            "last_export": None,
            "last_bundle": None,
            "last_qa": None,
            "renders": [],
        },
        "history": [],
    }


def normalize_project(data: dict[str, Any]) -> dict[str, Any]:
    """Fill defaults on older or hand-edited project files."""
    data.setdefault("schema_version", SCHEMA_VERSION)
    data.setdefault("id", uuid.uuid4().hex[:12])
    data.setdefault("name", "Untitled Project")
    data.setdefault("description", "")
    data.setdefault("created_at", utc_now())
    data.setdefault("updated_at", data["created_at"])
    settings = data.setdefault("settings", {})
    defaults = default_settings(settings.get("aspect_ratio", "16:9"), settings.get("fps", 30))
    for key, value in defaults.items():
        settings.setdefault(key, value)
    timeline = data.setdefault("timeline", {})
    base_tl = default_timeline()
    for key, value in base_tl.items():
        timeline.setdefault(key, value)
    if isinstance(timeline.get("captions"), dict):
        for key, value in base_tl["captions"].items():
            timeline["captions"].setdefault(key, value)
    data.setdefault("media", [])
    render = data.setdefault("render", {})
    render.setdefault("last_preview", None)
    render.setdefault("last_export", None)
    render.setdefault("last_bundle", None)
    render.setdefault("last_qa", None)
    render.setdefault("renders", [])
    data.setdefault("history", [])
    reflow_timeline(data)
    return data


# ---------------------------------------------------------------------------
# Timeline math
# ---------------------------------------------------------------------------


def clip_raw_duration(clip: dict[str, Any]) -> float:
    source_in = float(clip.get("in", 0.0) or 0.0)
    source_out = float(clip.get("out", 0.0) or 0.0)
    speed = max(0.05, float(clip.get("speed", 1.0) or 1.0))
    return max(0.05, (source_out - source_in) / speed)


def transition_of(clip: dict[str, Any]) -> tuple[str, float]:
    trans = clip.get("transition") or {}
    if not isinstance(trans, dict):
        return "none", 0.0
    kind = str(trans.get("type", "none") or "none").lower()
    if kind not in TRANSITION_TYPES:
        kind = "fade"
    duration = max(0.0, float(trans.get("duration", 0.0) or 0.0))
    if kind == "none" or duration <= 0:
        return "none", 0.0
    return kind, duration


def reflow_timeline(project: dict[str, Any]) -> float:
    """Recompute timeline starts/durations, clamping transitions safely.

    Clips are sequential. A clip's ``transition`` describes its outgoing
    transition into the next clip; the two clips overlap for the transition
    duration, so total duration = sum(clip durations) - sum(transitions).
    """
    timeline = project.setdefault("timeline", default_timeline())
    clips: list[dict[str, Any]] = timeline.setdefault("clips", [])
    for clip in clips:
        clip["speed"] = round(clamp(float(clip.get("speed", 1.0) or 1.0), 0.1, 8.0), 4)
        clip["volume"] = round(clamp(float(clip.get("volume", 1.0) if clip.get("volume") is not None else 1.0), 0.0, 4.0), 4)
        source_in = max(0.0, float(clip.get("in", 0.0) or 0.0))
        source_out = float(clip.get("out", 0.0) or 0.0)
        if source_out <= source_in:
            source_out = source_in + 0.05
        clip["in"] = round(source_in, 4)
        clip["out"] = round(source_out, 4)
        clip["fit"] = clip.get("fit") if clip.get("fit") in {"cover", "contain", "blend"} else "cover"
        clip["focus_x"] = round(clamp(float(clip.get("focus_x", 0.5) if clip.get("focus_x") is not None else 0.5), 0.0, 1.0), 4)
        clip["focus_y"] = round(clamp(float(clip.get("focus_y", 0.5) if clip.get("focus_y") is not None else 0.5), 0.0, 1.0), 4)
        clip["zoom"] = round(clamp(float(clip.get("zoom", 1.0) or 1.0), 1.0, 2.0), 4)

    raw = [clip_raw_duration(clip) for clip in clips]
    clamped_trans: list[tuple[str, float]] = []
    for index, clip in enumerate(clips):
        kind, duration = transition_of(clip)
        if index >= len(clips) - 1 or kind == "none":
            clamped_trans.append(("none", 0.0))
            if index >= len(clips) - 1:
                clip["transition"] = {"type": "none", "duration": 0.0}
            continue
        max_duration = min(raw[index], raw[index + 1]) * 0.5
        duration = min(duration, max_duration)
        if duration < 0.08:
            kind, duration = "none", 0.0
        duration = round(duration, 4)
        clip["transition"] = {"type": kind, "duration": duration}
        clamped_trans.append((kind, duration))

    cursor = 0.0
    for index, clip in enumerate(clips):
        effective = raw[index]
        clip["effective_duration"] = round(effective, 4)
        clip["timeline_start"] = round(cursor, 4)
        clip["timeline_end"] = round(cursor + effective, 4)
        cursor = cursor + effective - clamped_trans[index][1]
    total = round(max(0.0, cursor), 4)
    timeline["duration"] = total

    # Keep overlays and graphics inside the programme.
    for overlay in timeline.setdefault("overlays", []):
        overlay["start"] = round(max(0.0, float(overlay.get("start", 0.0) or 0.0)), 4)
        overlay["duration"] = round(max(0.0, float(overlay.get("duration", 0.0) or 0.0)), 4)
        if total > 0:
            overlay["duration"] = round(min(overlay["duration"], max(0.0, total - overlay["start"])), 4)
        overlay["opacity"] = round(clamp(float(overlay.get("opacity", 1.0) if overlay.get("opacity") is not None else 1.0), 0.0, 1.0), 4)
        overlay["width_ratio"] = round(clamp(float(overlay.get("width_ratio", 0.14) or 0.14), 0.02, 1.0), 4)
    timeline["overlays"] = [o for o in timeline["overlays"] if o["duration"] > 0.04]

    for graphic in timeline.setdefault("graphics", []):
        graphic["start"] = round(max(0.0, float(graphic.get("start", 0.0) or 0.0)), 4)
        graphic["duration"] = round(max(0.0, float(graphic.get("duration", 0.0) or 0.0)), 4)
        if total > 0:
            graphic["duration"] = round(min(graphic["duration"], max(0.0, total - graphic["start"])), 4)
    timeline["graphics"] = [g for g in timeline["graphics"] if g["duration"] > 0.1]

    for track in timeline.setdefault("audio", []):
        track["start"] = round(max(0.0, float(track.get("start", 0.0) or 0.0)), 4)
        track["volume"] = round(clamp(float(track.get("volume", 0.4) if track.get("volume") is not None else 0.4), 0.0, 4.0), 4)
        track["fade_in"] = round(max(0.0, float(track.get("fade_in", 0.0) or 0.0)), 4)
        track["fade_out"] = round(max(0.0, float(track.get("fade_out", 0.0) or 0.0)), 4)
        if total > 0 and track["start"] >= total:
            track["start"] = round(max(0.0, total - 0.1), 4)
    return total


def timeline_duration(project: dict[str, Any]) -> float:
    return float(project.get("timeline", {}).get("duration", 0.0) or 0.0)


def resolve_audio_window(
    track: dict[str, Any],
    project_duration: float,
    source_duration: float | None = None,
) -> dict[str, float]:
    """Return ``start``, ``active_duration``, ``source_in`` and ``source_out``.

    ``source_out`` is None when the source should simply play until it ends.
    """
    start = clamp(float(track.get("start", 0.0) or 0.0), 0.0, max(0.0, project_duration))
    remaining = max(0.0, project_duration - start)
    source_in = max(0.0, float(track.get("in", 0.0) or 0.0))
    raw_out = track.get("out")
    source_out = float(raw_out) if raw_out is not None else None
    source_span = None
    if source_out is not None:
        source_span = max(0.0, source_out - source_in)
    elif source_duration is not None:
        source_span = max(0.0, source_duration - source_in)

    fit = bool(track.get("fit_to_timeline", False))
    loop = bool(track.get("loop", False))
    explicit_duration = track.get("duration")
    if explicit_duration is not None:
        active = min(float(explicit_duration), remaining)
    elif fit:
        active = remaining
    elif source_span is not None:
        active = min(source_span, remaining)
    else:
        active = remaining
    active = max(0.0, min(active, remaining))
    if not loop and source_span is not None and explicit_duration is None and not fit:
        active = min(active, source_span)
    return {
        "start": round(start, 4),
        "active_duration": round(active, 4),
        "source_in": round(source_in, 4),
        "source_out": source_out,
    }


def find_clip(project: dict[str, Any], clip_id: str) -> dict[str, Any] | None:
    for clip in project["timeline"]["clips"]:
        if clip.get("id") == clip_id:
            return clip
    return None


def clip_at_time(project: dict[str, Any], time_s: float) -> dict[str, Any] | None:
    for clip in project["timeline"]["clips"]:
        if float(clip["timeline_start"]) - 1e-6 <= time_s < float(clip["timeline_end"]) - 1e-6:
            return clip
    clips = project["timeline"]["clips"]
    return clips[-1] if clips and time_s >= timeline_duration(project) - 1e-3 else None


def new_clip(
    source: str,
    source_in: float,
    source_out: float,
    media_id: str | None = None,
    kind: str = "video",
    name: str | None = None,
) -> dict[str, Any]:
    return {
        "id": new_id("clip"),
        "name": name or Path(source).stem,
        "kind": kind,
        "source": source,
        "media_id": media_id,
        "in": round(float(source_in), 4),
        "out": round(float(source_out), 4),
        "speed": 1.0,
        "volume": 1.0,
        "fit": "cover",
        "focus_x": 0.5,
        "focus_y": 0.5,
        "zoom": 1.0,
        "transition": {"type": "none", "duration": 0.0},
        "timeline_start": 0.0,
        "timeline_end": 0.0,
        "effective_duration": 0.0,
    }


def new_graphic(
    kind: str = "title",
    text: str = "",
    subtitle: str = "",
    start: float = 0.0,
    duration: float = 3.0,
    position: str = "center",
    style: str = "glass",
    accent: str = "#4C8DFF",
) -> dict[str, Any]:
    if kind not in GRAPHIC_TYPES:
        kind = "title"
    if position not in {"center", "top-left", "bottom-left", "top-right", "bottom-right", "lower-third"}:
        position = "center"
    return {
        "id": new_id("gfx"),
        "kind": kind,
        "text": text,
        "subtitle": subtitle,
        "start": round(float(start), 4),
        "duration": round(float(duration), 4),
        "position": position,
        "style": style if style in {"glass", "minimal", "editorial", "bold", "cinematic"} else "cinematic",
        "accent": accent,
    }


# ---------------------------------------------------------------------------
# Persistent store
# ---------------------------------------------------------------------------


class ProjectStore:
    """Reads and writes projects on disk. All mutations go through here."""

    def __init__(self) -> None:
        self._lock = threading.RLock()

    # -- paths ---------------------------------------------------------
    def project_file(self, project: dict[str, Any] | str | Path) -> Path:
        if isinstance(project, dict):
            return Path(project["_dir"]) / PROJECT_FILE
        return Path(project) / PROJECT_FILE

    def project_dir(self, project: dict[str, Any]) -> Path:
        return Path(project["_dir"])

    # -- lifecycle -----------------------------------------------------
    def create(
        self,
        workspace: str | Path,
        name: str,
        description: str = "",
        aspect: str = "16:9",
        fps: int = 30,
    ) -> dict[str, Any]:
        workspace = Path(workspace).expanduser().resolve()
        workspace.mkdir(parents=True, exist_ok=True)
        base_slug = slugify(name, "project")
        project_dir = workspace / base_slug
        counter = 2
        while project_dir.exists():
            project_dir = workspace / f"{base_slug}-{counter}"
            counter += 1
        project_dir.mkdir(parents=True)
        for directory in PROJECT_DIRS:
            (project_dir / directory).mkdir(exist_ok=True)
        (project_dir / "assets" / "subtitles").mkdir(exist_ok=True)
        (project_dir / "assets" / "images").mkdir(exist_ok=True)
        (project_dir / "assets" / "overlays").mkdir(exist_ok=True)
        (project_dir / "assets" / "fonts").mkdir(exist_ok=True)
        (project_dir / "memory" / "analysis").mkdir(exist_ok=True)
        (project_dir / "memory" / "checkpoints").mkdir(exist_ok=True)
        (project_dir / "previews" / "_work").mkdir(exist_ok=True)
        (project_dir / "hyperframes" / "assets").mkdir(parents=True, exist_ok=True)
        (project_dir / "logs").mkdir(exist_ok=True)

        project = new_project_dict(name, description, aspect, fps)
        project["_dir"] = str(project_dir)
        atomic_write_json(project_dir / PROJECT_FILE, self._public(project))
        atomic_write_json(project_dir / "memory" / "memory.json", default_memory())
        self.record_history(project, "project_created", f"Created project '{project['name']}'", save=True)
        return project

    @staticmethod
    def _public(project: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in project.items() if not k.startswith("_")}

    def load(self, project_dir: str | Path) -> dict[str, Any]:
        project_dir = Path(project_dir).expanduser().resolve()
        file = project_dir / PROJECT_FILE
        if not file.exists():
            raise FileNotFoundError(f"No project.json found in {project_dir}")
        data = read_json(file, None)
        if not isinstance(data, dict):
            raise ValueError(f"project.json in {project_dir} is not valid JSON")
        project = normalize_project(data)
        project["_dir"] = str(project_dir)
        return project

    def save(self, project: dict[str, Any]) -> None:
        with self._lock:
            project_dir = self.project_dir(project)
            project_dir.mkdir(parents=True, exist_ok=True)
            project["updated_at"] = utc_now()
            reflow_timeline(project)
            atomic_write_json(project_dir / PROJECT_FILE, self._public(project))

    def list_projects(self, workspace: str | Path) -> list[dict[str, Any]]:
        workspace = Path(workspace).expanduser()
        if not workspace.exists():
            return []
        items: list[dict[str, Any]] = []
        for candidate in sorted(workspace.iterdir()):
            if not candidate.is_dir() or not (candidate / PROJECT_FILE).exists():
                continue
            try:
                project = self.load(candidate)
            except Exception:
                continue
            timeline = project.get("timeline", {})
            items.append(
                {
                    "dir": str(candidate.resolve()),
                    "id": project.get("id"),
                    "name": project.get("name"),
                    "description": project.get("description", ""),
                    "updated_at": project.get("updated_at"),
                    "created_at": project.get("created_at"),
                    "media_count": len(project.get("media", [])),
                    "clip_count": len(timeline.get("clips", [])),
                    "duration": timeline.get("duration", 0.0),
                    "aspect_ratio": project.get("settings", {}).get("aspect_ratio", "16:9"),
                    "last_export": project.get("render", {}).get("last_export"),
                    "poster": self._poster_for(project),
                }
            )
        items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
        return items

    def _poster_for(self, project: dict[str, Any]) -> str | None:
        project_dir = self.project_dir(project)
        render = project.get("render", {})
        for key in ("last_export", "last_preview"):
            rel = render.get(key)
            if not rel:
                continue
            candidate = project_dir / (Path(rel).with_suffix(".jpg").as_posix())
            if candidate.exists():
                return str(candidate)
        return None

    def reveal_poster_candidates(self, project: dict[str, Any]) -> list[str]:
        return []

    # -- history -------------------------------------------------------
    def record_history(
        self,
        project: dict[str, Any],
        kind: str,
        summary: str,
        details: dict[str, Any] | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        entry = {
            "id": new_id("hist"),
            "timestamp": utc_now(),
            "type": kind,
            "summary": summary,
        }
        if details:
            entry["details"] = details
        project.setdefault("history", []).append(entry)
        if len(project["history"]) > 500:
            project["history"] = project["history"][-500:]
        if save:
            self.save(project)
        return entry

    # -- memory --------------------------------------------------------
    def memory_path(self, project: dict[str, Any]) -> Path:
        return self.project_dir(project) / "memory" / "memory.json"

    def load_memory(self, project: dict[str, Any]) -> dict[str, Any]:
        data = read_json(self.memory_path(project), None)
        if not isinstance(data, dict):
            data = default_memory()
            atomic_write_json(self.memory_path(project), data)
        for key, value in default_memory().items():
            data.setdefault(key, value)
        return data

    def save_memory(self, project: dict[str, Any], memory: dict[str, Any]) -> None:
        memory["updated_at"] = utc_now()
        atomic_write_json(self.memory_path(project), memory)

    def add_preference(self, project: dict[str, Any], text: str) -> dict[str, Any]:
        memory = self.load_memory(project)
        item = {"text": text.strip(), "created_at": utc_now()}
        if text.strip() and not any(p.get("text") == item["text"] for p in memory["preferences"]):
            memory["preferences"].append(item)
            self.save_memory(project, memory)
        return item

    def add_fact(self, project: dict[str, Any], text: str) -> dict[str, Any]:
        memory = self.load_memory(project)
        item = {"text": text.strip(), "created_at": utc_now()}
        if text.strip():
            memory["facts"].append(item)
            self.save_memory(project, memory)
        return item

    def add_summary(self, project: dict[str, Any], request: str, summary: str) -> None:
        memory = self.load_memory(project)
        memory["summaries"].append(
            {"request": request[:2000], "summary": summary[:4000], "timestamp": utc_now()}
        )
        if len(memory["summaries"]) > 60:
            memory["summaries"] = memory["summaries"][-60:]
        self.save_memory(project, memory)

    # -- checkpoints ---------------------------------------------------
    def _checkpoint_index_path(self, project: dict[str, Any]) -> Path:
        return self.project_dir(project) / "memory" / "checkpoints" / "index.json"

    def list_checkpoints(self, project: dict[str, Any]) -> list[dict[str, Any]]:
        return read_json(self._checkpoint_index_path(project), []) or []

    def create_checkpoint(self, project: dict[str, Any], label: str = "Checkpoint") -> dict[str, Any]:
        with self._lock:
            index_path = self._checkpoint_index_path(project)
            index = read_json(index_path, []) or []
            cp_id = f"cp_{timestamp_slug()}_{uuid.uuid4().hex[:4]}"
            cp_dir = self.project_dir(project) / "memory" / "checkpoints" / cp_id
            cp_dir.mkdir(parents=True, exist_ok=True)
            self.save(project)
            shutil.copy2(self.project_dir(project) / PROJECT_FILE, cp_dir / PROJECT_FILE)
            memory_file = self.memory_path(project)
            if memory_file.exists():
                shutil.copy2(memory_file, cp_dir / "memory.json")
            entry = {
                "id": cp_id,
                "label": label.strip() or "Checkpoint",
                "created_at": utc_now(),
                "path": f"memory/checkpoints/{cp_id}",
                "clip_count": len(project.get("timeline", {}).get("clips", [])),
                "media_count": len(project.get("media", [])),
            }
            index.append(entry)
            if len(index) > 40:
                index = index[-40:]
            atomic_write_json(index_path, index)
            return entry

    def restore_checkpoint(self, project: dict[str, Any], checkpoint_id: str) -> dict[str, Any]:
        with self._lock:
            index = self.list_checkpoints(project)
            entry = next((c for c in index if c["id"] == checkpoint_id), None)
            if not entry:
                raise FileNotFoundError(f"Checkpoint not found: {checkpoint_id}")
            cp_dir = self.project_dir(project) / entry["path"]
            snapshot = read_json(cp_dir / PROJECT_FILE, None)
            if not isinstance(snapshot, dict):
                raise ValueError("Checkpoint is corrupt")
            restored = normalize_project(snapshot)
            restored["_dir"] = project["_dir"]
            for key, value in restored.items():
                project[key] = value
            memory_snapshot = read_json(cp_dir / "memory.json", None)
            if isinstance(memory_snapshot, dict):
                atomic_write_json(self.memory_path(project), memory_snapshot)
            self.record_history(
                project, "checkpoint_restored", f"Restored checkpoint '{entry['label']}'", {"checkpoint_id": checkpoint_id}
            )
            return project


# Convenience functions for code that just needs the in-memory layout
def clips_summary(project: dict[str, Any]) -> list[dict[str, Any]]:
    items = []
    for clip in project.get("timeline", {}).get("clips", []):
        items.append(
            {
                "id": clip["id"],
                "name": clip.get("name", ""),
                "kind": clip.get("kind", "video"),
                "source": clip.get("source"),
                "in": clip.get("in"),
                "out": clip.get("out"),
                "duration": clip.get("effective_duration"),
                "timeline_start": clip.get("timeline_start"),
                "timeline_end": clip.get("timeline_end"),
                "speed": clip.get("speed"),
                "volume": clip.get("volume"),
                "fit": clip.get("fit"),
                "zoom": clip.get("zoom"),
                "transition": copy.deepcopy(clip.get("transition")),
            }
        )
    return items
