"""``compose.yaml`` as data, and the roles its services must keep."""

from typing import Any

import yaml

from tests.support.paths import ROOT


def load_compose() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((ROOT / "compose.yaml").read_text())
    return data


def services_in(profile: str) -> set[str]:
    services: dict[str, Any] = load_compose()["services"]
    return {name for name, svc in services.items() if profile in svc.get("profiles", [])}


UP_PROFILES = ("infra", "observability", "app")
ONE_SHOT = {"minio-init", "fetch-acord", "inbox-drop"}
INIT_JOBS = {"minio-init"}
# Distroless image with no shell, so no in-container healthcheck.
NO_IN_CONTAINER_HEALTHCHECK = {"otel-collector"}
