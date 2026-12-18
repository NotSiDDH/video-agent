"""Small shared helpers."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def timestamp_slug() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def slugify(value: str, default: str = "project", max_length: int = 48) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    value = value.lower().strip()
    value = re.sub(r"[^a-z0-9]+", "-", value).strip("-")
    return (value or default)[:max_length].rstrip("-") or default


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def sha256_file(path: str | Path, chunk_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def new_id(prefix: str, length: int = 8) -> str:
    return f"{prefix}_{os.urandom(length // 2).hex()}"


def atomic_write_text(path: str | Path, text: str, mode: int | None = None) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if mode is not None:
            try:
                os.chmod(tmp_name, mode)
            except OSError:  # pragma: no cover - Windows
                pass
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def atomic_write_json(path: str | Path, data: Any, mode: int | None = None) -> None:
    atomic_write_text(
        path,
        json.dumps(data, indent=2, ensure_ascii=False, default=str) + "\n",
        mode=mode,
    )


def read_json(path: str | Path, default: Any = None) -> Any:
    path = Path(path)
    if not path.exists():
        return default
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (json.JSONDecodeError, OSError):
        return default


def format_duration(seconds: float | int | None) -> str:
    if seconds is None:
        return "--:--"
    seconds = max(0.0, float(seconds))
    minutes, sec = divmod(int(round(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{sec:02d}"
    return f"{minutes}:{sec:02d}"


def format_timecode(seconds: float, fps: int = 30) -> str:
    seconds = max(0.0, float(seconds))
    total_frames = int(round(seconds * fps))
    frames = total_frames % fps
    total_seconds = total_frames // fps
    sec = total_seconds % 60
    minutes = (total_seconds // 60) % 60
    hours = total_seconds // 3600
    return f"{hours:02d}:{minutes:02d}:{sec:02d}:{frames:02d}"


def human_size(num_bytes: int | float | None) -> str:
    if num_bytes is None:
        return "—"
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def is_windows() -> bool:
    return sys.platform.startswith("win")


def safe_relative(path: str | Path, root: str | Path) -> str:
    """Return a POSIX-style path relative to root, refusing escapes."""
    root_path = Path(root).resolve()
    target = Path(path).resolve()
    try:
        rel = target.relative_to(root_path)
    except ValueError as exc:
        raise ValueError(f"Path escapes project directory: {path}") from exc
    return rel.as_posix()


def resolve_inside(root: str | Path, relative: str | Path) -> Path:
    """Resolve a project-relative path and refuse traversal outside the project."""
    root_path = Path(root).resolve()
    candidate = (root_path / relative).resolve()
    try:
        candidate.relative_to(root_path)
    except ValueError as exc:
        raise ValueError(f"Path escapes project directory: {relative}") from exc
    return candidate


def elapsed_ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)
