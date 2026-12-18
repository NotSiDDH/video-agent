from __future__ import annotations

import tempfile
from pathlib import Path
import pytest

from video_agent.config import AppConfig, ConfigStore, AppPaths


def test_app_config_serialization():
    config = AppConfig(provider="local", model="llama3", default_aspect="9:16", default_fps=60)
    d = config.to_dict()
    assert d["provider"] == "local"
    assert d["model"] == "llama3"
    assert d["default_aspect"] == "9:16"
    assert d["default_fps"] == 60

    restored = AppConfig.from_dict(d)
    assert restored.provider == "local"
    assert restored.default_aspect == "9:16"


def test_config_store_lifecycle():
    with tempfile.TemporaryDirectory() as tmpdir:
        paths = AppPaths(
            config_dir=Path(tmpdir) / "config",
            data_dir=Path(tmpdir) / "data",
            cache_dir=Path(tmpdir) / "cache",
        )
        paths.config_dir.mkdir(parents=True, exist_ok=True)
        store = ConfigStore(paths=paths)
        assert store.config.provider == "gemini"

        store.update(provider="local", max_agent_iterations=20)
        assert store.config.provider == "local"
        assert store.config.max_agent_iterations == 20

        # Reload store
        store2 = ConfigStore(paths=paths)
        assert store2.config.provider == "local"
        assert store2.config.max_agent_iterations == 20
