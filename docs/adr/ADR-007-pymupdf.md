# ADR-007: PyMuPDF for ACORD form filling and PDF rendering

- **Status:** Accepted · **Date:** 2026-12-02 · **Updated:** 2026-12-08

## Context
Intake reads AcroForm values, page text and page-1 crops from ACORD PDFs. The seed generator
fills the licensed 125/127/129/163 blanks from scenario data, reads the values back to prove the
round trip, produces the **flattened** and **scanned** variants, and draws loss-run PDFs.

pypdf fills AcroForm values but leaves appearance generation to the viewer
(`NeedAppearances`), cannot rasterise a page (needed for scans and crops), and has no
text-drawing API. PyMuPDF does all of these in one library and fills ACORD 129 (48 vehicles
across 10 pages) in about a second.

PyMuPDF is **AGPL-3.0** (or a commercial Artifex licence). The project owner approved its use
on 2026-12-02.

## Decision
- Use **PyMuPDF (`pymupdf>=1.28.2,<2`)** for filling, reading, flattening, rasterising and
  drawing PDFs. Only `fleetuw.documents` (`acroform`, `identify`, `text`, `variants`) and
  `fleetuw.seed.render` import it.
- Output is deterministic: `tobytes(garbage=3, deflate=True, no_new_id=True)` and empty
  metadata. A re-rendered package has the same bytes, so dropping it again writes nothing.
- PyMuPDF's type hints are partial, so mypy's `disallow_untyped_calls` is relaxed only for the
  modules that call it (`pyproject.toml`).

## Consequences
- ✅ One dependency covers fill, read-back, flatten, rasterise and draw.
- ⚠️ **AGPL.** Acceptable while the service is not offered to third parties. A commercial
  deployment needs an Artifex licence or a swap to pypdf plus pdfium/poppler, contained by the
  module boundary above.
- ⚠️ SWIG emits DeprecationWarnings on import; pytest filters them.

## Alternatives considered
- **pypdf** (BSD): fill and read only; no rasteriser or drawing; appearances left to viewers.
- **pdfrw / reportlab**: drawing without reliable AcroForm filling, or the reverse; two libraries.
- **poppler `pdftoppm`** for scans: a subprocess per page, and still needs a filler.
