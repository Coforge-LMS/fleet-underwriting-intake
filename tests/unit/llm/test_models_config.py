"""config/models/<env>.yaml: model tiers per task (ADR-005, ADR-016)."""

import pytest

from fleetuw.cost.pricing import Pricing
from fleetuw.llm.models import ModelsConfig, ModelsConfigError
from tests.support.llm import QWEN, QWEN_OLLAMA
from tests.support.paths import CONFIG

ONPREM = CONFIG / "models" / "onprem.yaml"
AWS = CONFIG / "models" / "aws.yaml"


def test_onprem_tiers_run_qwen_instruct_on_ollama() -> None:
    cfg = ModelsConfig.from_yaml(ONPREM)
    assert set(cfg.tiers) == {"classify", "extract_vision"}
    for tier in cfg.tiers.values():
        assert tier.model == QWEN
        assert tier.deployment == QWEN_OLLAMA
        assert tier.temperature == 0  # Qwen3-VL's default is 1
        assert tier.context_window is not None
        assert tier.context_window >= tier.max_tokens * 2
    # One size for the shared model: Ollama reloads it whenever num_ctx changes.
    assert len({t.context_window for t in cfg.tiers.values()}) == 1


def test_onprem_sends_one_call_at_a_time() -> None:
    # Ollama answers one request at a time; queued calls would time out waiting.
    assert ModelsConfig.from_yaml(ONPREM).max_concurrency == 1


def test_aws_tiers_run_qwen3_vl_235b_on_bedrock_within_its_output_limit() -> None:
    cfg = ModelsConfig.from_yaml(AWS)
    assert set(cfg.tiers) == set(ModelsConfig.from_yaml(ONPREM).tiers)  # intake asks for both
    for tier in cfg.tiers.values():
        assert tier.deployment == "bedrock/qwen.qwen3-vl-235b-a22b"
        assert tier.temperature == 0
        assert tier.max_tokens <= 8192  # Bedrock's output cap for this model
        assert tier.context_window is None  # Ollama-only
    assert cfg.max_concurrency is None


def test_every_aws_model_is_priced() -> None:
    pricing = Pricing.from_yaml(CONFIG / "pricing.yaml")
    for tier in ModelsConfig.from_yaml(AWS).tiers.values():
        assert pricing.model(tier.model).output > 0


def test_temperature_and_concurrency_are_optional() -> None:
    cfg = ModelsConfig.model_validate({"tiers": {"t": {"model": QWEN, "max_tokens": 1}}})
    assert (cfg.tier("t").temperature, cfg.max_concurrency) == (None, None)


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
    cfg = ModelsConfig.from_yaml(ONPREM)
    with pytest.raises(ModelsConfigError, match="unknown model tier 'nope'"):
        cfg.tier("nope")


def test_every_tier_model_is_priced() -> None:
    cfg = ModelsConfig.from_yaml(ONPREM)
    pricing = Pricing.from_yaml(CONFIG / "pricing.yaml")
    assert {t.model for t in cfg.tiers.values()} <= pricing.models.keys()


def test_provenance_confidence_of_the_vision_path() -> None:
    assert ModelsConfig.from_yaml(ONPREM).confidence.vision_llm == 0.8
