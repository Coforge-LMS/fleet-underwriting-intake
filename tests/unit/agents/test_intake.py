"""IntakeAgent end to end on in-memory adapters: fillable, flattened and scanned packages."""

import asyncio
import hashlib
import io
import json
from collections.abc import Callable
from typing import Any

import pytest
from openpyxl import Workbook, load_workbook
from pydantic import BaseModel

from fleetuw.adapters.documents.extractors import VariantDispatchExtractor
from fleetuw.adapters.documents.form_identifier import AcordFormIdentifier
from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.agents.intake import IntakeAgent, IntakeFailedError, IntakeReport
from fleetuw.config.infra import ARTIFACTS_BUCKET, INBOX_BUCKET
from fleetuw.contracts.activities import IntakeInput
from fleetuw.contracts.manifest import MANIFEST_NAME, SubmissionManifest
from fleetuw.contracts.refs import ObjectRef
from fleetuw.documents.package import AcordMaps
from fleetuw.domain.decision import DqFlag
from fleetuw.domain.extract import ExtractionPath, SubmissionExtract
from fleetuw.observability.testing import install
from fleetuw.ports.llm import LlmRequest, LlmRequestError, LlmUnavailableError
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


async def test_a_changed_schedule_fails_the_run_before_any_llm_call(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    # A flattened package: every document would be a paid vision call.
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_package(world, fake_renderer, SUMMIT), SUMMIT)
    await rig.store.put_bytes(INBOX_BUCKET, f"{SUMMIT}/{SCHEDULE_NAME}", b"changed")
    with pytest.raises(ObjectIntegrityError):
        await rig.agent.run(rig.input(SUMMIT, ref))
    assert rig.llm.requests == []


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


def _reader_raising(
    llm_answers: dict[Any, Any], error: Exception, when: Callable[[str], bool]
) -> ScriptedLLM:
    """The perfect reader, except calls whose idempotency item matches ``when`` raise."""
    reader = scripted_reader(llm_answers)
    perfect = reader.answer

    def answer(req: LlmRequest, out: type[BaseModel]) -> BaseModel | None:
        if when(item_of(req)):
            raise error
        return perfect(req, out)

    reader.answer = answer
    return reader


async def test_a_misconfigured_llm_fails_one_document_not_the_run(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    error = LlmRequestError("LLM returned 400: bad request")
    rig = Rig(_reader_raising(llm_answers, error, lambda i: i.startswith("acord163")), maps)
    ref = await rig.drop(_package(world, fake_renderer, SUMMIT), SUMMIT)
    result = await rig.agent.run(rig.input(SUMMIT, ref))

    assert DqFlag.DQ_LOW_CONFIDENCE in result.dq_flags
    assert DqFlag.DQ_UNKNOWN_FORM_EDITION not in result.dq_flags
    failed = [d for d in (await rig.report(SUMMIT)).documents if d.errors]
    assert [d.name for d in failed] == ["acord163_p1.pdf"]
    assert failed[0].identification.edition is not None  # identified, then extraction failed
    assert failed[0].errors == ["LlmRequestError: LLM returned 400: bad request"]
    assert result.cost.entries > 0  # the other documents are still billed


@pytest.mark.parametrize(
    ("sid", "step"),
    [(SUMMIT, ".extract"), (COASTAL, ".identify")],  # flattened: extract; scanned: identify too
)
async def test_an_unavailable_llm_fails_the_run_before_its_report_so_it_is_retried(
    world: World,
    maps: AcordMaps,
    fake_renderer: AcordRenderer,
    llm_answers: dict[Any, Any],
    sid: str,
    step: str,
) -> None:
    # A report marks the run done: written now, the queue would drop the retry as a duplicate.
    error = LlmUnavailableError("LLM returned 429: rate limited")
    rig = Rig(_reader_raising(llm_answers, error, lambda i: i.endswith(step)), maps)
    ref = await rig.drop(_package(world, fake_renderer, sid), sid)
    with pytest.raises(LlmUnavailableError):
        await rig.agent.run(rig.input(sid, ref))
    assert await rig.store.stat(ARTIFACTS_BUCKET, f"extraction/{sid}/run-1.report.json") is None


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


Files = dict[str, tuple[bytes, str]]


def _with_schedule(files: Files, data: bytes) -> Files:
    """The package with its driver schedule replaced, and the manifest updated to match."""
    files = {**files, SCHEDULE_NAME: (data, files[SCHEDULE_NAME][1])}
    raw, ctype = files[MANIFEST_NAME]
    manifest = json.loads(raw)
    for f in manifest["files"]:
        if f["name"] == SCHEDULE_NAME:
            f.update(sha256=hashlib.sha256(data).hexdigest(), size=len(data))
    files[MANIFEST_NAME] = (json.dumps(manifest).encode(), ctype)
    return files


def _workbook(sheet: str) -> bytes:
    wb = Workbook()
    assert wb.active is not None
    wb.active.title = sheet
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def test_an_unreadable_driver_schedule_is_reported_not_fatal(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    # A broker renamed the sheet: the PDFs still make the extract.
    rig = Rig(scripted_reader(llm_answers), maps)
    files = _with_schedule(_package(world, fake_renderer, RIDGELINE), _workbook("Sheet1"))
    ref = await rig.drop(files, RIDGELINE)
    result = await rig.agent.run(rig.input(RIDGELINE, ref))

    assert result.extract_ref.key == f"extraction/{RIDGELINE}/run-1.json"
    errors = (await rig.report(RIDGELINE)).schedule_errors
    assert len(errors) == 1
    assert errors[0].startswith(f"{SCHEDULE_NAME}: ")


async def test_driver_schedule_row_errors_are_in_the_report(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    files = _package(world, fake_renderer, RIDGELINE)
    wb = load_workbook(io.BytesIO(files[SCHEDULE_NAME][0]))
    wb["Drivers"]["D2"] = "not a date"  # Date of Birth, first driver
    buf = io.BytesIO()
    wb.save(buf)
    rig = Rig(scripted_reader(llm_answers), maps)
    ref = await rig.drop(_with_schedule(files, buf.getvalue()), RIDGELINE)
    await rig.agent.run(rig.input(RIDGELINE, ref))

    errors = (await rig.report(RIDGELINE)).schedule_errors
    assert any(e.startswith("row 2 Date of Birth: ") for e in errors), errors


class _ExtractWriteFails(InMemoryObjectStore):
    async def put_bytes(self, bucket: str, key: str, data: bytes, **kw: Any) -> ObjectRef:
        if bucket == ARTIFACTS_BUCKET and key.endswith(".json") and ".report." not in key:
            raise ConnectionError("storage went away")
        return await super().put_bytes(bucket, key, data, **kw)


async def test_a_failed_extract_write_leaves_no_report_so_the_run_resumes(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    # A report is the "done" marker that startup resume checks; it must not exist alone.
    rig = Rig(scripted_reader(llm_answers), maps, _ExtractWriteFails())
    ref = await rig.drop(_package(world, fake_renderer, RIDGELINE), RIDGELINE)
    with pytest.raises(ConnectionError):
        await rig.agent.run(rig.input(RIDGELINE, ref))
    assert (
        await rig.store.stat(ARTIFACTS_BUCKET, f"extraction/{RIDGELINE}/run-1.report.json") is None
    )


class _FirstPdfFailsOthersHang(InMemoryObjectStore):
    def __init__(self, first_pdf: str) -> None:
        super().__init__()
        self.first_pdf = first_pdf
        self.cancelled: list[str] = []

    async def get_bytes(self, ref: ObjectRef) -> bytes:
        name = ref.key.rsplit("/", 1)[-1]
        if not name.endswith(".pdf"):
            return await super().get_bytes(ref)
        if name == self.first_pdf:
            raise ObjectIntegrityError(f"{ref.uri} changed since the ref was issued")
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled.append(name)
            raise
        return b""  # pragma: no cover


async def test_a_run_that_fails_stops_its_other_documents(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer, llm_answers: dict[Any, Any]
) -> None:
    # Otherwise they keep reading (and paying for LLM calls) after the run has failed.
    files = _package(world, fake_renderer, RIDGELINE)
    pdfs = [n for n in files if n.endswith(".pdf")]
    rig = Rig(scripted_reader(llm_answers), maps, _FirstPdfFailsOthersHang(pdfs[0]))
    ref = await rig.drop(files, RIDGELINE)
    with pytest.raises(ObjectIntegrityError):
        await asyncio.wait_for(rig.agent.run(rig.input(RIDGELINE, ref)), timeout=10)
    await asyncio.sleep(0)
    assert isinstance(rig.store, _FirstPdfFailsOthersHang)
    assert rig.store.cancelled  # documents that were mid-read were stopped
