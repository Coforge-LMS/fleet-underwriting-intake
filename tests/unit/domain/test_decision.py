"""The data-quality flags."""

from fleetuw.domain.decision import DqFlag


def test_dq_flags_are_upper_snake_codes() -> None:
    assert all(f.value == f.name and f.value.startswith("DQ_") for f in DqFlag)
