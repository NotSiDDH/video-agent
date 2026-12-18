"""Media intelligence: scene detection, silence/loudness analysis, beat tracking."""

from __future__ import annotations

import asyncio
import json
import math
import re
import tempfile
import wave
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from ..cancellation import CancellationToken, OperationCancelled
from ..logging_setup import get_logger
from ..utils import clamp
from .ffmpeg import (
    MediaProcessError,
    find_ffmpeg,
    probe_media_async,
    require_ffmpeg,
    run_ffmpeg,
    run_process,
)

log = get_logger("analyzer")

ProgressCallback = Callable[[float, float], None]


async def detect_scenes(
    path: str | Path,
    threshold: float = 0.35,
    *,
    token: CancellationToken | None = None,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Detect hard cuts with FFmpeg's scene score and return scene intervals."""
    binary = require_ffmpeg()
    info = await probe_media_async(path, token=token)
    duration = float(info.get("duration") or 0.0)
    threshold = float(clamp(threshold, 0.05, 0.95))
    video = info.get("video") or {}
    fps = float(video.get("fps") or 30.0)
    command = [
        binary,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(path),
        "-vf",
        f"select='gt(scene,{threshold:.3f})',showinfo",
        "-an",
        "-f",
        "null",
        "-",
    ]
    cut_times: list[float] = []
    pts_re = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")
    time_re = re.compile(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)")

    def _on_stderr(line: str) -> None:
        if "pts_time:" in line:
            match = pts_re.search(line)
            if match:
                try:
                    cut_times.append(float(match.group(1)))
                except ValueError:
                    pass
        elif on_progress and duration:
            tm = time_re.search(line)
            if tm:
                h, m, s = tm.groups()
                sec = int(h) * 3600 + int(m) * 60 + float(s)
                try:
                    on_progress(clamp(sec / duration * 100.0, 0.0, 99.0), sec)
                except Exception:
                    pass

    result = await run_process(command, token=token, on_stderr_line=_on_stderr)
    if result.returncode != 0:
        raise MediaProcessError("Scene detection failed", command, result.stderr)
    cuts: list[float] = []
    min_gap = max(0.15, 2.0 / fps)
    for t in sorted(cut_times):
        if t <= min_gap or (duration and t >= duration - 0.05):
            continue
        if not cuts or t - cuts[-1] >= min_gap:
            cuts.append(round(t, 3))
    boundaries = [0.0, *cuts, round(duration, 3)] if duration else [0.0, *cuts]
    scenes: list[dict[str, Any]] = []
    for i in range(len(boundaries) - 1):
        start, end = boundaries[i], boundaries[i + 1]
        if end - start < 0.05:
            continue
        scenes.append(
            {
                "index": len(scenes),
                "start": round(start, 3),
                "end": round(end, 3),
                "duration": round(end - start, 3),
            }
        )
    if on_progress:
        try:
            on_progress(100.0, duration)
        except Exception:
            pass
    return {
        "filename": info.get("filename"),
        "duration": duration,
        "fps": fps,
        "threshold": threshold,
        "cuts": cuts,
        "scenes": scenes,
        "scene_count": len(scenes),
    }


async def detect_silences(
    path: str | Path,
    noise_db: float = -35.0,
    min_duration: float = 0.45,
    *,
    token: CancellationToken | None = None,
    total_duration: float | None = None,
) -> dict[str, Any]:
    binary = require_ffmpeg()
    if total_duration is None:
        info = await probe_media_async(path, token=token)
        total_duration = float(info.get("duration") or 0.0)
        if not info.get("has_audio"):
            return {"silences": [], "total_silence": 0.0, "has_audio": False}
    command = [
        binary,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(path),
        "-vn",
        "-af",
        f"silencedetect=noise={noise_db:.1f}dB:d={min_duration:.2f}",
        "-f",
        "null",
        "-",
    ]
    result = await run_process(command, token=token)
    if result.returncode != 0:
        raise MediaProcessError("Silence detection failed", command, result.stderr)
    silences: list[dict[str, float]] = []
    current_start: float | None = None
    for line in result.stderr.splitlines():
        m = re.search(r"silence_start:\s*(-?[0-9.]+)", line)
        if m:
            current_start = max(0.0, float(m.group(1)))
            continue
        m = re.search(r"silence_end:\s*(-?[0-9.]+)", line)
        if m and current_start is not None:
            end = min(float(m.group(1)), total_duration or float(m.group(1)))
            if end > current_start:
                silences.append(
                    {
                        "start": round(current_start, 3),
                        "end": round(end, 3),
                        "duration": round(end - current_start, 3),
                    }
                )
            current_start = None
    if current_start is not None and total_duration and total_duration > current_start:
        silences.append(
            {
                "start": round(current_start, 3),
                "end": round(total_duration, 3),
                "duration": round(total_duration - current_start, 3),
            }
        )
    return {
        "silences": silences,
        "total_silence": round(sum(s["duration"] for s in silences), 3),
        "has_audio": True,
    }


async def measure_loudness(
    path: str | Path,
    *,
    token: CancellationToken | None = None,
) -> dict[str, Any]:
    binary = require_ffmpeg()
    command = [
        binary,
        "-hide_banner",
        "-nostdin",
        "-i",
        str(path),
        "-vn",
        "-af",
        "volumedetect,ebur128=peak=true",
        "-f",
        "null",
        "-",
    ]
    result = await run_process(command, token=token)
    if result.returncode != 0:
        raise MediaProcessError("Loudness measurement failed", command, result.stderr)
    stderr = result.stderr
    mean_match = re.search(r"mean_volume:\s*(-?[0-9.]+)\s*dB", stderr)
    max_match = re.search(r"max_volume:\s*(-?[0-9.]+)\s*dB", stderr)

    def _last(pattern: str) -> float | None:
        found = re.findall(pattern, stderr)
        return float(found[-1]) if found else None

    integrated = _last(r"I:\s*(-?[0-9.]+)\s*LUFS")
    lra = _last(r"LRA:\s*(-?[0-9.]+)\s*LU")
    true_peak = _last(r"Peak:\s*(-?[0-9.]+)\s*dBFS")
    return {
        "mean_db": float(mean_match.group(1)) if mean_match else integrated,
        "max_db": float(max_match.group(1)) if max_match else None,
        "integrated_lufs": integrated,
        "lra": lra,
        "true_peak_db": true_peak,
    }


async def _decode_pcm_mono(path: str | Path, sr: int = 22050, token: CancellationToken | None = None) -> np.ndarray:
    """Decode audio to a mono float32 numpy array using a temporary WAV."""
    with tempfile.TemporaryDirectory(prefix="auteur-pcm-") as tmp:
        wav_path = Path(tmp) / "audio.wav"
        await run_ffmpeg(
            ["-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-c:a", "pcm_s16le", str(wav_path)],
            token=token,
            timeout=300,
        )
        with wave.open(str(wav_path), "rb") as handle:
            frames = handle.readframes(handle.getnframes())
            samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
    return samples


def estimate_beats_from_samples(samples: np.ndarray, sr: int = 22050) -> dict[str, Any]:
    """Estimate tempo and beat positions with an onset-envelope autocorrelation."""
    if samples.size < sr * 0.5:
        return {"bpm": 0.0, "beats": [], "confidence": 0.0}
    hop = 512
    win = 1024
    n_frames = 1 + max(0, (len(samples) - win) // hop)
    if n_frames < 8:
        return {"bpm": 0.0, "beats": [], "confidence": 0.0}
    # Frame energy via cumulative sum (fast and avoids large strided copies).
    sq = samples.astype(np.float64) ** 2
    csum = np.concatenate([[0.0], np.cumsum(sq)])
    starts = np.arange(n_frames) * hop
    energy = np.sqrt(np.maximum(0.0, (csum[starts + win] - csum[starts]) / win))
    if energy.max() < 1e-5:
        return {"bpm": 0.0, "beats": [], "confidence": 0.0}
    log_e = np.log(energy + 1e-5)
    flux = np.maximum(0.0, np.diff(log_e))
    if flux.max() <= 1e-6:
        flux = np.maximum(0.0, energy[1:] - energy[:-1])
    # Remove slowly varying baseline.
    kernel = np.ones(43) / 43.0
    baseline = np.convolve(flux, kernel, mode="same")
    onset = np.maximum(0.0, flux - baseline)
    if onset.max() <= 1e-9:
        return {"bpm": 0.0, "beats": [], "confidence": 0.0}
    onset = onset / onset.max()
    fps_env = sr / hop
    # Two minutes of onset envelope is plenty for tempo estimation and keeps
    # autocorrelation fast on long recordings.
    tempo_env = onset[: int(fps_env * 120)]
    ac = np.correlate(tempo_env, tempo_env, mode="full")[len(tempo_env) - 1 :]
    ac[0] = 0.0
    best_bpm, best_score = 0.0, 0.0
    for bpm in np.arange(58.0, 182.0, 0.5):
        lag = 60.0 / bpm * fps_env
        if lag >= len(ac) - 1:
            continue
        score = 0.0
        for harmonic, weight in ((1, 1.0), (2, 0.55), (4, 0.25)):
            idx = int(round(lag * harmonic))
            if 1 <= idx < len(ac) - 1:
                score += weight * max(ac[idx - 1], ac[idx], ac[idx + 1])
        # Mild prior toward 100-130 BPM.
        prior = 1.0 + 0.08 * math.exp(-((bpm - 115.0) / 45.0) ** 2)
        score *= prior
        if score > best_score:
            best_score, best_bpm = float(score), float(bpm)
    if best_score <= 1e-6 or best_bpm <= 0:
        return {"bpm": 0.0, "beats": [], "confidence": 0.0}
    period = 60.0 / best_bpm * fps_env
    # Choose the phase that lands on the strongest onsets.
    phase_scores = []
    for phase in range(max(1, int(round(period)))):
        positions = np.round(phase + np.arange(0, 2000) * period).astype(int)
        positions = positions[positions < len(onset)]
        if positions.size:
            phase_scores.append((float(onset[positions].sum()), phase))
    best_phase = max(phase_scores)[1] if phase_scores else 0
    beats: list[float] = []
    k = 0
    duration = len(samples) / sr
    max_beats = 400
    while k < max_beats:
        frame = int(round(best_phase + k * period))
        t = frame * hop / sr
        if t > duration:
            break
        # Snap to the nearest local onset peak within a small window.
        window = max(1, int(round(period * 0.16)))
        lo, hi = max(0, frame - window), min(len(onset), frame + window + 1)
        if hi > lo and onset[lo:hi].max() > 0.05:
            local = lo + int(np.argmax(onset[lo:hi]))
            t = local * hop / sr
        if not beats or t > beats[-1] + 0.08:
            beats.append(round(t, 3))
        k += 1
    mean_ac = float(np.mean(ac[1 : min(len(ac) - 1, int(period * 8) + 1)])) if len(ac) > 8 else 1.0
    confidence = float(clamp(best_score / (5.0 + 1e-6), 0.0, 1.0))
    return {"bpm": round(best_bpm, 2), "beats": beats, "confidence": round(confidence, 3)}


async def estimate_beats(
    path: str | Path,
    *,
    token: CancellationToken | None = None,
) -> dict[str, Any]:
    samples = await _decode_pcm_mono(path, token=token)
    result = await asyncio.to_thread(estimate_beats_from_samples, samples, 22050)
    result["duration"] = round(len(samples) / 22050, 3)
    return result


async def analyze_audio(
    path: str | Path,
    *,
    include_beats: bool = True,
    noise_db: float = -35.0,
    min_silence: float = 0.45,
    token: CancellationToken | None = None,
) -> dict[str, Any]:
    info = await probe_media_async(path, token=token)
    result: dict[str, Any] = {
        "filename": info.get("filename"),
        "path": str(path),
        "duration": float(info.get("duration") or 0.0),
        "has_audio": bool(info.get("has_audio")),
        "silences": [],
        "total_silence": 0.0,
        "mean_db": None,
        "max_db": None,
        "integrated_lufs": None,
        "bpm": 0.0,
        "beats": [],
    }
    if not info.get("has_audio"):
        return result
    silences = await detect_silences(
        path, noise_db=noise_db, min_duration=min_silence, token=token, total_duration=result["duration"]
    )
    result.update(silences)
    try:
        loud = await measure_loudness(path, token=token)
        result.update(loud)
    except Exception as exc:  # loudness is diagnostic, not fatal
        log.debug("loudness failed: %s", exc)
    if include_beats:
        try:
            beats = await estimate_beats(path, token=token)
            result["bpm"] = beats["bpm"]
            result["beats"] = beats["beats"]
            result["confidence"] = beats["confidence"]
        except (OperationCancelled, Exception) as exc:
            if isinstance(exc, OperationCancelled):
                raise
            log.debug("beat estimation failed: %s", exc)
    return result


# ---------------------------------------------------------------------------
# Frame / audio extraction helpers
# ---------------------------------------------------------------------------


async def extract_audio(
    source: str | Path,
    output: str | Path,
    *,
    sample_rate: int = 16000,
    channels: int = 1,
    token: CancellationToken | None = None,
) -> Path:
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    await run_ffmpeg(
        [
            "-i",
            str(source),
            "-vn",
            "-ac",
            str(channels),
            "-ar",
            str(sample_rate),
            "-c:a",
            "pcm_s16le" if output.suffix.lower() == ".wav" else "aac",
            str(output),
        ],
        token=token,
        timeout=600,
    )
    return output


async def make_poster(
    video: str | Path,
    output: str | Path,
    *,
    at: float | None = None,
    width: int = 1280,
    token: CancellationToken | None = None,
) -> Path | None:
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    times: list[float] = []
    if at is not None:
        times = [max(0.0, at)]
    else:
        try:
            info = await probe_media_async(video, token=token)
            duration = float(info.get("duration") or 0.0)
        except Exception:
            duration = 0.0
        if duration > 2.0:
            times = [min(duration * 0.25, 3.0), 0.0]
        else:
            times = [0.0]
    for t in times:
        try:
            await run_ffmpeg(
                [
                    "-ss",
                    f"{t:.3f}",
                    "-i",
                    str(video),
                    "-frames:v",
                    "1",
                    "-vf",
                    f"scale={max(64, int(width))}:-2:flags=lanczos",
                    "-q:v",
                    "3",
                    "-update",
                    "1",
                    str(output),
                ],
                token=token,
                timeout=60,
            )
            if output.exists() and output.stat().st_size > 0:
                return output
        except OperationCancelled:
            raise
        except Exception as exc:
            log.debug("poster attempt at %.2fs failed: %s", t, exc)
    return None


async def extract_frame(
    video: str | Path,
    output: str | Path,
    at: float = 0.0,
    width: int = 1280,
    token: CancellationToken | None = None,
) -> Path:
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    await run_ffmpeg(
        [
            "-ss",
            f"{max(0.0, at):.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-vf",
            f"scale={max(64, int(width))}:-2:flags=lanczos",
            "-q:v",
            "2",
            "-update",
            "1",
            str(output),
        ],
        token=token,
        timeout=60,
    )
    return output
