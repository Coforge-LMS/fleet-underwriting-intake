"""Decision outcome precedence, authority ordering and decision invariants."""

from decimal import Decimal

import pytest

from fleetuw.domain.decision import (
    Authority,
    Decision,
    DqFlag,
    Outcome,
    ReasonCode,
    UwAction,
    UwDecision,
    combine_outcomes,
    highest_authority,
)


@pytest.mark.parametrize(
    ("outcomes", "expected"),
    [
        ([Outcome.QUOTE], Outcome.QUOTE),
        ([Outcome.QUOTE, Outcome.REFER], Outcome.REFER),
        ([Outcome.REFER, Outcome.DECLINE, Outcome.QUOTE], Outcome.DECLINE),
    ],
)
def test_precedence_decline_over_refer_over_quote(
    outcomes: list[Outcome], expected: Outcome
) -> None:
    assert combine_outcomes(*outcomes) is expected


def test_combine_requires_at_least_one() -> None:
    with pytest.raises(ValueError, match="at least one"):
        combine_outcomes()


def test_authority_order() -> None:
    assert Authority.AUTO < Authority.UW1 < Authority.UW2 < Authority.SENIOR
    assert highest_authority(Authority.UW1, Authority.SENIOR, Authority.AUTO) is Authority.SENIOR


def test_known_reason_codes_include_plan_codes() -> None:
    for code in [
        "KO_PROHIBITED_HAZMAT",
        "KO_NON_ADMITTED_STATE",
        "CSA_HOS_ABOVE_THRESHOLD",
        "CLEARANCE_DUPLICATE",
    ]:
        assert ReasonCode(code)
    for flag in ["DQ_VEHICLE_COUNT_MISMATCH", "DQ_INVALID_VIN", "DQ_STAGE_SKIPPED"]:
        assert DqFlag(flag)


def test_quote_needs_premium() -> None:
    with pytest.raises(ValueError, match="premium"):
        Decision(outcome="QUOTE", authority="AUTO", rule_release="1.0.0")


def test_refer_needs_route_and_reason() -> None:
    with pytest.raises(ValueError, match="route_to"):
        Decision(
            outcome="REFER",
            authority="UW1",
            reason_codes=["CSA_HOS_ABOVE_THRESHOLD"],
            rule_release="1.0.0",
        )
    with pytest.raises(ValueError, match="reason"):
        Decision(outcome="REFER", authority="UW1", route_to="UW1", rule_release="1.0.0")


def test_decline_needs_reason() -> None:
    with pytest.raises(ValueError, match="reason"):
        Decision(outcome="DECLINE", authority="AUTO", rule_release="1.0.0")


def test_valid_decisions() -> None:
    q = Decision(
        outcome="QUOTE",
        authority="AUTO",
        premium=Decimal("84210.00"),
        excluded_drivers=["D07"],
        safety_tier="A",
        rule_release="1.0.0",
    )
    assert q.is_straight_through
    r = Decision(
        outcome="REFER",
        authority="UW1",
        route_to="UW1",
        reason_codes=["CSA_HOS_ABOVE_THRESHOLD"],
        premium=Decimal("120000"),
        rule_release="1.0.0",
    )
    assert not r.is_straight_through


def test_reason_codes_must_be_upper_snake() -> None:
    with pytest.raises(ValueError, match="reason_codes"):
        Decision(
            outcome="DECLINE", authority="AUTO", reason_codes=["bad code"], rule_release="1.0.0"
        )


def test_rule_release_is_semver() -> None:
    with pytest.raises(ValueError, match="rule_release"):
        Decision(outcome="DECLINE", authority="AUTO", reason_codes=["X_Y"], rule_release="latest")


def test_uw_decision() -> None:
    d = UwDecision(action=UwAction.APPROVE, user="uw.jane", note="HOS trend improving")
    assert d.action is UwAction.APPROVE
    with pytest.raises(ValueError, match="note"):
        UwDecision(action=UwAction.DECLINE, user="uw.jane")  # a decline must say why
