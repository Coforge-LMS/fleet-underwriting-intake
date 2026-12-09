"""PDF variant detection and the inputs for form identification (on ``acroform.facts``).

- **Variant:** AcroForm fields → ``FILLABLE``; otherwise a text layer → ``FLATTENED``;
  otherwise ``SCANNED`` (image-only pages).
- **Header/footer crops** for the LLM fallback: page 1's title band and footer band (where
  ACORD prints ``ACORD 129 (2009/11)``), rendered small. They carry the form's identity and,
  on ACORD layouts, none of the applicant's PII.
"""

import base64
from typing import Any, Final

import pymupdf

from fleetuw.documents.acroform import PdfFacts
from fleetuw.domain.acord import AcordFormRegistry, AcordFormSpec, parse_printed_editions
from fleetuw.ports.documents import PdfVariant

EDITION_FIELD: Final = "Form_EditionIdentifier_A"
HEADER_BAND: Final = 0.12  # top share of page 1
FOOTER_BAND: Final = 0.07  # bottom share of page 1
CROP_DPI: Final = 150
# Whole pages for the vision path: about 2100 Qwen3-VL tokens per letter page at 150 dpi.
PAGE_DPI: Final = 150
# Upper estimate of the vision tokens one letter page costs at PAGE_DPI (measured ~2100).
PAGE_TOKENS: Final = 2300


def detect_variant(pdf: PdfFacts) -> PdfVariant:
    if pdf.widgets > 0:
        return PdfVariant.FILLABLE
    if any(t.strip() for t in pdf.text):
        return PdfVariant.FLATTENED
    return PdfVariant.SCANNED


def from_acroform(pdf: PdfFacts, registry: AcordFormRegistry) -> AcordFormSpec | None:
    raw = pdf.values.get(EDITION_FIELD)
    return registry.match_identifier(raw) if isinstance(raw, str) else None


def from_printed_text(pdf: PdfFacts, registry: AcordFormRegistry) -> AcordFormSpec | None:
    """The first registered edition named in a printed ``ACORD nnn (YYYY/MM)`` footer."""
    for edition in parse_printed_editions(pdf.joined_text):
        try:
            return registry.get(edition.form, edition.edition)
        except KeyError:
            continue
    return None


def mentions_acord(pdf: PdfFacts) -> bool:
    """Whether the text layer names ACORD anywhere (every ACORD form prints its footer)."""
    return "ACORD" in pdf.joined_text.upper()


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


def page_pngs(pdf: bytes, *, dpi: int = PAGE_DPI) -> list[bytes]:
    """One PNG per page, in order (vision models read images, not PDFs)."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        return [bytes(doc[i].get_pixmap(dpi=dpi).tobytes("png")) for i in range(doc.page_count)]
    finally:
        doc.close()


def png_block(png: bytes) -> dict[str, Any]:
    """An LLM ``image`` content block for one PNG."""
    data = base64.standard_b64encode(png).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": data}}
