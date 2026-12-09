"""LLMProvider decorators: PII redaction, cost metering, and a spend cap.

Order in ``fleetuw.config.wiring`` (inner → outer): adapter → PiiRedactingLLM → MeteredLLM.
``BudgetLLM`` is not bound there: the live extraction eval wraps the metered stack in it.
"""

import re
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from fleetuw.config.settings import Settings, get_settings
from fleetuw.cost.pricing import Pricing
from fleetuw.ports.llm import LlmParsed, LLMProvider, LlmRequest, LlmRequestError, LlmText

REDACTED = "[REDACTED]"

_DATE = r"\d{1,4}[/.-]\d{1,2}[/.-]\d{1,4}"
_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Labelled dates of birth in prose or form text: "DOB: 04/12/1981", "DATE OF BIRTH 1981-04-12"
    re.compile(
        rf"(?P<label>\b(?:D\.?O\.?B\.?|DATE\s+OF\s+BIRTH|BIRTH\s*DATE)\b[\s:#.]*)(?P<value>{_DATE})",
        re.IGNORECASE,
    ),
    # Labelled licence numbers: "LICENSE #: K1234567", "DL NO. 123-456-789", "LIC: X99"
    re.compile(
        r"(?P<label>\b(?:DRIVER'?S?\s+)?(?:LICEN[CS]E|LIC\.?|DL)\s*(?:NUMBER|NO\.?|#)?[\s:#.]*)"
        r"(?P<value>(?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{3,19})\b",
        re.IGNORECASE,
    ),
    # JSON-ish keys (memo evidence): "date_of_birth": "1981-04-12", "license_number": "K12"
    re.compile(
        r'(?P<label>"(?:date_of_birth|birth_date|dob|license_number|licenseNumber|ssn)"\s*:\s*")'
        r'(?P<value>[^"]+)(?=")',
        re.IGNORECASE,
    ),
)
_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")


def redact_text(text: str) -> str:
    for pattern in _PATTERNS:
        text = pattern.sub(lambda m: m.group("label") + REDACTED, text)
    return _SSN.sub(REDACTED, text)


def redact_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Redact text content; image and document blocks pass through untouched."""
    out: list[dict[str, Any]] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            msg = {**msg, "content": redact_text(content)}
        elif isinstance(content, list):
            blocks = [
                {**b, "text": redact_text(b["text"])}
                if isinstance(b, dict) and b.get("type") == "text" and "text" in b
                else b
                for b in content
            ]
            msg = {**msg, "content": blocks}
        out.append(msg)
    return out


class _Decorator:
    def __init__(self, inner: LLMProvider) -> None:
        self.inner = inner

    @property
    def provider(self) -> str:
        return str(getattr(self.inner, "provider", "unknown"))


class PiiRedactingLLM(_Decorator):
    """Masks licence numbers, DOBs and SSNs in text blocks when ``request.redact_pii``."""

    @staticmethod
    def _apply(request: LlmRequest) -> LlmRequest:
        if not request.redact_pii:
            return request
        return request.model_copy(update={"messages": redact_messages(request.messages)})

    async def complete(self, request: LlmRequest) -> LlmText:
        return await self.inner.complete(self._apply(request))

    async def parse[T: BaseModel](self, request: LlmRequest, output: type[T]) -> LlmParsed[T]:
        return await self.inner.parse(self._apply(request), output)


class MeteredLLM(_Decorator):
    """Prices every call from its usage and attaches the ``CostEntry`` to the result.

    It records nothing itself: intake totals the entries into its report.
    """

    def __init__(
        self,
        inner: LLMProvider,
        settings: Settings | None = None,
        *,
        pricing: Pricing | None = None,
    ) -> None:
        super().__init__(inner)
        self._pricing = pricing or Pricing.from_yaml((settings or get_settings()).pricing_file)

    async def complete(self, request: LlmRequest) -> LlmText:
        result = await self.inner.complete(request)
        return result.model_copy(update={"cost": self._entry(request, result.model, result)})

    async def parse[T: BaseModel](self, request: LlmRequest, output: type[T]) -> LlmParsed[T]:
        result = await self.inner.parse(request, output)
        return result.model_copy(update={"cost": self._entry(request, result.model, result)})

    def _entry(self, request: LlmRequest, model: str, result: LlmText | LlmParsed[Any]) -> Any:
        return self._pricing.llm_entry(
            model, result.usage, idempotency_key=request.idempotency_key, provider=self.provider
        )


class BudgetExceededError(LlmRequestError):
    pass


class BudgetLLM(_Decorator):
    """Refuses to start a call once the metered spend reaches ``budget_usd``.

    Wrap it around ``MeteredLLM`` (it reads each result's ``cost``), so a run overshoots by at
    most one call.
    """

    def __init__(self, inner: LLMProvider, *, budget_usd: Decimal) -> None:
        super().__init__(inner)
        self.budget_usd = budget_usd
        self.spent_usd = Decimal(0)

    async def complete(self, request: LlmRequest) -> LlmText:
        self._check(request)
        result = await self.inner.complete(request)
        self.spent_usd += result.cost.usd if result.cost else Decimal(0)
        return result

    async def parse[T: BaseModel](self, request: LlmRequest, output: type[T]) -> LlmParsed[T]:
        self._check(request)
        result = await self.inner.parse(request, output)
        self.spent_usd += result.cost.usd if result.cost else Decimal(0)
        return result

    def _check(self, request: LlmRequest) -> None:
        if self.spent_usd >= self.budget_usd:
            raise BudgetExceededError(
                f"budget ${self.budget_usd} reached (spent ${self.spent_usd}); "
                f"not calling {request.idempotency_key}"
            )
