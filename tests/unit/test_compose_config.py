"""Static checks on compose.yaml: profiles, healthchecks, init jobs, pinned images."""

import re
from typing import Any

import pytest
import yaml

from fleetuw.config.infra import TELEMETRY_BUCKET
from fleetuw.config.settings import Settings
from tests.compose_model import (
    NO_IN_CONTAINER_HEALTHCHECK,
    ONE_SHOT,
    load_compose,
    services_in,
)
from tests.support.paths import ROOT

COMPOSE: dict[str, Any] = load_compose()
SERVICES: dict[str, dict[str, Any]] = COMPOSE["services"]


def test_settings_documented_in_env_example_reach_the_app_containers() -> None:
    documented = set(re.findall(r"^([A-Z_]+)=", (ROOT / ".env.example").read_text(), re.M))
    settings = {name.upper() for name in Settings.model_fields}

    assert (documented & settings) - set(SERVICES["api"]["environment"]) == set()


def test_every_service_has_a_profile() -> None:
    assert all(svc.get("profiles") for svc in SERVICES.values())


@pytest.mark.parametrize("name", sorted(set(SERVICES) - ONE_SHOT - NO_IN_CONTAINER_HEALTHCHECK))
def test_long_running_services_have_healthchecks(name: str) -> None:
    svc = SERVICES[name]
    has_compose_check = "healthcheck" in svc
    # Our own images declare HEALTHCHECK in the Dockerfile.
    builds_own_image = "build" in svc
    assert has_compose_check or builds_own_image, name


@pytest.mark.parametrize("name", sorted(ONE_SHOT))
def test_one_shot_jobs_do_not_restart(name: str) -> None:
    assert SERVICES[name].get("restart") == "no"


@pytest.mark.parametrize("name", sorted(services_in("app") | {"otel-collector", "inbox-drop"}))
def test_services_that_use_minio_wait_for_the_buckets(name: str) -> None:
    deps = SERVICES[name]["depends_on"]
    assert deps["minio-init"]["condition"] == "service_completed_successfully"


def test_tool_jobs_mount_the_blank_cache_and_only_fetch_writes_it() -> None:
    assert "./.cache/acord:/app/.cache/acord" in SERVICES["fetch-acord"]["volumes"]
    assert "./.cache/acord:/app/.cache/acord:ro" in SERVICES["inbox-drop"]["volumes"]
    assert "depends_on" not in SERVICES["fetch-acord"]  # the blanks never go to MinIO


def test_collector_writes_logs_and_traces_to_the_telemetry_bucket() -> None:
    cfg = yaml.safe_load((ROOT / "infra" / "otel-collector.yaml").read_text())
    s3 = cfg["exporters"]["awss3"]["s3uploader"]
    assert s3["s3_bucket"] == TELEMETRY_BUCKET
    assert s3["endpoint"] == "http://minio:9000"
    pipelines = cfg["service"]["pipelines"]
    assert set(pipelines) == {"logs", "traces"}
    assert all(p["exporters"] == ["awss3"] for p in pipelines.values())


@pytest.mark.parametrize("name", sorted(n for n, s in SERVICES.items() if "image" in s))
def test_third_party_images_are_pinned(name: str) -> None:
    image: str = SERVICES[name]["image"]
    if "@sha256:" in image:
        return
    tag = image.rsplit(":", 1)[-1] if ":" in image.split("/")[-1] else ""
    assert tag, f"{name}: image has no tag"
    assert not tag.startswith("latest"), f"{name}: unpinned {image}"


def test_python_targets_built_from_one_dockerfile() -> None:
    targets = {
        s["build"]["target"]
        for s in SERVICES.values()
        if s.get("build", {}).get("dockerfile") == "docker/python.Dockerfile"
    }
    assert targets == {"api", "tools"}
