"""Secret redaction helpers shared by errors, logs, and queue diagnostics."""
from __future__ import annotations

import re
from typing import Any, Iterable

SECRET_SETTING_KEYS = ("bazarr_api_key", "gemini_api_key", "gemini_api_key2", "tmdb_api_key")
API_KEY_PATTERN = re.compile(r"AIza[A-Za-z0-9_-]+")


def settings_secrets(settings: dict[str, Any] | None) -> list[str]:
    if not isinstance(settings, dict):
        return []
    return [str(settings.get(key) or "") for key in SECRET_SETTING_KEYS if settings.get(key)]


def redact_secrets(text: Any, secrets: Iterable[str] = ()) -> str:
    """Replace configured secret values and Gemini-shaped keys with a fixed marker."""
    result = str(text)
    for secret in secrets:
        value = str(secret or "")
        if value:
            result = result.replace(value, "[REDACTED]")
    return API_KEY_PATTERN.sub("[REDACTED]", result)
