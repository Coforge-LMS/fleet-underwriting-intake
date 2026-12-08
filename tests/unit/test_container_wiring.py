"""The repository's bindings in use: metering and tracing, the shared LLM."""

import pytest

from fleetuw.config.container import AdaptersConfig, Container
from fleetuw.documents.package import AcordMaps
from fleetuw.ports.documents import PdfVariant
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.generate import World
from tests.support.acord import registry
from tests.support.factories import make_settings
from tests.support.fake_llm import acord_answers, item_of, scripted_reader
from tests.support.paths import CONFIG
from tests.support.personas import RIDGELINE


def _chain(adapter: object) -> list[str]:
    out = []
    while adapter is not None:
        out.append(type(adapter).__name__)
        adapter = getattr(adapter, "inner", None)
    return out


@pytest.mark.parametrize(
    ("profile", "port", "chain"),
    [
        ("local", "llm_provider", ["TracedLLM", "MeteredLLM", "PiiRedactingLLM", "ClaudeLLM"]),
        ("local", "object_store", ["MinioObjectStore"]),
        ("test", "object_store", ["InMemoryObjectStore"]),
    ],
)
def test_bindings_are_metered_and_traced(profile: str, port: str, chain: list[str]) -> None:
    cfg = AdaptersConfig.from_yaml(CONFIG / "adapters.yaml")
    container = Container(cfg, profile, settings=make_settings())
    assert _chain(container.get(port)) == chain


def test_the_test_profile_binds_no_llm() -> None:
    cfg = AdaptersConfig.from_yaml(CONFIG / "adapters.yaml")
    assert "llm_provider" not in Container(cfg, "test", settings=make_settings()).bound_ports()


async def test_extractor_and_identifier_call_the_bound_llm(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> None:
    cfg = AdaptersConfig.from_yaml(CONFIG / "adapters.yaml")
    container = Container(cfg, "test", settings=make_settings())
    llm = scripted_reader(acord_answers(world, maps, fake_renderer, [RIDGELINE]))
    container.override("llm_provider", llm)
    scanned = fake_renderer.variant(world.by_id(RIDGELINE), PdfVariant.SCANNED)
    name, pdf = next(iter(scanned.items()))
    key = f"{RIDGELINE}:intake:{name}"
    found = await container.form_identifier.identify(
        pdf, filename=name, idempotency_key=f"{key}.identify"
    )
    assert found.edition is not None
    spec = registry().get(found.edition.form, found.edition.edition)
    await container.document_extractor.extract(
        pdf, form=spec, variant=PdfVariant.SCANNED, idempotency_key=f"{key}.extract"
    )
    asked = {item_of(r).rsplit(".", 1)[-1] for r in llm.requests}
    assert {"identify", "extract"} <= asked | {i.removesuffix(".vision") for i in asked}
