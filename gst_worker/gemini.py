from __future__ import annotations

import logging

from .http import HTTPClient
from .redaction import redact_secrets


GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models"
FALLBACK_GEMINI_MODELS = [
    "gemini-4-hydrogen",
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-flash-latest",
    "gemini-4-neon",
    "gemini-4-carbon",
]


def model_item(model_id: str) -> dict[str, str]:
    return {"id": model_id, "name": model_id}


def fallback_gemini_models() -> list[dict[str, str]]:
    return [model_item(model_id) for model_id in FALLBACK_GEMINI_MODELS]


def gemini_models(http: HTTPClient, settings: dict[str, str]) -> list[dict[str, str]]:
    api_key = str(settings.get("gemini_api_key") or "")
    if not api_key:
        return fallback_gemini_models()
    try:
        response = http.get_json(GEMINI_MODELS_URL, params={"key": api_key})
    except Exception as exc:
        logging.warning("Falling back to bundled Gemini model list: %s", redact_secrets(str(exc), [api_key]))
        return fallback_gemini_models()

    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in response.get("models", []) if isinstance(response, dict) else []:
        if not isinstance(entry, dict):
            continue
        methods = entry.get("supportedGenerationMethods") or []
        if "generateContent" not in methods:
            continue
        model_id = str(entry.get("name") or "").removeprefix("models/").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        items.append(model_item(model_id))
    return items or fallback_gemini_models()
