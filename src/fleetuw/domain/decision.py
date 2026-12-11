"""The data-quality flags intake raises."""

from enum import StrEnum


class DqFlag(StrEnum):
    """Data-quality flags raised at intake or by operators. Any DQ flag forces REFER."""

    DQ_VEHICLE_COUNT_MISMATCH = "DQ_VEHICLE_COUNT_MISMATCH"
    DQ_DRIVER_COUNT_MISMATCH = "DQ_DRIVER_COUNT_MISMATCH"
    DQ_INVALID_VIN = "DQ_INVALID_VIN"
    DQ_MISSING_REQUIRED_FIELD = "DQ_MISSING_REQUIRED_FIELD"
    DQ_LOW_CONFIDENCE = "DQ_LOW_CONFIDENCE"
    DQ_UNKNOWN_FORM_EDITION = "DQ_UNKNOWN_FORM_EDITION"
    DQ_STAGE_SKIPPED = "DQ_STAGE_SKIPPED"
