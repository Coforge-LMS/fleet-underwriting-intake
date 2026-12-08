"""The jobs: fetch-acord, blank lookup, inbox drop."""

import hashlib
from pathlib import Path

import pytest

from fleetuw.adapters.memory import InMemoryObjectStore
from fleetuw.documents.inventory import BlankCache, BlankMismatchError
from fleetuw.domain.acord import AcordFormRegistry, AcordFormSpec
from fleetuw.seed.runner import (
    AcordSource,
    AcordSources,
    SeedConfig,
    blank_source,
    fetch_acord,
    inbox_drop,
)
from tests.support.acord import fake_blanks
from tests.support.paths import CONFIG
from tests.support.personas import RIDGELINE

BLANK = b"%PDF-1.7 fake blank"
SHA = hashlib.sha256(BLANK).hexdigest()


def _registry() -> AcordFormRegistry:
    base = AcordFormRegistry.from_yaml(CONFIG / "acord" / "forms.yaml").get("129", "2009/11")
    return AcordFormRegistry([base.model_copy(update={"blank_sha256": SHA})])


def _sources(sha: str = SHA) -> AcordSources:
    return AcordSources(
        forms=[
            AcordSource(
                form="129", edition="2009/11", url="https://forms.example/129.pdf", sha256=sha
            )
        ]
    )


def test_fetch_downloads_once_then_uses_the_cache(tmp_path: Path) -> None:
    downloads: list[str] = []

    def download(url: str) -> bytes:
        downloads.append(url)
        return BLANK

    logs: list[str] = []
    for _ in range(2):
        fetch_acord(
            _sources(), _registry(), BlankCache(tmp_path), download=download, log=logs.append
        )
    assert downloads == ["https://forms.example/129.pdf"]
    assert (tmp_path / "acord129" / "2009-11.pdf").read_bytes() == BLANK
    assert logs[0].endswith("[downloaded]")
    assert logs[1].endswith("[cache]")


def test_fetch_rejects_a_wrong_download(tmp_path: Path) -> None:
    with pytest.raises(BlankMismatchError):
        fetch_acord(
            _sources(),
            _registry(),
            BlankCache(tmp_path),
            download=lambda _: b"not it",
            log=lambda _: None,
        )
    assert not any(tmp_path.rglob("*.pdf"))


def test_fetch_rejects_sources_that_disagree_with_the_registry(tmp_path: Path) -> None:
    with pytest.raises(BlankMismatchError, match="disagree"):
        fetch_acord(
            _sources("0" * 64),
            _registry(),
            BlankCache(tmp_path),
            download=lambda _: BLANK,
            log=lambda _: None,
        )


def test_blank_source_reads_only_intact_cached_blanks(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="fetch-acord"):
        blank_source(_registry(), BlankCache(tmp_path))
    path = tmp_path / "acord129" / "2009-11.pdf"
    path.parent.mkdir()
    path.write_bytes(BLANK)
    spec: AcordFormSpec = _registry().get("129", "2009/11")
    assert blank_source(_registry(), BlankCache(tmp_path))(spec) == BLANK
    path.write_bytes(b"corrupt")
    with pytest.raises(FileNotFoundError, match="corrupt"):
        blank_source(_registry(), BlankCache(tmp_path))


@pytest.mark.slow
async def test_inbox_drop_renders_the_package_manifest_last(seed_config: SeedConfig) -> None:
    store = InMemoryObjectStore()
    keys = await inbox_drop(seed_config, store, fake_blanks, RIDGELINE)
    assert keys[-1] == (f"submissions-inbox/{RIDGELINE}/manifest.json", True)
    assert (f"submissions-inbox/{RIDGELINE}/acord125.pdf", True) in keys
    ref = await store.stat("submissions-inbox", f"{RIDGELINE}/driver_schedule.xlsx")
    assert ref is not None
    assert ref.content_type == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    again = await inbox_drop(seed_config, store, fake_blanks, RIDGELINE)
    assert not any(written for _, written in again)  # identical bytes: no new event


async def test_inbox_drop_of_an_unknown_submission_fails(seed_config: SeedConfig) -> None:
    with pytest.raises(LookupError, match="no generated submission"):
        await inbox_drop(seed_config, InMemoryObjectStore(), fake_blanks, "SUB-2026-9999")
