"""Secure API-key handling.

Precedence: environment variable -> operating-system keychain (via keyring) ->
permission-restricted fallback file. Keys are never written to project files or
logs. Docker deployments use the environment variable only.
"""

from __future__ import annotations

import base64
import os

from .config import AppPaths, get_paths
from .utils import atomic_write_json, read_json

KEYRING_SERVICE = "auteur.video-agent"
KEYRING_USER = "gemini_api_key"
ENV_KEYS = ("GEMINI_API_KEY", "GOOGLE_API_KEY")


class SecretStore:
    def __init__(self, paths: AppPaths | None = None) -> None:
        self.paths = paths or get_paths()
        self.last_backend = ""

    def _env_key(self) -> tuple[str | None, str | None]:
        for name in ENV_KEYS:
            value = os.environ.get(name)
            if value and value.strip():
                return value.strip(), name
        return None, None

    def _keyring(self):
        if os.environ.get("AUTEUR_DISABLE_KEYRING", "").strip().lower() in {"1", "true", "yes"}:
            return None
        try:
            import keyring
            from keyring.backends import fail

            backend = keyring.get_keyring()
            if isinstance(backend, fail.Keyring):
                return None
            return keyring
        except Exception:
            return None

    def get_gemini_key(self) -> str | None:
        env_key, source = self._env_key()
        if env_key:
            self.last_backend = f"environment ({source})"
            return env_key
        try:
            kr = self._keyring()
            if kr is not None:
                value = kr.get_password(KEYRING_SERVICE, KEYRING_USER)
                if value:
                    self.last_backend = "system keychain"
                    return value
        except Exception:
            pass
        data = read_json(self.paths.secrets_file, {}) or {}
        encoded = data.get("gemini_api_key_b64")
        if encoded:
            try:
                self.last_backend = "protected local file"
                return base64.b64decode(encoded.encode("ascii")).decode("utf-8")
            except Exception:
                return None
        return None

    def set_gemini_key(self, api_key: str) -> str:
        api_key = api_key.strip()
        if not api_key:
            raise ValueError("API key cannot be empty")
        try:
            kr = self._keyring()
            if kr is not None:
                kr.set_password(KEYRING_SERVICE, KEYRING_USER, api_key)
                self._write_fallback(None)
                self.last_backend = "system keychain"
                return self.last_backend
        except Exception:
            pass
        self._write_fallback(api_key)
        self.last_backend = "protected local file"
        return self.last_backend

    def delete_gemini_key(self) -> None:
        try:
            kr = self._keyring()
            if kr is not None:
                kr.delete_password(KEYRING_SERVICE, KEYRING_USER)
        except Exception:
            pass
        self._write_fallback(None)

    def _write_fallback(self, api_key: str | None) -> None:
        if api_key is None:
            atomic_write_json(self.paths.secrets_file, {}, mode=0o600)
            return
        encoded = base64.b64encode(api_key.encode("utf-8")).decode("ascii")
        atomic_write_json(
            self.paths.secrets_file,
            {"gemini_api_key_b64": encoded, "note": "Fallback storage; install a system keyring for OS-level encryption."},
            mode=0o600,
        )
        try:
            os.chmod(self.paths.secrets_file, 0o600)
        except OSError:  # pragma: no cover - Windows
            pass

    def describe_backend(self) -> str:
        if self._env_key()[0]:
            return "environment variable"
        if self._keyring() is not None:
            return "system keychain"
        return "protected local file (mode 600)"
