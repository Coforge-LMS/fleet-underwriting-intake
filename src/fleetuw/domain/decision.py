"""Underwriting outcomes, authority levels, and the data-quality flags intake raises."""

from enum import StrEnum


class Outcome(StrEnum):
    QUOTE = "QUOTE"
    REFER = "REFER"
    DECLINE = "DECLINE"


class Authority(StrEnum):
    """Who may approve: the system (AUTO) or an underwriter level, lowest first."""

    AUTO = "AUTO"
    UW1 = "UW1"
    UW2 = "UW2"
    SENIOR = "SENIOR"

    @property
    def rank(self) -> int:
        return list(Authority).index(self)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, Authority):
            return NotImplemented
        return self.rank < other.rank

    # StrEnum inherits str's comparisons; route the rest through rank too.
    def __le__(self, other: object) -> bool:
        if not isinstance(other, Authority):
            return NotImplemented
        return self.rank <= other.rank

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, Authority):
            return NotImplemented
        return self.rank > other.rank

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, Authority):
            return NotImplemented
        return self.rank >= other.rank


class DqFlag(StrEnum):
    """Data-quality flags raised at intake or by operators. Any DQ flag forces REFER."""

    DQ_VEHICLE_COUNT_MISMATCH = "DQ_VEHICLE_COUNT_MISMATCH"
    DQ_DRIVER_COUNT_MISMATCH = "DQ_DRIVER_COUNT_MISMATCH"
    DQ_INVALID_VIN = "DQ_INVALID_VIN"
    DQ_MISSING_REQUIRED_FIELD = "DQ_MISSING_REQUIRED_FIELD"
    DQ_LOW_CONFIDENCE = "DQ_LOW_CONFIDENCE"
    DQ_UNKNOWN_FORM_EDITION = "DQ_UNKNOWN_FORM_EDITION"
    DQ_STAGE_SKIPPED = "DQ_STAGE_SKIPPED"
