"""The ``fleetuw fetch-acord`` and ``fleetuw inbox drop`` jobs.

Kept apart from the CLI so tests can drive them with an in-memory store and fake blanks.
"""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml
from pydantic import BaseModel, ConfigDict

from fleetuw.config.infra import INBOX_BUCKET
from fleetuw.contracts.manifest import MANIFEST_NAME
from fleetuw.documents.inventory import BlankCache, BlankMismatchError
from fleetuw.documents.package import AcordMaps
from fleetuw.domain.acord import AcordFormRegistry, AcordFormSpec
from fleetuw.ports.storage import ObjectStore
from fleetuw.seed.build import AcordRenderer, inbox_package
from fleetuw.seed.generate import World, generate_world, load_vin_patterns
from fleetuw.seed.scenarios import ScenarioSet


# ── config ───────────────────────────────────────────────────────────────────────────────
class AcordSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    form: str
    edition: str
    url: str
    sha256: str


class AcordSources(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_page: str | None = None
    forms: list[AcordSource]

    @classmethod
    def from_yaml(cls, path: Path) -> "AcordSources":
        return cls.model_validate(yaml.safe_load(path.read_text()))


@dataclass(frozen=True)
class SeedConfig:
    """Everything the generator reads from ``config/``."""

    config_dir: Path

    @property
    def registry(self) -> AcordFormRegistry:
        return AcordFormRegistry.from_yaml(self.config_dir / "acord" / "forms.yaml")

    @property
    def maps(self) -> AcordMaps:
        return AcordMaps.load(self.config_dir / "acord", self.registry)

    @property
    def scenarios(self) -> ScenarioSet:
        return ScenarioSet.from_yaml(self.config_dir / "seed" / "scenarios.yaml")

    def world(self) -> World:
        return generate_world(
            self.scenarios, load_vin_patterns(self.config_dir / "seed" / "vin_patterns.yaml")
        )


# ── fetch-acord ──────────────────────────────────────────────────────────────────────────
Downloader = Callable[[str], bytes]


def http_download(url: str) -> bytes:
    with httpx.Client(
        timeout=60, follow_redirects=True, headers={"User-Agent": "fleetuw-fetch-acord"}
    ) as c:
        resp = c.get(url)
        resp.raise_for_status()
        return resp.content


def fetch_acord(
    sources: AcordSources,
    registry: AcordFormRegistry,
    cache: BlankCache,
    *,
    download: Downloader = http_download,
    log: Callable[[str], None] = print,
) -> None:
    """Fill the local cache (download what is missing) and check every blank's sha256."""
    for src in sources.forms:
        spec = registry.get(src.form, src.edition)
        if src.sha256 != spec.blank_sha256:
            raise BlankMismatchError(
                f"sources.yaml and forms.yaml disagree on ACORD {src.form} {src.edition}"
            )
        data = cache.get(spec)
        origin = "cache"
        if data is None:
            data = download(src.url)
            cache.put(spec, data)  # raises BlankMismatchError on a wrong file
            origin = "downloaded"
        log(f"ACORD {spec.form} ({spec.edition}) → {cache.path_for(spec)} [{origin}]")


def blank_source(
    registry: AcordFormRegistry, cache: BlankCache
) -> Callable[[AcordFormSpec], bytes]:
    """Every active blank from the local cache, sha256-checked, loaded up front."""
    blanks: dict[tuple[str, str], bytes] = {}
    for spec in registry.active():
        data = cache.get(spec)  # None when missing or when it fails its sha256 check
        if data is None:
            raise FileNotFoundError(
                f"ACORD {spec.form} ({spec.edition}) blank missing or corrupt in {cache.root}: "
                "run `make fetch-acord`"
            )
        blanks[(spec.form, spec.edition)] = data
    return lambda spec: blanks[(spec.form, spec.edition)]


# ── inbox drop ───────────────────────────────────────────────────────────────────────────
async def inbox_drop(
    cfg: SeedConfig,
    store: ObjectStore,
    blanks: Callable[[AcordFormSpec], bytes],
    submission_id: str,
) -> list[tuple[str, bool]]:
    """Render one generated package into ``submissions-inbox``, the manifest last (it triggers).

    Returns ``(key, written)`` per file. Identical bytes are not re-put, so dropping an
    unchanged package fires no new event.
    """
    world = cfg.world()
    sub = next((s for s in world.submissions if s.submission_id == submission_id), None)
    if sub is None:
        raise LookupError(
            f"no generated submission {submission_id} (see config/seed/scenarios.yaml)"
        )
    renderer = AcordRenderer(cfg.maps, cfg.registry, blanks, seed=world.scenarios.seed)
    files = inbox_package(sub, renderer, world.scenarios.as_of)
    ordered = sorted(files, key=lambda n: (n == MANIFEST_NAME, n))
    out: list[tuple[str, bool]] = []
    for name in ordered:
        data, ctype = files[name]
        key = f"{submission_id}/{name}"
        _, written = await store.put_if_changed(INBOX_BUCKET, key, data, content_type=ctype)
        out.append((f"{INBOX_BUCKET}/{key}", written))
    return out
