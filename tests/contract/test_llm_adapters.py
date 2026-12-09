"""LLMProvider contract suite against the live adapter (faked ``litellm.acompletion``)."""

from typing import Any

import litellm
import pytest

from fleetuw.adapters.llm.litellm_llm import LiteLLM
from fleetuw.ports import LLMProvider
from tests.contract.suites import (
    LLM_ANSWER,
    LLM_TEXT,
    LLMProviderContract,
)
from tests.support.factories import make_settings
from tests.support.llm import fake_completion, response, user_text


def _canned(kwargs: dict[str, Any]) -> litellm.ModelResponse:
    question = user_text(kwargs)
    if question.endswith("parse"):
        return response(LLM_ANSWER.model_dump_json())
    if question.endswith("text"):
        return response(LLM_TEXT)
    return response("", finish_reason="content_filter")


class TestLiteLLM(LLMProviderContract):
    @pytest.fixture
    def llm(self) -> LLMProvider:
        return LiteLLM(make_settings(), acompletion=fake_completion(_canned))
