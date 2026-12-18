"""Preview and final render orchestration (HyperFrames + FFmpeg fallback)."""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..cancellation import CancellationToken, OperationCancelled
from ..logging_setup import get_logger
from ..project import ProjectStore, normalize_aspect, reflow_timeline, timeline_duration
from ..utils import atomic_write_json, atomic_write_text, resolve_inside, slugify, timestamp_slug, utc_now
from .analyzer import make_poster
from .ffmpeg import MediaProcessError, run_ffmpeg
from .hyperframes import (
    HyperFramesEngine,
    HyperFramesError,
    generate_master_composition,
)
from .quality import QAReport, verify_export
from .subtitles import build_ass, group_transcript, write_ass, write_subtitle_files
from .timeline_builder import BuildProgress, BuildResult, TimelineBuildError, build_base

log = get_logger("renderer")

RenderProgress = Callable[[float, str], None]


class RenderError(RuntimeError):
    pass


def _even(value: float) -> int:
    return max(2, int(round(value / 2.0)) * 2)


def _emit(callback: RenderProgress | None, percent: float, label: str) -> None:
    if callback:
        try:
            callback(max(0.0, min(100.0, percent)), label)
        except Exception:
            pass


def check_findings_summary(check: dict[str, Any]) -> tuple[bool, list[str]]:
    """Summarize a HyperFrames ``check --json`` payload."""
    if not check:
        return False, ["No check result returned"]
    ok = bool(check.get("ok"))
    errors: list[str] = []
    for section in ("lint", "runtime", "layout", "contrast", "craft", "motion"):
        block = check.get(section)
        if not isinstance(block, dict):
            continue
        for finding in block.get("findings") or []:
            if isinstance(finding, dict):
                severity = str(finding.get("severity", "error")).lower()
                if severity in {"error", "warning"} or (not ok and severity != "info"):
                    message = finding.get("message") or finding.get("code") or str(finding)
                    code = finding.get("code") or section
                    fix = finding.get("fix") or finding.get("hint")
                    text = f"[{section}/{code}] {message}"
                    if fix:
                        text += f" (Fix: {fix})"
                    errors.append(text[:400])
            elif isinstance(finding, str):
                errors.append(f"[{section}] {finding[:400]}")
        if block.get("ok") is False and not block.get("findings"):
            errors.append(f"[{section}] failed")
    if not errors and not ok:
        if check.get("error"):
            errors.append(str(check["error"]))
        else:
            errors.append("Composition check reported errors")
    return ok, errors[:8]


def _project_audio_expected(project: dict[str, Any], build: BuildResult) -> bool:
    return bool(build.has_any_audio_source)


def _captions_groups(project: dict[str, Any], width: int, height: int) -> list[dict[str, Any]]:
    captions = project.get("timeline", {}).get("captions", {})
    if not captions.get("enabled") or not captions.get("transcript"):
        return []
    project_dir = Path(project["_dir"])
    try:
        tpath = resolve_inside(project_dir, captions["transcript"])
        if not tpath.exists():
            return []
        transcript = json.loads(tpath.read_text(encoding="utf-8"))
    except Exception:
        return []
    return group_transcript(
        transcript,
        max_words=int(captions.get("max_words", 5) or 5),
        max_chars=34 if width <= 1200 else 42,
    )


class RenderManager:
    def __init__(self, store: ProjectStore, engine: HyperFramesEngine | None = None) -> None:
        self.store = store
        self.engine = engine or HyperFramesEngine()

    # ------------------------------------------------------------------
    # FFmpeg-only overlay pass (fallback when HyperFrames is unavailable)
    # ------------------------------------------------------------------
    async def _ffmpeg_fallback(
        self,
        project: dict[str, Any],
        build: BuildResult,
        output: Path,
        *,
        draft: bool,
        work_dir: Path,
        token: CancellationToken | None,
        on_progress: RenderProgress | None = None,
    ) -> dict[str, Any]:
        project_dir = Path(project["_dir"])
        timeline = project.get("timeline", {})
        captions = dict(timeline.get("captions") or {})
        width, height, fps, total = build.width, build.height, build.fps, build.total_duration
        groups = _captions_groups(project, width, height)
        captions_active = bool(captions.get("enabled")) and bool(groups)
        trimmed: list[dict[str, Any]] = []
        for group in groups:
            if group["start"] >= total - 0.05:
                continue
            g = dict(group)
            g["end"] = min(g["end"], total)
            if g["end"] - g["start"] > 0.08:
                trimmed.append(g)
        groups = trimmed
        graphics = [g for g in timeline.get("graphics", []) if float(g.get("duration", 0.0)) > 0.1]
        style = str(captions.get("style", "glass"))
        position = str(captions.get("position", "bottom"))
        uppercase = bool(captions.get("uppercase", True))
        accent = captions.get("accent") or "#4C8DFF"
        ass_text = build_ass(
            groups,
            style=style,
            width=width,
            height=height,
            position=position,
            uppercase=uppercase,
            accent=accent,
            captions_enabled=captions_active,
            graphics=graphics,
        )
        write_ass(work_dir / "captions.ass", ass_text)
        fonts_dir = work_dir / "fonts"
        fonts_dir.mkdir(parents=True, exist_ok=True)
        bundled_fonts = Path(__file__).resolve().parents[1] / "resources" / "fonts"
        for font_name in ("InterVariable.ttf", "InstrumentSerif-Regular.ttf", "InstrumentSerif-Italic.ttf"):
            if (bundled_fonts / font_name).exists():
                shutil.copy2(bundled_fonts / font_name, fonts_dir / font_name)

        args: list[str] = ["-i", str(build.base_with_audio)]
        overlays = timeline.get("overlays", [])
        overlay_inputs: list[dict[str, Any]] = []
        for overlay in overlays:
            rel = overlay.get("source")
            if not rel:
                continue
            src = resolve_inside(project_dir, rel)
            if not src.exists():
                raise RenderError(f"Missing overlay asset: {rel}")
            args += ["-i", str(src)]
            overlay_inputs.append(overlay)
        graph: list[str] = []
        current = "[0:v]"
        for i, overlay in enumerate(overlay_inputs):
            input_idx = i + 1
            target_w = _even(width * float(overlay.get("width_ratio", 0.14) or 0.14))
            start = float(overlay.get("start", 0.0))
            duration = float(overlay.get("duration", 1.0))
            end = min(total, start + duration)
            margin_x = int(round(width * 0.05))
            margin_y = int(round(height * 0.055))
            x_expr = {"left": str(margin_x), "center": "(W-w)/2", "right": f"W-w-{margin_x}"}.get(str(overlay.get("x", "right")), f"W-w-{margin_x}")
            y_expr = {"top": str(margin_y), "center": "(H-h)/2", "bottom": f"H-h-{int(round(height * 0.08))}"}.get(str(overlay.get("y", "top")), str(margin_y))
            opacity = max(0.0, min(1.0, float(overlay.get("opacity", 1.0) if overlay.get("opacity") is not None else 1.0)))
            graph.append(f"[{input_idx}:v]scale={target_w}:-2:flags=lanczos,format=rgba,colorchannelmixer=aa={opacity:.3f}[ov{i}]")
            label = f"[vov{i}]"
            graph.append(f"{current}[ov{i}]overlay=x={x_expr}:y={y_expr}:enable='between(t,{start:.3f},{end:.3f})'{label}")
            current = label
        graph.append(f"{current}ass=captions.ass:fontsdir=fonts,format=yuv420p[vout]")
        crf = 24 if draft else 18
        preset = "veryfast" if draft else "medium"
        args += [
            "-filter_complex",
            ";".join(graph),
            "-map",
            "[vout]",
            "-map",
            "0:a:0",
            "-c:v",
            "libx264",
            "-preset",
            preset,
            "-crf",
            str(crf),
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(fps),
            "-c:a",
            "copy",
            "-t",
            f"{total:.6f}",
            "-movflags",
            "+faststart",
            str(output),
        ]
        await run_ffmpeg(args, duration=total, token=token, cwd=work_dir, on_progress=lambda p, s: _emit(on_progress, p, "FFmpeg render"))
        bottom_safe = int(round(height * (0.18 if height > width * 1.15 else 0.11)))
        top_safe = int(round(height * 0.10))
        layout = {
            "canvas": {"width": width, "height": height, "fps": fps, "duration": total},
            "enabled": bool(groups) and bool(captions.get("enabled")),
            "style": style,
            "position": position,
            "count": len(groups),
            "safe_margin_bottom_px": bottom_safe,
            "safe_margin_top_px": top_safe,
            "title_safe": {
                "left": int(round(width * 0.10)),
                "right": int(round(width * 0.10)),
                "top": top_safe,
                "bottom": int(round(height * 0.10)),
            },
            "groups": [{"index": g["index"], "start": g["start"], "end": g["end"], "text": g["text"]} for g in groups],
        }
        return {"layout": layout, "engine": "ffmpeg", "check_ok": None}

    # ------------------------------------------------------------------
    # Preview
    # ------------------------------------------------------------------
    async def render_preview(
        self,
        project: dict[str, Any],
        *,
        token: CancellationToken | None = None,
        on_progress: RenderProgress | None = None,
        scale: float = 0.5,
    ) -> dict[str, Any]:
        project_dir = Path(project["_dir"])
        reflow_timeline(project)
        if not project["timeline"].get("clips"):
            raise RenderError("The timeline has no clips. Import media and add clips before building a preview.")
        settings = project.get("settings", {})
        width = _even(int(settings.get("width", 1920)) * max(0.25, min(1.0, scale)))
        height = _even(int(settings.get("height", 1080)) * max(0.25, min(1.0, scale)))
        fps = int(settings.get("fps", 30) or 30)
        stamp = timestamp_slug()
        preview_path = project_dir / "previews" / f"preview_{stamp}.mp4"
        poster_path = preview_path.with_suffix(".jpg")
        work_dir = project_dir / "previews" / "_work" / f"preview_{stamp}"
        work_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()

        def builder_progress(p: float, label: str) -> None:
            _emit(on_progress, 2.0 + p * 0.50, label)

        _emit(on_progress, 1.0, "Compiling timeline (draft)")
        try:
            build = await build_base(
                project,
                work_dir,
                width=width,
                height=height,
                fps=fps,
                draft=True,
                token=token,
                on_progress=builder_progress,
            )
            _emit(on_progress, 54.0, "Generating motion graphics composition")
            comp_dir = work_dir / "hyperframes"
            comp_info = generate_master_composition(project, build, comp_dir, draft=True)
            engine_used = "ffmpeg"
            check_ok: bool | None = None
            check_errors: list[str] = []
            allow_fallback = bool(settings.get("allow_ffmpeg_fallback", True))
            rendered = False
            if self.engine.is_available():
                try:
                    _emit(on_progress, 58.0, "Checking HyperFrames composition")
                    check = await self.engine.check(comp_dir, token=token)
                    check_ok, check_errors = check_findings_summary(check)
                    if check_ok:
                        _emit(on_progress, 62.0, "Rendering preview with HyperFrames")
                        await self.engine.render(
                            comp_dir,
                            preview_path,
                            quality="draft",
                            fps=fps,
                            token=token,
                            on_progress=lambda p, m: _emit(on_progress, 62.0 + p * 0.34, m),
                        )
                        engine_used = "hyperframes"
                        rendered = True
                        layout = comp_info["layout"]
                    else:
                        log.warning("HyperFrames preview check failed: %s", check_errors)
                except OperationCancelled:
                    raise
                except Exception as exc:
                    log.warning("HyperFrames preview failed (%s); considering fallback", exc)
                    if not allow_fallback:
                        raise RenderError(f"HyperFrames preview failed: {exc}") from exc
                    check_errors = [str(exc)]
            if not rendered:
                if not allow_fallback:
                    raise RenderError(
                        "HyperFrames is not available and FFmpeg fallback is disabled. "
                        + ("; ".join(check_errors) if check_errors else "Install HyperFrames and Chromium (see Settings → Diagnostics).")
                    )
                _emit(on_progress, 63.0, "Rendering preview with FFmpeg fallback")
                fb_work = work_dir / "ffmpeg_fallback"
                fb_work.mkdir(parents=True, exist_ok=True)
                fallback = await self._ffmpeg_fallback(
                    project,
                    build,
                    preview_path,
                    draft=True,
                    work_dir=fb_work,
                    token=token,
                    on_progress=lambda p, m: _emit(on_progress, 63.0 + p * 0.32, m),
                )
                engine_used = "ffmpeg"
                layout = fallback["layout"]
                check_ok = None
            token and token.raise_if_cancelled()
            _emit(on_progress, 97.0, "Creating preview poster")
            await make_poster(preview_path, poster_path, width=1280, token=token)
            rel_preview = preview_path.relative_to(project_dir).as_posix()
            rel_poster = poster_path.relative_to(project_dir).as_posix()
            project.setdefault("render", {})["last_preview"] = rel_preview
            project["render"]["last_preview_poster"] = rel_poster
            project["render"]["last_preview_engine"] = engine_used
            entry = {
                "id": f"prev_{stamp}",
                "kind": "preview",
                "timestamp": utc_now(),
                "path": rel_preview,
                "poster": rel_poster,
                "engine": engine_used,
                "width": width,
                "height": height,
                "fps": fps,
                "duration": build.total_duration,
                "elapsed": round(time.time() - started, 2),
            }
            project["render"]["renders"].append(entry)
            if len(project["render"]["renders"]) > 60:
                project["render"]["renders"] = project["render"]["renders"][-60:]
            self.store.record_history(
                project,
                "preview_rendered",
                f"Built {width}×{height} preview with {engine_used}",
                {"preview": rel_preview, "engine": engine_used, "duration": build.total_duration},
            )
            _emit(on_progress, 100.0, "Preview ready")
            return {
                "preview": rel_preview,
                "preview_abs": str(preview_path),
                "poster": rel_poster,
                "poster_abs": str(poster_path),
                "engine": engine_used,
                "width": width,
                "height": height,
                "fps": fps,
                "duration": build.total_duration,
                "check_ok": check_ok,
                "check_errors": check_errors,
                "layout": layout,
            }
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Final render
    # ------------------------------------------------------------------
    async def render_final(
        self,
        project: dict[str, Any],
        *,
        token: CancellationToken | None = None,
        on_progress: RenderProgress | None = None,
    ) -> dict[str, Any]:
        project_dir = Path(project["_dir"])
        reflow_timeline(project)
        if not project["timeline"].get("clips"):
            raise RenderError("The timeline has no clips. Add media to the timeline before rendering the final video.")
        settings = project.get("settings", {})
        width = _even(int(settings.get("width", 1920)))
        height = _even(int(settings.get("height", 1080)))
        fps = int(settings.get("fps", 30) or 30)
        stamp = timestamp_slug()
        slug = slugify(project.get("name", "project"))
        exports_dir = project_dir / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)
        export_path = exports_dir / f"{slug}_{stamp}.mp4"
        poster_path = export_path.with_suffix(".jpg")
        bundle_path = exports_dir / f"{slug}_{stamp}_project.zip"
        work_dir = project_dir / "renders" / f"_work_{stamp}"
        work_dir.mkdir(parents=True, exist_ok=True)
        started = time.time()
        allow_fallback = bool(settings.get("allow_ffmpeg_fallback", True))

        def builder_progress(p: float, label: str) -> None:
            _emit(on_progress, 2.0 + p * 0.42, label)

        _emit(on_progress, 1.0, "Compiling final timeline")
        try:
            build = await build_base(
                project,
                work_dir,
                width=width,
                height=height,
                fps=fps,
                draft=False,
                token=token,
                on_progress=builder_progress,
            )
            token and token.raise_if_cancelled()
            _emit(on_progress, 46.0, "Writing editable HyperFrames master project")
            hf_dir = project_dir / "hyperframes"
            if hf_dir.exists():
                # Preserve user notes if present; only generated files live here.
                for item in ("index.html", "hyperframes.json", "layout.json", "auteur.json"):
                    target = hf_dir / item
                    if target.exists():
                        target.unlink()
            (hf_dir / "assets").mkdir(parents=True, exist_ok=True)
            comp_info = generate_master_composition(project, build, hf_dir, draft=False)
            layout = comp_info["layout"]
            engine_used = "ffmpeg"
            check_ok: bool | None = None
            check_errors: list[str] = []
            check_raw: dict[str, Any] = {}
            rendered = False

            if self.engine.is_available():
                try:
                    _emit(on_progress, 51.0, "Auditing composition with HyperFrames check")
                    check_raw = await self.engine.check(hf_dir, token=token)
                    check_ok, check_errors = check_findings_summary(check_raw)
                    if check_ok:
                        _emit(on_progress, 58.0, "Rendering final delivery with HyperFrames")
                        quality = "delivery" if settings.get("render_quality", "delivery") == "delivery" else "looks"
                        await self.engine.render(
                            hf_dir,
                            export_path,
                            quality=quality,
                            fps=fps,
                            token=token,
                            on_progress=lambda p, m: _emit(on_progress, 58.0 + p * 0.32, m),
                        )
                        engine_used = "hyperframes"
                        rendered = True
                    else:
                        log.warning("HyperFrames check failed: %s", check_errors)
                        if not allow_fallback:
                            raise RenderError(
                                "HyperFrames composition check failed: " + "; ".join(check_errors[:4])
                            )
                except OperationCancelled:
                    raise
                except RenderError:
                    raise
                except Exception as exc:
                    log.warning("HyperFrames final render failed (%s)", exc)
                    if not allow_fallback:
                        raise RenderError(f"HyperFrames final render failed: {exc}") from exc
                    check_errors = [str(exc)]
                    check_ok = False

            if not rendered:
                if not allow_fallback:
                    raise RenderError(
                        "HyperFrames is not available and FFmpeg fallback is disabled."
                        + ("; ".join(check_errors) if check_errors else " Install HyperFrames and Chromium.")
                    )
                _emit(on_progress, 59.0, "Rendering final delivery with FFmpeg fallback")
                fb_work = work_dir / "ffmpeg_fallback"
                fb_work.mkdir(parents=True, exist_ok=True)
                fallback = await self._ffmpeg_fallback(
                    project,
                    build,
                    export_path,
                    draft=False,
                    work_dir=fb_work,
                    token=token,
                    on_progress=lambda p, m: _emit(on_progress, 59.0 + p * 0.30, m),
                )
                engine_used = "ffmpeg"
                layout = fallback["layout"]
                check_ok = None

            token and token.raise_if_cancelled()
            _emit(on_progress, 90.0, "Running pre-delivery quality checks")
            report: QAReport = await verify_export(
                export_path,
                project,
                expected_duration=build.total_duration,
                width=width,
                height=height,
                fps=fps,
                captions_meta=layout,
                engine=engine_used,
                engine_check_ok=check_ok,
                audio_expected=_project_audio_expected(project, build),
                token=token,
            )
            _emit(on_progress, 96.0, "Generating poster and editable project bundle")
            try:
                await make_poster(export_path, poster_path, width=1600, token=token)
            except Exception as exc:
                log.warning("poster extraction failed: %s", exc)
            rel_export = export_path.relative_to(project_dir).as_posix()
            rel_poster = poster_path.relative_to(project_dir).as_posix() if poster_path.exists() else None
            bundle_rel = None
            try:
                bundle_rel = self._create_bundle(project, build, export_path, bundle_path, report).relative_to(project_dir).as_posix()
            except Exception as exc:
                log.warning("project bundle creation failed: %s", exc)

            external = await self._copy_external_exports([export_path, poster_path, bundle_path], project_dir)
            render_dict = project.setdefault("render", {})
            render_dict["last_export"] = rel_export
            render_dict["last_export_poster"] = rel_poster
            render_dict["last_bundle"] = bundle_rel
            render_dict["last_qa"] = report.to_dict()
            render_dict["last_export_engine"] = engine_used
            entry = {
                "id": f"render_{stamp}",
                "kind": "final",
                "timestamp": utc_now(),
                "path": rel_export,
                "poster": rel_poster,
                "bundle": bundle_rel,
                "engine": engine_used,
                "width": width,
                "height": height,
                "fps": fps,
                "duration": build.total_duration,
                "elapsed": round(time.time() - started, 2),
                "qa_ok": report.ok,
                "qa_failures": [c.id for c in report.failures],
            }
            render_dict["renders"].append(entry)
            if len(render_dict["renders"]) > 60:
                render_dict["renders"] = render_dict["renders"][-60:]
            self.store.record_history(
                project,
                "render_final",
                f"Rendered final with {engine_used} · QA {'passed' if report.ok else 'failed'}",
                {"export": rel_export, "bundle": bundle_rel, "qa_ok": report.ok, "failures": entry["qa_failures"]},
            )
            atomic_write_json(
                project_dir / "renders" / "last_render.json",
                {
                    "timestamp": utc_now(),
                    "engine": engine_used,
                    "export": rel_export,
                    "bundle": bundle_rel,
                    "duration": build.total_duration,
                    "size_bytes": export_path.stat().st_size if export_path.exists() else 0,
                    "elapsed": round(time.time() - started, 2),
                    "check_ok": check_ok,
                    "check_errors": check_errors,
                    "qa": report.to_dict(),
                },
            )
            _emit(on_progress, 100.0, "Final render complete" if report.ok else "Render finished with QA issues")
            return {
                "export": rel_export,
                "export_abs": str(export_path),
                "poster": rel_poster,
                "poster_abs": str(poster_path) if poster_path.exists() else None,
                "bundle": bundle_rel,
                "bundle_abs": str(bundle_path) if bundle_path.exists() else None,
                "engine": engine_used,
                "duration": build.total_duration,
                "width": width,
                "height": height,
                "fps": fps,
                "elapsed": round(time.time() - started, 2),
                "qa": report.to_dict(),
                "qa_ok": report.ok,
                "engine_check_ok": check_ok,
                "engine_check_errors": check_errors,
                "layout": layout,
                "external_exports": external,
            }
        except OperationCancelled:
            for partial in (export_path, poster_path, bundle_path):
                try:
                    if partial.exists():
                        partial.unlink()
                except OSError:
                    pass
            raise
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    # ------------------------------------------------------------------
    # Bundle + external exports
    # ------------------------------------------------------------------
    def _create_bundle(
        self,
        project: dict[str, Any],
        build: BuildResult,
        export_path: Path,
        bundle_path: Path,
        report: QAReport,
    ) -> Path:
        project_dir = Path(project["_dir"])
        bundle_path.parent.mkdir(parents=True, exist_ok=True)
        readme = (
            f"{project.get('name', 'Project')}\n"
            f"{'=' * len(str(project.get('name', 'Project')))}\n\n"
            "This bundle contains:\n"
            "  video.mp4                  Final rendered video\n"
            "  editable-project/          Editable HyperFrames master composition\n"
            "  project.json               Auteur project configuration and timeline\n"
            "  subtitles/                 SRT/VTT captions (if generated)\n"
            "  transcripts/               Whisper transcripts (if generated)\n"
            "  memory/                    Persistent project memory\n\n"
            "To re-render the editable HyperFrames project on a machine with Node.js 22.19+,\n"
            "FFmpeg and HyperFrames installed:\n\n"
            "  cd editable-project\n"
            "  npx hyperframes render -o re-export.mp4 --quality delivery\n\n"
            f"Rendered: {utc_now()}\n"
            f"Resolution: {build.width}x{build.height} @ {build.fps} fps\n"
            f"Duration: {build.total_duration:.2f}s\n"
            f"Quality gate: {'PASSED' if report.ok else 'FAILED'}\n"
        )
        with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
            archive.writestr("README.txt", readme)
            if export_path.exists():
                archive.write(export_path, "video.mp4")
            project_file = project_dir / "project.json"
            if project_file.exists():
                archive.write(project_file, "project.json")
            hf_dir = project_dir / "hyperframes"
            for item in hf_dir.rglob("*"):
                if item.is_file() and ".hyperframes" not in item.parts:
                    archive.write(item, f"editable-project/{item.relative_to(hf_dir).as_posix()}")
            for folder, prefix in (("transcripts", "transcripts"), ("assets/subtitles", "subtitles"), ("memory", "memory")):
                base = project_dir / folder
                if not base.exists():
                    continue
                for item in base.iterdir():
                    if item.is_file() and item.suffix.lower() in {".json", ".srt", ".vtt", ".ass", ".txt", ".md"}:
                        archive.write(item, f"{prefix}/{item.name}")
        return bundle_path

    async def _copy_external_exports(self, paths: list[Path], project_dir: Path) -> list[str]:
        target_dir = None
        env = os.environ.get("AUTEUR_EXPORT_DIR")
        if env:
            target_dir = Path(env).expanduser()
        if not target_dir:
            return []
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            copied: list[str] = []
            for path in paths:
                if path.exists():
                    dest = target_dir / path.name
                    shutil.copy2(path, dest)
                    copied.append(str(dest))
            return copied
        except Exception as exc:
            log.warning("could not copy to AUTEUR_EXPORT_DIR: %s", exc)
            return []
