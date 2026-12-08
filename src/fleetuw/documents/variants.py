"""The three ACORD variants of a filled form.

- ``fillable``: the filled AcroForm, fields kept.
- ``flattened``: field appearances burned into the page; a text layer, no fields.
- ``scanned``: each page rasterised, skewed, speckled and JPEG-compressed, then rewrapped
  as an image-only PDF: no fields and no text layer, so only vision extraction works.

The scan is deterministic for a given seed: skew and noise come from ``random.Random(seed)``
and Pillow's encoders are deterministic, so rendered package hashes are stable.
"""

import io
import random
from dataclasses import dataclass
from typing import Final

import pymupdf
from PIL import Image, ImageChops, ImageFilter

from fleetuw.documents.acroform import flatten

__all__ = ["ScanSettings", "flatten", "scan"]

_WHITE: Final = 255


@dataclass(frozen=True)
class ScanSettings:
    dpi: int = 200
    max_skew_deg: float = 1.2
    speckle_per_million: int = 900  # dark specks per million pixels
    blur_radius: float = 0.4
    jpeg_quality: int = 55


def _speckle(size: tuple[int, int], rng: random.Random, per_million: int) -> Image.Image:
    """A white image with sparse dark specks, from seeded random bytes (fast, C-level)."""
    width, height = size
    noise = Image.frombytes("L", size, rng.randbytes(width * height))
    cutoff = 255 - max(1, round(256 * per_million / 1_000_000))
    return noise.point(lambda v: 40 if v > cutoff else _WHITE)


def _degrade(page: Image.Image, rng: random.Random, s: ScanSettings) -> Image.Image:
    angle = rng.uniform(-s.max_skew_deg, s.max_skew_deg)
    img = page.rotate(angle, resample=Image.Resampling.BICUBIC, expand=False, fillcolor=_WHITE)
    img = ImageChops.darker(img, _speckle(img.size, rng, s.speckle_per_million))
    return img.filter(ImageFilter.GaussianBlur(s.blur_radius))


def scan(pdf: bytes, *, seed: int, settings: ScanSettings | None = None) -> bytes:
    """An image-only PDF that looks like a fax/scan of ``pdf``."""
    s = settings or ScanSettings()
    rng = random.Random(seed)  # noqa: S311 - deterministic test data, not security
    out = pymupdf.open()
    with pymupdf.open(stream=pdf, filetype="pdf") as src:
        if src.is_form_pdf:
            src.bake(annots=True, widgets=True)
        for page in src:
            pix = page.get_pixmap(dpi=s.dpi, colorspace=pymupdf.csGRAY, annots=True)
            img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
            buf = io.BytesIO()
            _degrade(img, rng, s).save(buf, format="JPEG", quality=s.jpeg_quality, optimize=False)
            target = out.new_page(width=page.rect.width, height=page.rect.height)
            target.insert_image(target.rect, stream=buf.getvalue())
    out.set_metadata({})
    data = bytes(out.tobytes(garbage=3, deflate=True, no_new_id=True))
    out.close()
    return data
