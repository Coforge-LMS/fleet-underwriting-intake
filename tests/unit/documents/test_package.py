"""Package planning (ACORD 129/163 pagination) and the xlsx driver schedule.

The fill → extract round trip runs through the intake path in ``test_assemble``.
"""

import io
import math
import zipfile
from datetime import datetime

from openpyxl import Workbook

from fleetuw.documents.package import AcordMaps, plan_package
from fleetuw.documents.schedule import HEADERS, read_schedule, write_schedule
from fleetuw.seed.generate import World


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


def test_a_repeated_driver_number_keeps_the_first_row_and_is_reported() -> None:
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.title = "Drivers"
    ws.append(list(HEADERS))
    ws.append(["D03", "Ana", "Lopez"])
    ws.append(["D03", "Ben"])  # a typo for D04: must not overwrite Ana or lend her its cells
    buf = io.BytesIO()
    wb.save(buf)
    r = read_schedule(buf.getvalue())
    ana = {"driver_id": "D03", "first_name": "Ana", "last_name": "Lopez"}
    assert r.items["drivers"] == {2: ana}
    assert r.errors == ["row 3: driver number 'D03' repeats; row skipped"]
