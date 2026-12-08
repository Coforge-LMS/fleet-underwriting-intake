"""Text-layer reading for the flattened-PDF path."""

import pymupdf


def sorted_page_text(pdf: bytes) -> list[str]:
    """Each page's text in reading order (top-to-bottom, left-to-right)."""
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    try:
        return [str(doc[i].get_text("text", sort=True)) for i in range(doc.page_count)]
    finally:
        doc.close()
