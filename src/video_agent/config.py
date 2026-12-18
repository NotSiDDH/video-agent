"""Application paths, persisted preferences, and resource lookup."""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field, fields
from functools import lru_cache
from pathlib import Path
from typing import Any

from platformdirs import user_cache_dir, user_config_dir, user_data_dir

from .utils import atomic_write_json, read_json


def _env_flag(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class AppPaths:
    config_dir: Path
    data_dir: Path
    cache_dir: Path

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.json"

    @property
    def secrets_file(self) -> Path:
        return self.config_dir / "secrets.json"

    @property
    def app_log(self) -> Path:
        return self.config_dir / "logs" / "app.log"

    @property
    def hyperframes_cache(self) -> Path:
        return self.cache_dir / "hyperframes-cache"

    @property
    def whisper_cache(self) -> Path:
        return self.cache_dir / "whisper"

    @property
    def exports_dir(self) -> Path | None:
        value = os.environ.get("AUTEUR_EXPORT_DIR")
        return Path(value).expanduser() if value else None


def get_paths() -> AppPaths:
    """Resolve platform-appropriate writable directories.

    Environment overrides make tests, portable installs and Docker mounts
    deterministic:
      AUTEUR_CONFIG_DIR, AUTEUR_DATA_DIR, AUTEUR_CACHE_DIR
    """
    config_dir = Path(
        os.environ.get("AUTEUR_CONFIG_DIR") or user_config_dir("auteur", "auteur")
    ).expanduser()
    data_dir = Path(
        os.environ.get("AUTEUR_DATA_DIR") or user_data_dir("auteur", "auteur")
    ).expanduser()
    cache_dir = Path(
        os.environ.get("AUTEUR_CACHE_DIR") or user_cache_dir("auteur", "auteur")
    ).expanduser()
    paths = AppPaths(config_dir=config_dir, data_dir=data_dir, cache_dir=cache_dir)
    for directory in (
        paths.config_dir,
        paths.data_dir,
        paths.cache_dir,
        paths.config_dir / "logs",
        paths.hyperframes_cache,
        paths.whisper_cache,
    ):
        directory.mkdir(parents=True, exist_ok=True)
    for private in (paths.config_dir, paths.hyperframes_cache):
        try:
            os.chmod(private, 0o700)
        except OSError:  # pragma: no cover - Windows
            pass
    return paths


def default_workspace_dir() -> str:
    env = os.environ.get("AUTEUR_WORKSPACE_DIR")
    if env:
        return str(Path(env).expanduser())
    return str(Path.home() / "AuteurProjects")


@dataclass
class AppConfig:
    provider: str = "gemini"                # "gemini" | "local"
    model: str = "gemini-2.5-flash"
    workspace_dir: str = field(default_factory=default_workspace_dir)
    onboarding_complete: bool = False
    glass_effects: bool = True
    sidebar_collapsed: bool = False
    whisper_model: str = "base"
    render_quality: str = "delivery"
    default_aspect: str = "16:9"
    default_fps: int = 30
    last_project: str | None = None
    max_agent_iterations: int = 28
    ffmpeg_path: str = ""
    ffprobe_path: str = ""
    hyperframes_bin: str = ""
    node_path: str = ""
    hyperframes_version: str = "0.10.46"
    log_level: str = "INFO"
    recent_workspaces: list[str] = field(default_factory=list)
    ui_state: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AppConfig":
        data = data or {}
        valid = {f.name for f in fields(cls)}
        filtered = {k: v for k, v in data.items() if k in valid}
        return cls(**filtered)


class ConfigStore:
    """Load/save ``config.json`` inside the app's config directory."""

    def __init__(self, paths: AppPaths | None = None) -> None:
        self.paths = paths or get_paths()
        self.config = self.load()

    def load(self) -> AppConfig:
        return AppConfig.from_dict(read_json(self.paths.config_file, {}))

    def save(self, config: AppConfig | None = None) -> None:
        if config is not None:
            self.config = config
        atomic_write_json(
            self.paths.config_file,
            self.config.to_dict(),
            mode=0o600 if os.name != "nt" else None,
        )

    def update(self, **changes: Any) -> AppConfig:
        for key, value in changes.items():
            if hasattr(self.config, key):
                setattr(self.config, key, value)
        self.save()
        return self.config


@lru_cache(maxsize=1)
def resources_dir() -> Path:
    """Directory holding bundled skills, fonts, vendor JS and templates."""
    return Path(__file__).resolve().parent / "resources"


def bundled_skills_dir() -> Path:
    return resources_dir() / "skills"


def bundled_fonts_dir() -> Path:
    return resources_dir() / "fonts"


def bundled_vendor_dir() -> Path:
    return resources_dir() / "vendor"
