"""What several commands need from the settings."""

from typing import TYPE_CHECKING

from fleetuw.config.settings import Settings

if TYPE_CHECKING:
    from fleetuw.ports.storage import ObjectStore
    from fleetuw.seed.runner import SeedConfig


def object_store(settings: Settings) -> "ObjectStore":
    from fleetuw.config.container import Container

    return Container.from_settings(settings).object_store


def seed_config(settings: Settings) -> "SeedConfig":
    from fleetuw.seed.runner import SeedConfig

    return SeedConfig(settings.config_dir)
