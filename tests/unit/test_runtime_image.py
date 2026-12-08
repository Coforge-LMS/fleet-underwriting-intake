"""The runtime image copies every repo path the app reads at run time (relative to /app)."""

from pathlib import Path

from tests.support.factories import make_settings
from tests.support.paths import ROOT

DOCKERFILE = (ROOT / "docker/python.Dockerfile").read_text()
# Written at run time, mounted, or only used by host tools.
NOT_IN_IMAGE = {".cache", "audit"}


def test_runtime_image_copies_every_settings_path() -> None:
    s = make_settings()
    roots = {
        Path(v).parts[0]
        for v in s.model_dump().values()
        if isinstance(v, Path) and not v.is_absolute()
    }
    for root in sorted(roots - NOT_IN_IMAGE):
        assert f"COPY {root} ./" in DOCKERFILE, f"runtime image misses {root}/"
