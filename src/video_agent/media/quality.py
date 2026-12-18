"""Pre-delivery quality assurance for rendered videos."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..cancellation import CancellationToken
from ..utils import utc_now
from .analyzer import measure_loudness
from .ffmpeg import ffprobe_json, require_ffmpeg, run_process

BLACK_RE = re.compile(
    r"black_start:\s*([0-9.]+)\s+black_end:\s*([0-9.]+)(?:\s+black_duration:\s*([0-9.]+))?"
)


@dataclass
class QACheck:
    id: str
    label: str
    status: str  # pass | warn | fail
    detail: str


@dataclass
class QAReport:
    ok: bool
    file: str
    checked_at: str = field(default_factory=utc_now)
    checks: list[QACheck] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "file": self.file,
            "checked_at": self.checked_at,
            "checks": [asdict(c) for c in self.checks],
            "metrics": self.metrics,
        }

    @property
    def failures(self) -> list[QACheck]:
        return [c for c in self.checks if c.status == "fail"]

    @property
    def warnings(self) -> list[QACheck]:
        return [c for c in self.checks if c.status == "warn"]


def _expected_black_windows(project: dict[str, Any]) -> list[tuple[float, float]]:
    windows: list[tuple[float, float]] = []
    for clip in project.get("timeline", {}).get("clips", []):
        trans = clip.get("transition") or {}
        if str(trans.get("type", "")).lower() == "fadeblack":
            d = float(trans.get("duration", 0.0) or 0.0)
            boundary = float(clip.get("timeline_end", 0.0))
            windows.append((boundary - d * 0.55, boundary + d * 0.55))
    return windows


def _subtract_windows(
    segment: tuple[float, float], allowed: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    remaining = [segment]
    for a_start, a_end in allowed:
        next_remaining: list[tuple[float, float]] = []
        for s, e in remaining:
            if a_end <= s or a_start >= e:
                next_remaining.append((s, e))
                continue
            if a_start > s:
                next_remaining.append((s, min(a_start, e)))
            if a_end < e:
                next_remaining.append((max(a_end, s), e))
        remaining = next_remaining
    return [(s, e) for s, e in remaining if e - s > 0.05]


async def _decode_check(path: Path, token: CancellationToken | None) -> tuple[bool, str]:
    binary = require_ffmpeg()
    result = await run_process(
        [binary, "-hide_banner", "-nostdin", "-v", "error", "-i", str(path), "-f", "null", "-"],
        token=token,
        timeout=900,
    )
    err = result.stderr.strip()
    return result.returncode == 0 and not err, err[-500:]


async def _detect_black(path: Path, token: CancellationToken | None) -> list[dict[str, float]]:
    binary = require_ffmpeg()
    result = await run_process(
        [
            binary,
            "-hide_banner",
            "-nostdin",
            "-i",
            str(path),
            "-vf",
            "blackdetect=d=0.2:pix_th=0.10:pic_th=0.98",
            "-an",
            "-f",
            "null",
            "-",
        ],
        token=token,
        timeout=900,
    )
    segments: list[dict[str, float]] = []
    for line in result.stderr.splitlines():
        match = BLACK_RE.search(line)
        if not match:
            continue
        start = float(match.group(1))
        end = float(match.group(2))
        duration = float(match.group(3)) if match.group(3) else end - start
        segments.append({"start": round(start, 3), "end": round(end, 3), "duration": round(duration, 3)})
    return segments


async def verify_export(
    export_path: str | Path,
    project: dict[str, Any],
    *,
    expected_duration: float | None = None,
    width: int | None = None,
    height: int | None = None,
    fps: int | None = None,
    captions_meta: dict[str, Any] | None = None,
    engine: str = "hyperframes",
    engine_check_ok: bool | None = None,
    audio_expected: bool | None = None,
    token: CancellationToken | None = None,
) -> QAReport:
    """Verify a rendered file against the project configuration and content."""
    export_path = Path(export_path)
    project_dir = Path(project["_dir"])
    settings = project.get("settings", {})
    expected_duration = float(
        expected_duration if expected_duration is not None else project.get("timeline", {}).get("duration", 0.0)
    )
    width = int(width or settings.get("width", 1920))
    height = int(height or settings.get("height", 1080))
    fps = int(fps or settings.get("fps", 30) or 30)
    checks: list[QACheck] = []
    metrics: dict[str, Any] = {"engine": engine}

    def add(check_id: str, label: str, status: str, detail: str) -> None:
        checks.append(QACheck(check_id, label, status, detail))

    # 1. Output exists ---------------------------------------------------
    exists = export_path.exists() and export_path.is_file()
    size = export_path.stat().st_size if exists else 0
    if exists and size > 1024:
        add("output_exists", "Output file exists", "pass", f"{export_path.name} · {size / 1_048_576:.2f} MB")
    else:
        add("output_exists", "Output file exists", "fail", "Rendered file is missing or empty")
        return QAReport(ok=False, file=str(export_path), checks=checks, metrics=metrics)

    # 2. Probe + full decode --------------------------------------------
    fmt: dict[str, Any] = {}
    streams: list[dict[str, Any]] = []
    try:
        probe = await ffprobe_json(export_path, token=token)
        fmt = probe.get("format") or {}
        streams = probe.get("streams") or []
        add("probe", "Container and streams readable", "pass", f"{fmt.get('format_name', 'unknown')} · {fmt.get('nb_streams', len(streams))} streams")
    except Exception as exc:
        add("probe", "Container and streams readable", "fail", str(exc))
        return QAReport(ok=False, file=str(export_path), checks=checks, metrics=metrics)

    decode_ok, decode_err = await _decode_check(export_path, token)
    if decode_ok:
        add("plays", "Video decodes and plays cleanly", "pass", "Full decode completed without errors")
    else:
        add("plays", "Video decodes and plays cleanly", "fail", decode_err or "FFmpeg decode reported errors")

    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video:
        add("video_stream", "Video stream present", "fail", "No video stream found")
    else:
        vw, vh = int(video.get("width") or 0), int(video.get("height") or 0)
        metrics.update({"width": vw, "height": vh, "video_codec": video.get("codec_name")})
        if vw == width and vh == height:
            add("resolution", "Correct resolution and aspect ratio", "pass", f"{vw}×{vh} ({settings.get('aspect_ratio', 'custom')})")
        else:
            add("resolution", "Correct resolution and aspect ratio", "fail", f"Expected {width}×{height}, got {vw}×{vh}")
        sar = str(video.get("sample_aspect_ratio") or "1:1")
        if sar not in {"1:1", "0:1", "N/A"}:
            add("pixel_aspect", "Square pixels", "warn", f"Non-square sample aspect ratio {sar}")

    # 3. Duration --------------------------------------------------------
    format_duration = float(fmt.get("duration") or 0.0)
    metrics["duration"] = round(format_duration, 3)
    metrics["expected_duration"] = round(expected_duration, 3)
    tolerance = max(0.2, 3.0 / max(1, fps) + 0.05)
    if expected_duration <= 0:
        add("duration", "Duration matches timeline", "warn", "Timeline duration is unknown")
    elif abs(format_duration - expected_duration) <= tolerance:
        add("duration", "Duration matches timeline", "pass", f"{format_duration:.2f}s (timeline {expected_duration:.2f}s, ±{tolerance:.2f}s)")
    else:
        add("duration", "Duration matches timeline", "fail", f"Output is {format_duration:.2f}s but timeline expects {expected_duration:.2f}s")

    # 4. Audio presence and sync ----------------------------------------
    if not audio:
        add("audio_present", "Audio stream present", "fail", "Rendered file has no audio stream")
    else:
        metrics["audio_codec"] = audio.get("codec_name")
        add("audio_present", "Audio stream present", "pass", f"{audio.get('codec_name')} · {audio.get('sample_rate')} Hz · {audio.get('channels')} ch")
        v_start = float(video.get("start_time") or 0.0) if video else 0.0
        a_start = float(audio.get("start_time") or 0.0)
        v_dur = float(video.get("duration") or format_duration) if video else format_duration
        a_dur = float(audio.get("duration") or format_duration)
        start_diff = abs(a_start - v_start)
        dur_diff = abs(a_dur - v_dur)
        metrics["audio_video_start_delta"] = round(start_diff, 4)
        metrics["audio_video_duration_delta"] = round(dur_diff, 4)
        if start_diff <= 0.1 and dur_diff <= 0.35:
            add("audio_sync", "Audio is synchronized with video", "pass", f"Start offset {start_diff*1000:.0f} ms · duration delta {dur_diff*1000:.0f} ms")
        else:
            add("audio_sync", "Audio is synchronized with video", "fail", f"Start offset {start_diff*1000:.0f} ms; audio/video duration delta {dur_diff*1000:.0f} ms")
        try:
            loud = await measure_loudness(export_path, token=token)
            metrics["loudness"] = loud
            lufs = loud.get("integrated_lufs")
            mean_db = loud.get("mean_db")
            should_have_audio = audio_expected
            if should_have_audio is None:
                timeline_audio = project.get("timeline", {}).get("audio", [])
                should_have_audio = bool(timeline_audio) or any(
                    bool((m.get("metadata") or {}).get("has_audio")) for m in project.get("media", [])
                )
            is_silent = (lufs is not None and lufs <= -55.0) or (lufs is None and mean_db is not None and mean_db <= -60.0)
            if is_silent and should_have_audio:
                add("audio_levels", "Audio is audible", "fail", f"Audio appears silent (integrated {lufs if lufs is not None else mean_db} LUFS/dB)")
            elif is_silent and not should_have_audio:
                add("audio_levels", "Audio is audible", "warn", "No audio sources were added; the audio track is silent")
            else:
                level_desc = f"{lufs:.1f} LUFS" if lufs is not None else f"{mean_db} dB"
                if lufs is not None and (lufs > -8.0 or lufs < -30.0):
                    add("audio_levels", "Audio is audible", "warn", f"Loudness {level_desc} is outside the typical -24 to -10 LUFS range")
                else:
                    add("audio_levels", "Audio is audible", "pass", f"Integrated loudness {level_desc}; peak {loud.get('true_peak_db', 'n/a')} dBFS")
        except Exception as exc:
            add("audio_levels", "Audio is audible", "warn", f"Could not measure loudness: {exc}")

    # 5. Captions --------------------------------------------------------
    captions = project.get("timeline", {}).get("captions", {})
    if captions.get("enabled"):
        meta = captions_meta or {}
        count = int(meta.get("count", meta.get("captions", {}).get("count", 0)) or 0)
        groups = meta.get("groups") or meta.get("captions", {}).get("groups") or []
        if meta.get("enabled") is False and count == 0:
            add("captions", "Captions are styled and positioned", "fail", "Captions are enabled but no transcript was available to generate captions")
        elif count <= 0:
            add("captions", "Captions are styled and positioned", "fail", "Captions are enabled but no caption groups were produced")
        else:
            safe_ok = True
            detail_parts = [f"{count} caption groups"]
            if meta:
                title_safe = meta.get("title_safe") or meta.get("captions", {}).get("title_safe") or {}
                position = str(meta.get("position") or meta.get("captions", {}).get("position") or captions.get("position", "bottom"))
                canvas = meta.get("canvas") or {}
                h = int(canvas.get("height") or height)
                if position == "bottom" and title_safe:
                    margin = int(meta.get("safe_margin_bottom_px") or meta.get("captions", {}).get("safe_margin_bottom_px") or 0)
                    if margin < int(round(h * 0.10)):
                        safe_ok = False
                    detail_parts.append(f"{position} margin {margin}px (title-safe ≥{int(round(h * 0.10))}px)")
                elif position == "top" and title_safe:
                    margin = int(meta.get("safe_margin_top_px") or meta.get("captions", {}).get("safe_margin_top_px") or 0)
                    if margin < int(round(h * 0.10)):
                        safe_ok = False
                    detail_parts.append(f"top margin {margin}px")
                else:
                    detail_parts.append(f"{position} placement")
                detail_parts.append(f"style '{meta.get('style') or meta.get('captions', {}).get('style') or captions.get('style', 'glass')}'")
            # Ensure caption timings fit the programme.
            overrun = [g for g in groups if float(g.get("end", 0.0)) > expected_duration + 0.15]
            if overrun:
                safe_ok = False
                detail_parts.append(f"{len(overrun)} groups extend past the video end")
            if engine == "hyperframes" and engine_check_ok is False:
                safe_ok = False
                detail_parts.append("HyperFrames layout check did not pass")
            if safe_ok:
                add("captions", "Captions are styled and positioned", "pass", " · ".join(detail_parts))
            else:
                add("captions", "Captions are styled and positioned", "fail", " · ".join(detail_parts) or "Caption layout validation failed")
    else:
        add("captions", "Captions are styled and positioned", "pass", "Captions are disabled for this project")

    # 6. Missing media references ---------------------------------------
    missing: list[str] = []
    for clip in project.get("timeline", {}).get("clips", []):
        rel = clip.get("source")
        if rel and not (project_dir / rel).exists():
            missing.append(rel)
    for overlay in project.get("timeline", {}).get("overlays", []):
        rel = overlay.get("source")
        if rel and not (project_dir / rel).exists():
            missing.append(rel)
    for track in project.get("timeline", {}).get("audio", []):
        rel = track.get("source")
        if rel and not (project_dir / rel).exists():
            missing.append(rel)
    if captions.get("enabled") and captions.get("transcript"):
        if not (project_dir / captions["transcript"]).exists():
            missing.append(captions["transcript"])
    if missing:
        add("media_references", "No missing media", "fail", "Missing: " + ", ".join(sorted(set(missing))[:5]))
    else:
        add("media_references", "No missing media", "pass", "All timeline, overlay, audio and caption sources resolve")

    # 7. Unexpected black frames ----------------------------------------
    try:
        black_segments = await _detect_black(export_path, token=token)
        allowed = _expected_black_windows(project)
        unexpected: list[dict[str, float]] = []
        for seg in black_segments:
            remaining = _subtract_windows((seg["start"], seg["end"]), allowed)
            if sum(e - s for s, e in remaining) >= 0.25:
                unexpected.append(seg)
        metrics["black_segments"] = black_segments
        if unexpected:
            desc = ", ".join(f"{b['start']:.2f}–{b['end']:.2f}s" for b in unexpected[:4])
            add("black_frames", "No unexpected black frames", "fail", f"Black segments detected: {desc}")
        else:
            add("black_frames", "No unexpected black frames", "pass", "No unintentional black frames ≥0.25s detected")
    except Exception as exc:
        add("black_frames", "No unexpected black frames", "warn", f"Black-frame scan unavailable: {exc}")

    # 8. Render completion ----------------------------------------------
    if engine == "hyperframes" and engine_check_ok is not None:
        if engine_check_ok:
            add("render_completed", "Render completed successfully", "pass", "HyperFrames render and composition check succeeded")
        else:
            add("render_completed", "Render completed successfully", "warn", "Rendered with HyperFrames, but the prior composition check reported findings")
    else:
        add("render_completed", "Render completed successfully", "pass", f"Render pipeline completed ({engine})")

    ok = not any(c.status == "fail" for c in checks)
    report = QAReport(ok=ok, file=str(export_path), checks=checks, metrics=metrics)
    return report


def format_qa_report(report: QAReport | dict[str, Any]) -> str:
    data = report.to_dict() if isinstance(report, QAReport) else report
    lines = [f"QA {'PASSED' if data.get('ok') else 'FAILED'} — {Path(data.get('file', '')).name}"]
    marks = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}
    for check in data.get("checks", []):
        lines.append(f"  [{marks.get(check.get('status'), '?')}] {check.get('label')}: {check.get('detail')}")
    return "\n".join(lines)
