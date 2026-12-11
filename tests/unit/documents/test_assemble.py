"""Assembling per-document extractions and the intake DQ checks."""

from typing import Any

import pytest

from fleetuw.adapters.documents.extractors import AcroFormExtractor
from fleetuw.documents.assemble import Assembly, SourceDocument, assemble
from fleetuw.documents.package import AcordMaps
from fleetuw.documents.schedule import read_schedule
from fleetuw.documents.validate import dq_checks
from fleetuw.domain.decision import DqFlag
from fleetuw.domain.extract import ExtractionPath
from fleetuw.ports.documents import PdfVariant
from fleetuw.seed.build import SCHEDULE_NAME, AcordRenderer, driver_schedule
from fleetuw.seed.generate import World
from tests.support.acord import real_blank_cache, registry
from tests.support.factories import make_settings
from tests.support.paths import CONFIG

pytestmark = pytest.mark.slow

SETTINGS = make_settings(config_dir=CONFIG)


async def _sources(renderer: AcordRenderer, world: World, sid: str) -> list[SourceDocument]:
    ex = AcroFormExtractor(SETTINGS)
    out = []
    for d in renderer.fillable(world.by_id(sid)):
        spec = registry().get(d.planned.form, d.planned.edition)
        got = await ex.extract(
            d.fillable, form=spec, variant=PdfVariant.FILLABLE, idempotency_key=f"{sid}:t:x"
        )
        out.append(SourceDocument(d.planned.filename, f"{sid}/{d.planned.filename}", got))
    return out


async def _assembly(renderer: AcordRenderer, world: World, sid: str) -> Assembly:
    docs = await _sources(renderer, world, sid)
    schedule = read_schedule(driver_schedule(world.by_id(sid)))
    return assemble(docs, schedule=schedule, schedule_key=f"{sid}/{SCHEDULE_NAME}")


def _maps(maps: AcordMaps) -> list[Any]:
    return [maps.map_for(s.form, s.edition) for s in registry().active()]


async def test_clean_package_assembles_to_ground_truth_without_flags(
    fake_renderer: AcordRenderer, world: World, maps: AcordMaps
) -> None:
    sid = "SUB-2026-0001"
    out = await _assembly(fake_renderer, world, sid)
    assert out.errors == []
    assert out.conflicts == []
    assert out.extract is not None
    assert out.extract.flatten() == world.by_id(sid).extract.flatten()
    vin = out.extract.provenance["vehicles[0].vin"]
    assert vin.document.object_key == f"{sid}/acord129_p1.pdf"
    cdl = out.extract.provenance["drivers[0].license.cdl_class"]
    assert cdl.path is ExtractionPath.XLSX
    assert cdl.document.object_key == f"{sid}/{SCHEDULE_NAME}"
    paths = {p.path for p in out.extract.provenance.values()}
    assert paths == {ExtractionPath.ACROFORM, ExtractionPath.XLSX}
    assert dq_checks(out.extract, _maps(maps)).flags == []


async def test_coastal_flags_count_mismatch_and_bad_vin(
    fake_renderer: AcordRenderer, world: World, maps: AcordMaps
) -> None:
    sid = "SUB-2026-0008"
    out = await _assembly(fake_renderer, world, sid)
    assert (out.errors, out.conflicts) == ([], [])
    assert out.extract is not None
    assert out.extract.flatten() == world.by_id(sid).extract.flatten()  # bad VIN kept, flagged
    report = dq_checks(out.extract, _maps(maps))
    assert report.flags == [DqFlag.DQ_VEHICLE_COUNT_MISMATCH, DqFlag.DQ_INVALID_VIN]
    assert report.details[DqFlag.DQ_VEHICLE_COUNT_MISMATCH] == ["9 vehicles scheduled, 10 declared"]


async def test_an_unconfirmed_bad_vin_is_low_confidence_not_invalid(
    fake_renderer: AcordRenderer, world: World, maps: AcordMaps
) -> None:
    # The LLM path gives a VIN the page does not confirm confidence 0: it may be a misread,
    # so a person checks it (DQ_LOW_CONFIDENCE) rather than the broker being blamed.
    out = await _assembly(fake_renderer, world, "SUB-2026-0008")
    assert out.extract is not None
    bad = next(i for i, v in enumerate(out.extract.vehicles) if v.vin_issues)
    key = f"vehicles[{bad}].vin"
    unconfirmed = out.extract.provenance[key].model_copy(update={"confidence": 0.0})
    extract = out.extract.model_copy(
        update={"provenance": {**out.extract.provenance, key: unconfirmed}}
    )

    report = dq_checks(extract, _maps(maps))

    assert (report.flags, report.details[DqFlag.DQ_LOW_CONFIDENCE]) == (
        [DqFlag.DQ_VEHICLE_COUNT_MISMATCH, DqFlag.DQ_LOW_CONFIDENCE],
        [f"{key} (0.00)"],
    )


async def test_a_rejected_value_is_dropped_not_fatal(
    fake_renderer: AcordRenderer, world: World, maps: AcordMaps
) -> None:
    docs = await _sources(fake_renderer, world, "SUB-2026-0001")
    i = next(i for i, d in enumerate(docs) if d.filename == "acord129_p1.pdf")
    bad = docs[i].extraction.model_copy(
        update={"values": {**docs[i].extraction.values, "vehicles[1].garaging_state": "Ohio"}}
    )
    docs[i] = SourceDocument(docs[i].filename, docs[i].object_key, bad)
    out = assemble(docs)
    assert out.extract is not None
    assert out.extract.vehicles[1].garaging_state is None
    assert out.rejected[0].startswith("vehicles.1.garaging_state")
    assert "vehicles[1].garaging_state" not in out.extract.provenance
    report = dq_checks(out.extract, _maps(maps))
    assert "vehicles[1].garaging_state" in report.details[DqFlag.DQ_MISSING_REQUIRED_FIELD]


async def test_a_bad_required_value_drops_its_object_not_the_extract(
    fake_renderer: AcordRenderer, world: World, maps: AcordMaps
) -> None:
    docs = await _sources(fake_renderer, world, "SUB-2026-0001")
    i = next(i for i, d in enumerate(docs) if d.filename == "acord125.pdf")
    ex = docs[i].extraction
    bad = {**ex.values, "insured.mailing_address.state": "Ohio"}
    docs[i] = SourceDocument(
        docs[i].filename, docs[i].object_key, ex.model_copy(update={"values": bad})
    )
    out = assemble(docs)
    assert out.extract is not None
    assert out.extract.insured.mailing_address is None
    assert out.rejected[-1] == "insured.mailing_address: dropped, no state"
    report = dq_checks(out.extract, _maps(maps))
    assert "insured.mailing_address.state" in report.details[DqFlag.DQ_MISSING_REQUIRED_FIELD]


async def test_a_driver_missing_a_licence_field_keeps_the_driver(
    fake_renderer: AcordRenderer, world: World, maps: AcordMaps
) -> None:
    docs = await _sources(fake_renderer, world, "SUB-2026-0001")
    i = next(i for i, d in enumerate(docs) if d.filename == "acord127.pdf")
    ex, gone = docs[i].extraction, "drivers[0].license.state"
    assert gone in ex.values
    values = {k: v for k, v in ex.values.items() if k != gone}
    prov = {k: v for k, v in ex.provenance.items() if k != gone}
    docs[i] = SourceDocument(
        docs[i].filename, docs[i].object_key,
        ex.model_copy(update={"values": values, "provenance": prov}),
    )  # fmt: skip
    out = assemble(docs)
    truth = world.by_id("SUB-2026-0001").extract
    assert out.extract is not None
    assert out.dropped_rows == []
    assert out.extract.drivers[0].license is None
    assert out.extract.drivers[0].date_of_birth == truth.drivers[0].date_of_birth
    report = dq_checks(out.extract, _maps(maps))
    assert gone in report.details[DqFlag.DQ_MISSING_REQUIRED_FIELD]


async def test_a_row_without_a_vin_is_dropped_and_provenance_shifts(
    fake_renderer: AcordRenderer, world: World, maps: AcordMaps
) -> None:
    docs = await _sources(fake_renderer, world, "SUB-2026-0001")
    i = next(i for i, d in enumerate(docs) if d.filename == "acord129_p1.pdf")
    ex = docs[i].extraction
    values = {k: v for k, v in ex.values.items() if k != "vehicles[0].vin"}
    prov = {k: v for k, v in ex.provenance.items() if k != "vehicles[0].vin"}
    docs[i] = SourceDocument(
        docs[i].filename, docs[i].object_key,
        ex.model_copy(update={"values": values, "provenance": prov}),
    )  # fmt: skip
    out = assemble(docs)
    truth = world.by_id("SUB-2026-0001").extract
    assert out.extract is not None
    assert out.dropped_rows == ["vehicles[0]: row dropped, no vin"]
    assert len(out.extract.vehicles) == len(truth.vehicles) - 1
    assert out.extract.vehicles[0].vin == truth.vehicles[1].vin
    assert out.extract.provenance["vehicles[0].vin"].source_field == "Vehicle_VINIdentifier_B"
    report = dq_checks(out.extract, _maps(maps), dropped_rows=out.dropped_rows)
    assert DqFlag.DQ_MISSING_REQUIRED_FIELD in report.flags
    assert DqFlag.DQ_VEHICLE_COUNT_MISMATCH in report.flags


async def test_a_missing_page_leaves_a_gap_and_a_valid_extract(
    fake_renderer: AcordRenderer, world: World
) -> None:
    docs = [
        d
        for d in await _sources(fake_renderer, world, "SUB-2026-0001")
        if d.filename != "acord129_p1.pdf"
    ]
    out = assemble(docs)
    assert out.missing_items["vehicles"] == [0, 1, 2, 3, 4]
    assert out.extract is not None
    second_page_first = world.by_id("SUB-2026-0001").extract.vehicles[5].vin
    assert out.extract.vehicles[0].vin == second_page_first
    assert out.extract.provenance["vehicles[0].vin"].source_field == "Vehicle_VINIdentifier_A"


@pytest.mark.acord
async def test_the_licensed_blanks_assemble_to_ground_truth(world: World, maps: AcordMaps) -> None:
    cache = real_blank_cache()
    if cache is None:
        pytest.skip("licensed ACORD blanks not in .cache/acord (make fetch-acord)")

    def blanks(spec):  # type: ignore[no-untyped-def]
        data = cache.get(spec)
        assert data is not None
        return data

    renderer = AcordRenderer(maps, registry(), blanks, seed=1)
    sid = "SUB-2026-0002"  # 18 PU, 21 drivers: 125, 127, 163, 129 x4
    out = await _assembly(renderer, world, sid)
    assert (out.errors, out.conflicts) == ([], [])
    assert out.extract is not None
    assert out.extract.flatten() == world.by_id(sid).extract.flatten()


def test_no_insured_means_no_extract() -> None:
    out = assemble([])
    assert out.extract is None
    assert out.errors[0].startswith("invalid extract")
    assert dq_checks(None, []).flags == [DqFlag.DQ_MISSING_REQUIRED_FIELD]


@pytest.mark.parametrize(
    ("kw", "flag"),
    [
        ({"unknown_documents": ["mystery.pdf"]}, DqFlag.DQ_UNKNOWN_FORM_EDITION),
        ({"failed_documents": ["acord129_p1.pdf"]}, DqFlag.DQ_LOW_CONFIDENCE),
        ({"threshold": 1.01}, DqFlag.DQ_LOW_CONFIDENCE),
    ],
)
async def test_document_level_flags(
    fake_renderer: AcordRenderer, world: World, maps: AcordMaps, kw: dict[str, Any], flag: DqFlag
) -> None:
    out = await _assembly(fake_renderer, world, "SUB-2026-0001")
    assert dq_checks(out.extract, _maps(maps), **kw).flags == [flag]
