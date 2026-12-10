"""IntakeAgent end to end on in-memory adapters: fillable, flattened and scanned packages."""

import hashlib
import io
import json
from typing import Any

import pytest
from openpyxl import load_workbook
from pydantic import BaseModel

from fleetuw.adapters.documents.extractors import VariantDispatchExtractor
from fleetuw.adapters.documents.form_identifier import AcordFormIdentifier
from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.agents.intake import IntakeAgent, IntakeFailedError, IntakeReport
from fleetuw.config.infra import ARTIFACTS_BUCKET, INBOX_BUCKET
from fleetuw.contracts.activities import IntakeInput
from fleetuw.contracts.manifest import MANIFEST_NAME, SubmissionManifest
from fleetuw.contracts.refs import ObjectRef
from fleetuw.documents.fieldmap import MapError
from fleetuw.documents.package import AcordMaps
from fleetuw.documents.schedule import HEADERS
from fleetuw.domain.decision import DqFlag
from fleetuw.domain.extract import ExtractionPath, SubmissionExtract
from fleetuw.observability.testing import install
from fleetuw.ports.llm import LlmRequest, LlmUnavailableError
from fleetuw.ports.storage import ObjectIntegrityError, get_model
from fleetuw.seed.build import SCHEDULE_NAME, AcordRenderer, inbox_package
from fleetuw.seed.generate import World
from tests.support.acord import registry
from tests.support.factories import make_settings
from tests.support.fake_llm import ScriptedLLM, acord_answers, item_of, scripted_reader
from tests.support.paths import CONFIG
from tests.support.personas import AS_OF

pytestmark = pytest.mark.slow

SETTINGS = make_settings(config_dir=CONFIG)
RIDGELINE, SUMMIT, COASTAL = "SUB-2026-0001", "SUB-2026-0002", "SUB-2026-0008"


class Rig:
    def __init__(
        self, llm: ScriptedLLM, maps: AcordMaps, store: InMemoryObjectStore | None = None
    ) -> None:
        self.llm = llm
        self.store = store or InMemoryObjectStore()
        self.agent = IntakeAgent(
            object_store=self.store,
            form_identifier=AcordFormIdentifier(SETTINGS, llm_provider=llm),
            document_extractor=VariantDispatchExtractor(SETTINGS, llm_provider=llm),
            registry=registry(),
            maps=maps,
        )

    async def drop(self, files: dict[str, tuple[bytes, str]], sid: str) -> ObjectRef:
        ref = None
        for name, (data, ctype) in files.items():
            ref = await self.store.put_bytes(
                INBOX_BUCKET, f"{sid}/{name}", data, content_type=ctype
            )
        assert ref is not None
        assert ref.key.endswith(MANIFEST_NAME)
        return ref

    def input(self, sid: str, ref: ObjectRef, run: str = "run-1") -> IntakeInput:
        return IntakeInput(submission_id=sid, run_id=run, stage="intake", manifest_ref=ref)

    async def report(self, sid: str, run: str = "run-1") -> IntakeReport:
        ref = await self.store.stat(ARTIFACTS_BUCKET, f"extraction/{sid}/{run}.report.json")
        assert ref is not None
        return await get_model(self.store, ref, IntakeReport)


@pytest.fixture(scope="module")
def llm_answers(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> dict[tuple[str, str], tuple[Any, dict[str, Any]]]:
    return acord_answers(world, maps, fake_renderer, (RIDGELINE, SUMMIT, COASTAL))


def _package(world: World, renderer: AcordRenderer, sid: str) -> dict[str, tuple[bytes, str]]:
    return inbox_package(world.by_id(sid), renderer, AS_OF)


def _replace(files: dict[str, tuple[bytes, str]], name: str, data: bytes) -> None:
    """Swap one file's bytes and re-pin it in the manifest, as a broker's own file would be."""
    files[name] = (data, files[name][1])
    manifest = json.loads(files[MANIFEST_NAME][0])
    for f in manifest["files"]:
        if f["name"] == name:
            f.update(sha256=hashlib.sha256(data).hexdigest(), size=len(data))
    files[MANIFEST_NAME] = (json.dumps(manifest).encode(), files[MANIFEST_NAME][1])


class ExtractWriteFails(InMemoryObjectStore):
    """S3 throttles the extract's write (``SlowDown``) after the documents were read."""

    async def put_bytes(self, bucket: str, key: str, data: bytes, **kw: Any) -> ObjectRef:
        if bucket == ARTIFACTS_BUCKET and not key.endswith(".report.json"):
            raise RuntimeError("SlowDown")
        return await super().put_bytes(bucket, key, data, **kw)


async def test_fillable_package_is_exact_and_free(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_package(world, fake_renderer, RIDGELINE), RIDGELINE)
    result = await rig.agent.run(rig.input(RIDGELINE, ref))

    assert set(result.path_per_doc.values()) == {ExtractionPath.ACROFORM}
    assert result.dq_flags == []
    assert result.cost.total_usd == 0
    assert rig.llm.requests == []
    truth = world.by_id(RIDGELINE).extract
    extract = await get_model(rig.store, result.extract_ref, SubmissionExtract)
    assert extract.flatten() == truth.flatten()
    assert (result.vehicle_count, result.driver_count) == (len(truth.vehicles), len(truth.drivers))
    assert result.extract_ref.key == f"extraction/{RIDGELINE}/run-1.json"
    assert result.extract_ref.bucket == ARTIFACTS_BUCKET

    report = await rig.report(RIDGELINE)
    assert report.other_documents
    assert all(n.startswith("loss_run_") for n in report.other_documents)
    assert {d.identification.method for d in report.documents} == {"acroform_field"}


async def test_flattened_package_takes_the_vision_path(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_package(world, fake_renderer, SUMMIT), SUMMIT)
    result = await rig.agent.run(rig.input(SUMMIT, ref))
    assert set(result.path_per_doc.values()) == {ExtractionPath.VISION_LLM}
    assert result.dq_flags == []
    extract = await get_model(rig.store, result.extract_ref, SubmissionExtract)
    assert extract.flatten() == world.by_id(SUMMIT).extract.flatten()
    assert result.cost.llm_usd > 0
    assert (await rig.report(SUMMIT)).cost == result.cost
    assert all(r.idempotency_key.endswith(".extract") for r in rig.llm.requests)  # no identify


async def test_scanned_package_takes_the_vision_path_and_raises_dq_flags(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_package(world, fake_renderer, COASTAL), COASTAL)
    result = await rig.agent.run(rig.input(COASTAL, ref))
    assert set(result.path_per_doc.values()) == {ExtractionPath.VISION_LLM}
    # The seeded bad check digit is unconfirmable on a scan: low confidence, not invalid.
    assert result.dq_flags == [DqFlag.DQ_VEHICLE_COUNT_MISMATCH, DqFlag.DQ_LOW_CONFIDENCE]
    kinds = sorted(r.idempotency_key.rsplit(".", 1)[1] for r in rig.llm.requests)
    n = len(result.path_per_doc)
    assert kinds == ["extract"] * n + ["identify"] * n
    assert result.cost.entries == 2 * n


async def test_a_rerun_rewrites_the_same_artifacts(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_package(world, fake_renderer, SUMMIT), SUMMIT)
    first = await rig.agent.run(rig.input(SUMMIT, ref))
    again = await rig.agent.run(rig.input(SUMMIT, ref))
    assert again.extract_ref == first.extract_ref
    assert again.cost == first.cost
    assert (await rig.report(SUMMIT)).cost == first.cost


async def test_a_tampered_file_fails_integrity(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_package(world, fake_renderer, RIDGELINE), RIDGELINE)
    await rig.store.put_bytes(INBOX_BUCKET, f"{RIDGELINE}/acord125.pdf", b"%PDF-1.7 tampered")
    with pytest.raises(ObjectIntegrityError):
        await rig.agent.run(rig.input(RIDGELINE, ref))


async def test_a_manifest_for_another_submission_is_refused(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_package(world, fake_renderer, RIDGELINE), RIDGELINE)
    with pytest.raises(IntakeFailedError, match="manifest is for SUB-2026-0001"):
        await rig.agent.run(rig.input(SUMMIT, ref))


async def test_no_usable_extract_raises_after_writing_the_billed_report(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> None:
    rig = Rig(ScriptedLLM(lambda _r, _o: None), maps)  # every LLM call refuses
    ref = await rig.drop(_package(world, fake_renderer, COASTAL), COASTAL)
    with pytest.raises(IntakeFailedError, match="no usable extract"):
        await rig.agent.run(rig.input(COASTAL, ref))
    assert (await rig.report(COASTAL)).cost.entries > 0
    manifest = await get_model(rig.store, ref, SubmissionManifest)
    assert manifest.submission_id == COASTAL


async def test_an_unavailable_llm_fails_the_run_so_it_is_retried(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    reader = scripted_reader(llm_answers)
    perfect = reader.answer

    def answer(req: LlmRequest, out: type[BaseModel]) -> BaseModel | None:
        if item_of(req).startswith("acord163"):
            raise LlmUnavailableError("LLM returned 429: rate limited")
        return perfect(req, out)

    reader.answer = answer
    rig = Rig(reader, maps)
    ref = await rig.drop(_package(world, fake_renderer, SUMMIT), SUMMIT)

    with pytest.raises(LlmUnavailableError):
        await rig.agent.run(rig.input(SUMMIT, ref))

    # No report: the worker and the API resume see an unfinished run and run it again.
    assert await rig.store.stat(ARTIFACTS_BUCKET, f"extraction/{SUMMIT}/run-1.report.json") is None


async def test_the_report_is_written_after_the_extract(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps, ExtractWriteFails())
    ref = await rig.drop(_package(world, fake_renderer, RIDGELINE), RIDGELINE)

    with pytest.raises(RuntimeError, match="SlowDown"):
        await rig.agent.run(rig.input(RIDGELINE, ref))

    # A report would mark the run done and its redelivery a duplicate, with no extract.
    key = f"extraction/{RIDGELINE}/run-1.report.json"
    assert await rig.store.stat(ARTIFACTS_BUCKET, key) is None


async def test_a_bad_driver_schedule_fails_before_any_llm_call(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps)
    files = _package(world, fake_renderer, SUMMIT)
    _replace(files, SCHEDULE_NAME, b"Driver #,First Name\n1,Ann\n")  # a CSV, not an xlsx
    ref = await rig.drop(files, SUMMIT)

    with pytest.raises(MapError, match="not an xlsx"):
        await rig.agent.run(rig.input(SUMMIT, ref))

    assert rig.llm.requests == []


async def test_unreadable_schedule_cells_are_listed_in_the_report(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    rig = Rig(scripted_reader(llm_answers), maps)
    files = _package(world, fake_renderer, RIDGELINE)
    wb = load_workbook(io.BytesIO(files[SCHEDULE_NAME][0]))
    wb["Drivers"].cell(row=2, column=HEADERS.index("Hire Date") + 1, value="TBD")
    buf = io.BytesIO()
    wb.save(buf)
    _replace(files, SCHEDULE_NAME, buf.getvalue())
    ref = await rig.drop(files, RIDGELINE)

    await rig.agent.run(rig.input(RIDGELINE, ref))

    rejected = (await rig.report(RIDGELINE)).rejected
    assert any("row 2 Hire Date" in r for r in rejected), rejected


async def test_each_document_is_an_extraction_span_without_values(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    otel = install()
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_package(world, fake_renderer, SUMMIT), SUMMIT)
    with otel.record():
        result = await rig.agent.run(rig.input(SUMMIT, ref))
    docs = {
        (s.attributes or {})["extraction.document"]: s.attributes or {}
        for s in otel.spans()
        if s.name == "extraction.document"
    }
    assert set(result.path_per_doc) <= set(docs)
    for name, path in result.path_per_doc.items():
        assert docs[name]["extraction.path"] == str(path)
        assert docs[name]["acord.form"]
        assert int(str(docs[name]["extraction.fields"])) > 0
    pii = {d.license.number for d in world.by_id(SUMMIT).extract.drivers if d.license is not None}
    assert not any(p in str(v) for a in docs.values() for v in a.values() for p in pii)
