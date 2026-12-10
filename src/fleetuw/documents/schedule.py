"""The broker's driver schedule spreadsheet (xlsx).

ACORD 127/163 have no CDL class or endorsement columns, so brokers send them on a driver
schedule. Columns map to driver paths the same way ACORD fields do (``fieldmap``), and the
sheet reads back into a ``ReadResult`` that merges with the ACORD reads.

openpyxl stamps the current time into the workbook and its zip entries; ``write_schedule``
pins both so the same drivers always give the same bytes.
"""

import io
import re
import zipfile
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any, Final

from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

from fleetuw.documents.fieldmap import (
    MapError,
    ReadResult,
    ValueFormat,
    driver_number,
    get_path,
    set_path,
)

SHEET: Final = "Drivers"
GROUP_PATH: Final = "drivers"
_ZIP_EPOCH: Final = (1980, 1, 1, 0, 0, 0)

# (header, driver path, format). The first column is the row key (driver number).
COLUMNS: Final[tuple[tuple[str, str, ValueFormat], ...]] = (
    ("Driver #", "driver_id", ValueFormat.DRIVER_ID),
    ("First Name", "first_name", ValueFormat.TEXT),
    ("Last Name", "last_name", ValueFormat.TEXT),
    ("Date of Birth", "date_of_birth", ValueFormat.DATE),
    ("License #", "license.number", ValueFormat.TEXT),
    ("License State", "license.state", ValueFormat.TEXT),
    ("CDL Class", "license.cdl_class", ValueFormat.TEXT),
    ("Endorsements", "license.endorsements", ValueFormat.CSV),
    ("Restrictions", "license.restrictions", ValueFormat.CSV),
    ("Hire Date", "hire_date", ValueFormat.DATE),
    ("Years CDL Experience", "years_commercial_experience", ValueFormat.INT),
)
HEADERS: Final = tuple(c[0] for c in COLUMNS)
PATHS: Final = tuple(c[1] for c in COLUMNS)


def _cell(fmt: ValueFormat, value: Any) -> Any:
    if value is None:
        return None
    match fmt:
        case ValueFormat.DATE:
            return date.fromisoformat(str(value))
        case ValueFormat.INT:
            return int(value)
        case ValueFormat.CSV:
            return ", ".join(str(v) for v in value) or None
        case ValueFormat.DRIVER_ID:
            return driver_number(value)
        case _:
            return str(value)


def _uncell(fmt: ValueFormat, value: Any) -> Any:
    if isinstance(value, datetime):
        value = value.date()
    if fmt is ValueFormat.DATE:
        if isinstance(value, date):
            return value.isoformat()
        raise MapError(f"expected a date, got {value!r}")
    if fmt is ValueFormat.CSV:
        return [p.strip() for p in str(value).split(",") if p.strip()]
    if fmt is ValueFormat.DRIVER_ID:
        return f"D{driver_number(value):02d}"
    if fmt is ValueFormat.INT:
        return int(value)
    return str(value).strip()


_MODIFIED = re.compile(rb"(<dcterms:modified[^>]*>)[^<]*(</dcterms:modified>)")


def _pin_zip(data: bytes, modified: datetime) -> bytes:
    """Fixed zip timestamps and order, and ``dcterms:modified`` (openpyxl stamps "now" on save)."""
    stamp = modified.strftime("%Y-%m-%dT%H:%M:%SZ").encode()
    src = zipfile.ZipFile(io.BytesIO(data))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in sorted(src.infolist(), key=lambda i: i.filename):
            pinned = zipfile.ZipInfo(info.filename, date_time=_ZIP_EPOCH)
            pinned.compress_type = zipfile.ZIP_DEFLATED
            pinned.external_attr = 0o600 << 16
            body = src.read(info.filename)
            if info.filename == "docProps/core.xml":
                body = _MODIFIED.sub(rb"\g<1>" + stamp + rb"\g<2>", body)
            dst.writestr(pinned, body)
    return out.getvalue()


def write_schedule(drivers: Sequence[Mapping[str, Any]], *, title: str, created: datetime) -> bytes:
    """Driver rows (JSON-mode driver dicts) as a deterministic xlsx."""
    wb = Workbook()
    ws = wb.active
    if ws is None:  # pragma: no cover - a new Workbook always has a sheet
        raise RuntimeError("openpyxl created a workbook without a sheet")
    ws.title = SHEET
    ws.append(list(HEADERS))
    for d in drivers:
        ws.append([_cell(fmt, get_path(d, path)) for _, path, fmt in COLUMNS])
    for col, (header, _, fmt) in zip(ws.iter_cols(min_row=2), COLUMNS, strict=False):
        for cell in col:
            if fmt is ValueFormat.DATE:
                cell.number_format = "mm/dd/yyyy"
        letter = get_column_letter(col[0].column or 1) if col else "A"
        ws.column_dimensions[letter].width = max(12, len(header) + 2)
    wb.properties.title = title
    wb.properties.creator = "fleetuw seed"
    wb.properties.created = created
    wb.properties.modified = created
    buf = io.BytesIO()
    wb.save(buf)
    return _pin_zip(buf.getvalue(), created)


def read_schedule(data: bytes) -> ReadResult:
    """Rows back to ``drivers[i]`` values, keyed by the driver number in column 1.

    ``MapError`` when the file is not a driver schedule (not an xlsx, no Drivers sheet, wrong
    header): retrying cannot fix that.
    """
    result = ReadResult()
    slots = result.items.setdefault(GROUP_PATH, {})
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except zipfile.BadZipFile as e:
        raise MapError(f"driver schedule is not an xlsx file: {e}") from e
    try:
        if SHEET not in wb.sheetnames:
            raise MapError(f"driver schedule has no {SHEET!r} sheet (sheets: {wb.sheetnames})")
        ws = wb[SHEET]
        rows = ws.iter_rows(values_only=True)
        header = tuple(next(rows, ()))
        if header[: len(HEADERS)] != HEADERS:
            raise MapError(f"unexpected driver schedule header {header!r}")
        for n, row in enumerate(rows, start=2):
            if not row or row[0] is None:
                continue
            try:
                index = driver_number(row[0]) - 1
            except ValueError:
                index = -1
            if index < 0:
                result.errors.append(f"row {n}: driver number {row[0]!r}")
                continue
            item = slots.setdefault(index, {})
            for (header_name, path, fmt), value in zip(COLUMNS, row, strict=False):
                if value is None or value == "":
                    continue
                try:
                    decoded = _uncell(fmt, value)
                except (MapError, ValueError) as e:
                    result.errors.append(f"row {n} {header_name}: {e}")
                    continue
                set_path(item, path, decoded)
                leaves = (
                    [f"{GROUP_PATH}[{index}].{path}[{i}]" for i in range(len(decoded))]
                    if isinstance(decoded, list)
                    else [f"{GROUP_PATH}[{index}].{path}"]
                )
                for leaf in leaves:
                    result.provenance[leaf] = f"{SHEET}!{header_name}:{n}"
    finally:
        wb.close()
    return result
