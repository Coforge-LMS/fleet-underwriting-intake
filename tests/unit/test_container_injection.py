"""Port injection by parameter name, and decorator chains."""

from typing import Any

import pytest

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.config.container import AdaptersConfig, Container, ContainerError

MEM = "fleetuw.adapters.memory"


def _config(profiles: dict[str, Any]) -> AdaptersConfig:
    return AdaptersConfig.model_validate({"profiles": profiles})


FAKES = "tests.support.container_fakes"


def test_other_ports_are_injected_by_parameter_name() -> None:
    c = Container(
        _config(
            {
                "t": {
                    "ports": {
                        "object_store": {"adapter": f"{MEM}:InMemoryObjectStore"},
                        "llm_provider": {"adapter": f"{FAKES}:LlmNeedingStore"},
                    }
                }
            }
        ),
        "t",
    )
    llm = c.llm_provider
    assert llm.object_store is c.object_store  # type: ignore[attr-defined]


def test_port_dependency_cycles_are_reported() -> None:
    c = Container(
        _config(
            {
                "t": {
                    "ports": {
                        "object_store": {"adapter": f"{FAKES}:StoreNeedingLlm"},
                        "llm_provider": {"adapter": f"{FAKES}:LlmNeedingStore"},
                    }
                }
            }
        ),
        "t",
    )
    with pytest.raises(ContainerError, match="dependency cycle: object_store -> llm_provider"):
        c.get("object_store")


def test_optional_port_parameters_are_skipped_when_unbound() -> None:
    cfg = {"object_store": {"adapter": f"{FAKES}:OptionalLlmStore"}}
    c = Container(_config({"t": {"ports": cfg}}), "t")
    assert c.object_store.llm_provider is None  # type: ignore[attr-defined]


def test_required_port_parameter_that_is_unbound_fails_clearly() -> None:
    cfg = {"llm_provider": {"adapter": f"{FAKES}:LlmNeedingStore"}}
    c = Container(_config({"t": {"ports": cfg}}), "t")
    with pytest.raises(ContainerError, match="port 'object_store' is not bound"):
        c.get("llm_provider")


def test_decorators_wrap_inner_to_outer_and_get_options() -> None:
    binding = {
        "adapter": f"{MEM}:InMemoryObjectStore",
        "decorators": [
            {"adapter": f"{FAKES}:TaggedStore", "options": {"tag": "inner"}},
            {"adapter": f"{FAKES}:TaggedStore", "options": {"tag": "outer"}},
        ],
    }
    c = Container(_config({"t": {"ports": {"object_store": binding}}}), "t")
    outer = c.object_store
    assert outer.tag == "outer"  # type: ignore[attr-defined]
    assert outer.inner.tag == "inner"  # type: ignore[attr-defined]
    assert isinstance(outer.inner.inner, InMemoryObjectStore)  # type: ignore[attr-defined]


def test_decorators_must_satisfy_the_port_too() -> None:
    binding = {
        "adapter": f"{MEM}:InMemoryObjectStore",
        "decorators": [{"adapter": f"{FAKES}:NotAStore"}],
    }
    c = Container(_config({"t": {"ports": {"object_store": binding}}}), "t")
    with pytest.raises(ContainerError, match="does not implement ObjectStore"):
        c.get("object_store")
