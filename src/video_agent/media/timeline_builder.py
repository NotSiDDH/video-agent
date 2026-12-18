"""Compile the editable project timeline into normalized media assets.

The builder is deliberately staged:

1. Each clip is normalized into a constant-frame-rate, target-resolution segment
   (trim, speed, reframe/fit, per-clip audio).
2. Segments are joined with FFmpeg ``xfade``/``acrossfade`` or ``concat`` to
   produce a silent base video and a clip-audio stem.
3. External audio tracks (music, voiceover, SFX) are trimmed, looped, faded
   and mixed with optional sidechain ducking, then loudness-normalized.
4. Video and mixed audio are muxed together.

On top of these assets, the HyperFrames master composition (or the FFmpeg
fallback) adds titles, motion graphics, logo overlays and animated captions.
"""

from __future__ import annotations

import asyncio
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..cancellation import CancellationToken
from ..logging_setup import get_logger
from ..project import clip_raw_duration, reflow_timeline, resolve_audio_window, timeline_duration
from ..utils import resolve_inside
from .ffmpeg import MediaProcessError, probe_media_async, run_ffmpeg

log = get_logger("timeline")

BuildProgress = Callable[[float, str], None]


class TimelineBuildError(RuntimeError):
    pass


@dataclass
class BuildResult:
    work_dir: Path
    base_video: Path
    clip_audio: Path
    mix_audio: Path
    base_with_audio: Path
    total_duration: float
    width: int
    height: int
    fps: int
    draft: bool
    has_voice: bool = False
    has_music: bool = False
    has_any_audio_source: bool = False
    audio_tracks: list[dict[str, Any]] = field(default_factory=list)
    segments: list[Path] = field(default_factory=list)
    clip_durations: list[float] = field(default_factory=list)


def _even(value: float) -> int:
    return max(2, int(round(value / 2.0)) * 2)


def atempo_chain(speed: float) -> str:
    speed = max(0.1, min(8.0, float(speed)))
    if abs(speed - 1.0) < 1e-4:
        return ""
    parts: list[str] = []
    remaining = speed
    while remaining > 2.0:
        parts.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        parts.append("atempo=0.5")
        remaining /= 0.5
    parts.append(f"atempo={remaining:.6f}")
    return ",".join(parts)


def _progress(callback: BuildProgress | None, pct: float, label: str) -> None:
    if callback:
        try:
            callback(max(0.0, min(100.0, pct)), label)
        except Exception:
            pass


def _clip_source_info(clip: dict[str, Any], project_dir: Path) -> tuple[Path, str]:
    rel = clip.get("source")
    if not rel:
        raise TimelineBuildError(f"Clip {clip.get('id')} has no source")
    path = resolve_inside(project_dir, rel)
    if not path.exists():
        raise TimelineBuildError(f"Missing media referenced by clip '{clip.get('name', clip.get('id'))}': {rel}")
    kind = clip.get("kind") or ("image" if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"} else "video")
    return path, kind


def _fit_filters(clip: dict[str, Any], width: int, height: int) -> str:
    fit = clip.get("fit", "cover")
    zoom = max(1.0, float(clip.get("zoom", 1.0) or 1.0))
    if fit == "contain":
        return (
            f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,"
            f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=0x0B0C0F,setsar=1"
        )
    # Default: cover (smart crop with adjustable focus). "blend" falls back to cover.
    zw, zh = _even(width * zoom), _even(height * zoom)
    fx = float(clip.get("focus_x", 0.5) if clip.get("focus_x") is not None else 0.5)
    fy = float(clip.get("focus_y", 0.5) if clip.get("focus_y") is not None else 0.5)
    return (
        f"scale={zw}:{zh}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height}:(iw-ow)*{fx:.4f}:(ih-oh)*{fy:.4f},setsar=1"
    )


async def _build_clip_segment(
    clip: dict[str, Any],
    project_dir: Path,
    work_dir: Path,
    index: int,
    *,
    width: int,
    height: int,
    fps: int,
    draft: bool,
    token: CancellationToken | None,
    probe_cache: dict[str, dict[str, Any]],
) -> tuple[Path, float]:
    source_path, kind = _clip_source_info(clip, project_dir)
    source_key = str(source_path)
    if source_key not in probe_cache:
        probe_cache[source_key] = await probe_media_async(source_path, token=token)
    info = probe_cache[source_key]
    is_image = kind == "image" or info.get("kind") == "image"
    source_in = float(clip.get("in", 0.0) or 0.0)
    source_out = float(clip.get("out", 0.0) or 0.0)
    speed = max(0.1, float(clip.get("speed", 1.0) or 1.0))
    if is_image:
        source_in = 0.0
    raw_duration = clip_raw_duration(clip)
    effective = raw_duration
    volume = max(0.0, float(clip.get("volume", 1.0) if clip.get("volume") is not None else 1.0))
    output = work_dir / f"clip_{index:03d}.mp4"
    preset = "veryfast" if draft else "fast"
    base_crf = 27 if draft else 17

    args: list[str] = []
    if is_image:
        args += [
            "-loop",
            "1",
            "-framerate",
            str(fps),
            "-t",
            f"{raw_duration + 0.75:.4f}",
            "-i",
            str(source_path),
        ]
    else:
        args += ["-i", str(source_path)]

    v_chain = [
        f"trim=start={source_in:.5f}:end={source_out:.5f}",
        f"setpts=(PTS-STARTPTS)/{speed:.6f}",
        f"fps={fps}",
        "setsar=1",
        _fit_filters(clip, width, height),
        "format=yuv420p",
        f"trim=duration={effective:.6f}",
        "setpts=PTS-STARTPTS",
    ]
    graph: list[str] = [f"[0:v]{','.join(v_chain)}[v]"]

    source_has_audio = (not is_image) and bool(info.get("has_audio"))
    if source_has_audio:
        a_chain = [f"atrim=start={source_in:.5f}:end={source_out:.5f}", "asetpts=PTS-STARTPTS"]
        tempo = atempo_chain(speed)
        if tempo:
            a_chain.append(tempo)
        a_chain += [
            f"volume={volume:.5f}",
            "aresample=48000",
            "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo",
            f"apad=whole_dur={effective:.6f}",
            f"atrim=duration={effective:.6f}",
            "asetpts=PTS-STARTPTS",
        ]
        graph.append(f"[0:a]{','.join(a_chain)}[a]")
    else:
        graph.append(
            f"anullsrc=r=48000:cl=stereo,atrim=duration={effective:.6f},asetpts=PTS-STARTPTS[a]"
        )

    args += [
        "-filter_complex",
        ";".join(graph),
        "-map",
        "[v]",
        "-map",
        "[a]",
        "-t",
        f"{effective:.6f}",
        "-r",
        str(fps),
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(base_crf),
        "-pix_fmt",
        "yuv420p",
        "-profile:v",
        "high",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-movflags",
        "+faststart",
        str(output),
    ]
    try:
        await run_ffmpeg(args, duration=effective, token=token)
    except MediaProcessError as exc:
        raise TimelineBuildError(f"Failed to prepare clip {index + 1}: {exc}") from exc
    return output, effective


async def _combine_segments(
    segments: list[Path],
    durations: list[float],
    clips: list[dict[str, Any]],
    work_dir: Path,
    *,
    fps: int,
    total: float,
    draft: bool,
    token: CancellationToken | None,
) -> tuple[Path, Path]:
    base_video = work_dir / "base_video.mp4"
    clip_audio = work_dir / "clip_audio.wav"
    preset = "veryfast" if draft else "fast"
    base_crf = 24 if draft else 15

    if len(segments) == 1:
        args = [
            "-i",
            str(segments[0]),
            "-map",
            "0:v:0",
            "-c:v",
            "copy",
            "-an",
            "-movflags",
            "+faststart",
            str(base_video),
            "-map",
            "0:a:0",
            "-vn",
            "-c:a",
            "pcm_s16le",
            "-ar",
            "48000",
            "-ac",
            "2",
            f"-t",
            f"{total:.6f}",
            str(clip_audio),
        ]
        await run_ffmpeg(args, duration=total, token=token)
        return base_video, clip_audio

    args = []
    for segment in segments:
        args += ["-i", str(segment)]
    graph: list[str] = []
    cur_v, cur_a = "[0:v]", "[0:a]"
    cur_dur = durations[0]
    for i in range(1, len(segments)):
        trans = (clips[i - 1].get("transition") or {})
        kind = str(trans.get("type", "none") or "none")
        d = float(trans.get("duration", 0.0) or 0.0)
        nv, na = f"[v{i}]", f"[a{i}]"
        if kind != "none" and d > 0.01:
            offset = max(0.0, cur_dur - d)
            graph.append(
                f"{cur_v}[{i}:v]xfade=transition={kind}:duration={d:.5f}:offset={offset:.5f}{nv}"
            )
            graph.append(f"{cur_a}[{i}:a]acrossfade=d={d:.5f}:c1=tri:c2=tri{na}")
            cur_dur = cur_dur + durations[i] - d
        else:
            graph.append(f"{cur_v}[{i}:v]concat=n=2:v=1:a=0{nv}")
            graph.append(f"{cur_a}[{i}:a]concat=n=2:v=0:a=1{na}")
            cur_dur = cur_dur + durations[i]
        cur_v, cur_a = nv, na
    args += [
        "-filter_complex",
        ";".join(graph),
        "-map",
        cur_v,
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        preset,
        "-crf",
        str(base_crf),
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-t",
        f"{total:.6f}",
        "-movflags",
        "+faststart",
        str(base_video),
        "-map",
        cur_a,
        "-vn",
        "-c:a",
        "pcm_s16le",
        "-ar",
        "48000",
        "-ac",
        "2",
        "-t",
        f"{total:.6f}",
        str(clip_audio),
    ]
    try:
        await run_ffmpeg(args, duration=total, token=token)
    except MediaProcessError as exc:
        raise TimelineBuildError(
            f"Could not combine clips (check transitions and clip durations): {exc}"
        ) from exc
    return base_video, clip_audio


async def _render_audio_track(
    track: dict[str, Any],
    project_dir: Path,
    work_dir: Path,
    index: int,
    *,
    total: float,
    probe_cache: dict[str, dict[str, Any]],
    token: CancellationToken | None,
) -> tuple[Path | None, dict[str, Any]]:
    rel = track.get("source")
    if not rel:
        return None, track
    path = resolve_inside(project_dir, rel)
    if not path.exists():
        raise TimelineBuildError(f"Missing audio asset: {rel}")
    key = str(path)
    if key not in probe_cache:
        probe_cache[key] = await probe_media_async(path, token=token)
    info = probe_cache[key]
    if not info.get("has_audio"):
        raise TimelineBuildError(f"Audio track has no audio stream: {rel}")
    window = resolve_audio_window(track, total, float(info.get("duration") or 0.0))
    active = window["active_duration"]
    if active <= 0.01:
        return None, track
    start = window["start"]
    source_in = window["source_in"]
    source_duration = float(info.get("duration") or 0.0)
    loop = bool(track.get("loop", False))
    raw_out = track.get("out")
    use_end: float | None = None
    if raw_out is not None:
        requested_out = float(raw_out)
        if requested_out <= source_duration + 0.05:
            use_end = max(source_in + 0.02, requested_out)
    elif not loop:
        use_end = None
    volume = max(0.0, float(track.get("volume", 0.4) if track.get("volume") is not None else 0.4))
    fade_in = max(0.0, min(active, float(track.get("fade_in", 0.0) or 0.0)))
    fade_out = max(0.0, min(active, float(track.get("fade_out", 0.0) or 0.0)))

    output = work_dir / f"audio_{index:02d}.wav"
    args: list[str] = []
    if loop:
        args += ["-stream_loop", "-1"]
    args += ["-i", str(path)]
    chain = [f"atrim=start={source_in:.5f}"]
    if use_end is not None:
        chain[0] += f":end={use_end:.5f}"
    chain += ["asetpts=PTS-STARTPTS", "aresample=48000", "aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo"]
    chain.append(f"volume={volume:.5f}")
    chain.append(f"atrim=duration={active:.6f}")
    chain.append("asetpts=PTS-STARTPTS")
    if fade_in > 0.001:
        chain.append(f"afade=t=in:st=0:d={fade_in:.4f}")
    if fade_out > 0.001:
        chain.append(f"afade=t=out:st={max(0.0, active - fade_out):.4f}:d={fade_out:.4f}")
    delay_ms = int(round(start * 1000))
    if delay_ms > 0:
        chain.append(f"adelay={delay_ms}:all=1")
    chain += [f"apad=whole_dur={total:.6f}", f"atrim=duration={total:.6f}", "asetpts=PTS-STARTPTS"]
    args += [
        "-filter_complex",
        f"[0:a]{','.join(chain)}[a]",
        "-map",
        "[a]",
        "-t",
        f"{total:.6f}",
        "-c:a",
        "pcm_s16le",
        "-ar",
        "48000",
        "-ac",
        "2",
        str(output),
    ]
    try:
        await run_ffmpeg(args, duration=total, token=token)
    except MediaProcessError as exc:
        raise TimelineBuildError(f"Failed to prepare audio track '{track.get('label') or rel}': {exc}") from exc
    return output, {**track, "_window": window, "_file": str(output)}


async def _mix_audio(
    work_dir: Path,
    total: float,
    *,
    clip_audio: Path,
    track_files: list[tuple[Path, dict[str, Any]]],
    project: dict[str, Any],
    token: CancellationToken | None,
) -> Path:
    output = work_dir / "mix.wav"
    inputs: list[Path] = [clip_audio]
    voice_indices: list[int] = []
    music_duck_indices: list[int] = []
    music_plain_indices: list[int] = []
    for path, track in track_files:
        idx = len(inputs)
        inputs.append(path)
        role = str(track.get("role", "music"))
        if role == "music":
            if track.get("duck_under_voice", False):
                music_duck_indices.append(idx)
            else:
                music_plain_indices.append(idx)
        else:
            voice_indices.append(idx)

    args: list[str] = []
    for path in inputs:
        args += ["-i", str(path)]
    graph: list[str] = []
    # Input 0 is always the clip audio stem.
    voice_inputs = [0, *voice_indices]
    if len(voice_inputs) == 1:
        graph.append("[0:a]aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo,anull[voice]")
        voice_label = "[voice]"
    else:
        for idx in voice_inputs:
            graph.append(f"[{idx}:a]anull[vin{idx}]")
        labels = "".join(f"[vin{idx}]" for idx in voice_inputs)
        graph.append(f"{labels}amix=inputs={len(voice_inputs)}:duration=longest:normalize=0,anull[voice]")
        voice_label = "[voice]"

    labels_to_mix: list[str] = [voice_label]
    if music_duck_indices:
        if len(music_duck_indices) == 1:
            src = music_duck_indices[0]
            graph.append(f"[{src}:a]anull[duckmusic]")
        else:
            for src in music_duck_indices:
                graph.append(f"[{src}:a]anull[mdi{src}]")
            labels = "".join(f"[mdi{src}]" for src in music_duck_indices)
            graph.append(f"{labels}amix=inputs={len(music_duck_indices)}:duration=longest:normalize=0,anull[duckmusic]")
        graph.append("[voice]asplit=2[voice_out][voice_sc]")
        graph.append(
            "[duckmusic][voice_sc]sidechaincompress=threshold=0.028:ratio=10:attack=20:release=380:makeup=1[ducked_music]"
        )
        labels_to_mix = ["[voice_out]", "[ducked_music]"]
    if music_plain_indices:
        if len(music_plain_indices) == 1:
            src = music_plain_indices[0]
            graph.append(f"[{src}:a]anull[plainmusic]")
        else:
            for src in music_plain_indices:
                graph.append(f"[{src}:a]anull[mpi{src}]")
            labels = "".join(f"[mpi{src}]" for src in music_plain_indices)
            graph.append(f"{labels}amix=inputs={len(music_plain_indices)}:duration=longest:normalize=0,anull[plainmusic]")
        labels_to_mix.append("[plainmusic]")

    target_lufs = float(project.get("settings", {}).get("audio_target_lufs", -16.0) or -16.0)
    if len(labels_to_mix) == 1:
        graph.append(
            f"{labels_to_mix[0]}loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11,aresample=48000,"
            f"atrim=duration={total:.6f},apad=whole_dur={total:.6f},alimiter=limit=0.97[aout]"
        )
    else:
        labels = "".join(labels_to_mix)
        graph.append(
            f"{labels}amix=inputs={len(labels_to_mix)}:duration=longest:normalize=0,"
            f"loudnorm=I={target_lufs:.1f}:TP=-1.5:LRA=11,aresample=48000,"
            f"atrim=duration={total:.6f},apad=whole_dur={total:.6f},alimiter=limit=0.97[aout]"
        )
    args += [
        "-filter_complex",
        ";".join(graph),
        "-map",
        "[aout]",
        "-t",
        f"{total:.6f}",
        "-c:a",
        "pcm_s16le",
        "-ar",
        "48000",
        "-ac",
        "2",
        str(output),
    ]
    try:
        await run_ffmpeg(args, duration=total, token=token)
    except MediaProcessError as exc:
        raise TimelineBuildError(f"Audio mix failed: {exc}") from exc
    return output


async def build_base(
    project: dict[str, Any],
    work_dir: str | Path,
    *,
    width: int | None = None,
    height: int | None = None,
    fps: int | None = None,
    draft: bool = False,
    token: CancellationToken | None = None,
    on_progress: BuildProgress | None = None,
) -> BuildResult:
    """Compile timeline clips and audio into normalized assets for overlay rendering."""
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    project_dir = Path(project["_dir"])
    settings = project.get("settings", {})
    width = _even(width or settings.get("width", 1920))
    height = _even(height or settings.get("height", 1080))
    fps = int(fps or settings.get("fps", 30) or 30)
    reflow_timeline(project)
    clips = project.get("timeline", {}).get("clips", [])
    if not clips:
        raise TimelineBuildError("The timeline has no clips. Add media to the timeline before rendering.")
    total = timeline_duration(project)
    if total <= 0.05:
        raise TimelineBuildError("Timeline duration is zero")

    probe_cache: dict[str, dict[str, Any]] = {}
    for media in project.get("media", []):
        if media.get("metadata"):
            rel = media.get("path")
            if rel:
                probe_cache[str((project_dir / rel).resolve())] = media["metadata"]

    _progress(on_progress, 2.0, "Checking media")
    clip_count = len(clips)
    segments: list[Path] = []
    durations: list[float] = []
    for i, clip in enumerate(clips):
        token and token.raise_if_cancelled()
        _progress(
            on_progress,
            5.0 + (i / clip_count) * 50.0,
            f"Preparing clip {i + 1} of {clip_count}: {clip.get('name') or clip.get('source')}",
        )
        segment, duration = await _build_clip_segment(
            clip,
            project_dir,
            work_dir,
            i,
            width=width,
            height=height,
            fps=fps,
            draft=draft,
            token=token,
            probe_cache=probe_cache,
        )
        segments.append(segment)
        durations.append(duration)

    token and token.raise_if_cancelled()
    _progress(on_progress, 58.0, "Assembling timeline")
    base_video, clip_audio = await _combine_segments(
        segments,
        durations,
        clips,
        work_dir,
        fps=fps,
        total=total,
        draft=draft,
        token=token,
    )

    tracks = project.get("timeline", {}).get("audio", [])
    usable_tracks = []
    for t in tracks:
        if float(t.get("volume", 0.4) if t.get("volume") is not None else 0.4) <= 0.0001:
            continue
        if t.get("muted"):
            continue
        usable_tracks.append(t)
    track_files: list[tuple[Path, dict[str, Any]]] = []
    for i, track in enumerate(usable_tracks):
        token and token.raise_if_cancelled()
        _progress(
            on_progress,
            65.0 + (i / max(1, len(usable_tracks))) * 18.0,
            f"Preparing audio: {track.get('label') or track.get('source')}",
        )
        path, resolved = await _render_audio_track(
            track, project_dir, work_dir, i, total=total, probe_cache=probe_cache, token=token
        )
        if path is not None:
            track_files.append((path, resolved))

    token and token.raise_if_cancelled()
    _progress(on_progress, 86.0, "Mixing audio")
    mix_audio = await _mix_audio(
        work_dir, total, clip_audio=clip_audio, track_files=track_files, project=project, token=token
    )

    _progress(on_progress, 93.0, "Muxing preview master")
    base_with_audio = work_dir / "base_with_audio.mp4"
    await run_ffmpeg(
        [
            "-i",
            str(base_video),
            "-i",
            str(mix_audio),
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-t",
            f"{total:.6f}",
            "-movflags",
            "+faststart",
            str(base_with_audio),
        ],
        duration=total,
        token=token,
    )

    has_music = any(str(t.get("role", "music")) == "music" for _, t in track_files)
    has_voice_tracks = any(str(t.get("role", "music")) != "music" for _, t in track_files)
    clip_has_audio = any(
        bool((probe_cache.get(str(resolve_inside(project_dir, c["source"]))) or {}).get("has_audio"))
        and float(c.get("volume", 1.0) if c.get("volume") is not None else 1.0) > 0.0001
        for c in clips
    )
    has_any_audio_source = clip_has_audio or bool(track_files)
    _progress(on_progress, 96.0, "Base timeline ready")
    return BuildResult(
        work_dir=work_dir,
        base_video=base_video,
        clip_audio=clip_audio,
        mix_audio=mix_audio,
        base_with_audio=base_with_audio,
        total_duration=total,
        width=width,
        height=height,
        fps=fps,
        draft=draft,
        has_voice=clip_has_audio or has_voice_tracks,
        has_music=has_music,
        has_any_audio_source=has_any_audio_source,
        audio_tracks=[t for _, t in track_files],
        segments=segments,
        clip_durations=durations,
    )
