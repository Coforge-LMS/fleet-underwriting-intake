"""The composition root: each profile's adapters, metering and tracing, the shared LLM."""

import pytest

from fleetuw.config import wiring
from fleetuw.documents.package import AcordMaps
from fleetuw.ports import DocumentExtractor, FormIdentifier, ObjectStore
from fleetuw.ports.documents import PdfVariant
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.generate import World
from tests.support.acord import registry
from tests.support.factories import make_settings
from tests.support.fake_llm import acord_answers, item_of, scripted_reader
from tests.support.personas import RIDGELINE


def _chain(adapter: object) -> list[str]:
    out = []
    while adapter is not None:
        out.append(type(adapter).__name__)
        adapter = getattr(adapter, "inner", None)
    return out


@pytest.mark.parametrize(
    ("profile", "store"), [("local", "MinioObjectStore"), ("test", "InMemoryObjectStore")]
)
def test_every_profile_builds_its_adapters(profile: str, store: str) -> None:
    adapters = wiring.build(make_settings(adapters_profile=profile))
    assert type(adapters.object_store).__name__ == store
    assert isinstance(adapters.object_store, ObjectStore)
    assert isinstance(adapters.form_identifier, FormIdentifier)
    assert isinstance(adapters.document_extractor, DocumentExtractor)


def test_the_live_llm_is_redacted_metered_and_traced() -> None:
    llm = wiring.llm_provider(make_settings(adapters_profile="local"))
    assert _chain(llm) == ["TracedLLM", "MeteredLLM", "PiiRedactingLLM", "ClaudeLLM"]


def test_the_test_profile_binds_no_llm() -> None:
    assert wiring.llm_provider(make_settings(adapters_profile="test")) is None


async def test_extractor_and_identifier_call_the_given_llm(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> None:
    llm = scripted_reader(acord_answers(world, maps, fake_renderer, [RIDGELINE]))
    adapters = wiring.build(make_settings(adapters_profile="test"), llm=llm)
    scanned = fake_renderer.variant(world.by_id(RIDGELINE), PdfVariant.SCANNED)
    name, pdf = next(iter(scanned.items()))
    key = f"{RIDGELINE}:intake:{name}"
    found = await adapters.form_identifier.identify(
        pdf, filename=name, idempotency_key=f"{key}.identify"
    )
    assert found.edition is not None
    spec = registry().get(found.edition.form, found.edition.edition)
    await adapters.document_extractor.extract(
        pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=f"{key}.extract"
    )
    asked = {item_of(r).rsplit(".", 1)[-1] for r in llm.requests}
    assert {"identify", "extract"} <= asked | {i.removesuffix(".vision") for i in asked}
