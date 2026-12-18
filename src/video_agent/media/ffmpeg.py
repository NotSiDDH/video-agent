"""Async FFmpeg/FFprobe wrappers with progress, cancellation and logging."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..cancellation import CancellationToken, OperationCancelled
from ..logging_setup import get_logger
from ..utils import is_windows

log = get_logger("ffmpeg")

ProgressCallback = Callable[[float, float], None]  # (percent 0..100, seconds)


class MediaProcessError(RuntimeError):
    def __init__(self, message: str, command: list[str] | None = None, stderr: str = "") -> None:
        super().__init__(message)
        self.command = command or []
        self.stderr = stderr[-6000:]


@dataclass
class ProcessResult:
    returncode: int
    stdout: str
    stderr: str


_FFMPEG: str | None = None
_FFPROBE: str | None = None


def _env_bin(*names: str) -> str | None:
    for name in names:
        value = os.environ.get(name)
        if value:
            candidate = Path(value).expanduser()
            if candidate.exists():
                return str(candidate)
            found = shutil.which(value)
            if found:
                return found
    return None


def find_ffmpeg() -> str | None:
    global _FFMPEG
    env = _env_bin("AUTEUR_FFMPEG", "FFMPEG_BIN")
    if env:
        _FFMPEG = env
        return env
    if _FFMPEG and Path(_FFMPEG).exists():
        return _FFMPEG
    _FFMPEG = shutil.which("ffmpeg")
    return _FFMPEG


def find_ffprobe() -> str | None:
    global _FFPROBE
    env = _env_bin("AUTEUR_FFPROBE", "FFPROBE_BIN")
    if env:
        _FFPROBE = env
        return env
    if _FFPROBE and Path(_FFPROBE).exists():
        return _FFPROBE
    _FFPROBE = shutil.which("ffprobe")
    return _FFPROBE


def set_binary_paths(ffmpeg: str | None = None, ffprobe: str | None = None) -> None:
    """Allow the Settings page to override discovered binaries."""
    global _FFMPEG, _FFPROBE
    if ffmpeg is not None:
        _FFMPEG = ffmpeg or None
    if ffprobe is not None:
        _FFPROBE = ffprobe or None


def require_ffmpeg() -> str:
    binary = find_ffmpeg()
    if not binary:
        raise MediaProcessError(
            "FFmpeg was not found. Install FFmpeg and ensure it is on PATH, or set AUTEUR_FFMPEG."
        )
    return binary


def require_ffprobe() -> str:
    binary = find_ffprobe()
    if not binary:
        raise MediaProcessError(
            "FFprobe was not found. Install FFmpeg (which includes ffprobe) or set AUTEUR_FFPROBE."
        )
    return binary


def _popen_kwargs() -> dict[str, Any]:
    if is_windows():
        return {"creationflags": getattr(__import__("subprocess"), "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


async def _terminate_process(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    try:
        if is_windows():
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                proc.kill()
        else:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
                await proc.wait()
    except ProcessLookupError:
        pass


async def run_process(
    command: list[str],
    *,
    cwd: str | Path | None = None,
    token: CancellationToken | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    on_stdout_line: Callable[[str], None] | None = None,
    on_stderr_line: Callable[[str], None] | None = None,
) -> ProcessResult:
    """Run a subprocess asynchronously, streaming lines and supporting cancellation."""
    if token:
        token.raise_if_cancelled()
    log.debug("exec: %s", " ".join(command[:12]) + (" ..." if len(command) > 12 else ""))
    proc = await asyncio.create_subprocess_exec(
        *command,
        cwd=str(cwd) if cwd else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL,
        env=env,
        **_popen_kwargs(),
    )
    stdout_lines: list[str] = []
    stderr_lines: list[str] = []
    cancelled = False

    async def _read(stream: asyncio.StreamReader, sink: list[str], callback: Callable[[str], None] | None) -> None:
        while True:
            raw = await stream.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            sink.append(line)
            if len(sink) > 500:
                del sink[:250]
            if callback:
                try:
                    callback(line)
                except Exception:
                    pass

    def _on_cancel() -> None:
        nonlocal cancelled
        cancelled = True
        asyncio.create_task(_terminate_process(proc))

    remove_cancel = token.on_cancel(_on_cancel) if token else None
    readers = asyncio.gather(
        _read(proc.stdout, stdout_lines, on_stdout_line),  # type: ignore[arg-type]
        _read(proc.stderr, stderr_lines, on_stderr_line),  # type: ignore[arg-type]
    )
    try:
        if timeout:
            await asyncio.wait_for(asyncio.gather(proc.wait(), readers), timeout=timeout)
        else:
            await asyncio.gather(proc.wait(), readers)
    except asyncio.TimeoutError as exc:
        await _terminate_process(proc)
        raise MediaProcessError(f"Process timed out after {timeout}s", command, "\n".join(stderr_lines)) from exc
    except asyncio.CancelledError:
        await _terminate_process(proc)
        raise
    finally:
        if remove_cancel:
            remove_cancel()
        if not readers.done():
            readers.cancel()
    if cancelled or (token and token.cancelled):
        raise OperationCancelled("Operation cancelled")
    return ProcessResult(proc.returncode or 0, "\n".join(stdout_lines), "\n".join(stderr_lines))


async def run_ffmpeg(
    args: list[str],
    *,
    duration: float | None = None,
    token: CancellationToken | None = None,
    on_progress: ProgressCallback | None = None,
    cwd: str | Path | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
) -> ProcessResult:
    """Run FFmpeg with ``-progress pipe:1`` and report percentage progress."""
    binary = require_ffmpeg()
    command = [
        binary,
        "-hide_banner",
        "-nostdin",
        "-y",
        "-loglevel",
        "error",
        "-progress",
        "pipe:1",
        "-nostats",
        *args,
    ]
    current_seconds = 0.0
    last_report = 0.0

    def _on_line(line: str) -> None:
        nonlocal current_seconds, last_report
        if line.startswith("out_time_us="):
            try:
                current_seconds = int(line.split("=", 1)[1]) / 1_000_000
            except ValueError:
                return
        elif line.startswith("out_time_ms="):
            # FFmpeg's out_time_ms is actually microseconds.
            try:
                current_seconds = int(line.split("=", 1)[1]) / 1_000_000
            except ValueError:
                return
        if on_progress and duration and (line.startswith("progress=") or line.startswith("out_time_us=")):
            now = time.monotonic()
            if line.startswith("progress=") or now - last_report > 0.15:
                last_report = now
                pct = max(0.0, min(99.5, (current_seconds / duration) * 100.0))
                try:
                    on_progress(pct, current_seconds)
                except Exception:
                    pass

    result = await run_process(
        command,
        cwd=cwd,
        token=token,
        timeout=timeout,
        env=env,
        on_stdout_line=_on_line,
    )
    if result.returncode != 0:
        message = _friendly_ffmpeg_error(result.stderr)
        raise MediaProcessError(message, command, result.stderr)
    if on_progress:
        final_seconds = duration or current_seconds
        try:
            on_progress(100.0, final_seconds)
        except Exception:
            pass
    return result


def _friendly_ffmpeg_error(stderr: str) -> str:
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    if not lines:
        return "FFmpeg failed without an error message"
    priority = [ln for ln in lines if any(k in ln.lower() for k in ("error", "invalid", "no such file", "not found", "failed"))]
    return (priority or lines)[-1][:500]


async def ffprobe_json(path: str | Path, token: CancellationToken | None = None) -> dict[str, Any]:
    binary = require_ffprobe()
    command = [
        binary,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    result = await run_process(command, token=token, timeout=60)
    if result.returncode != 0:
        raise MediaProcessError(f"FFprobe could not read {Path(path).name}: {result.stderr.strip()[:300]}", command, result.stderr)
    try:
        return json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise MediaProcessError("FFprobe returned invalid JSON", command, result.stderr) from exc


def _fraction_to_float(value: str | None) -> float | None:
    if not value or value in {"0/0", "N/A"}:
        return None
    try:
        if "/" in value:
            num, den = value.split("/", 1)
            den_f = float(den)
            return float(num) / den_f if den_f else None
        return float(value)
    except (ValueError, ZeroDivisionError):
        return None


def _rotation_of(stream: dict[str, Any]) -> int:
    tags = stream.get("tags") or {}
    try:
        if "rotate" in tags:
            return int(float(tags["rotate"])) % 360
    except (TypeError, ValueError):
        pass
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            try:
                return int(float(side["rotation"])) % 360
            except (TypeError, ValueError):
                pass
    return 0


def _kind_from(probe: dict[str, Any], path: str | Path) -> str:
    has_video = any(s.get("codec_type") == "video" for s in probe.get("streams", []))
    has_audio = any(s.get("codec_type") == "audio" for s in probe.get("streams", []))
    if has_video and not has_audio:
        fmt = str(probe.get("format", {}).get("format_name", ""))
        vcodec = next((s.get("codec_name", "") for s in probe.get("streams", []) if s.get("codec_type") == "video"), "")
        ext = Path(path).suffix.lower()
        image_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
        if (
            ext in image_exts
            or "image2" in fmt
            or "pipe" == fmt
            or vcodec in {"png", "mjpeg", "webp", "bmp", "tiff"}
            and float(probe.get("format", {}).get("duration") or 0) <= 0.1
        ):
            return "image"
    if has_audio and not has_video:
        return "audio"
    if has_video:
        return "video"
    return "unknown"


def probe_media(path: str | Path) -> dict[str, Any]:
    """Blocking convenience probe used in worker threads where needed."""
    binary = require_ffprobe()
    import subprocess

    command = [binary, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    completed = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    if completed.returncode != 0:
        raise MediaProcessError(f"FFprobe could not read {Path(path).name}: {completed.stderr.strip()[:300]}", command, completed.stderr)
    return parse_probe(json.loads(completed.stdout or "{}"), path)


async def probe_media_async(path: str | Path, token: CancellationToken | None = None) -> dict[str, Any]:
    probe = await ffprobe_json(path, token=token)
    return parse_probe(probe, path)


def parse_probe(probe: dict[str, Any], path: str | Path) -> dict[str, Any]:
    fmt = probe.get("format") or {}
    videos = [s for s in probe.get("streams", []) if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    audios = [s for s in probe.get("streams", []) if s.get("codec_type") == "audio"]
    kind = _kind_from(probe, path)
    duration = _fraction_to_float(fmt.get("duration"))
    if duration is None:
        durations = [float(s.get("duration") or 0) for s in videos + audios if s.get("duration")]
        duration = max(durations) if durations else 0.0
    info: dict[str, Any] = {
        "filename": Path(path).name,
        "path": str(path),
        "duration": round(float(duration or 0.0), 4),
        "size": int(fmt.get("size") or (Path(path).stat().st_size if Path(path).exists() else 0)),
        "bit_rate": int(float(fmt.get("bit_rate") or 0)),
        "format_name": fmt.get("format_name", ""),
        "has_video": bool(videos),
        "has_audio": bool(audios),
        "kind": kind,
        "video": None,
        "audio": None,
        "title": (fmt.get("tags") or {}).get("title") or Path(path).stem,
    }
    if videos:
        v = videos[0]
        width = int(v.get("width") or 0)
        height = int(v.get("height") or 0)
        rotation = _rotation_of(v)
        display_w, display_h = (height, width) if rotation in (90, 270) else (width, height)
        fps = _fraction_to_float(v.get("avg_frame_rate")) or _fraction_to_float(v.get("r_frame_rate")) or 0.0
        info["video"] = {
            "codec": v.get("codec_name"),
            "width": width,
            "height": height,
            "display_width": display_w,
            "display_height": display_h,
            "fps": round(fps, 4),
            "pix_fmt": v.get("pix_fmt"),
            "duration": _fraction_to_float(v.get("duration")) or round(float(duration or 0.0), 4),
            "rotation": rotation,
            "bit_rate": int(float(v.get("bit_rate") or 0)),
            "sample_aspect_ratio": v.get("sample_aspect_ratio", "1:1"),
        }
        if kind == "image":
            info["image"] = {"width": display_w, "height": display_h}
    if audios:
        a = audios[0]
        info["audio"] = {
            "codec": a.get("codec_name"),
            "sample_rate": int(float(a.get("sample_rate") or 0)),
            "channels": int(a.get("channels") or 0),
            "channel_layout": a.get("channel_layout"),
            "duration": _fraction_to_float(a.get("duration")) or round(float(duration or 0.0), 4),
            "bit_rate": int(float(a.get("bit_rate") or 0)),
        }
    if videos:
        info["video"]["fps"] = info["video"]["fps"] or 30.0
    return info


def parse_ffmpeg_time(line: str) -> float | None:
    """Parse FFmpeg stderr ``time=00:00:01.23`` for tools without progress output."""
    match = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
    if not match:
        return None
    h, m, s = match.groups()
    return int(h) * 3600 + int(m) * 60 + float(s)
