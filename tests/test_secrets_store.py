from __future__ import annotations

import os
import tempfile
from pathlib import Path
import pytest

from video_agent.secrets_store import SecretStore
from video_agent.config import AppPaths


def test_secret_store_fallback_and_env(monkeypatch):
    with tempfile.TemporaryDirectory() as tmpdir:
        paths = AppPaths(
            config_dir=Path(tmpdir) / "config",
            data_dir=Path(tmpdir) / "data",
            cache_dir=Path(tmpdir) / "cache",
        )
        paths.config_dir.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("AUTEUR_DISABLE_KEYRING", "1")

        store = SecretStore(paths=paths)

        # Initially no key
        assert store.get_gemini_key() is None

        # Set key (saves to protected local fallback file because keyring disabled)
        backend = store.set_gemini_key("AIzaSyTestApiKey123456789")
        assert backend == "protected local file"

        # Retrieve key
        key = store.get_gemini_key()
        assert key == "AIzaSyTestApiKey123456789"
        assert "protected local file" in store.describe_backend()

        # Delete key
        store.delete_gemini_key()
        assert store.get_gemini_key() is None

        # Test environment variable override
        monkeypatch.setenv("GEMINI_API_KEY", "env_test_key_xyz")
        assert store.get_gemini_key() == "env_test_key_xyz"
        assert "environment" in store.describe_backend()
