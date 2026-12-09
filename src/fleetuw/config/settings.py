"""Runtime settings, read from environment variables (and `.env` for local runs)."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Blank values (compose's `${VAR:-}` when unset) mean "not configured", not "".
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    env: str = "local"
    log_level: str = "INFO"

    # ── Observability. No endpoint = telemetry off (tests, CLI). Logs + traces → MinIO. ──
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "fleetuw"

    # MinIO (S3 API)
    minio_endpoint: str = "minio:9000"
    minio_access_key: str = "fleetuw"
    minio_secret_key: SecretStr = SecretStr("fleetuw-dev-secret")
    minio_secure: bool = False
    # Shared secret MinIO sends in the Authorization header of bucket notifications.
    minio_webhook_token: SecretStr | None = None

    # Repository files. Relative paths resolve against the working directory (/app in images).
    config_dir: Path = Path("config")
    contracts_dir: Path = Path("contracts")
    # Git-ignored local copies of the licensed ACORD blanks (ADR-006).
    acord_cache_dir: Path = Path(".cache/acord")
    # Which adapters back the ports (fleetuw.config.wiring): in-memory and no LLM, or live.
    adapters_profile: Literal["test", "local"] = "local"

    # ── LLM (ADR-005, ADR-016), through LiteLLM. The model per tier is in models_file. ──
    # Server base URL (Ollama: http://localhost:11434 from the host, host.docker.internal from
    # compose). Unset: LiteLLM's default for the provider.
    llm_api_base: str | None = None
    # Not needed for a local Ollama.
    llm_api_key: SecretStr | None = None
    # A thinking model reading several page images on a laptop takes minutes.
    llm_timeout_s: float = 600
    models_file: Path = Path("config/models.yaml")
    pricing_file: Path = Path("config/pricing.yaml")
    # Spend cap (USD) for the live extraction eval.
    max_eval_usd: Decimal = Decimal(5)


@lru_cache
def get_settings() -> Settings:
    return Settings()
