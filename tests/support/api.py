"""The API on a container of fakes."""

import asyncio
from collections.abc import Coroutine
from typing import Any

from fastapi.testclient import TestClient

from fleetuw.api.app import create_app
from tests.support.factories import make_settings
from tests.support.fakes import container_with_fakes
from tests.support.paths import CONFIG, CONTRACTS


class Api:
    def __init__(self, **settings: Any) -> None:
        self.settings = make_settings(
            adapters_profile="test", config_dir=CONFIG, contracts_dir=CONTRACTS, **settings
        )
        fakes = container_with_fakes(self.settings)
        self.container, self.store = fakes.container, fakes.store
        self.client = TestClient(create_app(self.settings, container=self.container))

    def run[T](self, coro: Coroutine[Any, Any, T]) -> T:
        return asyncio.run(coro)
