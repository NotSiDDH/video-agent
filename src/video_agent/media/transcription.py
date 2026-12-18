"""Speech transcription with word-level timestamps via Whisper."""

from __future__ import annotations

import asyncio
import importlib.util
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..cancellation import CancellationToken, OperationCancelled
from ..logging_setup import get_logger
from ..utils import utc_now
from .analyzer import extract_audio
from .ffmpeg import probe_media_async

log = get_logger("transcription")

ProgressCallback = Callable[[float, float], None]  # (percent, seconds)


class TranscriptionError(RuntimeError):
    pass


def whisper_available() -> tuple[bool, str]:
    if importlib.util.find_spec("faster_whisper") is not None:
        return True, "faster-whisper"
    if importlib.util.find_spec("whisper") is not None:
        return True, "openai-whisper"
    return False, "not installed"


class WhisperTranscriber:
    """Transcribes an audio or video file on a worker thread.

    faster-whisper (CTranslate2) is the default backend. If the original
    ``openai-whisper`` package is installed instead, it is used as a fallback.
    Models are cached in the app cache directory (or ``AUTEUR_WHISPER_CACHE``).
    """

    def __init__(
        self,
        model_size: str = "base",
        cache_dir: str | Path | None = None,
        device: str | None = None,
        compute_type: str | None = None,
    ) -> None:
        self.model_size = model_size or "base"
        self.cache_dir = Path(
            cache_dir
            or os.environ.get("AUTEUR_WHISPER_CACHE")
            or (Path.home() / ".cache" / "auteur" / "whisper")
        )
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.device = device or os.environ.get("AUTEUR_WHISPER_DEVICE", "cpu")
        if compute_type:
            self.compute_type = compute_type
        elif self.device == "cuda":
            self.compute_type = "float16"
        else:
            self.compute_type = "int8"
        self._model: Any = None
        self._backend: str | None = None

    def _load_model(self) -> tuple[str, Any]:
        if self._model is not None and self._backend:
            return self._backend, self._model
        if importlib.util.find_spec("faster_whisper") is not None:
            try:
                from faster_whisper import WhisperModel

                model = WhisperModel(
                    self.model_size,
                    device=self.device,
                    compute_type=self.compute_type,
                    download_root=str(self.cache_dir),
                )
                self._backend = "faster-whisper"
                self._model = model
                return self._backend, model
            except Exception as exc:
                log.warning("faster-whisper init failed (%s); retrying on CPU/int8", exc)
                try:
                    from faster_whisper import WhisperModel

                    model = WhisperModel(
                        self.model_size,
                        device="cpu",
                        compute_type="int8",
                        download_root=str(self.cache_dir),
                    )
                    self._backend = "faster-whisper"
                    self._model = model
                    return self._backend, model
                except Exception as exc2:
                    raise TranscriptionError(
                        f"Could not initialise faster-whisper model '{self.model_size}': {exc2}"
                    ) from exc2
        if importlib.util.find_spec("whisper") is not None:
            import whisper  # type: ignore

            model = whisper.load_model(self.model_size, download_root=str(self.cache_dir))
            self._backend = "openai-whisper"
            self._model = model
            return self._backend, model
        raise TranscriptionError(
            "Whisper is not installed. Install dependencies with `pip install faster-whisper` "
            "(included in requirements.txt)."
        )

    def _transcribe_sync(
        self,
        audio_path: Path,
        language: str | None,
        token: CancellationToken | None,
        on_progress: ProgressCallback | None,
        total_duration: float,
    ) -> dict[str, Any]:
        backend, model = self._load_model()
        if token and token.cancelled:
            raise OperationCancelled("Operation cancelled")
        segments: list[dict[str, Any]] = []
        detected_language = language or ""
        language_probability = 1.0
        duration = total_duration
        if backend == "faster-whisper":
            # Decode the 16 kHz mono PCM WAV ourselves and hand faster-whisper a
            # float32 numpy array. This avoids its PyAV file decoder, which can
            # break on newer PyAV releases (e.g. removed ``metadata_errors``).
            audio_input: Any = str(audio_path)
            try:
                import wave

                import numpy as _np

                with wave.open(str(audio_path), "rb") as wav:
                    if wav.getnchannels() == 1 and wav.getframerate() == 16000 and wav.getsampwidth() == 2:
                        frames = wav.readframes(wav.getnframes())
                        audio_input = _np.frombuffer(frames, dtype=_np.int16).astype(_np.float32) / 32768.0
            except Exception as exc:  # pragma: no cover - fall back to path decoding
                log.debug("WAV preload failed (%s); letting faster-whisper decode the file", exc)
            try:
                raw_segments, info = model.transcribe(
                    audio_input,
                    language=language or None,
                    word_timestamps=True,
                    vad_filter=True,
                    vad_parameters={"min_silence_duration_ms": 450, "speech_pad_ms": 120},
                    beam_size=5,
                )
            except Exception as exc:
                raise TranscriptionError(f"Whisper transcription failed: {exc}") from exc
            detected_language = getattr(info, "language", language) or (language or "")
            language_probability = float(getattr(info, "language_probability", 1.0) or 1.0)
            duration = float(getattr(info, "duration", 0.0) or duration or total_duration)
            for index, seg in enumerate(raw_segments):
                if token and token.cancelled:
                    raise OperationCancelled("Operation cancelled")
                words: list[dict[str, Any]] = []
                for w in getattr(seg, "words", None) or []:
                    word_text = getattr(w, "word", "") or ""
                    if not word_text.strip():
                        continue
                    words.append(
                        {
                            "word": word_text.strip(),
                            "start": round(float(getattr(w, "start", seg.start) or seg.start), 3),
                            "end": round(float(getattr(w, "end", seg.end) or seg.end), 3),
                            "probability": round(float(getattr(w, "probability", 1.0) or 1.0), 3),
                        }
                    )
                segments.append(
                    {
                        "id": index,
                        "start": round(float(seg.start), 3),
                        "end": round(float(seg.end), 3),
                        "text": (seg.text or "").strip(),
                        "words": words,
                    }
                )
                if on_progress and duration > 0:
                    try:
                        on_progress(min(99.0, float(seg.end) / duration * 100.0), float(seg.end))
                    except Exception:
                        pass
        else:
            try:
                result = model.transcribe(
                    str(audio_path),
                    language=language or None,
                    word_timestamps=True,
                    verbose=False,
                )
            except Exception as exc:
                raise TranscriptionError(f"Whisper transcription failed: {exc}") from exc
            if token and token.cancelled:
                raise OperationCancelled("Operation cancelled")
            detected_language = result.get("language", language or "")
            for index, seg in enumerate(result.get("segments", [])):
                words = []
                for w in seg.get("words", []) or []:
                    if not (w.get("word") or "").strip():
                        continue
                    words.append(
                        {
                            "word": w["word"].strip(),
                            "start": round(float(w.get("start", seg.get("start", 0.0))), 3),
                            "end": round(float(w.get("end", seg.get("end", 0.0))), 3),
                            "probability": round(float(w.get("probability", 1.0)), 3),
                        }
                    )
                segments.append(
                    {
                        "id": index,
                        "start": round(float(seg.get("start", 0.0)), 3),
                        "end": round(float(seg.get("end", 0.0)), 3),
                        "text": (seg.get("text") or "").strip(),
                        "words": words,
                    }
                )
            if segments:
                duration = max(duration, segments[-1]["end"])
        full_text = " ".join(s["text"] for s in segments if s["text"]).strip()
        return {
            "engine": backend,
            "model": self.model_size,
            "language": detected_language,
            "language_probability": round(language_probability, 3),
            "duration": round(duration, 3),
            "text": full_text,
            "segments": segments,
            "created_at": utc_now(),
        }

    async def transcribe(
        self,
        media_path: str | Path,
        *,
        language: str | None = None,
        token: CancellationToken | None = None,
        on_progress: ProgressCallback | None = None,
        work_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """Transcribe video or audio. Returns a JSON-serialisable transcript."""
        media_path = Path(media_path)
        info = await probe_media_async(media_path, token=token)
        if not info.get("has_audio"):
            raise TranscriptionError(f"{media_path.name} has no audio stream to transcribe")
        total_duration = float(info.get("duration") or 0.0)
        if work_dir:
            wav_path = Path(work_dir) / "whisper_input.wav"
        else:
            wav_path = media_path.parent / f".{media_path.stem}_whisper.wav"
        if on_progress:
            try:
                on_progress(1.0, 0.0)
            except Exception:
                pass
        await extract_audio(media_path, wav_path, sample_rate=16000, channels=1, token=token)
        try:
            transcript = await asyncio.to_thread(
                self._transcribe_sync, wav_path, language, token, on_progress, total_duration
            )
        finally:
            try:
                if wav_path.exists() and wav_path.parent == media_path.parent:
                    wav_path.unlink()
            except OSError:
                pass
        if token and token.cancelled:
            raise OperationCancelled("Operation cancelled")
        if on_progress:
            try:
                on_progress(100.0, transcript.get("duration", total_duration))
            except Exception:
                pass
        return transcript


def transcript_plain_text(transcript: dict[str, Any]) -> str:
    return str(transcript.get("text") or "").strip()
