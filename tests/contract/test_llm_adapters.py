"""LLMProvider contract suite against the live adapter (faked transport)."""

from typing import Any

import httpx2
import pytest

from fleetuw.adapters.llm.anthropic import ClaudeLLM
from fleetuw.ports import LLMProvider
from tests.contract.suites import (
    LLM_ANSWER,
    LLM_TEXT,
    LLMProviderContract,
)
from tests.support.factories import make_settings
from tests.support.llm import foundry_client, message


def _canned(body: dict[str, Any], _req: httpx2.Request) -> httpx2.Response:
    question = body["messages"][0]["content"]
    if question.endswith("parse"):
        return httpx2.Response(200, json=message(LLM_ANSWER.model_dump_json()))
    if question.endswith("text"):
        return httpx2.Response(200, json=message(LLM_TEXT))
    return httpx2.Response(
        200,
        json=message("", stop_reason="refusal", stop_details={"type": "refusal", "category": None}),
    )


def _claude() -> ClaudeLLM:
    return ClaudeLLM(make_settings(), client=foundry_client(_canned))


class TestClaudeLLM(LLMProviderContract):
    @pytest.fixture
    def llm(self) -> LLMProvider:
        return _claude()
