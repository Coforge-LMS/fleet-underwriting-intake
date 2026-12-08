"""Test doubles for the ACORD blanks (which never enter images or source control: ADR-006).

A *fake blank* is built from the committed field inventory: the same field names, kinds,
pages, rects and max lengths, plus a printed footer naming the form edition, but none of
ACORD's text or artwork. Fills, read-backs, flattening and scanning behave as they do on
the real form, so the documents library and the seeder are testable everywhere.

Tests needing the real blanks use the ``real_blanks`` fixture: they skip when the local
cache (``make fetch-acord``) is empty, unless ``REQUIRE_ACORD_BLANKS=1``.
"""

import os
from functools import cache

import pymupdf
import pytest
from pymupdf import mupdf

from fleetuw.documents.inventory import BlankCache, FieldInventory
from fleetuw.domain.acord import AcordFormRegistry, AcordFormSpec
from tests.support.paths import CONFIG, CONTRACTS, ROOT

_WIDGET_TYPES = {
    "text": mupdf.PDF_WIDGET_TYPE_TEXT,
    "checkbox": mupdf.PDF_WIDGET_TYPE_CHECKBOX,
    "radio": mupdf.PDF_WIDGET_TYPE_CHECKBOX,
    "combobox": mupdf.PDF_WIDGET_TYPE_TEXT,
    "listbox": mupdf.PDF_WIDGET_TYPE_TEXT,
    "signature": mupdf.PDF_WIDGET_TYPE_TEXT,
    "button": mupdf.PDF_WIDGET_TYPE_TEXT,
}


@cache
def registry() -> AcordFormRegistry:
    return AcordFormRegistry.from_yaml(CONFIG / "acord" / "forms.yaml")


@cache
def inventory(form: str, edition: str) -> FieldInventory:
    spec = registry().get(form, edition)
    return FieldInventory.load(CONTRACTS / "acord" / spec.inventory_file)


EDITION_FIELD = "Form_EditionIdentifier_A"


@cache
def fake_blank(form: str, edition: str) -> bytes:
    """Fields, footer and the pre-filled edition identifier, like the licensed blank."""
    inv = inventory(form, edition)
    identifier = registry().get(form, edition).edition_identifier
    doc = pymupdf.open()
    for _ in range(inv.page_count):
        doc.new_page(width=612, height=792)  # inserting pages invalidates earlier Page objects
    for i in range(1, inv.page_count + 1):
        page = doc[i - 1]
        page.insert_text(
            (36, 780),
            f"FAKE ACORD {form} ({edition}) page {i} - test double, not the licensed form",
            fontsize=6,
        )
        for f in (f for f in inv.fields if f.page == i):
            x0, y0, x1, y1 = f.rect
            w = pymupdf.Widget()
            w.field_name = f.name
            w.field_type = _WIDGET_TYPES[f.kind.value]
            w.rect = pymupdf.Rect(x0, y0, max(x1, x0 + 4), max(y1, y0 + 4))
            w.text_fontsize = 0
            if f.max_length:
                w.text_maxlen = f.max_length
            if f.name == EDITION_FIELD:
                w.field_value = identifier
            page.add_widget(w)
    doc.set_metadata({})
    data = bytes(doc.tobytes(garbage=3, deflate=True, no_new_id=True))
    doc.close()
    return data


def fake_blanks(spec: AcordFormSpec) -> bytes:
    """A ``BlankSource`` for ``AcordRenderer``."""
    return fake_blank(spec.form, spec.edition)


def real_blank_cache() -> BlankCache | None:
    cache_ = BlankCache(ROOT / ".cache" / "acord")
    if all(cache_.get(s) is not None for s in registry().active()):
        return cache_
    if os.environ.get("REQUIRE_ACORD_BLANKS") == "1":
        pytest.fail(
            "REQUIRE_ACORD_BLANKS=1 but the ACORD blank cache is incomplete "
            "(run `make fetch-acord`)"
        )
    return None
