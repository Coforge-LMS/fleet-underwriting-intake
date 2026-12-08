import logging
from collections.abc import Iterator

import pytest

from fleetuw.observability.logs import configure


@pytest.fixture(autouse=True)
def _restore_fleetuw_logger() -> Iterator[None]:
    logger = logging.getLogger("fleetuw")
    saved_level, saved_handlers = logger.level, list(logger.handlers)
    yield
    logger.setLevel(saved_level)
    logger.handlers[:] = saved_handlers


def test_configure_enables_app_loggers_at_level() -> None:
    configure("INFO")
    assert logging.getLogger("fleetuw.api").isEnabledFor(logging.INFO)
    assert not logging.getLogger("fleetuw.api").isEnabledFor(logging.DEBUG)


def test_configure_is_idempotent() -> None:
    configure("INFO")
    configure("DEBUG")
    ours = [h for h in logging.getLogger("fleetuw").handlers if h.get_name() == "fleetuw-stderr"]
    assert len(ours) == 1
    assert logging.getLogger("fleetuw.worker").isEnabledFor(logging.DEBUG)
