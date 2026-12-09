"""Field-map value formats, map validation, and fill ↔ read symmetry (no PDFs involved)."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from fleetuw.documents.acroform import AcroField, FieldKind
from fleetuw.documents.fieldmap import (
    FieldMap,
    GroupMap,
    MapEntry,
    MapError,
    ReadResult,
    ValueFormat,
    decode,
    encode,
    fields_for,
    get_path,
    merge,
    read_values,
    set_path,
)

F = ValueFormat


@given(st.dates(min_value=date(1900, 1, 1), max_value=date(2100, 12, 31)))
def test_dates_round_trip(d: date) -> None:
    raw = encode(F.DATE, d.isoformat())
    assert raw == d.strftime("%m/%d/%Y")
    assert decode(F.DATE, raw) == d.isoformat()


@given(st.decimals(min_value=0, max_value=10**9, places=2, allow_nan=False, allow_infinity=False))
def test_money_round_trips_with_two_places(v: Decimal) -> None:
    raw = encode(F.MONEY, str(v))
    assert isinstance(raw, str)
    assert decode(F.MONEY, raw) == str(v.quantize(Decimal("0.01")))


@given(st.integers(min_value=1, max_value=99))
def test_driver_ids_round_trip(n: int) -> None:
    did = f"D{n:02d}"
    assert decode(F.DRIVER_ID, encode(F.DRIVER_ID, did)) == did  # type: ignore[arg-type]


@given(
    st.lists(st.text(alphabet="abcdefghij klm", min_size=1).map(str.strip).filter(bool), max_size=5)
)
def test_csv_round_trips(items: list[str]) -> None:
    raw = encode(F.CSV, items)
    assert (decode(F.CSV, raw) if raw is not None else []) == items


@pytest.mark.parametrize(
    ("fmt", "value", "raw"),
    [
        (F.TEXT, "Acme", "Acme"),
        (F.INT, 12, "12"),
        (F.YES_NO, True, "Y"),
        (F.YES_NO, False, "N"),
        (F.INT_CSV, [1, 3], "1, 3"),
        (F.CHECKBOX, True, True),
        (F.MONEY, "125000.00", "125,000.00"),
    ],
)
def test_encode_decode_examples(fmt: ValueFormat, value: object, raw: object) -> None:
    assert encode(fmt, value) == raw
    assert decode(fmt, raw) == value  # type: ignore[arg-type]


def test_none_and_empty_lists_leave_fields_empty() -> None:
    assert encode(F.TEXT, None) is None
    assert encode(F.CSV, []) is None


@pytest.mark.parametrize(
    ("fmt", "raw"),
    [
        (F.DATE, "13/45/2020"),
        (F.INT, "twelve"),
        (F.YES_NO, "maybe"),
        (F.MONEY, "lots"),
        (F.DATE, True),
    ],
)
def test_unreadable_values_raise_map_error(fmt: ValueFormat, raw: object) -> None:
    with pytest.raises(MapError):
        decode(fmt, raw)  # type: ignore[arg-type]


def test_entry_needs_exactly_one_source() -> None:
    with pytest.raises(ValidationError):
        MapEntry(field="X", path="a", value="b")
    with pytest.raises(ValidationError):
        MapEntry(field="X")


def test_group_fields_must_be_templated() -> None:
    with pytest.raises(ValidationError):
        GroupMap(
            name="vehicles",
            path="vehicles",
            rows=["A"],
            key="Vehicle_Key_{row}",
            entries=[MapEntry(field="Vehicle_VIN", path="vin")],
        )


def _map() -> FieldMap:
    return FieldMap(
        form="999",
        edition="2020/01",
        map_version=1,
        entries=[
            MapEntry(field="Name", path="insured.legal_name", required=True),
            MapEntry(field="Remarks", path="insured.usdot_number", label="USDOT"),
            MapEntry(
                field="Remarks", path="operations.interstate", label="Interstate", format=F.YES_NO
            ),
            MapEntry(field="Eff", path="policy.effective_date", format=F.DATE),
            MapEntry(field="Done", context="completion_date", format=F.DATE),
            MapEntry(field="Hazmat", path="operations.hazmat", format=F.CHECKBOX),
        ],
        groups=[
            GroupMap(
                name="vehicles",
                path="vehicles",
                rows=["A", "B"],
                key="Veh_No_{row}",
                entries=[
                    MapEntry(field="Veh_VIN_{row}", path="vin"),
                    MapEntry(field="Veh_Cost_{row}", path="cost_new", format=F.MONEY),
                ],
            )
        ],
    )


DATA: dict[str, Any] = {
    "insured": {"legal_name": "Ridgeline Freight LLC", "usdot_number": "1695145"},
    "operations": {"interstate": True, "hazmat": True},
    "policy": {"effective_date": "2027-01-01"},
    "vehicles": [
        {"vin": "1XKYD49X0LJ123456", "cost_new": "150000.00"},
        {"vin": "3AKJHHDR5NSAA0001", "cost_new": "99000.50"},
    ],
}


def test_fields_for_packs_labels_and_rows() -> None:
    fmap = _map()
    items = {"vehicles": list(enumerate(DATA["vehicles"]))}
    values = fields_for(fmap, DATA, items=items, context={"completion_date": "2026-11-26"})
    assert values["Remarks"] == "USDOT: 1695145; Interstate: Y"
    assert values["Done"] == "11/26/2026"
    assert values["Hazmat"] is True
    assert values["Veh_No_B"] == "2"
    assert values["Veh_Cost_A"] == "150,000.00"


def test_read_values_inverts_fields_for() -> None:
    fmap = _map()
    items = {"vehicles": list(enumerate(DATA["vehicles"]))}
    r = read_values(
        fmap, fields_for(fmap, DATA, items=items, context={"completion_date": "2026-11-26"})
    )
    assert r.errors == []
    assert r.data["insured"] == DATA["insured"]
    assert r.data["operations"] == DATA["operations"]
    assert r.items["vehicles"] == {0: DATA["vehicles"][0], 1: DATA["vehicles"][1]}
    assert r.provenance["insured.usdot_number"] == "Remarks"
    assert r.provenance["vehicles[1].vin"] == "Veh_VIN_B"


def test_read_values_reports_bad_values() -> None:
    r = read_values(_map(), {"Eff": "not a date", "Veh_No_A": "x"})
    assert len(r.errors) == 2


def test_rows_without_or_with_a_repeated_item_number_are_reported() -> None:
    no_number = read_values(_map(), {"Veh_VIN_A": "1XKYD49X0LJ123456"})
    assert no_number.items["vehicles"] == {}
    assert no_number.errors == ["Veh_No_A: row A has values but no item number"]

    repeated = read_values(
        _map(),
        {"Veh_No_A": "1", "Veh_VIN_A": "1XKYD49X0LJ123456",
         "Veh_No_B": "1", "Veh_VIN_B": "3AKJHHDR5NSAA0001"},
    )  # fmt: skip
    assert repeated.items["vehicles"] == {0: {"vin": "1XKYD49X0LJ123456"}}  # first row wins
    assert repeated.errors == ["Veh_No_B: item number 1 repeats; row B skipped"]


def test_merge_first_value_wins_and_reports_conflicts() -> None:
    a = ReadResult(
        data={"insured": {"legal_name": "A"}},
        items={"vehicles": {0: {"vin": "V1"}}},
        provenance={"insured.legal_name": "N1"},
    )
    b = ReadResult(
        data={"insured": {"legal_name": "B"}},
        items={"vehicles": {2: {"vin": "V3"}}},
        provenance={"insured.legal_name": "N2"},
    )
    m = merge([a, b])
    assert m.data["insured"]["legal_name"] == "A"
    assert m.provenance["insured.legal_name"] == (0, "N1")
    assert m.conflicts == ["insured.legal_name: 'A' vs 'B'"]
    assert m.missing_items == {"vehicles": [1]}


def test_check_inventory_finds_missing_fields_kind_mismatches_and_row_counts() -> None:
    fields = [
        AcroField(name=n, kind=FieldKind.TEXT, page=1, rect=(0, 0, 1, 1), widgets=1)
        for n in (
            "Name",
            "Remarks",
            "Eff",
            "Done",
            "Hazmat",
            "Veh_No_A",
            "Veh_VIN_A",
            "Veh_Cost_A",
            "Veh_No_B",
            "Veh_VIN_B",
        )
    ]
    problems = _map().check_inventory(fields, {"vehicles": 3})
    assert "Veh_Cost_B: not in the form" in problems
    assert any(p.startswith("Hazmat: mapped as checkbox") for p in problems)
    assert "group vehicles: 2 rows, registry says 3" in problems


def test_paths() -> None:
    d: dict[str, object] = {}
    set_path(d, "a.b.c", 1)
    assert get_path(d, "a.b.c") == 1
    assert get_path(d, "a.x") is None
