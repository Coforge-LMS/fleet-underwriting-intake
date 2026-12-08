"""The seeded world, built once for every test that needs it."""

from functools import cache

from fleetuw.seed.generate import World
from fleetuw.seed.runner import SeedConfig
from tests.support.paths import CONFIG


@cache
def seed_config() -> SeedConfig:
    return SeedConfig(CONFIG)


@cache
def world() -> World:
    return seed_config().world()
