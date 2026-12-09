"""Package planning (ACORD 129/163 pagination) and the fill → read-back round trip."""

import io
import math
import zipfile
from datetime import datetime

import pytest
from openpyxl import Workbook

from fleetuw.documents.package import AcordMaps, PackageFile, plan_package, read_acroform_package
from fleetuw.documents.schedule import HEADERS, read_schedule, write_schedule
from fleetuw.domain.acord import FormEdition
from fleetuw.domain.extract import ExtractionPath
from fleetuw.seed.build import SCHEDULE_NAME, AcordRenderer, driver_schedule
from fleetuw.seed.generate import GeneratedSubmission, World
from tests.support.acord import real_blank_cache, registry


def _files(renderer: AcordRenderer, sub: GeneratedSubmission) -> list[PackageFile]:
    files = [
        PackageFile(
            d.planned.filename,
            FormEdition(form=d.planned.form, edition=d.planned.edition),
            d.fillable,
        )
        for d in renderer.fillable(sub)
    ]
    return [*files, PackageFile(SCHEDULE_NAME, None, driver_schedule(sub))]


def test_titan_48_power_units_paginate_onto_ten_129_pages(world: World, maps: AcordMaps) -> None:
    titan = world.by_id("SUB-2026-0005")
    assert len(titan.extract.vehicles) == 48
    plan = plan_package(titan.extract, maps)
    pages = [d for d in plan if d.form == "129"]
    assert [d.filename for d in pages] == [f"acord129_p{i}.pdf" for i in range(1, 11)]
    assert [len(d.items["vehicles"]) for d in pages] == [5] * 9 + [3]
    assert sorted(i for d in pages for i in d.items["vehicles"]) == list(range(48))


def test_titan_drivers_fill_127_then_spill_onto_163(world: World, maps: AcordMaps) -> None:
    titan = world.by_id("SUB-2026-0005")
    plan = plan_package(titan.extract, maps)
    driver_docs = [
        (d.filename, len(d.items.get("drivers", []))) for d in plan if d.form in ("127", "163")
    ]
    assert driver_docs == [("acord127.pdf", 13), ("acord163_p1.pdf", 24), ("acord163_p2.pdf", 18)]


def test_small_fleets_need_no_163(world: World, maps: AcordMaps) -> None:
    bayou = world.by_id("SUB-2026-0003")  # 10 drivers fit on ACORD 127
    forms = [d.form for d in plan_package(bayou.extract, maps)]
    assert "163" not in forms
    assert forms.count("129") == math.ceil(len(bayou.extract.vehicles) / 5)


@pytest.mark.slow
@pytest.mark.parametrize("sid", ["SUB-2026-0001", "SUB-2026-0008"])
def test_round_trip_equals_ground_truth(
    sid: str, world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> None:
    sub = world.by_id(sid)
    read = read_acroform_package(_files(fake_renderer, sub), maps)
    assert read.errors == []
    assert read.extract is not None
    assert read.extract.flatten() == sub.extract.flatten()


@pytest.mark.slow
def test_round_trip_records_provenance(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> None:
    sub = world.by_id("SUB-2026-0001")
    read = read_acroform_package(_files(fake_renderer, sub), maps)
    assert read.extract is not None
    vin = read.extract.provenance.get("vehicles[0].vin")
    cdl = read.extract.provenance.get("drivers[0].license.cdl_class")
    assert vin is not None
    assert vin.path is ExtractionPath.ACROFORM
    assert vin.document.form == "129"
    assert cdl is not None
    assert cdl.path is ExtractionPath.XLSX
    paths = {p.path for p in read.extract.provenance.values()}
    assert paths == {ExtractionPath.ACROFORM, ExtractionPath.XLSX}


@pytest.mark.slow
def test_a_missing_129_page_is_reported(
    world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> None:
    sub = world.by_id("SUB-2026-0001")
    files = [f for f in _files(fake_renderer, sub) if f.filename != "acord129_p2.pdf"]
    read = read_acroform_package(files, maps)
    assert any(e.startswith("missing vehicles rows") for e in read.errors)


def test_driver_schedule_round_trip(world: World) -> None:
    sub = world.by_id("SUB-2026-0001")
    drivers = sub.extract.model_dump(mode="json")["drivers"]
    data = write_schedule(drivers, title="t", created=datetime(2026, 11, 26, 9, 0))
    assert data == write_schedule(drivers, title="t", created=datetime(2026, 11, 26, 9, 0))
    core = zipfile.ZipFile(io.BytesIO(data)).read("docProps/core.xml")
    assert b">2026-11-26T09:00:00Z</dcterms:modified>" in core  # openpyxl would stamp "now"
    r = read_schedule(data)
    assert r.errors == []
    assert len(r.items["drivers"]) == len(drivers)
    assert r.items["drivers"][0]["license"]["cdl_class"] == drivers[0]["license"]["cdl_class"]
    assert r.provenance["drivers[0].first_name"].startswith("Drivers!")
    assert "Driver #" in HEADERS


def test_driver_numbers_may_carry_the_d_prefix() -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Drivers"
    ws.append(list(HEADERS))
    ws.append(["D02", "Ana", "Ruiz"])
    ws.append([" 3 ", "Bo", "Li"])
    ws.append(["D00", "No", "One"])
    buf = io.BytesIO()
    wb.save(buf)
    r = read_schedule(buf.getvalue())
    assert r.items["drivers"][1]["first_name"] == "Ana"
    assert r.items["drivers"][2]["first_name"] == "Bo"
    assert r.errors == ["row 4: driver number 'D00'"]


@pytest.mark.acord
def test_round_trip_on_the_licensed_blanks(world: World, maps: AcordMaps) -> None:
    cache = real_blank_cache()
    if cache is None:
        pytest.skip("licensed ACORD blanks not in .cache/acord (make fetch-acord)")

    def blanks(spec):  # type: ignore[no-untyped-def]
        data = cache.get(spec)
        assert data is not None
        return data

    renderer = AcordRenderer(maps, registry(), blanks, seed=1)
    sub = world.by_id("SUB-2026-0002")  # 18 PU, 21 drivers: 125, 127, 163, 129 x4
    read = read_acroform_package(_files(renderer, sub), maps)
    assert read.errors == []
    assert read.extract is not None
    assert read.extract.flatten() == sub.extract.flatten()
