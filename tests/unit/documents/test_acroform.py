"""AcroForm primitives and the PDF variants, on fake blanks built from the inventories."""

import threading

import pytest

from fleetuw.documents import acroform, variants
from fleetuw.documents.acroform import UnknownFieldError
from tests.support.acord import fake_blank, inventory

BLANK_129 = ("129", "2009/11")


@pytest.fixture(scope="module")
def blank() -> bytes:
    return fake_blank(*BLANK_129)


@pytest.fixture(scope="module")
def filled(blank: bytes) -> bytes:
    return acroform.fill(
        blank,
        {
            "NamedInsured_FullName_A": "Ridgeline Freight LLC",
            "Vehicle_VINIdentifier_A": "1XKYD49X0LJ123456",
        },
    )


def test_inventory_of_a_fake_blank_matches_the_committed_one(blank: bytes) -> None:
    got = {(f.name, f.page) for f in acroform.inventory(blank)}
    want = {(f.name, f.page) for f in inventory(*BLANK_129).fields}
    assert got == want


def test_fill_then_read_back(filled: bytes) -> None:
    values = acroform.read_fields(filled)
    assert values == {
        # Pre-filled on the blank, as on the licensed form; it identifies the edition.
        "Form_EditionIdentifier_A": "ACORD 0129 2009-11 Acroform",
        "NamedInsured_FullName_A": "Ridgeline Freight LLC",
        "Vehicle_VINIdentifier_A": "1XKYD49X0LJ123456",
    }


def test_fill_rejects_unknown_fields(blank: bytes) -> None:
    with pytest.raises(UnknownFieldError, match="Not_A_Field"):
        acroform.fill(blank, {"Not_A_Field": "x"})


def test_fill_is_byte_deterministic(blank: bytes, filled: bytes) -> None:
    again = acroform.fill(
        blank,
        {
            "NamedInsured_FullName_A": "Ridgeline Freight LLC",
            "Vehicle_VINIdentifier_A": "1XKYD49X0LJ123456",
        },
    )
    assert again == filled


def test_flattened_has_no_fields_but_keeps_text(filled: bytes) -> None:
    flat = variants.flatten(filled)
    assert acroform.field_count(flat) == 0
    assert "Ridgeline Freight LLC" in acroform.page_text(flat)[0]


def test_scanned_has_no_text_layer_and_no_fields(filled: bytes) -> None:
    scan = variants.scan(filled, seed=7)
    assert acroform.field_count(scan) == 0
    assert all(not t.strip() for t in acroform.page_text(scan))
    assert acroform.page_count(scan) == acroform.page_count(filled)


def test_scan_is_seeded(filled: bytes) -> None:
    assert variants.scan(filled, seed=7) == variants.scan(filled, seed=7)
    assert variants.scan(filled, seed=7) != variants.scan(filled, seed=8)


@pytest.mark.parametrize("variant", ["fillable", "flattened"])
def test_facts_are_the_separate_reads_in_one_parse(filled: bytes, variant: str) -> None:
    pdf = filled if variant == "fillable" else variants.flatten(filled)
    got = acroform.facts(pdf)
    assert got.widgets == acroform.field_count(pdf)
    assert got.values == acroform.read_fields(pdf)
    assert got.text == acroform.page_text(pdf)


async def test_pdf_work_runs_on_one_thread_off_the_event_loop(filled: bytes) -> None:
    def where(pdf: bytes) -> tuple[str, int]:
        return threading.current_thread().name, acroform.page_count(pdf)

    first, second = [await acroform.on_pdf_thread(where, filled) for _ in range(2)]
    assert first[0] == second[0] != threading.current_thread().name
    assert first[0].startswith("pymupdf")
    assert first[1] == acroform.page_count(filled)
