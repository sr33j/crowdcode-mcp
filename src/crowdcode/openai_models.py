"""Every model the backend and the cron call, and a check that OpenAI still serves them.

OpenAI retired gpt-5-mini on 2026-12-11 (announced six months before). From
about 18:00 UTC that day every call to it answered 404 `model_not_found`:
search fell back to retrieval without a word, and the cron's summaries and
capability tree failed every call but reported only `RuntimeError`, and only
from midnight, once a new day's budget let them call at all. This check reads
`GET /v1/models` (free; no tokens) every hour and fails the cron's `models`
job naming the configuration that points at a model OpenAI no longer lists.
"""

from __future__ import annotations

import os

import httpx

from crowdcode.settings import Settings, get_settings


class ModelRetired(Exception):
    """A configured model is not in OpenAI's list of served models."""


class ModelsNotConfigured(Exception):
    """No OpenAI key: every model-backed job would do nothing, so the check fails."""


def configured(settings: Settings | None = None) -> dict[str, str]:
    """Which setting chooses each model a call can use, and the model it chooses now."""
    from crowdcode import request_screen

    settings = settings or get_settings()
    env = lambda name: os.environ.get(name, "").strip()  # noqa: E731
    return {
        "OPENAI_MODEL": settings.openai_model,
        "CROWDCODE_FIND_MODEL": settings.find_model or settings.openai_model,
        "CROWDCODE_PROPOSAL_MODEL": settings.proposal_model,
        "CROWDCODE_SCREEN_MODEL": env("CROWDCODE_SCREEN_MODEL") or settings.proposal_model,
        "request_screen.FALLBACK_MODEL": request_screen.FALLBACK_MODEL,
        "CROWDCODE_TREE_MODEL": env("CROWDCODE_TREE_MODEL") or settings.openai_model,
        "CROWDCODE_TREE_PROPOSER_MODEL": env("CROWDCODE_TREE_PROPOSER_MODEL") or settings.openai_model,
    }


def served(settings: Settings | None = None, timeout: float = 20.0) -> set[str]:
    settings = settings or get_settings()
    response = httpx.get(
        f"{settings.openai_base_url.rstrip('/')}/models",
        headers={"Authorization": f"Bearer {settings.openai_api_key}"},
        timeout=timeout,
    )
    response.raise_for_status()
    return {str(row.get("id")) for row in response.json().get("data") or [] if isinstance(row, dict)}


def check(settings: Settings | None = None) -> dict[str, str]:
    """Raise ModelRetired unless OpenAI lists every configured model; return them."""
    settings = settings or get_settings()
    chosen = configured(settings)
    if not settings.openai_api_key:
        raise ModelsNotConfigured("OPENAI_API_KEY is not set")
    available = served(settings)
    missing = {name: model for name, model in chosen.items() if model not in available}
    if missing:
        # The message reaches the cron's log; the status page shows only the class.
        raise ModelRetired(", ".join(f"{name}={model}" for name, model in sorted(missing.items()))
                           + " is not served by OpenAI any more; choose a model GET /v1/models lists")
    return chosen
