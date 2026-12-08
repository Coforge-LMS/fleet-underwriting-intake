"""config/models.yaml: model tiers per task (ADR-005, amended for Foundry by ADR-009)."""

import pytest

from fleetuw.cost.pricing import Pricing
from fleetuw.llm.models import ModelsConfig, ModelsConfigError
from tests.support.paths import CONFIG


def test_repo_tiers_match_the_foundry_deployment() -> None:
    cfg = ModelsConfig.from_yaml(CONFIG / "models.yaml")
    assert cfg.tier("classify").model == "claude-haiku-5-5"
    assert cfg.tier("classify").effort == "low"
    assert cfg.tier("extract_text").model == "claude-sonnet-5-5"
    assert cfg.tier("extract_vision").model == "claude-sonnet-5-5"
    assert set(cfg.tiers) == {"classify", "extract_text", "extract_vision"}


def test_deployment_defaults_to_the_model_id() -> None:
    cfg = ModelsConfig.model_validate(
        {"tiers": {"classify": {"model": "claude-haiku-5-5", "max_tokens": 512}}}
    )
    assert cfg.tier("classify").deployment == "claude-haiku-5-5"
    assert cfg.deployment_for("claude-haiku-5-5") == "claude-haiku-5-5"


def test_deployment_override_maps_back_to_the_model() -> None:
    tier = {"model": "claude-haiku-5-5", "deployment": "haiku-prod", "max_tokens": 1}
    cfg = ModelsConfig.model_validate({"tiers": {"classify": tier}})
    assert cfg.deployment_for("claude-haiku-5-5") == "haiku-prod"
    assert cfg.model_for_deployment("haiku-prod") == "claude-haiku-5-5"


def test_unknown_tier_is_a_clear_error() -> None:
    cfg = ModelsConfig.from_yaml(CONFIG / "models.yaml")
    with pytest.raises(ModelsConfigError, match="unknown model tier 'nope'"):
        cfg.tier("nope")


def test_every_tier_model_is_priced() -> None:
    cfg = ModelsConfig.from_yaml(CONFIG / "models.yaml")
    pricing = Pricing.from_yaml(CONFIG / "pricing.yaml")
    assert {t.model for t in cfg.tiers.values()} <= pricing.models.keys()


def test_provenance_confidence_per_llm_path() -> None:
    cfg = ModelsConfig.from_yaml(CONFIG / "models.yaml")
    assert cfg.confidence.text_llm == 0.9
    assert cfg.confidence.vision_llm == 0.8
