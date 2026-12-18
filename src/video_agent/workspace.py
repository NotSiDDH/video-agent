"""Workspace and media-library management for Auteur projects."""

from __future__ import annotations

import asyncio
import re
import shutil
from pathlib import Path
from typing import Any

from .cancellation import CancellationToken
from .config import ConfigStore, get_paths
from .logging_setup import ProjectLog, get_logger
from .media.analyzer import analyze_audio, detect_scenes
from .media.ffmpeg import probe_media_async
from .project import ProjectStore, normalize_project, reflow_timeline, timeline_duration
from .skills.manager import SkillManager
from .utils import (
    atomic_write_json,
    format_duration,
    new_id,
    read_json,
    resolve_inside,
    safe_relative,
    sha256_file,
    slugify,
    utc_now,
)

log = get_logger("workspace")

VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".mts", ".mxf", ".ts", ".3gp", ".wmv", ".flv", ".mpg", ".mpeg"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".aiff", ".wma"}
SUBTITLE_EXTENSIONS = {".srt", ".vtt"}
SUPPORTED_EXTENSIONS = VIDEO_EXTENSIONS | IMAGE_EXTENSIONS | AUDIO_EXTENSIONS | SUBTITLE_EXTENSIONS


class WorkspaceError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Subtitle import helpers (SRT/VTT -> Whisper-like transcript JSON)
# ---------------------------------------------------------------------------

_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[.,](\d{1,3})"
)


def _ts_to_seconds(h: str, m: str, s: str, ms: str) -> float:
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000.0


def parse_subtitle_text(text: str) -> dict[str, Any]:
    """Parse SRT or VTT cue text into a transcript dict with estimated word timings."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    segments: list[dict[str, Any]] = []
    lines = normalized.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        match = _TIME_RE.search(line)
        if not match:
            i += 1
            continue
        start = _ts_to_seconds(*match.groups()[:4])
        end = _ts_to_seconds(*match.groups()[4:])
        i += 1
        text_lines: list[str] = []
        while i < len(lines) and lines[i].strip() and not _TIME_RE.search(lines[i]):
            text_lines.append(lines[i].strip())
            i += 1
        cue_text = " ".join(text_lines)
        cue_text = re.sub(r"<[^>]+>", "", cue_text).strip()
        if not cue_text:
            continue
        if end <= start:
            end = start + max(0.4, 0.06 * len(cue_text.split()))
        words_raw = cue_text.split()
        total_chars = sum(len(w) for w in words_raw) or 1
        cursor = start
        span = max(0.05, end - start)
        words = []
        for word in words_raw:
            w_dur = span * (len(word) / total_chars)
            words.append(
                {
                    "word": word,
                    "start": round(cursor, 3),
                    "end": round(min(end, cursor + w_dur), 3),
                    "probability": 1.0,
                }
            )
            cursor += w_dur
        segments.append(
            {"id": len(segments), "start": round(start, 3), "end": round(end, 3), "text": cue_text, "words": words}
        )
    if not segments:
        raise WorkspaceError("No subtitle cues were found in the file (expected SRT or WebVTT timestamps).")
    return {
        "engine": "imported-subtitles",
        "model": "n/a",
        "language": "",
        "language_probability": 1.0,
        "duration": round(segments[-1]["end"], 3),
        "text": " ".join(s["text"] for s in segments),
        "segments": segments,
        "created_at": utc_now(),
    }


class ProjectManager:
    """High-level workspace operations shared by the CLI, agent tools and UI."""

    def __init__(self, store: ProjectStore | None = None, config: ConfigStore | None = None) -> None:
        self.store = store or ProjectStore()
        self.config_store = config or ConfigStore()
        self._import_lock = asyncio.Lock()

    @property
    def config(self):
        return self.config_store.config

    @property
    def workspace_dir(self) -> Path:
        path = Path(self.config.workspace_dir).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def set_workspace(self, path: str | Path) -> Path:
        resolved = Path(path).expanduser().resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        self.config_store.update(workspace_dir=str(resolved))
        return resolved

    # -- projects --------------------------------------------------------
    def create_project(
        self,
        name: str,
        description: str = "",
        aspect: str = "16:9",
        fps: int = 30,
        workspace: str | Path | None = None,
    ) -> dict[str, Any]:
        ws = Path(workspace).expanduser() if workspace else self.workspace_dir
        project = self.store.create(ws, name, description, aspect, fps)
        self.config_store.update(last_project=project["_dir"])
        try:
            SkillManager(project_dir=project["_dir"]).sync_to_project(project["_dir"])
        except Exception as exc:  # pragma: no cover - skill sync must never block project creation
            log.warning("skill sync failed: %s", exc)
        return project

    def open_project(self, project_dir: str | Path) -> dict[str, Any]:
        project = self.store.load(project_dir)
        self.config_store.update(last_project=project["_dir"])
        return project

    def save(self, project: dict[str, Any]) -> None:
        self.store.save(project)

    def list_projects(self, workspace: str | Path | None = None) -> list[dict[str, Any]]:
        ws = Path(workspace).expanduser() if workspace else self.workspace_dir
        return self.store.list_projects(ws)

    def last_project(self) -> dict[str, Any] | None:
        last = self.config.last_project
        if last and (Path(last) / "project.json").exists():
            try:
                return self.store.load(last)
            except Exception:
                return None
        projects = self.list_projects()
        if projects:
            try:
                return self.store.load(projects[0]["dir"])
            except Exception:
                return None
        return None

    def delete_project(self, project_dir: str | Path) -> None:
        """Permanently delete a project folder (caller must confirm)."""
        path = Path(project_dir).resolve()
        if not (path / "project.json").exists():
            raise WorkspaceError("Not an Auteur project folder")
        shutil.rmtree(path)
        if self.config.last_project and Path(self.config.last_project).resolve() == path:
            self.config_store.update(last_project=None)

    # -- media import ------------------------------------------------------
    def _unique_destination(self, directory: Path, filename: str) -> Path:
        candidate = directory / filename
        counter = 2
        while candidate.exists():
            candidate = directory / f"{Path(filename).stem}_{counter}{Path(filename).suffix}"
            counter += 1
        return candidate

    def _find_duplicate(self, project: dict[str, Any], sha256: str) -> dict[str, Any] | None:
        for media in project.get("media", []):
            if media.get("sha256") == sha256:
                return media
        return None

    async def import_media(
        self,
        project: dict[str, Any],
        source_path: str | Path,
        *,
        analyze: bool = True,
        token: CancellationToken | None = None,
        tags: list[str] | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        """Copy a media file into the project (originals are never modified) and probe it."""
        src = Path(source_path).expanduser().resolve()
        if not src.exists() or not src.is_file():
            raise WorkspaceError(f"File not found: {source_path}")
        ext = src.suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise WorkspaceError(
                f"Unsupported file type '{ext or '(none)'}'. Supported: video, image, audio and SRT/VTT subtitles."
            )
        if ext in SUBTITLE_EXTENSIONS:
            return await self.import_subtitles(project, src, save=save)
        project_dir = Path(project["_dir"])
        sha256 = await asyncio.to_thread(sha256_file, src)
        existing = self._find_duplicate(project, sha256)
        if existing:
            return {"status": "duplicate", "duplicate": True, "media": existing, "message": f"Already imported as '{existing['name']}'"}

        if ext in AUDIO_EXTENSIONS:
            kind = "audio"
            dest_dir = project_dir / "audio"
        elif ext in IMAGE_EXTENSIONS:
            kind = "image"
            dest_dir = project_dir / "source"
        else:
            kind = "video"
            dest_dir = project_dir / "source"
        dest_dir.mkdir(parents=True, exist_ok=True)
        slug = slugify(src.stem, "media", max_length=60)
        dest = self._unique_destination(dest_dir, f"{slug}{ext}")
        token and token.raise_if_cancelled()
        await asyncio.to_thread(shutil.copy2, src, dest)
        rel = safe_relative(dest, project_dir)
        try:
            info = await probe_media_async(dest, token=token)
        except Exception as exc:
            dest.unlink(missing_ok=True)
            raise WorkspaceError(f"Could not read media file '{src.name}': {exc}") from exc
        detected_kind = info.get("kind") or kind
        # Trust the container's probe for audio-only files (e.g. mp4 without video).
        if detected_kind == "audio":
            kind = "audio"
        elif detected_kind == "image":
            kind = "image"
        elif info.get("has_video"):
            kind = "video" if kind != "image" else "image"
        media_id = new_id("med")
        media: dict[str, Any] = {
            "id": media_id,
            "name": src.name,
            "path": rel,
            "kind": kind,
            "ext": ext,
            "size_bytes": dest.stat().st_size,
            "sha256": sha256,
            "original_path": str(src),
            "imported_at": utc_now(),
            "duration": float(info.get("duration") or 0.0),
            "has_audio": bool(info.get("has_audio")),
            "metadata": info,
            "analysis": {},
            "transcript": None,
            "tags": list(tags or []),
            "in_timeline": False,
        }
        project.setdefault("media", []).append(media)
        self.store.record_history(
            project,
            "media_imported",
            f"Imported {kind} '{src.name}' ({format_duration(media['duration'])})",
            {"media_id": media_id, "path": rel, "sha256": sha256[:16]},
            save=False,
        )
        if analyze:
            try:
                await self.analyze_media(project, media_id, token=token, save=False)
            except Exception as exc:
                log.warning("initial analysis failed for %s: %s", src.name, exc)
        if save:
            self.store.save(project)
        return {"status": "imported", "duplicate": False, "media": media, "message": f"Imported '{src.name}' as {rel}"}

    async def import_subtitles(self, project: dict[str, Any], source_path: str | Path, *, save: bool = True) -> dict[str, Any]:
        src = Path(source_path).expanduser().resolve()
        if not src.exists():
            raise WorkspaceError(f"File not found: {source_path}")
        raw = await asyncio.to_thread(src.read_text, encoding="utf-8", errors="replace")
        transcript = parse_subtitle_text(raw)
        project_dir = Path(project["_dir"])
        tdir = project_dir / "transcripts"
        tdir.mkdir(exist_ok=True)
        slug = slugify(src.stem, "subtitles", max_length=50)
        dest = self._unique_destination(tdir, f"{slug}.json")
        transcript["source"] = "imported-subtitles"
        transcript["original_filename"] = src.name
        await asyncio.to_thread(atomic_write_json, dest, transcript)
        rel = safe_relative(dest, project_dir)
        self.store.record_history(
            project,
            "subtitles_imported",
            f"Imported subtitles '{src.name}' ({len(transcript['segments'])} cues)",
            {"transcript": rel},
            save=save,
        )
        return {
            "status": "imported_subtitles",
            "duplicate": False,
            "transcript": rel,
            "segments": len(transcript["segments"]),
            "duration": transcript["duration"],
            "text": transcript["text"],
        }

    async def analyze_media(
        self,
        project: dict[str, Any],
        media_id: str,
        *,
        token: CancellationToken | None = None,
        save: bool = True,
    ) -> dict[str, Any]:
        media = next((m for m in project.get("media", []) if m.get("id") == media_id), None)
        if not media:
            raise WorkspaceError(f"Unknown media id: {media_id}")
        project_dir = Path(project["_dir"])
        path = resolve_inside(project_dir, media["path"])
        if not path.exists():
            raise WorkspaceError(f"Media file is missing: {media['path']}")
        analysis: dict[str, Any] = dict(media.get("analysis") or {})
        meta = dict(media.get("metadata") or {})
        if not meta:
            meta = await probe_media_async(path, token=token)

        async def _scenes() -> dict[str, Any] | None:
            if media.get("kind") != "video":
                return None
            try:
                return await detect_scenes(path, threshold=0.32, token=token)
            except Exception as exc:
                log.warning("scene detection failed: %s", exc)
                return None

        async def _audio() -> dict[str, Any] | None:
            if not media.get("has_audio"):
                return None
            try:
                return await analyze_audio(path, token=token)
            except Exception as exc:
                log.warning("audio analysis failed: %s", exc)
                return None

        scenes_result, audio_result = await asyncio.gather(_scenes(), _audio())
        if scenes_result is not None:
            analysis["scenes"] = scenes_result
        if audio_result is not None:
            analysis["audio"] = audio_result
        meta["analyzed_at"] = utc_now()
        media["metadata"] = meta
        media["duration"] = float(meta.get("duration") or media.get("duration") or 0.0)
        media["has_audio"] = bool(meta.get("has_audio"))
        media["analysis"] = analysis
        analysis_dir = project_dir / "memory" / "analysis"
        analysis_dir.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(atomic_write_json, analysis_dir / f"{media_id}.json", analysis)
        if save:
            self.store.save(project)
        return analysis

    def attach_transcript(self, project: dict[str, Any], media_id: str | None, transcript_rel: str) -> None:
        if media_id:
            for media in project.get("media", []):
                if media.get("id") == media_id:
                    media["transcript"] = transcript_rel

    # -- skills ----------------------------------------------------------
    def sync_skills(self, project: dict[str, Any]) -> dict[str, Any]:
        return SkillManager(project_dir=project["_dir"]).sync_to_project(project["_dir"])

    # -- logging ---------------------------------------------------------
    def project_log(self, project: dict[str, Any], name: str = "agent") -> ProjectLog:
        return ProjectLog(Path(project["_dir"]), name)


# ---------------------------------------------------------------------------
# Compact project digest for prompts and UI
# ---------------------------------------------------------------------------


def media_summary(media: dict[str, Any]) -> dict[str, Any]:
    meta = media.get("metadata") or {}
    video = meta.get("video") or {}
    audio = meta.get("audio") or {}
    analysis = media.get("analysis") or {}
    audio_an = analysis.get("audio") or {}
    scenes = analysis.get("scenes") or {}
    return {
        "id": media.get("id"),
        "name": media.get("name"),
        "path": media.get("path"),
        "kind": media.get("kind"),
        "duration": round(float(media.get("duration") or meta.get("duration") or 0.0), 3),
        "width": video.get("display_width") or video.get("width") or meta.get("width"),
        "height": video.get("display_height") or video.get("height") or meta.get("height"),
        "fps": video.get("fps"),
        "has_audio": bool(meta.get("has_audio")),
        "video_codec": video.get("codec"),
        "audio_codec": audio.get("codec"),
        "sample_rate": audio.get("sample_rate"),
        "size_mb": round(float(meta.get("size") or media.get("size_bytes") or 0) / 1_048_576, 2),
        "loudness_lufs": audio_an.get("integrated_lufs"),
        "bpm": audio_an.get("bpm"),
        "mean_db": audio_an.get("mean_db"),
        "silence_ratio": round(
            float(audio_an.get("total_silence") or 0.0) / max(0.1, float(media.get("duration") or 1.0)), 3
        )
        if audio_an
        else None,
        "scene_count": len(scenes.get("scenes") or []) if scenes else None,
        "scene_cuts": (scenes.get("cuts") or [])[:40] if scenes else None,
        "transcript": media.get("transcript"),
        "tags": media.get("tags") or [],
    }


def timeline_summary(project: dict[str, Any]) -> dict[str, Any]:
    timeline = project.get("timeline", {})
    reflow_timeline(project)
    clips = []
    for idx, clip in enumerate(timeline.get("clips", [])):
        trans = clip.get("transition") or {}
        clips.append(
            {
                "index": idx,
                "id": clip.get("id"),
                "name": clip.get("name"),
                "source": clip.get("source"),
                "kind": clip.get("kind"),
                "in": clip.get("in"),
                "out": clip.get("out"),
                "speed": clip.get("speed"),
                "timeline_start": clip.get("timeline_start"),
                "timeline_end": clip.get("timeline_end"),
                "effective_duration": clip.get("effective_duration"),
                "volume": clip.get("volume"),
                "fit": clip.get("fit"),
                "focus_x": clip.get("focus_x"),
                "focus_y": clip.get("focus_y"),
                "zoom": clip.get("zoom"),
                "transition_out": trans,
            }
        )
    return {
        "duration": round(timeline_duration(project), 3),
        "clips": clips,
        "audio": timeline.get("audio", []),
        "overlays": timeline.get("overlays", []),
        "graphics": timeline.get("graphics", []),
        "captions": timeline.get("captions", {}),
    }


def project_digest(project: dict[str, Any], memory: dict[str, Any] | None = None, max_text: int = 12000) -> dict[str, Any]:
    """Compact, JSON-serialisable snapshot of the project for agent prompts."""
    digest = {
        "id": project.get("id"),
        "name": project.get("name"),
        "description": project.get("description", ""),
        "settings": {
            "aspect_ratio": project["settings"].get("aspect_ratio"),
            "width": project["settings"].get("width"),
            "height": project["settings"].get("height"),
            "fps": project["settings"].get("fps"),
            "render_engine": project["settings"].get("render_engine"),
        },
        "media": [media_summary(m) for m in project.get("media", [])],
        "timeline": timeline_summary(project),
        "render": {
            "last_preview": project.get("render", {}).get("last_preview"),
            "last_export": project.get("render", {}).get("last_export"),
            "last_bundle": project.get("render", {}).get("last_bundle"),
            "last_export_engine": project.get("render", {}).get("last_export_engine"),
            "qa_ok": (project.get("render", {}).get("last_qa") or {}).get("ok"),
        },
    }
    if memory:
        digest["memory"] = {
            "preferences": [p.get("text") for p in memory.get("preferences", [])][-12:],
            "facts": [f.get("text") for f in memory.get("facts", [])][-16:],
            "recent_summaries": [
                {"request": s.get("request", "")[:200], "summary": s.get("summary", "")[:400]}
                for s in memory.get("summaries", [])[-4:]
            ],
        }
    import json

    text = json.dumps(digest, ensure_ascii=False)
    if len(text) > max_text:
        digest["media"] = digest["media"][:24]
        digest["timeline"]["graphics"] = digest["timeline"]["graphics"][:20]
        text = json.dumps(digest, ensure_ascii=False)
        if len(text) > max_text:
            digest["timeline"]["graphics"] = []
            digest["timeline"]["clips"] = digest["timeline"]["clips"][:30]
            digest["timeline"]["audio"] = digest["timeline"]["audio"][:10]
            text = json.dumps(digest, ensure_ascii=False)
            if len(text) > max_text:
                digest["memory"] = {"preferences": (digest.get("memory") or {}).get("preferences", [])[:6]}
                text = json.dumps(digest, ensure_ascii=False)
                if len(text) > max_text:
                    digest["media"] = digest["media"][:8]
                    digest["timeline"]["clips"] = digest["timeline"]["clips"][:10]
    return digest


def read_agent_log_tail(project: dict[str, Any], limit: int = 8000) -> str:
    path = Path(project["_dir"]) / "logs" / "agent.jsonl"
    if not path.exists():
        return ""
    data = path.read_text(encoding="utf-8", errors="replace")
    return data[-limit:]
