"""Output parsing and usage helpers for the LiteLLM adapter."""

import logging
from typing import Any

from pydantic import BaseModel, ValidationError

from fleetuw.contracts.cost import Usage

log = logging.getLogger(__name__)

# Stop reasons after which structured output is absent or truncated.
NO_OUTPUT_STOPS = frozenset({"refusal", "max_tokens"})


def parsed_value[T: BaseModel](output: type[T], text: str, stop_reason: str | None) -> T | None:
    """The validated output, or ``None`` on a refusal, truncation or schema mismatch."""
    if stop_reason in NO_OUTPUT_STOPS or not text:
        return None
    try:
        return output.model_validate_json(text)
    except ValidationError as e:
        # Without the input: an answer holds DOBs and licence numbers, and logs reach telemetry.
        errors = e.errors(include_input=False, include_url=False)
        log.warning("structured output failed validation against %s: %s", output.__name__, errors)
        return None


def usage_from(raw: Any) -> Usage:
    """``Usage`` from an OpenAI-style usage block. ``prompt_tokens`` there includes cache
    reads (``prompt_tokens_details.cached_tokens``), which are split out. Cache writes are
    reported as given and never subtracted: not every provider counts them in the prompt."""
    if raw is None:
        return Usage()
    details = getattr(raw, "prompt_tokens_details", None)
    cached = (getattr(details, "cached_tokens", None) or 0) if details else 0
    created = getattr(raw, "cache_creation_input_tokens", None) or 0
    prompt = getattr(raw, "prompt_tokens", None) or 0
    return Usage(
        input_tokens=max(prompt - cached, 0),
        output_tokens=getattr(raw, "completion_tokens", None) or 0,
        cache_read_input_tokens=cached,
        cache_creation_input_tokens=created,
    )
