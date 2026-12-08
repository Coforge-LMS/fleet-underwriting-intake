"""Builders for the objects many tests need, so a test states only what it cares about."""

from typing import Any

from fleetuw.config.settings import Settings

SHA = "c" * 64


def make_settings(**over: Any) -> Settings:
    """Settings that ignore the developer's ``.env``."""
    return Settings(_env_file=None, **over)


def present[T](value: T | None) -> T:
    """An optional value the test relies on."""
    assert value is not None, "expected a value, got None"
    return value
