"""config/models.yaml: model tiers per task (ADR-005, ADR-016)."""

import pytest

from fleetuw.cost.pricing import Pricing
from fleetuw.llm.models import ModelsConfig, ModelsConfigError
from tests.support.llm import QWEN, QWEN_OLLAMA
from tests.support.paths import CONFIG


def test_repo_tiers_run_qwen_on_local_ollama() -> None:
    cfg = ModelsConfig.from_yaml(CONFIG / "models.yaml")
    assert set(cfg.tiers) == {"classify", "extract_text", "extract_vision"}
    for tier in cfg.tiers.values():
        assert tier.model == QWEN
        assert tier.deployment == QWEN_OLLAMA
        # The thinking model reasons before it answers, inside the same max_tokens budget.
        assert tier.max_tokens >= 4096
        assert tier.context_window is not None
        assert tier.context_window >= tier.max_tokens * 2
    # One size for the shared model: Ollama reloads it whenever num_ctx changes.
    assert len({t.context_window for t in cfg.tiers.values()}) == 1


def test_context_window_is_optional() -> None:
    cfg = ModelsConfig.model_validate({"tiers": {"t": {"model": QWEN, "max_tokens": 1}}})
    assert cfg.tier("t").context_window is None


def test_tier_for_model() -> None:
    tier = {"model": QWEN, "deployment": QWEN_OLLAMA, "max_tokens": 1, "context_window": 8192}
    cfg = ModelsConfig.model_validate({"tiers": {"t": tier}})
    found = cfg.tier_for_model(QWEN)
    assert found is not None
    assert found.context_window == 8192
    assert cfg.tier_for_model("other") is None


def test_deployment_defaults_to_the_model_id() -> None:
    cfg = ModelsConfig.model_validate({"tiers": {"classify": {"model": QWEN, "max_tokens": 512}}})
    assert cfg.tier("classify").deployment == QWEN
    assert cfg.deployment_for(QWEN) == QWEN


def test_deployment_override_maps_back_to_the_model() -> None:
    tier = {"model": QWEN, "deployment": "qwen-prod", "max_tokens": 1}
    cfg = ModelsConfig.model_validate({"tiers": {"classify": tier}})
    assert cfg.deployment_for(QWEN) == "qwen-prod"
    assert cfg.model_for_deployment("qwen-prod") == QWEN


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
