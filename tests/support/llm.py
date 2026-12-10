"""Fakes for LLM tests: a canned ``litellm.acompletion`` and test models (no network)."""

from collections.abc import Awaitable, Callable
from typing import Any

import litellm
from pydantic import BaseModel

QWEN = "qwen3-vl-8b-instruct"
QWEN_OLLAMA = "ollama_chat/qwen3-vl:8b-instruct"


class Answer(BaseModel):
    city: str
    population: int


def response(
    text: str,
    *,
    finish_reason: str = "stop",
    reasoning: str | None = None,
    usage: dict[str, Any] | None = None,
) -> litellm.ModelResponse:
    """A chat completion as LiteLLM returns it."""
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    return litellm.ModelResponse(
        model=QWEN_OLLAMA,
        choices=[{"index": 0, "finish_reason": finish_reason, "message": message}],
        usage=usage or {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
    )


Handler = Callable[[dict[str, Any]], litellm.ModelResponse]
Completion = Callable[..., Awaitable[litellm.ModelResponse]]


def fake_completion(handler: Handler, *, seen: list[dict[str, Any]] | None = None) -> Completion:
    """Stands in for ``litellm.acompletion``: records the kwargs, answers via ``handler``."""

    async def acompletion(**kwargs: Any) -> litellm.ModelResponse:
        if seen is not None:
            seen.append(kwargs)
        return handler(kwargs)

    return acompletion


def ok(text: str, **kw: Any) -> Handler:
    return lambda _kwargs: response(text, **kw)


def raises(error: Exception) -> Handler:
    def handler(_kwargs: dict[str, Any]) -> litellm.ModelResponse:
        raise error

    return handler


def user_text(kwargs: dict[str, Any]) -> str:
    """The text of the (single) user message the adapter sent."""
    content = next(m["content"] for m in kwargs["messages"] if m["role"] == "user")
    if isinstance(content, str):
        return content
    return "".join(b["text"] for b in content if b["type"] == "text")
