"""The synthetic world: determinism, persona traits, uniqueness, invariants."""

import hashlib
import json
from datetime import date

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from fleetuw.domain.carrier import BasicCategory, CarrierProfile
from fleetuw.domain.driver import Endorsement, age_on, minimum_age
from fleetuw.domain.vin import is_valid_vin
from fleetuw.seed.generate import (
    World,
    corrupt_check_digit,
    generate_world,
    load_vin_patterns,
    need,
)
from fleetuw.seed.runner import SeedConfig
from tests.support.paths import CONFIG

# Pinned digest of the whole generated world. It changes when scenarios.yaml, the patterns,
# the generator, or the locked Faker version change: update it deliberately.
WORLD_SHA256 = "0cc7d99052d4358154240b6131267db954275e085df471d39cc53f1f0e20f521"


def _digest(w: World) -> str:
    payload = json.dumps([s.model_dump(mode="json") for s in w.submissions], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def test_world_is_deterministic(seed_config: SeedConfig, world: World) -> None:
    assert _digest(seed_config.world()) == _digest(world) == WORLD_SHA256


def test_volume_matches_the_plan(world: World) -> None:
    originals = world.originals()
    assert len(world.submissions) == 31  # 9 personas (one a duplicate) + 22 background
    assert len(world.golden()) == 8
    assert 300 <= sum(len(s.extract.vehicles) for s in originals) <= 420
    assert all(3 <= len(s.loss_periods) <= 5 for s in originals)


def test_vins_licences_feins_and_dots_are_unique(world: World) -> None:
    subs = world.originals()
    vins = [v.vin for s in subs for v in s.extract.vehicles]
    lics = [
        (d.license.state, d.license.number) for s in subs for d in s.extract.drivers if d.license
    ]
    feins = [s.extract.insured.fein for s in subs]
    dots = [s.extract.insured.usdot_number for s in subs]
    for values in (vins, lics, feins, dots):
        assert len(values) == len(set(values))


def test_titan_is_the_large_fleet(world: World) -> None:
    titan = world.by_id("SUB-2026-0005")
    assert (len(titan.extract.vehicles), len(titan.extract.drivers)) == (48, 55)
    assert len(titan.loss_periods) == 5


def test_summit_hos_percentile(world: World) -> None:
    summit = world.by_id("SUB-2026-0002")
    hos = summit.carrier_safety.basic(BasicCategory.HOS_COMPLIANCE)
    assert hos is not None
    assert hos.percentile == 78.0
    assert hos.threshold == 65
    assert summit.persona.inbox_variant.value == "flattened"


def test_bayou_driver_has_a_recent_dui(world: World) -> None:
    bayou = world.by_id("SUB-2026-0003")
    events = bayou.history("D04").events
    assert [e.acd_code for e in events] == ["A21"]
    assert date(2025, 9, 1) <= events[0].event_date <= date(2025, 11, 1)  # ~14 months before as_of


def test_apex_hauls_class_1_with_hazmat_drivers(world: World) -> None:
    apex = world.by_id("SUB-2026-0004")
    assert need(apex.extract.operations, "ops").hazmat_classes == [1]
    assert apex.carrier_safety.profile is CarrierProfile.HAZMAT
    assert all(
        d.license and {Endorsement.HAZMAT, Endorsement.TANKER_HAZMAT} & set(d.license.endorsements)
        for d in apex.extract.drivers
    )


def test_duplicate_shares_the_insured_but_not_the_broker(world: World) -> None:
    orig, dup = world.by_id("SUB-2026-0001"), world.by_id("SUB-2026-0006")
    assert dup.is_duplicate
    assert not dup.persona.golden
    assert dup.extract.insured == orig.extract.insured
    assert dup.extract.vehicles == orig.extract.vehicles
    assert need(dup.extract.producer, "p").code != need(orig.extract.producer, "p").code
    assert dup.received_at > orig.received_at


def test_coastal_has_the_dq_defects(world: World) -> None:
    coastal = world.by_id("SUB-2026-0008")
    assert coastal.persona.inbox_variant.value == "scanned"
    assert coastal.extract.declared_vehicle_count == 10 != len(coastal.extract.vehicles)
    invalid = [i for i, v in enumerate(coastal.extract.vehicles) if not is_valid_vin(v.vin)]
    assert invalid == [4]
    assert coastal.extract.insured.mailing_address is not None
    assert coastal.extract.insured.mailing_address.state == "FL"


def test_prairie_and_granite_vendor_behaviour(world: World) -> None:
    prairie = world.by_id("SUB-2026-0007")
    assert (prairie.mvr_behaviour.pending_polls, prairie.mvr_behaviour.error_burst) == (3, 2)
    assert world.by_id("SUB-2026-0009").persona.vendor_outage is True


def test_corrupt_check_digit_breaks_only_the_check_digit() -> None:
    good = load_vin_patterns(CONFIG / "seed" / "vin_patterns.yaml")[0].vin(123456)
    bad = corrupt_check_digit(good)
    assert is_valid_vin(good)
    assert not is_valid_vin(bad)
    assert bad[:8] == good[:8]
    assert bad[9:] == good[9:]


@settings(
    max_examples=8, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(st.integers(min_value=1, max_value=2**31))
def test_any_seed_yields_a_valid_world(seed_config: SeedConfig, seed: int) -> None:
    """Hypothesis over the scenario seed: the invariants seed-verify checks always hold."""
    scenarios = seed_config.scenarios.model_copy(update={"seed": seed})
    w = generate_world(scenarios, load_vin_patterns(CONFIG / "seed" / "vin_patterns.yaml"))
    as_of = scenarios.as_of
    for s in w.originals():
        ex = s.extract
        bad = s.persona.defects.bad_check_digit_vehicle
        assert [i for i, v in enumerate(ex.vehicles) if not is_valid_vin(v.vin)] == (
            [] if bad is None else [bad]
        )
        ops = need(ex.operations, "operations")
        for d in ex.drivers:
            dob = need(d.date_of_birth, "dob")
            assert age_on(dob, as_of) >= minimum_age(interstate=ops.interstate)
            assert d.license is not None
            assert d.license.cdl_class is not None
            assert d.hire_date is not None
            assert dob < d.hire_date <= as_of
        for p in s.loss_periods:
            assert 0 <= p.paid <= p.incurred
            assert p.policy_effective < p.policy_expiration
        for h in s.driver_histories:
            assert all(e.event_date <= as_of for e in h.events)
