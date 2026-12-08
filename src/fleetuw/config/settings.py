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
    # The host a browser reaches MinIO on: presigned URLs are signed for it (the API's own
    # client talks to minio:9000 inside compose). None: sign for minio_endpoint.
    minio_public_url: str | None = None
    # Shared secret MinIO sends in the Authorization header of bucket notifications.
    minio_webhook_token: SecretStr | None = None

    # Repository files. Relative paths resolve against the working directory (/app in images).
    config_dir: Path = Path("config")
    contracts_dir: Path = Path("contracts")
    # Git-ignored local copies of the licensed ACORD blanks (ADR-006).
    acord_cache_dir: Path = Path(".cache/acord")
    # Profile in config/adapters.yaml that binds ports to adapters.
    adapters_profile: str = "local"

    # ── LLM (ADR-005, ADR-009). Claude on Microsoft Foundry by default. ──
    llm_backend: Literal["foundry", "anthropic"] = "foundry"
    anthropic_foundry_api_key: SecretStr | None = None
    # Foundry resource name (https://<resource>.services.ai.azure.com/anthropic/), or a full
    # base URL when the endpoint is custom.
    anthropic_foundry_resource: str | None = None
    anthropic_foundry_base_url: str | None = None
    # Per model family, when Haiku / Sonnet / Opus are deployed on different Foundry resources
    # (each with its own key). Unset values fall back to the shared ones above.
    anthropic_foundry_haiku_resource: str | None = None
    anthropic_foundry_haiku_api_key: SecretStr | None = None
    anthropic_foundry_sonnet_resource: str | None = None
    anthropic_foundry_sonnet_api_key: SecretStr | None = None
    anthropic_foundry_opus_resource: str | None = None
    anthropic_foundry_opus_api_key: SecretStr | None = None
    # First-party Claude API, used only when llm_backend=anthropic.
    anthropic_api_key: SecretStr | None = None
    models_file: Path = Path("config/models.yaml")
    pricing_file: Path = Path("config/pricing.yaml")
    # Spend cap (USD) for the live extraction eval.
    max_eval_usd: Decimal = Decimal(5)


@lru_cache
def get_settings() -> Settings:
    return Settings()
