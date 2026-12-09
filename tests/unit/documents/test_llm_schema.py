"""Field map → structured-output model → AcroForm fields, lossless against the fill."""

import json
from typing import get_args

import pytest
from pydantic import BaseModel

from fleetuw.adapters.llm.litellm_llm import strict_schema
from fleetuw.documents.fieldmap import read_values
from fleetuw.documents.llm_schema import (
    ITEM_NUMBER,
    from_acro_fields,
    output_model_for,
    to_acro_fields,
)
from fleetuw.documents.package import AcordMaps
from fleetuw.seed.build import AcordRenderer
from fleetuw.seed.generate import World

SIDS = ["SUB-2026-0001", "SUB-2026-0002", "SUB-2026-0008"]  # 125/127/129, +163, bad VIN


@pytest.mark.parametrize("sid", SIDS)
def test_round_trip_reproduces_the_acroform_read(
    sid: str, world: World, maps: AcordMaps, fake_renderer: AcordRenderer
) -> None:
    for doc in fake_renderer.fillable(world.by_id(sid)):
        fmap = maps.map_for(doc.planned.form, doc.planned.edition)
        model = output_model_for(fmap)
        answer = model.model_validate_json(from_acro_fields(fmap, doc.values).model_dump_json())
        fields, errors = to_acro_fields(fmap, answer)
        assert errors == []
        got, want = read_values(fmap, fields), read_values(fmap, doc.values)
        assert (got.data, got.items) == (want.data, want.items), doc.planned.filename
        assert got.provenance == want.provenance


def test_every_property_is_required_and_has_no_nulls(maps: AcordMaps) -> None:
    for form, edition in [("125", "2016/03"), ("127", "2015/12"), ("129", "2009/11")]:
        model = output_model_for(maps.map_for(form, edition))
        schema = model.model_json_schema()
        text = json.dumps(schema)
        assert '"null"' not in text
        assert "anyOf" not in text
        assert set(schema["required"]) == set(schema["properties"])
        strict = json.dumps(strict_schema(model))  # what constrained decoding receives
        assert "$ref" not in strict
        assert '"additionalProperties": true' not in strict


def test_properties_are_named_after_paths_and_describe_the_format(maps: AcordMaps) -> None:
    schema = output_model_for(maps.map_for("129", "2009/11")).model_json_schema()
    assert "insured__legal_name" in schema["properties"]
    assert "Form_CompletionDate_A" not in json.dumps(schema)  # fill-only context entries
    row = schema["$defs"][schema["properties"]["vehicles"]["items"]["$ref"].split("/")[-1]]
    assert {ITEM_NUMBER, "vin", "model_year", "cost_new"} <= set(row["properties"])
    assert "MM/DD/YYYY" in schema["properties"]["policy__effective_date"]["description"]
    assert "Vehicle_VINIdentifier" in row["properties"]["vin"]["description"]


def test_163_rows_are_keyed_by_driver_number(maps: AcordMaps) -> None:
    schema = output_model_for(maps.map_for("163", "2012/06")).model_json_schema()
    row = schema["$defs"][schema["properties"]["drivers"]["items"]["$ref"].split("/")[-1]]
    assert ITEM_NUMBER not in row["properties"]  # the key field is the driver_id entry
    assert "driver_id" in row["properties"]


def test_labelled_segments_join_back(maps: AcordMaps) -> None:
    fmap = maps.map_for("127", "2015/12")
    model = output_model_for(fmap)
    blank = from_acro_fields(fmap, {})
    answer = model.model_validate(
        {**blank.model_dump(), "insured__usdot_number": "3141592", "operations__interstate": "Y"}
    )
    fields, _ = to_acro_fields(fmap, answer)
    assert fields["CommercialVehicleLineOfBusiness_RemarkText_A"] == "USDOT: 3141592; Interstate: Y"


def _row_model(model: type[BaseModel], group: str) -> type[BaseModel]:
    row: type[BaseModel] = get_args(model.model_fields[group].annotation)[0]
    return row


def test_blank_strings_false_boxes_and_empty_rows_are_dropped(maps: AcordMaps) -> None:
    fmap = maps.map_for("129", "2009/11")
    model = output_model_for(fmap)
    blank = from_acro_fields(fmap, {}).model_dump()
    assert blank["vehicles"] == []
    empty_row = dict.fromkeys(_row_model(model, "vehicles").model_fields, "")
    answer = model.model_validate({**blank, "vehicles": [empty_row]})
    assert to_acro_fields(fmap, answer) == ({}, [])


def test_too_many_rows_are_reported(maps: AcordMaps) -> None:
    fmap = maps.map_for("129", "2009/11")
    model = output_model_for(fmap)
    blank = from_acro_fields(fmap, {}).model_dump()
    row_model = model.model_fields["vehicles"].annotation.__args__[0]  # type: ignore[union-attr]
    rows = [
        {**dict.fromkeys(row_model.model_fields, ""), ITEM_NUMBER: str(i), "vin": f"V{i}"}
        for i in range(1, 8)
    ]
    fields, errors = to_acro_fields(fmap, model.model_validate({**blank, "vehicles": rows}))
    assert errors == ["vehicles: 7 rows read, the form has 5; extra rows dropped"]
    assert fields["Vehicle_VINIdentifier_E"] == "V5"
