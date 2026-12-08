"""SubmissionExtract with per-field provenance."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from fleetuw.domain.extract import (
    DocumentRef,
    ExtractionPath,
    FieldProvenance,
    SubmissionExtract,
)


def _extract_data() -> dict[str, Any]:
    return {
        "policy": {"effective_date": date(2027, 1, 1), "expiration_date": date(2028, 1, 1)},
        "producer": {"name": "Great Lakes Wholesale", "code": "GLW-001"},
        "insured": {
            "legal_name": "Ridgeline Freight LLC",
            "fein": "31-1234567",
            "usdot_number": "3012345",
            "mailing_address": {
                "line1": "400 Industrial Pkwy",
                "city": "Columbus",
                "state": "OH",
                "postal_code": "43215",
            },
        },
        "operations": {
            "radius_band": "INTERMEDIATE",
            "max_radius_miles": 180,
            "commodities": ["general freight"],
            "interstate": True,
        },
        "vehicles": [
            {
                "vin": "1M8GDM9AXKP042788",
                "model_year": 2021,
                "make": "Freightliner",
                "gvwr_lb": 80000,
                "body_type": "TRACTOR",
                "cost_new": Decimal("165000"),
                "garaging_state": "OH",
            },
            {"vin": "11111111111111111", "model_year": 2020, "garaging_state": "OH"},
        ],
        "drivers": [
            {
                "driver_id": "D01",
                "first_name": "Dana",
                "last_name": "Ortiz",
                "date_of_birth": date(1985, 4, 12),
                "license": {"number": "OH1234567", "state": "OH", "cdl_class": "A"},
            }
        ],
        "declared_vehicle_count": 2,
        "declared_driver_count": 1,
    }


def _prov(form: str, page: int, path: ExtractionPath, field: str | None = None) -> FieldProvenance:
    return FieldProvenance(
        document=DocumentRef(form=form, edition="2016/03", page=page),
        path=path,
        source_field=field,
        confidence=1.0 if path is ExtractionPath.ACROFORM else 0.9,
    )


def test_extract_flattens_to_dotted_paths() -> None:
    x = SubmissionExtract.model_validate(_extract_data())
    flat = x.flatten()
    assert flat["insured.legal_name"] == "Ridgeline Freight LLC"
    assert flat["insured.mailing_address.city"] == "Columbus"
    assert flat["vehicles[0].vin"] == "1M8GDM9AXKP042788"
    assert flat["vehicles[1].vin"] == "11111111111111111"
    assert flat["drivers[0].license.number"] == "OH1234567"
    assert flat["vehicles[0].cost_new"] == "165000"
    assert flat["policy.effective_date"] == "2027-01-01"
    assert flat["operations.commodities[0]"] == "general freight"
    assert "provenance" not in " ".join(flat)
    assert "schema_version" not in flat


def test_flatten_skips_unset_values() -> None:
    flat = SubmissionExtract.model_validate(_extract_data()).flatten()
    assert "vehicles[1].make" not in flat


def test_provenance_keys_must_be_real_paths() -> None:
    data = _extract_data()
    data["provenance"] = {
        "vehicles[0].vin": _prov("129", 1, ExtractionPath.ACROFORM, "Vehicle_VINIdentifier_A")
    }
    x = SubmissionExtract.model_validate(data)
    assert x.provenance_for("vehicles[0].vin") is not None

    data["provenance"] = {"vehicles[7].vin": _prov("129", 2, ExtractionPath.ACROFORM)}
    with pytest.raises(ValueError, match=r"vehicles\[7\]\.vin"):
        SubmissionExtract.model_validate(data)


def test_paths_by_extraction_path() -> None:
    data = _extract_data()
    data["provenance"] = {
        "vehicles[0].vin": _prov("129", 1, ExtractionPath.ACROFORM),
        "vehicles[1].vin": _prov("129", 1, ExtractionPath.VISION_LLM),
        "insured.legal_name": _prov("125", 1, ExtractionPath.TEXT_LLM),
    }
    x = SubmissionExtract.model_validate(data)
    counts = x.provenance_summary()
    assert counts == {
        ExtractionPath.ACROFORM: 1,
        ExtractionPath.TEXT_LLM: 1,
        ExtractionPath.VISION_LLM: 1,
    }


def test_confidence_bounds() -> None:
    with pytest.raises(ValueError, match="confidence"):
        FieldProvenance(
            document=DocumentRef(form="129", page=1), path=ExtractionPath.ACROFORM, confidence=1.5
        )


def test_page_numbers_start_at_one() -> None:
    with pytest.raises(ValueError, match="page"):
        DocumentRef(form="129", page=0)


def test_power_units_and_counts() -> None:
    x = SubmissionExtract.model_validate(_extract_data())
    assert x.power_unit_count == 2  # unknown body type counts as a power unit
    assert x.vin_set == {"1M8GDM9AXKP042788", "11111111111111111"}


def test_json_round_trip_is_lossless() -> None:
    x = SubmissionExtract.model_validate(_extract_data())
    again = SubmissionExtract.model_validate_json(x.model_dump_json())
    assert again == x
    assert again.flatten() == x.flatten()


def test_extract_is_immutable() -> None:
    x = SubmissionExtract.model_validate(_extract_data())
    with pytest.raises(ValueError, match="frozen"):
        x.declared_vehicle_count = 3  # type: ignore[misc]


def test_minimal_extract_is_allowed_so_missing_fields_become_dq_flags() -> None:
    x = SubmissionExtract.model_validate({"insured": {"legal_name": "Unknown Co"}})
    assert x.vehicles == []
    assert x.operations is None
