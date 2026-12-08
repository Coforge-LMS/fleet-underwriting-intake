"""Fakes for LLM tests: a canned Messages API over httpx2.MockTransport, and test models."""

import json
from collections.abc import Callable
from typing import Any

import httpx2
from anthropic import AsyncAnthropicFoundry
from pydantic import BaseModel


class Answer(BaseModel):
    city: str
    population: int


def message(
    text: str,
    *,
    stop_reason: str = "end_turn",
    usage: dict[str, int] | None = None,
    stop_details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": [{"type": "text", "text": text}] if text else [],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": usage
        or {
            "input_tokens": 100,
            "output_tokens": 20,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 50,
        },
    }
    if stop_details is not None:
        body["stop_details"] = stop_details
    return body


Handler = Callable[[dict[str, Any], httpx2.Request], httpx2.Response]


def foundry_client(handler: Handler, *, seen: list[dict[str, Any]] | None = None) -> Any:
    """An ``AsyncAnthropicFoundry`` whose HTTP calls go to ``handler`` (no network)."""

    def _transport(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        if seen is not None:
            seen.append({"body": body, "headers": dict(request.headers), "url": str(request.url)})
        return handler(body, request)

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(_transport))
    return AsyncAnthropicFoundry(
        resource="acme-test", api_key="fk-test", http_client=http, max_retries=0
    )


def ok(text: str, **kw: Any) -> Handler:
    return lambda _body, _req: httpx2.Response(200, json=message(text, **kw))
