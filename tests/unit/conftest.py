import pytest

from fleetuw.config.settings import Settings

# Unit tests must not depend on the developer's shell or an exported .env.
_SETTINGS_ENV = [name.upper() for name in Settings.model_fields]


@pytest.fixture(autouse=True)
def _hermetic_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _SETTINGS_ENV:
        monkeypatch.delenv(name, raising=False)


# ── seed / documents fixtures (session-wide: generating and filling is the slow part) ──────
from fleetuw.documents.package import AcordMaps  # noqa: E402
from fleetuw.seed.build import AcordRenderer  # noqa: E402
from fleetuw.seed.generate import World  # noqa: E402
from fleetuw.seed.runner import SeedConfig  # noqa: E402
from tests.support import world as support_world  # noqa: E402
from tests.support.acord import fake_blanks, registry  # noqa: E402


@pytest.fixture(scope="session")
def seed_config() -> SeedConfig:
    return support_world.seed_config()


@pytest.fixture(scope="session")
def world() -> World:
    return support_world.world()


@pytest.fixture(scope="session")
def fake_renderer(seed_config: SeedConfig, world: World) -> AcordRenderer:
    """Fills on fake blanks, memoised per submission across the whole session."""
    return AcordRenderer(seed_config.maps, registry(), fake_blanks, seed=world.scenarios.seed)


@pytest.fixture(scope="session")
def maps(seed_config: SeedConfig) -> AcordMaps:
    return seed_config.maps
