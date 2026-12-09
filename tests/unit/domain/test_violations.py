"""MVR events and their ACD codes."""

import pytest
from pydantic import ValidationError

from fleetuw.domain.violations import MvrEvent, MvrEventType
from tests.support.personas import AS_OF


def _event(code: str) -> MvrEvent:
    return MvrEvent(type=MvrEventType.VIOLATION, acd_code=code, event_date=AS_OF)


def test_codes_are_normalised() -> None:
    assert _event(" s92 ").acd_code == "S92"


@pytest.mark.parametrize("code", ["", "S9", "S9222", "92S", "S-92"])
def test_malformed_codes_are_rejected(code: str) -> None:
    with pytest.raises(ValidationError, match="acd_code"):
        _event(code)
