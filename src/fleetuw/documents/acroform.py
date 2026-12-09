"""AcroForm primitives on PDF bytes: inventory, fill, read, and layer checks (PyMuPDF).

Values are plain strings for text fields and booleans for checkboxes. Fills are
byte-deterministic: metadata is cleared and no new document ID is generated, so the same
blank and values always produce the same bytes (seed determinism).

PyMuPDF is not thread-safe, so async callers run PDF work through ``on_pdf_thread``: one
thread, off the event loop.
"""

import asyncio
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

import pymupdf
from pydantic import BaseModel, ConfigDict, Field
from pymupdf import mupdf

FieldValue = str | bool

_KINDS: Final[dict[int, str]] = {
    mupdf.PDF_WIDGET_TYPE_BUTTON: "button",
    mupdf.PDF_WIDGET_TYPE_CHECKBOX: "checkbox",
    mupdf.PDF_WIDGET_TYPE_COMBOBOX: "combobox",
    mupdf.PDF_WIDGET_TYPE_LISTBOX: "listbox",
    mupdf.PDF_WIDGET_TYPE_RADIOBUTTON: "radio",
    mupdf.PDF_WIDGET_TYPE_SIGNATURE: "signature",
    mupdf.PDF_WIDGET_TYPE_TEXT: "text",
}
_TOGGLES: Final = (mupdf.PDF_WIDGET_TYPE_CHECKBOX, mupdf.PDF_WIDGET_TYPE_RADIOBUTTON)
_OFF: Final = "Off"


class FieldKind(StrEnum):
    TEXT = "text"
    CHECKBOX = "checkbox"
    RADIO = "radio"
    COMBOBOX = "combobox"
    LISTBOX = "listbox"
    SIGNATURE = "signature"
    BUTTON = "button"


class AcroField(BaseModel):
    """One AcroForm field (metadata only: no ACORD text is copied, ADR-006)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    kind: FieldKind
    page: int = Field(ge=1, description="First page the field appears on")
    rect: tuple[float, float, float, float]
    widgets: int = Field(ge=1, description="Widgets sharing the name (repeated headers)")
    max_length: int | None = Field(default=None, ge=1)
    on_value: str | None = Field(default=None, description="Checkbox/radio 'on' state")


class UnknownFieldError(KeyError):
    """A value was given for a field the form does not have."""


_PDF_THREAD: Final = ThreadPoolExecutor(max_workers=1, thread_name_prefix="pymupdf")


async def on_pdf_thread[**P, T](fn: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """``fn(*args, **kwargs)`` on the one PDF thread, so the event loop keeps serving."""
    return await asyncio.get_running_loop().run_in_executor(
        _PDF_THREAD, lambda: fn(*args, **kwargs)
    )


def _open(pdf: bytes) -> pymupdf.Document:
    return pymupdf.open(stream=pdf, filetype="pdf")


def _save(doc: pymupdf.Document) -> bytes:
    doc.set_metadata({})
    return bytes(doc.tobytes(garbage=3, deflate=True, no_new_id=True))


def inventory(pdf: bytes) -> list[AcroField]:
    """Every field once, in page then widget order."""
    seen: dict[str, AcroField] = {}
    with _open(pdf) as doc:
        for page in doc:
            for w in page.widgets():
                name = w.field_name
                if name in seen:
                    seen[name] = seen[name].model_copy(update={"widgets": seen[name].widgets + 1})
                    continue
                toggle = w.field_type in _TOGGLES
                seen[name] = AcroField(
                    name=name,
                    kind=FieldKind(_KINDS.get(w.field_type, "text")),
                    page=page.number + 1,
                    rect=(
                        round(w.rect.x0, 1),
                        round(w.rect.y0, 1),
                        round(w.rect.x1, 1),
                        round(w.rect.y1, 1),
                    ),
                    widgets=1,
                    max_length=(w.text_maxlen or None) if not toggle else None,
                    on_value=str(w.on_state()) if toggle else None,
                )
    return list(seen.values())


def _values(doc: Any) -> dict[str, FieldValue]:  # an open pymupdf.Document
    out: dict[str, FieldValue] = {}
    for page in doc:
        for w in page.widgets():
            if w.field_type in _TOGGLES:
                value = w.field_value
                if value not in (None, "", _OFF, False) and str(value) == str(w.on_state()):
                    out[w.field_name] = True
                continue
            text = (w.field_value or "").strip() if isinstance(w.field_value, str) else ""
            if text:
                out[w.field_name] = text
    return out


def read_fields(pdf: bytes) -> dict[str, FieldValue]:
    """Non-empty values: text fields as stripped strings, checked boxes as ``True``."""
    with _open(pdf) as doc:
        return _values(doc)


@dataclass(frozen=True)
class PdfFacts:
    """What form identification reads from a PDF, from one parse."""

    widgets: int
    values: dict[str, FieldValue]  # as ``read_fields``
    text: list[str]  # as ``page_text``: one entry per page

    @property
    def joined_text(self) -> str:
        return "\n".join(self.text)


def facts(pdf: bytes) -> PdfFacts:
    with _open(pdf) as doc:
        widgets = sum(1 for page in doc for _ in page.widgets())
        return PdfFacts(widgets, _values(doc), [str(page.get_text()) for page in doc])


def fill(pdf: bytes, values: Mapping[str, FieldValue]) -> bytes:
    """Fill fields by name (every widget of a repeated field) and set NeedAppearances."""
    with _open(pdf) as doc:
        seen: set[str] = set()
        for page in doc:  # one pass: iterating widgets is the expensive part
            for w in page.widgets():
                seen.add(w.field_name)
                if w.field_name not in values:
                    continue
                value = values[w.field_name]
                if w.field_type in _TOGGLES:
                    w.field_value = w.on_state() if value else _OFF
                else:
                    w.field_value = "" if value is False else str(value)
                w.update()
        unknown = sorted(set(values) - seen)
        if unknown:
            raise UnknownFieldError(f"fields not in this form: {unknown}")
        doc.need_appearances(True)
        return _save(doc)


def flatten(pdf: bytes) -> bytes:
    """Burn field appearances into page content and drop the AcroForm (text layer stays)."""
    with _open(pdf) as doc:
        doc.bake(annots=True, widgets=True)
        return _save(doc)


def field_count(pdf: bytes) -> int:
    with _open(pdf) as doc:
        return sum(1 for page in doc for _ in page.widgets())


def page_count(pdf: bytes) -> int:
    with _open(pdf) as doc:
        return int(doc.page_count)


def page_text(pdf: bytes) -> list[str]:
    """Extractable text per page; empty strings mean no text layer (scanned)."""
    with _open(pdf) as doc:
        return [str(page.get_text()) for page in doc]
