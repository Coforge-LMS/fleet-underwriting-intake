"""The composition root: each profile's adapters, metering and tracing, the shared LLM."""

import pytest

from fleetuw.adapters.storage.s3_boto import S3ObjectStore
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
    ("profile", "store"), [(None, "S3ObjectStore"), ("test", "InMemoryObjectStore")]
)
def test_every_profile_builds_its_adapters(profile: str | None, store: str) -> None:
    adapters = wiring.build(make_settings(adapters_profile=profile))
    assert type(adapters.object_store).__name__ == store
    assert isinstance(adapters.object_store, ObjectStore)
    assert isinstance(adapters.form_identifier, FormIdentifier)
    assert isinstance(adapters.document_extractor, DocumentExtractor)


def test_onprem_stores_in_minio_through_the_s3_store() -> None:
    store = wiring.object_store(make_settings(minio_endpoint="minio:9000", minio_secure=False))
    assert isinstance(store, S3ObjectStore)
    assert store.client.meta.endpoint_url == "http://minio:9000"
    assert store.physical("artifacts") == "artifacts"


def test_onprem_ignores_the_s3_bucket_prefix() -> None:
    # MinIO's buckets are created without it (infra/minio/init.sh).
    store = wiring.object_store(make_settings(s3_bucket_prefix="nk-fleetuw-"))
    assert isinstance(store, S3ObjectStore)
    assert store.physical("artifacts") == "artifacts"


def test_aws_stores_in_s3_with_the_same_llm_chain(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")  # boto3 builds a client without calling
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    settings = make_settings(env="aws", aws_region="us-east-1")
    store = wiring.object_store(settings)
    assert type(store).__name__ == "S3ObjectStore"
    assert isinstance(store, ObjectStore)
    llm = wiring.llm_provider(settings)
    assert _chain(llm) == ["TracedLLM", "MeteredLLM", "PiiRedactingLLM", "LiteLLM"]
    assert getattr(_inner(llm), "provider", None) == "bedrock"


def test_aws_reads_the_inbox_queue_from_sqs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    from fleetuw.ports.queue import MessageQueue

    url = "https://sqs.us-east-1.amazonaws.com/111122223333/fleetuw-intake"
    queue = wiring.inbox_queue(make_settings(env="aws", intake_queue_url=url))
    assert type(queue).__name__ == "SqsQueue"
    assert isinstance(queue, MessageQueue)


@pytest.mark.parametrize(
    ("overrides", "name"),
    [
        ({"env": "aws", "s3_bucket_prefix": "nk-fleetuw-"}, "nk-fleetuw-submissions-inbox"),
        ({"env": "aws"}, "submissions-inbox"),
        ({"env": "onprem", "s3_bucket_prefix": "nk-fleetuw-"}, "submissions-inbox"),
        (
            {"env": "aws", "s3_bucket_prefix": "nk-fleetuw-", "adapters_profile": "test"},
            "submissions-inbox",
        ),
    ],
    ids=["aws-prefixed", "aws-no-prefix", "onprem-ignores-prefix", "test-profile-in-memory"],
)
def test_the_inbox_bucket_name_is_the_one_notifications_carry(
    overrides: dict[str, str], name: str
) -> None:
    # Only the S3 store adds the prefix, so only it changes the name events carry.
    assert wiring.inbox_bucket_name(make_settings(**overrides)) == name


def test_aws_without_a_queue_url_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="INTAKE_QUEUE_URL"):
        wiring.inbox_queue(make_settings(env="aws"))


def test_onprem_has_no_queue_it_has_the_webhook() -> None:
    with pytest.raises(ValueError, match="webhook"):
        wiring.inbox_queue(make_settings(env="onprem"))


def _inner(adapter: object) -> object:
    while getattr(adapter, "inner", None) is not None:
        adapter = adapter.inner  # type: ignore[attr-defined]
    return adapter


def test_the_live_llm_is_redacted_metered_and_traced() -> None:
    llm = wiring.llm_provider(make_settings())
    assert _chain(llm) == ["TracedLLM", "MeteredLLM", "PiiRedactingLLM", "LiteLLM"]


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
    assert {item_of(r).rsplit(".", 1)[-1] for r in llm.requests} == {"identify", "extract"}
