"""Authorized media downloads via yt-dlp."""

from __future__ import annotations

import asyncio
import importlib.util
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..cancellation import CancellationToken, OperationCancelled

ProgressCallback = Callable[[float, str], None]


class DownloadError(RuntimeError):
    pass


def ytdlp_available() -> bool:
    return importlib.util.find_spec("yt_dlp") is not None


def _validate_url(url: str) -> str:
    url = (url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise DownloadError("Only public http(s) URLs can be downloaded")
    return url


async def download_media(
    url: str,
    destination_dir: str | Path,
    *,
    authorized: bool,
    audio_only: bool = False,
    language: str | None = None,
    token: CancellationToken | None = None,
    on_progress: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Download a single media item into ``destination_dir``.

    ``authorized`` must be True: this is the explicit confirmation that the
    caller has the rights to download the media. Playlists are not expanded.
    """
    url = _validate_url(url)
    if authorized is not True:
        raise DownloadError(
            "Download refused: confirm you own the media or have permission to download it."
        )
    if not ytdlp_available():
        raise DownloadError("yt-dlp is not installed. Install it with `pip install yt-dlp`.")
    destination = Path(destination_dir).expanduser()
    destination.mkdir(parents=True, exist_ok=True)

    def _work() -> dict[str, Any]:
        import yt_dlp
        from yt_dlp.utils import DownloadCancelled

        with tempfile.TemporaryDirectory(prefix="auteur-dl-") as tmp:
            tmp_path = Path(tmp)
            last_report = {"pct": -1.0}

            def hook(status: dict[str, Any]) -> None:
                if token and token.cancelled:
                    raise DownloadCancelled("Cancelled by user")
                if not on_progress:
                    return
                if status.get("status") == "downloading":
                    total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
                    downloaded = status.get("downloaded_bytes") or 0
                    if total:
                        pct = min(99.0, downloaded / total * 100.0)
                        if abs(pct - last_report["pct"]) >= 1.0:
                            last_report["pct"] = pct
                            try:
                                on_progress(pct, f"Downloading… {pct:.0f}%")
                            except Exception:
                                pass
                elif status.get("status") == "finished":
                    try:
                        on_progress(99.0, "Download complete, finalising…")
                    except Exception:
                        pass

            options: dict[str, Any] = {
                "outtmpl": {"default": "%(title).80s [%(id)s].%(ext)s"},
                "paths": {"home": str(tmp_path)},
                "noplaylist": True,
                "quiet": True,
                "no_warnings": True,
                "noprogress": True,
                "windowsfilenames": True,
                "restrictfilenames": True,
                "retries": 3,
                "fragment_retries": 3,
                "socket_timeout": 30,
                "progress_hooks": [hook],
                "overwrites": True,
            }
            if audio_only:
                options["format"] = "bestaudio/best"
                options["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "192",
                    }
                ]
            else:
                options["format"] = "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/bv*+ba/b"
                options["merge_output_format"] = "mp4"
            if language and language != "auto":
                options["subtitleslangs"] = [language]
            try:
                with yt_dlp.YoutubeDL(options) as ydl:
                    info = ydl.extract_info(url, download=True)
            except DownloadCancelled as exc:
                raise OperationCancelled("Download cancelled") from exc
            except Exception as exc:
                if token and token.cancelled:
                    raise OperationCancelled("Download cancelled") from exc
                raise DownloadError(f"yt-dlp failed: {exc}") from exc
            if token and token.cancelled:
                raise OperationCancelled("Download cancelled")
            files = [p for p in tmp_path.rglob("*") if p.is_file()]
            if not files:
                raise DownloadError("yt-dlp finished without producing a media file")
            files.sort(key=lambda p: p.stat().st_size, reverse=True)
            produced = files[0]
            target = destination / produced.name
            counter = 2
            while target.exists():
                target = destination / f"{produced.stem} ({counter}){produced.suffix}"
                counter += 1
            shutil.move(str(produced), str(target))
            if on_progress:
                try:
                    on_progress(100.0, "Download complete")
                except Exception:
                    pass
            if not isinstance(info, dict):
                info = {}
            return {
                "title": info.get("title") or target.stem,
                "id": info.get("id"),
                "webpage_url": info.get("webpage_url") or url,
                "uploader": info.get("uploader"),
                "duration": info.get("duration"),
                "description": (info.get("description") or "")[:2000],
                "path": str(target),
                "filename": target.name,
                "filesize": target.stat().st_size,
                "audio_only": audio_only,
            }

    return await asyncio.to_thread(_work)
