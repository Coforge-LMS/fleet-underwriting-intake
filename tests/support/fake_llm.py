"""Scripted LLMProvider for unit tests: answers by idempotency-key item, records requests."""

import json
from collections.abc import Callable, Iterable
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from fleetuw.adapters.documents.form_identifier import IdentifiedForm
from fleetuw.contracts.cost import CostEntry, CostKind, Usage
from fleetuw.contracts.idempotency import parse_idempotency_key
from fleetuw.documents.package import AcordMaps
from fleetuw.ports.llm import LlmParsed, LlmRequest, LlmText
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.generate import World
from tests.support.acord import registry

Answerer = Callable[[LlmRequest, type[BaseModel]], BaseModel | None]


class ScriptedLLM:
    """``answer(request, output)`` returns the parsed value (``None`` = refusal)."""

    provider = "scripted"

    def __init__(self, answer: Answerer, *, usd: str = "0.001", text: str = "ok") -> None:
        self.answer = answer
        self.usd = Decimal(usd)
        self.text = text
        self.requests: list[LlmRequest] = []

    def _cost(self, request: LlmRequest) -> CostEntry:
        return CostEntry(
            kind=CostKind.LLM,
            provider=self.provider,
            product=request.model,
            usage=Usage(input_tokens=100, output_tokens=10),
            usd=self.usd,
            idempotency_key=request.idempotency_key,
        )

    async def complete(self, request: LlmRequest) -> LlmText:
        self.requests.append(request)
        return LlmText(
            text=self.text,
            model=request.model,
            usage=Usage(input_tokens=100, output_tokens=10),
            stop_reason="end_turn",
            cost=self._cost(request),
        )

    async def parse[T: BaseModel](self, request: LlmRequest, output: type[T]) -> LlmParsed[T]:
        self.requests.append(request)
        value = self.answer(request, output)
        cost = self._cost(request)
        return LlmParsed[T](
            value=value if isinstance(value, output) else None,
            model=request.model,
            usage=Usage(input_tokens=100, output_tokens=10),
            stop_reason="end_turn" if value is not None else "refusal",
            cost=cost,
        )


def call_everything(request: LlmRequest, output: type[BaseModel]) -> BaseModel:
    """A dispatch agent's answer: every call it was given."""
    return output.model_validate({"calls": json.loads(request.messages[0]["content"])})


def item_of(request: LlmRequest) -> str:
    return parse_idempotency_key(request.idempotency_key)[2]


def blocks(request: LlmRequest) -> list[dict[str, Any]]:
    content = request.messages[0]["content"]
    return content if isinstance(content, list) else [{"type": "text", "text": content}]


def perfect_reader(
    answers: dict[tuple[str, str], tuple[Any, dict[str, Any]]],
) -> Callable[[LlmRequest, type[BaseModel]], BaseModel]:
    """Answers extraction requests from the fill values: ``answers[(sid, filename)] =
    (field_map, acroform_values)``. Keys look like ``SID:stage:acord129_p1.pdf.extract``
    (an escalation adds ``.vision``)."""
    from fleetuw.documents.llm_schema import from_acro_fields

    def answer(request: LlmRequest, _out: type[BaseModel]) -> BaseModel:
        sid, _stage, item = parse_idempotency_key(request.idempotency_key)
        filename = item.removesuffix(".vision").removesuffix(".extract")
        fmap, values = answers[(sid, filename)]
        return from_acro_fields(fmap, values)

    return answer


Answers = dict[tuple[str, str], tuple[Any, dict[str, Any]]]


def acord_answers(
    world: World, maps: AcordMaps, renderer: AcordRenderer, sids: Iterable[str]
) -> Answers:
    """What a perfect reader returns for every fillable document of ``sids``."""
    return {
        (sid, d.planned.filename): (maps.map_for(d.planned.form, d.planned.edition), d.values)
        for sid in sids
        for d in renderer.fillable(world.by_id(sid))
    }


def scripted_reader(answers: Answers, *, vin_typo: bool = False) -> ScriptedLLM:
    """Identifies each form from its file name and extracts it perfectly (or with one wrong
    VIN character on the first vehicle)."""
    perfect = perfect_reader(answers)

    def answer(req: LlmRequest, out: type[BaseModel]) -> BaseModel:
        if out is IdentifiedForm:
            spec = next(s for s in registry().active() if item_of(req).startswith(f"acord{s.form}"))
            return IdentifiedForm(form=spec.form, edition=spec.edition)
        got = perfect(req, out)
        if vin_typo and "vehicles" in out.model_fields:
            data = got.model_dump()
            for row in data["vehicles"][:1]:
                row["vin"] = row["vin"][:-1] + ("0" if row["vin"][-1] != "0" else "1")
            return out.model_validate(data)
        return got

    return ScriptedLLM(answer)
