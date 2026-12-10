"""Runtime settings, read from environment variables (and `.env` for local runs)."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Blank values (compose's `${VAR:-}` when unset) mean "not configured", not "".
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # The deployment environment (FLEETUW_ENV). It picks the live adapters (wiring) and the
    # model file, config/models/<env>.yaml: onprem (MinIO, Ollama, the inbox webhook) or aws
    # (S3, Bedrock, the inbox queue).
    env: Literal["onprem", "aws"] = Field(
        default="onprem", validation_alias=AliasChoices("fleetuw_env", "env")
    )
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

    # ── AWS (FLEETUW_ENV=aws). Credentials come from boto3's default chain: the ECS task
    # role on Fargate, your AWS CLI login on a laptop. Never set access keys here. ──
    # Region of the buckets, the queue and Bedrock (ECS sets AWS_REGION in every task).
    aws_region: str = "us-east-1"
    # S3 bucket names are global, so the logical names (fleetuw.config.infra) get a prefix:
    # "<prefix>submissions-inbox", "<prefix>artifacts". Refs keep the logical name.
    s3_bucket_prefix: str = ""
    # The SQS queue the inbox bucket notifies on each manifest.json (`fleetuw intake worker`).
    intake_queue_url: str | None = None

    # Repository files. Relative paths resolve against the working directory (/app in images).
    config_dir: Path = Path("config")
    contracts_dir: Path = Path("contracts")
    # Git-ignored local copies of the licensed ACORD blanks (ADR-006).
    acord_cache_dir: Path = Path(".cache/acord")
    # "test": an in-memory store and no LLM (fleetuw.config.wiring). Unset: the environment's.
    adapters_profile: Literal["test"] | None = None

    # ── LLM (ADR-005, ADR-016), through LiteLLM. The model per tier is in models_file. ──
    # Server base URL (Ollama: http://localhost:11434 from the host, host.docker.internal from
    # compose). Unset: LiteLLM's default for the provider.
    llm_api_base: str | None = None
    # Not needed for a local Ollama.
    llm_api_key: SecretStr | None = None
    # Seconds per call, not counting the wait for a free slot (max_concurrency in the models
    # file). A 4-page scan at 300 dpi takes about 4 minutes on a laptop.
    llm_timeout_s: float = 600
    # Unset: config/models/<env>.yaml (see models_path).
    models_file: Path | None = None
    pricing_file: Path = Path("config/pricing.yaml")
    # Spend cap (USD) for the live extraction eval.
    max_eval_usd: Decimal = Decimal(5)

    @property
    def models_path(self) -> Path:
        return self.models_file or self.config_dir / "models" / f"{self.env}.yaml"


@lru_cache
def get_settings() -> Settings:
    return Settings()
