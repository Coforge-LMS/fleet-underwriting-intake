"""Output parsing and usage helpers for the Claude adapter."""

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
        log.warning("structured output failed validation against %s: %s", output.__name__, e)
        return None


def usage_from(raw: Any) -> Usage:
    return Usage(
        input_tokens=raw.input_tokens or 0,
        output_tokens=raw.output_tokens or 0,
        cache_read_input_tokens=getattr(raw, "cache_read_input_tokens", None) or 0,
        cache_creation_input_tokens=getattr(raw, "cache_creation_input_tokens", None) or 0,
    )
