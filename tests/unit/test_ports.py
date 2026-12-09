"""Port definitions: every port is a runtime-checkable Protocol; port DTOs validate."""

from typing import Protocol

import pytest
from pydantic import BaseModel, ValidationError

from fleetuw.contracts.cost import Usage
from fleetuw.ports import DocumentExtractor, FormIdentifier, LLMProvider, ObjectStore
from fleetuw.ports.llm import LlmParsed, LlmRequest

PORTS = {
    "object_store": ObjectStore,
    "form_identifier": FormIdentifier,
    "document_extractor": DocumentExtractor,
    "llm_provider": LLMProvider,
}


@pytest.mark.parametrize(("name", "port"), sorted(PORTS.items()))
def test_ports_are_runtime_checkable_protocols(name: str, port: type) -> None:
    assert Protocol in port.__mro__
    assert getattr(port, "_is_runtime_protocol", False), name
    assert not isinstance(object(), port), f"{name}: a bare object must not satisfy the port"


class _Answer(BaseModel):
    n: int


def test_llm_parsed_is_generic_over_the_output_model() -> None:
    ok = LlmParsed[_Answer].model_validate(
        {"value": {"n": 3}, "model": "claude-sonnet-5-5", "usage": Usage()}
    )
    assert ok.value == _Answer(n=3)
    with pytest.raises(ValidationError):
        LlmParsed[_Answer].model_validate({"value": {"n": "x"}, "model": "m", "usage": Usage()})


def test_llm_request_needs_messages_and_a_key() -> None:
    with pytest.raises(ValidationError):
        LlmRequest(model="m", messages=[], max_tokens=10, idempotency_key="a:b:c")
