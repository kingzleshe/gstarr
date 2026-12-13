"""Pure queue lifecycle decisions."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Collection
from zoneinfo import ZoneInfo

PROVIDER_RETRY_DELAYS = (300, 900, 1800, 3600)
# Content errors are usually model nondeterminism on one batch; give each round
# room to differ while bounding the requests a bad subtitle can spend.
CONTENT_RETRY_DELAYS = (1800, 7200, 21600)
# Gemini resets requests-per-day quotas at midnight Pacific time; the margin
# keeps a retry from racing the reset.
DAILY_QUOTA_RESET_ZONE = ZoneInfo("America/Los_Angeles")
DAILY_QUOTA_RESET_MARGIN_SECONDS = 300

@dataclass(frozen=True)
class RetryDecision:
    state: str
    retry_at: float | None = None
    retry_count: int | None = None
    model: str | None = None

def provider_retry_decision(retry_count: int, now: float, fallback_available: bool = False) -> RetryDecision:
    """Try the fallback model at once; back off only after every usable model was unavailable.

    `fallback_available` means this round has not tried the fallback yet. Each
    delayed retry starts a new round on the primary model.
    """
    if fallback_available:
        return RetryDecision("fallback")
    next_count = retry_count + 1
    if next_count <= len(PROVIDER_RETRY_DELAYS):
        return RetryDecision("deferred", now + PROVIDER_RETRY_DELAYS[next_count - 1], next_count)
    return RetryDecision("failed")

def content_retry_decision(
    retry_count: int,
    now: float,
    models: tuple[str, ...],
    tried: Collection[str],
    paused: Collection[str] = (),
) -> RetryDecision:
    """Switch to an untried model at once; back off only after every usable model rejected the content.

    `tried` holds the models that already stopped on a content error in this
    round. Each delayed retry starts a new round on the primary model.
    """
    for model in models:
        if model not in tried and model not in paused:
            return RetryDecision("switch-model", model=model)
    next_count = retry_count + 1
    if next_count <= len(CONTENT_RETRY_DELAYS):
        return RetryDecision("deferred", now + CONTENT_RETRY_DELAYS[next_count - 1], next_count)
    return RetryDecision("failed")

def daily_quota_retry_at(now: float) -> float:
    """When a model whose daily quota ran out at `now` may be used again: the next Pacific midnight.

    A quota error within the margin after midnight predates the reset, so it
    waits only for the end of that margin.
    """
    today = datetime.fromtimestamp(now, DAILY_QUOTA_RESET_ZONE).date()

    def reset_at(day: date) -> float:
        return datetime.combine(day, time(), tzinfo=DAILY_QUOTA_RESET_ZONE).timestamp() + DAILY_QUOTA_RESET_MARGIN_SECONDS

    return reset_at(today) if reset_at(today) > now else reset_at(today + timedelta(days=1))

def configured_models(primary: str, fallback: str = "") -> tuple[str, ...]:
    """Primary model first; a fallback equal to the primary is no fallback."""
    models: list[str] = []
    for model in (str(primary or "").strip(), str(fallback or "").strip()):
        if model and model not in models:
            models.append(model)
    return tuple(models)

def select_model(models: tuple[str, ...], paused: Collection[str], prefer_fallback: bool = False) -> str | None:
    """Pick the model for the next translation attempt, or None when every model is quota-paused."""
    usable = [model for model in models if model not in paused]
    if not usable:
        return None
    if prefer_fallback and len(models) > 1 and models[1] in usable:
        return models[1]
    return usable[0]
