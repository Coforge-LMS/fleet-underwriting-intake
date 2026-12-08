"""PDF variant detection and the inputs for form identification (pure, no I/O).

- **Variant:** AcroForm fields → ``FILLABLE``; otherwise a text layer → ``FLATTENED``;
  otherwise ``SCANNED`` (image-only pages).
- **Header/footer crops** for the LLM fallback: page 1's title band and footer band (where
  ACORD prints ``ACORD 129 (2009/11)``), rendered small. They carry the form's identity and,
  on ACORD layouts, none of the applicant's PII.
"""

from typing import Final

import pymupdf

from fleetuw.documents import acroform
from fleetuw.domain.acord import AcordFormRegistry, AcordFormSpec, parse_printed_editions
from fleetuw.ports.documents import PdfVariant

EDITION_FIELD: Final = "Form_EditionIdentifier_A"
HEADER_BAND: Final = 0.12  # top share of page 1
FOOTER_BAND: Final = 0.07  # bottom share of page 1
CROP_DPI: Final = 150


def detect_variant(pdf: bytes) -> PdfVariant:
    if acroform.field_count(pdf) > 0:
        return PdfVariant.FILLABLE
    if any(t.strip() for t in acroform.page_text(pdf)):
        return PdfVariant.FLATTENED
    return PdfVariant.SCANNED


def from_acroform(pdf: bytes, registry: AcordFormRegistry) -> AcordFormSpec | None:
    raw = acroform.read_fields(pdf).get(EDITION_FIELD)
    return registry.match_identifier(raw) if isinstance(raw, str) else None


def from_printed_text(pdf: bytes, registry: AcordFormRegistry) -> AcordFormSpec | None:
    """The first registered edition named in a printed ``ACORD nnn (YYYY/MM)`` footer."""
    for edition in parse_printed_editions("\n".join(acroform.page_text(pdf))):
        try:
            return registry.get(edition.form, edition.edition)
        except KeyError:
            continue
    return None


def mentions_acord(pdf: bytes) -> bool:
    """Whether the text layer names ACORD anywhere (every ACORD form prints its footer)."""
    return "ACORD" in "\n".join(acroform.page_text(pdf)).upper()


def header_footer_png(pdf: bytes, *, dpi: int = CROP_DPI) -> list[bytes]:
    """PNG crops of page 1's header and footer bands."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        page = doc[0]
        r = page.rect
        bands = [
            pymupdf.Rect(r.x0, r.y0, r.x1, r.y0 + r.height * HEADER_BAND),
            pymupdf.Rect(r.x0, r.y1 - r.height * FOOTER_BAND, r.x1, r.y1),
        ]
        return [bytes(page.get_pixmap(dpi=dpi, clip=b).tobytes("png")) for b in bands]
    finally:
        doc.close()
