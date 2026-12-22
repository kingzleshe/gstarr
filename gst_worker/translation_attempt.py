"""Deep interface for a translation attempt's work-file protocol."""
from typing import Any
from . import translation
from .job import TranslationJob

class TranslationAttempt:
    def progress(self, job: TranslationJob) -> dict[str, int]:
        return translation.translation_progress(job)
    def run(self, job: TranslationJob, description: str, settings: dict[str, Any]) -> str:
        return translation.run_translation(job, description, settings)

DEFAULT_ATTEMPT = TranslationAttempt()
