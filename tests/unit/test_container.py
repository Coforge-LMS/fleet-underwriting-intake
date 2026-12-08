"""The container: profiles, inheritance and the errors a bad binding gives."""

from typing import Any

import pytest

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.config.container import PORTS, AdaptersConfig, Container, ContainerError
from fleetuw.ports import ObjectStore
from tests.support.factories import make_settings

MEM = "fleetuw.adapters.memory"


def _config(profiles: dict[str, Any]) -> AdaptersConfig:
    return AdaptersConfig.model_validate({"profiles": profiles})


def test_get_returns_a_singleton_of_the_bound_adapter() -> None:
    c = Container(
        _config({"t": {"ports": {"object_store": {"adapter": f"{MEM}:InMemoryObjectStore"}}}}), "t"
    )
    store = c.object_store
    assert isinstance(store, InMemoryObjectStore)
    assert isinstance(store, ObjectStore)
    assert c.object_store is store


def test_profiles_inherit_and_override() -> None:
    cfg = _config(
        {
            "base": {
                "ports": {
                    "object_store": {"adapter": f"{MEM}:InMemoryObjectStore"},
                    "llm_provider": {"adapter": "fleetuw.adapters.llm.anthropic:ClaudeLLM"},
                }
            },
            "child": {
                "extends": "base",
                "ports": {
                    "object_store": {
                        "adapter": f"{MEM}:InMemoryObjectStore",
                        "options": {"name": "child"},
                    }
                },
            },
        }
    )
    c = Container(cfg, "child")
    assert c.bound_ports() == ["llm_provider", "object_store"]
    assert c.binding("object_store").options == {"name": "child"}


def test_inheritance_cycle_is_rejected() -> None:
    cfg = _config({"a": {"extends": "b", "ports": {}}, "b": {"extends": "a", "ports": {}}})
    with pytest.raises(ContainerError, match="cycle"):
        Container(cfg, "a")


def test_unknown_profile_and_unknown_parent() -> None:
    with pytest.raises(ContainerError, match="unknown profile 'nope'"):
        Container(_config({}), "nope")
    with pytest.raises(ContainerError, match="unknown profile 'ghost'"):
        Container(_config({"a": {"extends": "ghost", "ports": {}}}), "a")


def test_unknown_port_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown port"):
        _config({"t": {"ports": {"teleporter": {"adapter": f"{MEM}:InMemoryObjectStore"}}}})


def test_unbound_port_has_a_helpful_error() -> None:
    c = Container(_config({"t": {"ports": {}}}), "t")
    with pytest.raises(ContainerError, match="port 'llm_provider' is not bound in profile 't'"):
        c.get("llm_provider")


def test_adapter_that_does_not_satisfy_the_port_is_rejected() -> None:
    fake = "tests.support.container_fakes:NotAStore"
    cfg = _config({"t": {"ports": {"object_store": {"adapter": fake}}}})
    with pytest.raises(ContainerError, match="does not implement ObjectStore"):
        Container(cfg, "t").get("object_store")


@pytest.mark.parametrize(
    ("adapter", "match"),
    [
        ("fleetuw.adapters.nope:X", "cannot import"),
        (f"{MEM}:Nope", "has no attribute"),
        ("no-colon", "module:attribute"),
    ],
)
def test_bad_adapter_paths(adapter: str, match: str) -> None:
    if adapter == "no-colon":
        with pytest.raises(ValueError, match=match):
            _config({"t": {"ports": {"object_store": {"adapter": adapter}}}})
        return
    c = Container(_config({"t": {"ports": {"object_store": {"adapter": adapter}}}}), "t")
    with pytest.raises(ContainerError, match=match):
        c.get("object_store")


def test_settings_are_injected_when_the_adapter_asks_for_them() -> None:
    fake = "tests.support.container_fakes:SettingsStore"
    cfg = _config({"t": {"ports": {"object_store": {"adapter": fake}}}})
    settings = make_settings()
    c = Container(cfg, "t", settings=settings)
    assert c.object_store.settings is settings  # type: ignore[attr-defined]


def test_every_port_has_a_typed_accessor() -> None:
    for name in PORTS:
        assert isinstance(getattr(Container, name), property), name
