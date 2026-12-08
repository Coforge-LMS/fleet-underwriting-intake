"""config/adapters.yaml: every profile resolves, and the bindings do what the plan says."""

import pytest

from fleetuw.config.container import PORTS, AdaptersConfig, Container
from tests.support.factories import make_settings
from tests.support.paths import CONFIG


def test_repository_config_has_the_planned_profiles() -> None:
    cfg = AdaptersConfig.from_yaml(CONFIG / "adapters.yaml")
    assert set(cfg.profiles) == {"test", "local"}


@pytest.mark.parametrize("profile", ["test", "local"])
def test_every_repository_binding_resolves(profile: str) -> None:
    cfg = AdaptersConfig.from_yaml(CONFIG / "adapters.yaml")
    container = Container(cfg, profile, settings=make_settings())
    for port in container.bound_ports():
        assert isinstance(container.get(port), PORTS[port])
