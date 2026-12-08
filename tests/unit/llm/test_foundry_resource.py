"""Foundry resource names, including endpoint URLs pasted from the Azure portal."""

import pytest

from fleetuw.adapters.llm.anthropic import ClaudeLLM, resource_name
from tests.support.factories import make_settings


@pytest.mark.parametrize(
    "value",
    [
        "acme-ai",
        " acme-ai ",
        "https://acme-ai.services.ai.azure.com/anthropic/v1/messages",
        "https://acme-ai.openai.azure.com/openai/deployments/claude-haiku-5-5/chat/completions"
        "?api-version=2025-01-01",
    ],
)
def test_resource_name_accepts_a_bare_name_or_an_endpoint_url(value: str) -> None:
    assert resource_name(value) == "acme-ai"


def test_each_family_routes_to_its_own_resource_given_as_a_url() -> None:
    llm = ClaudeLLM(
        make_settings(
            anthropic_foundry_haiku_resource="https://h-res.openai.azure.com/openai/x?api-version=1",
            anthropic_foundry_haiku_api_key="hk",
            anthropic_foundry_sonnet_resource="https://s-res.services.ai.azure.com/anthropic/v1/messages",
            anthropic_foundry_sonnet_api_key="sk",
        )
    )
    assert llm._foundry_target("claude-haiku-5-5") == ("resource", "h-res", "hk")
    assert llm._foundry_target("claude-sonnet-5-5") == ("resource", "s-res", "sk")
