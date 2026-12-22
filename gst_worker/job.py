"""Typed shape of queue jobs and the runtime fields added by queue transitions."""
from __future__ import annotations

from typing import TypedDict


class TranslationJob(TypedDict, total=False):
    job_id: str
    created_at: int
    video_path: str
    subtitle_path: str
    output_path: str
    language: str
    source_code: str
    source_language: str
    target_code: str
    target_language: str
    provider: str
    media_type: str
    series_id: str
    media_id: str
    gst_model: str
    stage: str
    started_at: float
    updated_at: float
    use_fallback_model: bool
    content_tried_models: list[str]
    content_retry_count: int
    provider_retry_count: int
    retry_at: float
    deferred_reason: str
    last_error: str
