"""Model tiers per task, from ``config/models.yaml`` (ADR-005, ADR-009).

Agents ask for a *tier* (``classify``, ``extract_text``…), never a model id, so a model swap
is a config change. ``deployment`` is the name the provider routes on: on Microsoft Foundry
it is the deployment name, which defaults to the model id. Pricing is keyed by model id.
"""

from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from fleetuw.ports.llm import Effort


class ModelsConfigError(LookupError):
    pass


class ModelTier(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model: str = Field(min_length=1, description="Anthropic model id (pricing key)")
    deployment: str = Field(default="", description="Provider routing name; defaults to model")
    effort: Effort | None = None
    max_tokens: int = Field(ge=1)

    @model_validator(mode="after")
    def _default_deployment(self) -> Self:
        if not self.deployment:
            object.__setattr__(self, "deployment", self.model)
        return self


class PathConfidence(BaseModel):
    """Provenance confidence recorded for fields read by each LLM path."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    text_llm: float = Field(default=0.9, ge=0, le=1)
    vision_llm: float = Field(default=0.8, ge=0, le=1)


class ModelsConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tiers: dict[str, ModelTier]
    confidence: PathConfidence = PathConfidence()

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

    def deployment_for(self, model: str) -> str:
        for t in self.tiers.values():
            if t.model == model:
                return t.deployment
        return model

    def model_for_deployment(self, deployment: str) -> str:
        for t in self.tiers.values():
            if t.deployment == deployment:
                return t.model
        return deployment
