"""``ClaudeLLM``: Claude through Microsoft Foundry (default) or the first-party Claude API.

- Structured output: ``messages.create`` with ``output_config.format`` (a JSON schema built by
  ``anthropic.transform_schema``), then validated here. Unlike ``messages.parse``, a refusal
  or truncated output returns ``value=None`` with usage intact, so it is still metered.
  (Forced ``tool_choice`` returns a 400 on the 5.5 models, so tools are not used for JSON.)
- Effort is always explicit (``output_config.effort``); adaptive thinking is the default.
- The system prompt is sent as a cached block (``cache_control: ephemeral``).
- Refusals: Foundry has no server-side ``fallbacks`` and we deploy no fallback model, so a
  refusal is returned as ``value=None`` / ``stop_reason="refusal"`` for the caller to handle.
- Errors map to ``LlmUnavailableError`` (retry) or ``LlmRequestError`` (do not retry).
- Clients are created on first use, so profiles bind this adapter without credentials.
- Foundry routing: each model family (haiku / sonnet / opus) may live on its own resource with
  its own key (``ANTHROPIC_FOUNDRY_{FAMILY}_RESOURCE`` / ``_API_KEY``), falling back to the
  shared ``ANTHROPIC_FOUNDRY_RESOURCE`` / ``_API_KEY``. One client per distinct target.
"""

import logging
import re
import time
from typing import Any, Final
from urllib.parse import urlsplit

import anthropic
from pydantic import BaseModel

from fleetuw.adapters.llm._common import parsed_value, usage_from
from fleetuw.config.settings import Settings, get_settings
from fleetuw.llm.models import ModelsConfig
from fleetuw.ports.llm import (
    LlmParsed,
    LlmRequest,
    LlmRequestError,
    LlmText,
    LlmUnavailableError,
)

log = logging.getLogger(__name__)

_RETRYABLE_STATUS = frozenset({408, 409, 429})
_FAMILY: Final = re.compile(r"^claude-(haiku|sonnet|opus)-")


def model_family(model: str) -> str | None:
    m = _FAMILY.match(model)
    return m.group(1) if m else None


def resource_name(value: str) -> str:
    """The Foundry resource name. An endpoint URL pasted from the Azure portal works too
    (``https://<name>.services.ai.azure.com/...`` or ``https://<name>.openai.azure.com/...``)."""
    value = value.strip()
    host = urlsplit(value).hostname if "://" in value else None
    return host.split(".")[0] if host else value


class ClaudeLLM:
    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: Any | None = None,
        models: ModelsConfig | None = None,
        http_client: Any | None = None,
    ) -> None:
        """``client`` serves every model (tests); ``http_client`` is passed to built clients."""
        self._settings = settings or get_settings()
        self.provider = self._settings.llm_backend
        self._client = client
        self._http_client = http_client
        self._clients: dict[tuple[str, str, str], Any] = {}
        if models is None and self._settings.models_file.exists():
            models = ModelsConfig.from_yaml(self._settings.models_file)
        self._models = models
        self._schemas: dict[type[BaseModel], dict[str, Any]] = {}

    async def complete(self, request: LlmRequest) -> LlmText:
        msg, latency = await self._create(request, output_format=None)
        return LlmText(
            text=_text_of(msg),
            model=request.model,
            usage=usage_from(msg.usage),
            stop_reason=msg.stop_reason,
            latency_ms=latency,
        )

    async def parse[T: BaseModel](self, request: LlmRequest, output: type[T]) -> LlmParsed[T]:
        msg, latency = await self._create(request, output_format=self._schema(output))
        if msg.stop_reason == "refusal":
            details = getattr(msg, "stop_details", None)
            log.warning(
                "model refused (%s): category=%s",
                request.idempotency_key,
                getattr(details, "category", None),
            )
        return LlmParsed[T](
            value=parsed_value(output, _text_of(msg), msg.stop_reason),
            model=request.model,
            usage=usage_from(msg.usage),
            stop_reason=msg.stop_reason,
            latency_ms=latency,
        )

    # ── internals ──────────────────────────────────────────────────────────────────────────
    def _schema(self, output: type[BaseModel]) -> dict[str, Any]:
        if output not in self._schemas:
            self._schemas[output] = {
                "type": "json_schema",
                "schema": anthropic.transform_schema(output.model_json_schema()),
            }
        return self._schemas[output]

    async def _create(
        self, request: LlmRequest, *, output_format: dict[str, Any] | None
    ) -> tuple[Any, int]:
        kwargs: dict[str, Any] = {
            "model": self._deployment(request.model),
            "max_tokens": request.max_tokens,
            "messages": request.messages,
        }
        if request.system:
            block: dict[str, Any] = {"type": "text", "text": request.system}
            if request.cache_system:
                block["cache_control"] = {"type": "ephemeral"}
            kwargs["system"] = [block]
        output_config: dict[str, Any] = {}
        if request.effort:
            output_config["effort"] = request.effort
        if output_format is not None:
            output_config["format"] = output_format
        if output_config:
            kwargs["output_config"] = output_config
        start = time.monotonic()
        try:
            msg = await self._client_for(request.model).messages.create(**kwargs)
        except anthropic.APIConnectionError as e:  # includes APITimeoutError
            raise LlmUnavailableError(f"LLM connection failed: {e}") from e
        except anthropic.APIStatusError as e:
            if e.status_code >= 500 or e.status_code in _RETRYABLE_STATUS:
                raise LlmUnavailableError(f"LLM returned {e.status_code}: {e.message}") from e
            raise LlmRequestError(f"LLM returned {e.status_code}: {e.message}") from e
        return msg, int((time.monotonic() - start) * 1000)

    def _deployment(self, model: str) -> str:
        return self._models.deployment_for(model) if self._models else model

    def _client_for(self, model: str) -> Any:
        if self._client is not None:
            return self._client
        s = self._settings
        if s.llm_backend == "anthropic":
            if s.anthropic_api_key is None:
                raise LlmRequestError("LLM_BACKEND=anthropic but ANTHROPIC_API_KEY is not set")
            key = s.anthropic_api_key.get_secret_value()
            target = ("anthropic", "", key)
        else:
            target = self._foundry_target(model)
        if target not in self._clients:
            kind, where, key = target
            http = {"http_client": self._http_client} if self._http_client is not None else {}
            if kind == "anthropic":
                self._clients[target] = anthropic.AsyncAnthropic(api_key=key, **http)
            elif kind == "resource":
                self._clients[target] = anthropic.AsyncAnthropicFoundry(
                    api_key=key, resource=where, **http
                )
            else:
                self._clients[target] = anthropic.AsyncAnthropicFoundry(
                    api_key=key, base_url=where, **http
                )
        return self._clients[target]

    def _foundry_target(self, model: str) -> tuple[str, str, str]:
        """``(kind, resource | base_url, key)``: the family's settings, else the shared ones."""
        s = self._settings
        family = model_family(model)
        prefix = f"ANTHROPIC_FOUNDRY_{family.upper()}_" if family else None
        secret = getattr(s, f"anthropic_foundry_{family}_api_key", None) if family else None
        resource = getattr(s, f"anthropic_foundry_{family}_resource", None) if family else None
        secret = secret or s.anthropic_foundry_api_key
        if secret is None:
            names = (
                f"{prefix}API_KEY or ANTHROPIC_FOUNDRY_API_KEY"
                if prefix
                else "ANTHROPIC_FOUNDRY_API_KEY"
            )
            raise LlmRequestError(
                f"{names} is not set (needed by the live ClaudeLLM adapter for {model}; "
                "fillable PDFs need no key)"
            )
        key = secret.get_secret_value()
        if resource:
            return "resource", resource_name(resource), key
        if s.anthropic_foundry_base_url:
            return "base_url", s.anthropic_foundry_base_url, key
        if s.anthropic_foundry_resource:
            return "resource", resource_name(s.anthropic_foundry_resource), key
        names = (
            f"{prefix}RESOURCE or ANTHROPIC_FOUNDRY_RESOURCE"
            if prefix
            else "ANTHROPIC_FOUNDRY_RESOURCE"
        )
        raise LlmRequestError(f"set {names} (or ANTHROPIC_FOUNDRY_BASE_URL) for Foundry")


def _text_of(msg: Any) -> str:
    return "".join(b.text for b in msg.content if getattr(b, "type", None) == "text")
