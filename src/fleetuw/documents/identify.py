"""PDF variant detection and the inputs for form identification (on ``acroform.facts``).

- **Variant:** AcroForm fields → ``FILLABLE``; otherwise a text layer → ``FLATTENED``;
  otherwise ``SCANNED`` (image-only pages).
- **Header/footer crops** for the LLM fallback: page 1's title band and footer band (where
  ACORD prints ``ACORD 129 (2009/11)``), rendered small. They carry the form's identity and,
  on ACORD layouts, none of the applicant's PII.
- **Page images** for the vision path: vision models read images, not PDFs.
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
# Whole pages for the vision path, at the dpi each variant was measured at in the local Qwen3-VL
# eval (2026-12-09). Scans: 300 read hard VINs that 200 missed. Flattened: 200 (98.9%); at 300
# the model shifted the ACORD 125 mailing address a field (city into line2, 2026-12-10).
PAGE_DPI: Final = {PdfVariant.FLATTENED: 200, PdfVariant.SCANNED: 300}
# Upper estimate of the vision tokens one letter page costs at 300 dpi (measured ~4300).
PAGE_TOKENS: Final = 4300
# (dpi drop, JPEG quality), tried in order when a request is capped (page_images).
JPEG_STEPS: Final = ((0, 75), (0, 60), (50, 75), (50, 60), (100, 75), (100, 60))
JPEG_MIN_DPI: Final = 150  # below it the eval misread digits in amounts (ADR-016)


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


def page_pngs(pdf: bytes, *, dpi: int) -> list[bytes]:
    """One grayscale PNG per page, in order."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        return [
            bytes(doc[i].get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY).tobytes("png"))
            for i in range(doc.page_count)
        ]
    finally:
        doc.close()


def page_images(pdf: bytes, *, dpi: int, max_bytes: int | None = None) -> list[dict[str, Any]]:
    """One ``image`` block per page: lossless grayscale PNGs, or, when the request is capped
    (``max_request_mb`` in the models file), grayscale JPEGs at the first step of
    ``JPEG_STEPS`` (dpi lowered by 50, then quality) whose base64 total fits ``max_bytes``.
    ``ValueError`` if even the last step does not fit.

    Bedrock's Qwen3-VL rejects a request over about 4 MB, and one 300 dpi PNG of a scanned
    page is 3-4 MB, so on AWS every scan and every multi-page form failed.
    """
    if max_bytes is None:
        return [png_block(png) for png in page_pngs(pdf, dpi=dpi)]
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        for drop, quality in JPEG_STEPS:
            if dpi - drop < JPEG_MIN_DPI:
                break
            pixmaps = (doc[i].get_pixmap(dpi=dpi - drop, colorspace=pymupdf.csGRAY)
                       for i in range(doc.page_count))  # fmt: skip
            images = [_block(bytes(px.tobytes("jpg", jpg_quality=quality)), "image/jpeg")
                      for px in pixmaps]  # fmt: skip
            if sum(len(b["source"]["data"]) for b in images) <= max_bytes:
                return images
        raise ValueError(
            f"{doc.page_count} pages do not fit the {max_bytes / 1e6:.1f} MB request limit "
            f"even as JPEG at {max(dpi - JPEG_STEPS[-1][0], JPEG_MIN_DPI)} dpi"
        )
    finally:
        doc.close()


def png_block(png: bytes) -> dict[str, Any]:
    """An LLM ``image`` content block for one PNG."""
    return _block(png, "image/png")


def _block(data: bytes, media_type: str) -> dict[str, Any]:
    b64 = base64.standard_b64encode(data).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}}
