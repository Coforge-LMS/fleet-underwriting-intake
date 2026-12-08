"""DI container: binds each port to an adapter for a profile from ``config/adapters.yaml``.

Profiles can ``extends`` another and override individual bindings. Adapters are imported
lazily on first use, checked against the port Protocol, and cached as singletons.

Constructor injection, by parameter name:
- ``settings`` receives the ``Settings`` instance;
- a parameter named after another port (``llm_provider``, ``object_store``…) receives that
  port's adapter, built on demand. Dependency cycles are reported. A port parameter with a
  default is skipped when that port is unbound.

A binding may list ``decorators``: each is built with ``inner=`` (the adapter so far) plus its
own options and the same injection rules, inner to outer. Every layer must satisfy the port.
"""

import importlib
import inspect
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final, Self, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from fleetuw.config.settings import Settings
from fleetuw.ports import DocumentExtractor, FormIdentifier, LLMProvider, ObjectStore

PORTS: Final[dict[str, type]] = {
    "object_store": ObjectStore,
    "form_identifier": FormIdentifier,
    "document_extractor": DocumentExtractor,
    "llm_provider": LLMProvider,
}


class ContainerError(LookupError):
    pass


class DecoratorBinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    adapter: str = Field(description="module:attribute; constructed with inner=")
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("adapter")
    @classmethod
    def _adapter_path(cls, v: str) -> str:
        if not re.fullmatch(r"[\w.]+:\w+", v):
            raise ValueError(f"adapter must be 'module:attribute', got {v!r}")
        return v


class AdapterBinding(DecoratorBinding):
    decorators: list[DecoratorBinding] = Field(
        default_factory=list, description="Wrappers applied inner to outer"
    )


class ProfileConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    extends: str | None = None
    ports: dict[str, AdapterBinding] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _known_ports(self) -> Self:
        unknown = sorted(set(self.ports) - PORTS.keys())
        if unknown:
            raise ValueError(f"unknown port(s) {unknown}; known: {sorted(PORTS)}")
        return self


class AdaptersConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    profiles: dict[str, ProfileConfig]

    @classmethod
    def from_yaml(cls, path: Path) -> Self:
        return cls.model_validate(yaml.safe_load(path.read_text()))

    def resolve(self, profile: str) -> dict[str, AdapterBinding]:
        """Bindings of ``profile`` after applying its ``extends`` chain (child wins)."""
        chain: list[str] = []
        name: str | None = profile
        while name is not None:
            if name in chain:
                raise ContainerError(f"profile inheritance cycle: {' -> '.join([*chain, name])}")
            if name not in self.profiles:
                raise ContainerError(f"unknown profile {name!r}")
            chain.append(name)
            name = self.profiles[name].extends
        merged: dict[str, AdapterBinding] = {}
        for n in reversed(chain):
            merged.update(self.profiles[n].ports)
        return merged


class Container:
    def __init__(
        self, config: AdaptersConfig, profile: str, *, settings: Settings | None = None
    ) -> None:
        self.profile = profile
        self.settings = settings
        self._bindings = config.resolve(profile)
        self._instances: dict[str, object] = {}
        self._building: list[str] = []

    @classmethod
    def from_settings(cls, settings: Settings) -> Self:
        config = AdaptersConfig.from_yaml(settings.config_dir / "adapters.yaml")
        return cls(config, settings.adapters_profile, settings=settings)

    def override(self, port: str, instance: object) -> None:
        """Use ``instance`` for ``port`` (tests: in-process vendors, a scripted LLM)."""
        if port not in PORTS:
            raise ContainerError(f"unknown port {port!r}")
        self._check(instance, type(instance).__name__, port)
        self._instances[port] = instance

    def bound_ports(self) -> list[str]:
        return sorted(self._bindings)

    def binding(self, port: str) -> AdapterBinding:
        try:
            return self._bindings[port]
        except KeyError:
            raise ContainerError(
                f"port {port!r} is not bound in profile {self.profile!r} "
                f"(bound: {self.bound_ports()})"
            ) from None

    def get(self, port: str) -> object:
        if port not in self._instances:
            if port in self._building:
                cycle = " -> ".join([*self._building[self._building.index(port) :], port])
                raise ContainerError(f"adapter dependency cycle: {cycle}")
            self._building.append(port)
            try:
                self._instances[port] = self._build(port)
            finally:
                self._building.pop()
        return self._instances[port]

    def _build(self, port: str) -> object:
        binding = self.binding(port)
        instance = self._construct(binding.adapter, binding.options, port)
        self._check(instance, binding.adapter, port)
        return self.decorate(port, instance)

    def decorate(self, port: str, instance: object) -> object:
        """Wrap ``instance`` in the port's bound decorators."""
        for deco in self.binding(port).decorators:
            instance = self._construct(deco.adapter, {**deco.options, "inner": instance}, port)
            self._check(instance, deco.adapter, port)
        return instance

    def _construct(self, path: str, options: dict[str, Any], port: str) -> object:
        return self.inject(_import(path), options, port=port)

    def inject[T](
        self,
        factory: Callable[..., T],
        options: Mapping[str, Any] | None = None,
        *,
        port: str | None = None,
        settings: Settings | None = None,
    ) -> T:
        """Call ``factory`` with ``options`` plus the ports and ``settings`` its parameters name.

        ``port`` is the port being built: an adapter never receives itself."""
        kwargs = dict(options or {})
        for name, param in inspect.signature(factory).parameters.items():
            if name in kwargs:
                continue
            if name == "settings":
                kwargs[name] = settings or self.settings
            elif name in PORTS and name != port:
                if name in self._bindings or name in self._instances:
                    kwargs[name] = self.get(name)
                elif param.default is inspect.Parameter.empty:
                    self.binding(name)  # raises the "not bound" error
        return factory(**kwargs)

    @staticmethod
    def _check(instance: object, path: str, port: str) -> None:
        proto = PORTS[port]
        if not isinstance(instance, proto):
            raise ContainerError(f"{path} does not implement {proto.__name__} (port {port!r})")

    # Typed accessors, one per port.
    @property
    def object_store(self) -> ObjectStore:
        return cast(ObjectStore, self.get("object_store"))

    @property
    def form_identifier(self) -> FormIdentifier:
        return cast(FormIdentifier, self.get("form_identifier"))

    @property
    def document_extractor(self) -> DocumentExtractor:
        return cast(DocumentExtractor, self.get("document_extractor"))

    @property
    def llm_provider(self) -> LLMProvider:
        return cast(LLMProvider, self.get("llm_provider"))


def _import(path: str) -> Any:
    module_name, attr = path.split(":")
    try:
        module = importlib.import_module(module_name)
    except ImportError as e:
        raise ContainerError(f"cannot import adapter module {module_name!r}: {e}") from e
    try:
        return getattr(module, attr)
    except AttributeError:
        raise ContainerError(f"{module_name!r} has no attribute {attr!r}") from None
