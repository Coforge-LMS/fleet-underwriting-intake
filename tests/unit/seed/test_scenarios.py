"""scenarios.yaml: loading, cross-references and the named sub-seed streams."""

from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from fleetuw.seed.scenarios import ScenarioSet, sub_rng, sub_seed
from tests.support.paths import CONFIG

PATH = CONFIG / "seed" / "scenarios.yaml"


def _raw() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(PATH.read_text())
    return data


def test_the_committed_scenarios_load() -> None:
    s = ScenarioSet.from_yaml(PATH)
    assert len([p for p in s.personas if p.golden and p.duplicate_of is None]) == 8
    assert s.persona("ridgeline_dup").duplicate_of == "ridgeline"
    assert (
        s.broker(s.persona("ridgeline").broker).code
        != s.broker(s.persona("ridgeline_dup").broker).code
    )
    assert {p.expected.outcome.value for p in s.personas if p.expected} == {
        "QUOTE",
        "REFER",
        "DECLINE",
    }


def test_unknown_broker_is_rejected() -> None:
    raw = _raw()
    raw["personas"][0]["broker"] = "BRK-NOPE"
    with pytest.raises(ValidationError, match="unknown broker"):
        ScenarioSet.model_validate(raw)


def test_duplicate_ids_are_rejected() -> None:
    raw = _raw()
    raw["personas"][1]["id"] = raw["personas"][0]["id"]
    with pytest.raises(ValidationError, match="unique"):
        ScenarioSet.model_validate(raw)


def test_duplicate_of_must_point_backwards() -> None:
    raw = _raw()
    raw["personas"][0]["duplicate_of"] = raw["personas"][1]["id"]
    with pytest.raises(ValidationError, match="earlier persona"):
        ScenarioSet.model_validate(raw)


def test_original_personas_must_be_complete() -> None:
    raw = _raw()
    del raw["personas"][0]["power_units"]
    with pytest.raises(ValidationError, match="missing"):
        ScenarioSet.model_validate(raw)


def test_sub_seeds_are_stable_and_independent() -> None:
    assert sub_seed(1, "persona", "ridgeline") == sub_seed(1, "persona", "ridgeline")
    assert sub_seed(1, "persona", "ridgeline") != sub_seed(1, "persona", "summit")
    assert sub_seed(1, "persona", "ridgeline") != sub_seed(2, "persona", "ridgeline")
    assert 0 <= sub_seed(1, "x") < 2**63
    assert sub_rng(1, "x").random() == sub_rng(1, "x").random()
