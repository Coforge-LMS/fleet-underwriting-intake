import pytest
from pydantic import ValidationError

from fleetuw.config.settings import Settings


def test_defaults_point_at_compose_service_names() -> None:
    s = Settings(_env_file=None)
    assert s.minio_endpoint == "minio:9000"
    assert s.adapters_profile == "local"
    assert s.otel_exporter_otlp_endpoint is None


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
    assert s.llm_backend == "foundry"
    assert s.anthropic_foundry_api_key is None
    assert s.models_file.name == "models.yaml"
    assert s.pricing_file.name == "pricing.yaml"
    assert str(s.max_eval_usd) == "5"


def test_foundry_key_is_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "fk-very-secret")
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_RESOURCE", "acme-ai")
    s = Settings(_env_file=None)
    assert "fk-very-secret" not in repr(s)
    assert s.anthropic_foundry_resource == "acme-ai"


def test_unknown_llm_backend_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BACKEND", "openai")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_blank_env_values_mean_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_FOUNDRY_API_KEY", "")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
    s = Settings(_env_file=None)
    assert s.anthropic_foundry_api_key is None
    assert s.otel_exporter_otlp_endpoint is None
