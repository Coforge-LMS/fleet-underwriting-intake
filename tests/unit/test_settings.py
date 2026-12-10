from pathlib import Path

import pytest
from pydantic import ValidationError

from fleetuw.config.settings import Settings


def test_defaults_point_at_compose_service_names() -> None:
    s = Settings(_env_file=None)
    assert s.minio_endpoint == "minio:9000"
    assert s.adapters_profile is None
    assert s.otel_exporter_otlp_endpoint is None


def test_the_environment_defaults_to_onprem_and_picks_its_models_file() -> None:
    s = Settings(_env_file=None)
    assert (s.env, s.models_path) == ("onprem", Path("config/models/onprem.yaml"))


def test_fleetuw_env_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FLEETUW_ENV", "onprem")
    assert Settings(_env_file=None).env == "onprem"


def test_aws_picks_its_models_file_and_reads_its_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FLEETUW_ENV", "aws")
    monkeypatch.setenv("AWS_REGION", "us-west-2")
    monkeypatch.setenv("S3_BUCKET_PREFIX", "nk-fleetuw-")
    monkeypatch.setenv("INTAKE_QUEUE_URL", "https://sqs.us-west-2.amazonaws.com/1/fleetuw-intake")
    s = Settings(_env_file=None)
    assert (s.env, s.models_path) == ("aws", Path("config/models/aws.yaml"))
    assert (s.aws_region, s.s3_bucket_prefix) == ("us-west-2", "nk-fleetuw-")
    assert s.intake_queue_url == "https://sqs.us-west-2.amazonaws.com/1/fleetuw-intake"


def test_aws_defaults() -> None:
    s = Settings(_env_file=None)
    assert (s.aws_region, s.s3_bucket_prefix, s.intake_queue_url) == ("us-east-1", "", None)


def test_an_unknown_environment_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # A typo must not silently run another environment's adapters.
    monkeypatch.setenv("FLEETUW_ENV", "azure")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_models_file_overrides_the_environment_default() -> None:
    s = Settings(_env_file=None, models_file=Path("elsewhere.yaml"))
    assert s.models_path == Path("elsewhere.yaml")


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIO_ENDPOINT", "localhost:9000")
    monkeypatch.setenv("MINIO_WEBHOOK_TOKEN", "s3cret")
    s = Settings(_env_file=None)
    assert s.minio_endpoint == "localhost:9000"
    assert s.minio_webhook_token is not None
    assert s.minio_webhook_token.get_secret_value() == "s3cret"


def test_secrets_are_not_leaked_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIO_SECRET_KEY", "very-secret")
    assert "very-secret" not in repr(Settings(_env_file=None))


def test_llm_defaults() -> None:
    s = Settings(_env_file=None)
    assert s.llm_api_key is None
    assert s.llm_api_base is None
    assert s.llm_timeout_s == 600
    assert s.models_file is None
    assert s.pricing_file.name == "pricing.yaml"
    assert str(s.max_eval_usd) == "5"


def test_llm_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "lk-very-secret")
    monkeypatch.setenv("LLM_API_BASE", "http://host.docker.internal:11434")
    monkeypatch.setenv("LLM_TIMEOUT_S", "120")
    s = Settings(_env_file=None)
    assert "lk-very-secret" not in repr(s)
    assert s.llm_api_key is not None
    assert s.llm_api_key.get_secret_value() == "lk-very-secret"
    assert s.llm_api_base == "http://host.docker.internal:11434"
    assert s.llm_timeout_s == 120


def test_blank_env_values_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_API_BASE", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    s = Settings(_env_file=None)
    assert s.llm_api_key is None
    assert s.llm_api_base is None
    assert s.otel_exporter_otlp_endpoint is None
