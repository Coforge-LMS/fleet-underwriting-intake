"""Authority ordering and the data-quality flags."""

from fleetuw.domain.decision import Authority, DqFlag


def test_authority_order() -> None:
    assert Authority.AUTO < Authority.UW1 < Authority.UW2 < Authority.SENIOR
    assert max([Authority.UW1, Authority.SENIOR, Authority.AUTO]) is Authority.SENIOR
    assert Authority.SENIOR >= Authority.UW2 > Authority.AUTO
    assert Authority.UW1 <= Authority.UW1


def test_dq_flags_are_upper_snake_codes() -> None:
    assert all(f.value == f.name and f.value.startswith("DQ_") for f in DqFlag)
