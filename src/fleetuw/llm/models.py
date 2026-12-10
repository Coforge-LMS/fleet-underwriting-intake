"""Model tiers per task, from ``config/models/<env>.yaml`` (ADR-005, ADR-016).

Agents ask for a *tier* (``classify``, ``extract_vision``), never a model id, so a model swap
is a config change. ``model`` is the pricing key; ``deployment`` is the LiteLLM model string
the call is routed on (``ollama_chat/…``, later ``bedrock/…``), defaulting to the model id.
"""

from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelsConfigError(LookupError):
    pass


class ModelTier(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(min_length=1, description="Model id (pricing key)")
    deployment: str = Field(default="", description="LiteLLM model string; defaults to model")
    max_tokens: int = Field(ge=1, description="Output budget, reasoning included")
    temperature: float | None = Field(
        default=None, ge=0, description="Sent when set; otherwise the model's default"
    )
    context_window: int | None = Field(
        default=None, ge=1, description="Context to load the model with (Ollama's num_ctx)"
    )

    @model_validator(mode="after")
    def _default_deployment(self) -> Self:
        if not self.deployment:
            object.__setattr__(self, "deployment", self.model)
        return self


class PathConfidence(BaseModel):
    """Provenance confidence recorded for fields read by the LLM."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    vision_llm: float = Field(default=0.8, ge=0, le=1)


class ModelsConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tiers: dict[str, ModelTier]
    confidence: PathConfidence = PathConfidence()
    max_concurrency: int | None = Field(
        default=None, ge=1, description="LLM calls in flight at once; unset is unlimited"
    )

    @classmethod
    def from_yaml(cls, path: Path) -> Self:
        return cls.model_validate(yaml.safe_load(path.read_text()))

    def tier(self, name: str) -> ModelTier:
        try:
            return self.tiers[name]
        except KeyError:
            raise ModelsConfigError(
                f"unknown model tier {name!r} (configured: {sorted(self.tiers)})"
            ) from None

    def tier_for_model(self, model: str) -> ModelTier | None:
        return next((t for t in self.tiers.values() if t.model == model), None)

    def deployment_for(self, model: str) -> str:
        tier = self.tier_for_model(model)
        return tier.deployment if tier else model

    def model_for_deployment(self, deployment: str) -> str:
        for t in self.tiers.values():
            if t.deployment == deployment:
                return t.model
        return deployment
