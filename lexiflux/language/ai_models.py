from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from django.conf import settings
from llmbroker import curated_paid

POOL = "pool"

OPENAI = "openai"
ANTHROPIC = "anthropic"

EFFORT_NONE = "none"
TIER_PRIORITY = "priority"
TIER_STANDARD = "standard"


@dataclass(frozen=True)
class OfferedModel:
    # `key` doubles as the llmbroker paid-catalog alias.
    key: str
    title: str
    suffix: str
    provider: str | None
    # Measured, see specs/ai-articles.md.
    hint: str
    default_effort: str | None = None
    default_tier: str | None = None
    # Overrides the provider's efforts for a model that refuses some of them.
    efforts: tuple[str, ...] | None = None


OFFERED_MODELS: dict[str, OfferedModel] = {
    model.key: model
    for model in (
        OfferedModel(POOL, "Free pool", "free", None, "Free. Starts in about 1 second."),
        OfferedModel(
            "gpt-mini",
            "GPT-6.2 Sol",
            "Sol",
            OPENAI,
            "About 1.3 cents an article. Starts in about 0.5 seconds. Fewest mistakes.",
            "low",
            TIER_PRIORITY,
            efforts=("low", "medium", "high"),  # GPT-6.2 refuses "none"
        ),
        OfferedModel(
            "gpt-fast",
            "GPT-6 Luna",
            "Luna",
            OPENAI,
            "About 0.1 cents an article. Starts in about 2.5 seconds.",
            "low",
            TIER_PRIORITY,
        ),
        OfferedModel(
            "opus",
            "Claude Opus",
            "Opus",
            ANTHROPIC,
            "About 6 cents an article. Starts in about 18 seconds.",
            "low",
        ),
    )
}

EFFORTS: dict[str, tuple[str, ...]] = {
    OPENAI: (EFFORT_NONE, "low", "medium", "high"),
    ANTHROPIC: (EFFORT_NONE, "low", "medium", "high"),
}

TIERS: dict[str, tuple[str, ...]] = {
    OPENAI: (TIER_PRIORITY, TIER_STANDARD),
}

DEFAULT_AI_MODEL = "gpt-mini"


def _offered(model: str) -> OfferedModel:
    try:
        return OFFERED_MODELS[model]
    except KeyError:
        raise ValueError(f"Model `{model}` is not offered") from None


def efforts_of(model: str) -> tuple[str, ...]:
    offered = _offered(model)
    if offered.efforts is not None:
        return offered.efforts
    return EFFORTS.get(offered.provider, ()) if offered.provider else ()


def tiers_of(model: str) -> tuple[str, ...]:
    provider = _offered(model).provider
    return TIERS.get(provider, ()) if provider else ()


def default_knobs(model: str) -> dict[str, str]:
    offered = _offered(model)
    knobs = {}
    if offered.default_effort:
        knobs["effort"] = offered.default_effort
    if offered.default_tier:
        knobs["tier"] = offered.default_tier
    return knobs


def validate_knobs(model: str, effort: str | None = None, tier: str | None = None) -> None:
    _offered(model)
    if effort and effort not in efforts_of(model):
        raise ValueError(f"Reasoning effort `{effort}` is not available for model `{model}`")
    if tier and tier not in tiers_of(model):
        raise ValueError(f"Processing tier `{tier}` is not available for model `{model}`")


def request_params(
    model: str,
    effort: str | None = None,
    tier: str | None = None,
) -> dict[str, Any]:
    # Only what echo-words measured is ever sent; anything else stays the model default.
    validate_knobs(model, effort, tier)
    provider = _offered(model).provider
    params: dict[str, Any] = {}
    if effort:
        if provider == ANTHROPIC and effort == EFFORT_NONE:
            params["thinking"] = {"type": "disabled"}
        else:
            params["reasoning_effort"] = effort
    if tier == TIER_PRIORITY:
        params["service_tier"] = TIER_PRIORITY
    return params


@lru_cache(maxsize=1)
def _catalog_providers() -> dict[str, str]:
    return {
        row.alias: row.provider.id
        for row in curated_paid(home=settings.LLMBROKER_HOME)
        if row.alias
    }


def provider_of(model: str) -> str | None:
    return _catalog_providers().get(model)


def is_available(model: str) -> bool:
    # A paid option lasts only while the installed catalog still carries its alias.
    offered = OFFERED_MODELS.get(model)
    if offered is None:
        return False
    if offered.provider is None:
        return True
    return provider_of(model) == offered.provider


def editor_models() -> list[dict[str, Any]]:
    return [
        {
            "key": model.key,
            "title": model.title,
            "suffix": model.suffix,
            "provider": model.provider,
            "hint": model.hint,
            "efforts": list(efforts_of(model.key)),
            "tiers": list(tiers_of(model.key)),
            "defaults": default_knobs(model.key),
        }
        for model in OFFERED_MODELS.values()
        if is_available(model.key)
    ]
