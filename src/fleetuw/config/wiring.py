"""Composition root: the adapter behind each port, for the environment (``FLEETUW_ENV``).

- ``onprem`` (compose, the extraction eval): MinIO through the same boto3 store as S3, and
  the live LLM through LiteLLM (the models in ``config/models/onprem.yaml``: Qwen3-VL on
  Ollama, ADR-016) behind PII redaction, metering and tracing.
- ``aws`` (the intake worker on Fargate): S3 and the SQS inbox queue through boto3, and the
  same LiteLLM chain routed to Qwen3-VL on Bedrock (``config/models/aws.yaml``). Credentials
  come from the ECS task role; nothing secret is configured.
- ``ADAPTERS_PROFILE=test`` overrides it: an in-memory store and no LLM, so nothing can reach
  a model (non-fillable PDFs come back as failed extractions). Tests pass their own
  ``store`` / ``llm``.
"""

from dataclasses import dataclass

from fleetuw.adapters.documents.extractors import VariantDispatchExtractor
from fleetuw.adapters.documents.form_identifier import AcordFormIdentifier
from fleetuw.adapters.llm.decorators import MeteredLLM, PiiRedactingLLM
from fleetuw.adapters.llm.litellm_llm import LiteLLM
from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.adapters.queue.sqs import SqsQueue
from fleetuw.adapters.storage.s3_boto import S3ObjectStore
from fleetuw.agents.intake import IntakeAgent
from fleetuw.config.infra import INBOX_BUCKET
from fleetuw.config.settings import Settings
from fleetuw.documents.package import AcordMaps
from fleetuw.domain.acord import AcordFormRegistry
from fleetuw.observability.tracing import TracedLLM
from fleetuw.ports import (
    DocumentExtractor,
    FormIdentifier,
    LLMProvider,
    MessageQueue,
    ObjectStore,
)


def object_store(settings: Settings) -> ObjectStore:
    if settings.adapters_profile == "test":
        return InMemoryObjectStore()
    return S3ObjectStore(settings=settings)  # S3 or MinIO, by settings.env


def inbox_bucket_name(settings: Settings) -> str:
    """The inbox bucket name notifications carry: only the S3 store on AWS adds the prefix."""
    if settings.env == "aws" and settings.adapters_profile != "test":
        return f"{settings.s3_bucket_prefix}{INBOX_BUCKET}"
    return INBOX_BUCKET


def inbox_queue(settings: Settings) -> MessageQueue:
    """The queue the inbox bucket notifies. On-prem has none: MinIO calls the webhook."""
    if settings.env != "aws":
        raise ValueError(
            f"FLEETUW_ENV={settings.env} has no inbox queue: intake starts from the MinIO webhook"
        )
    if not settings.intake_queue_url:
        raise ValueError("FLEETUW_ENV=aws needs INTAKE_QUEUE_URL (the SQS inbox queue)")
    return SqsQueue(settings=settings)


def llm_provider(settings: Settings) -> LLMProvider | None:
    """``None`` in the ``test`` profile. Tracing is outermost, so its spans see the cost."""
    if settings.adapters_profile == "test":
        return None
    return TracedLLM(MeteredLLM(PiiRedactingLLM(LiteLLM(settings)), settings))


@dataclass(frozen=True)
class Adapters:
    object_store: ObjectStore
    form_identifier: FormIdentifier
    document_extractor: DocumentExtractor
    # Loaded once here and shared, with the extractors and the intake agent.
    registry: AcordFormRegistry
    maps: AcordMaps


def build(
    settings: Settings, *, store: ObjectStore | None = None, llm: LLMProvider | None = None
) -> Adapters:
    """Every port's adapter; ``store`` / ``llm`` replace the profile's (tests, the eval)."""
    llm = llm or llm_provider(settings)
    registry = AcordFormRegistry.from_yaml(settings.config_dir / "acord" / "forms.yaml")
    maps = AcordMaps.load(settings.config_dir / "acord", registry)
    return Adapters(
        object_store=store or object_store(settings),
        form_identifier=AcordFormIdentifier(settings, llm_provider=llm, registry=registry),
        document_extractor=VariantDispatchExtractor(
            settings, llm_provider=llm, registry=registry, maps=maps
        ),
        registry=registry,
        maps=maps,
    )


def intake_agent(a: Adapters) -> IntakeAgent:
    """The one intake agent recipe, for the API, the CLI and the worker."""
    return IntakeAgent(
        object_store=a.object_store,
        form_identifier=a.form_identifier,
        document_extractor=a.document_extractor,
        registry=a.registry,
        maps=a.maps,
    )
