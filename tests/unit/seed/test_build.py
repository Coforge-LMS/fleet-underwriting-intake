"""Broker package layout and determinism (rendered on fake blanks)."""

import email
import hashlib
from email.policy import default

import pytest

from fleetuw.contracts.manifest import SubmissionManifest
from fleetuw.documents import acroform
from fleetuw.seed.build import AcordRenderer, inbox_package
from fleetuw.seed.generate import World
from fleetuw.seed.runner import SeedConfig
from tests.support.acord import fake_blanks, registry
from tests.support.personas import COASTAL, RIDGELINE, SEED_SUBSET

Package = dict[str, tuple[bytes, str]]


@pytest.fixture(scope="module")
def packages(world: World, fake_renderer: AcordRenderer) -> dict[str, Package]:
    as_of = world.scenarios.as_of
    return {sid: inbox_package(world.by_id(sid), fake_renderer, as_of) for sid in SEED_SUBSET}


def test_inbox_package_uses_the_persona_variant(packages: dict[str, Package]) -> None:
    ridgeline = packages[RIDGELINE]["acord125.pdf"][0]
    coastal = packages[COASTAL]["acord125.pdf"][0]
    scan = acroform.facts(coastal)
    assert acroform.facts(ridgeline).widgets > 0
    assert scan.widgets == 0
    assert not any(t.strip() for t in scan.text)


def test_manifest_lists_every_package_file_with_its_sha(packages: dict[str, Package]) -> None:
    files = packages[RIDGELINE]
    m = SubmissionManifest.model_validate_json(files["manifest.json"][0])
    names = {f.name for f in m.files}
    assert {"email.eml", "driver_schedule.xlsx", "acord125.pdf", "acord127.pdf"} <= names
    assert any(n.startswith("loss_run_") for n in names)
    assert names == set(files) - {"manifest.json"}
    for f in m.files:
        assert hashlib.sha256(files[f.name][0]).hexdigest() == f.sha256
    assert m.broker_code == "BRK-KEYSTONE"


def test_cover_email(packages: dict[str, Package]) -> None:
    msg = email.message_from_bytes(packages[RIDGELINE]["email.eml"][0], policy=default)
    assert msg["Message-ID"] == "<sub-2026-0001@keystone-wholesale.example>"
    assert msg["X-Submission-Id"] == "SUB-2026-0001"
    assert "Ridgeline Freight LLC" in msg["Subject"]
    body = msg.get_body()
    assert body is not None
    assert "acord129_p1.pdf" in body.get_content()


def test_loss_runs_are_readable_pdfs(packages: dict[str, Package]) -> None:
    runs = [data for name, (data, _) in packages[RIDGELINE].items() if "loss_run_" in name]
    assert runs
    text = acroform.facts(runs[0]).text[0]
    assert "LOSS RUN" in text
    assert "Ridgeline Freight LLC" in text
    assert "Synthetic" in text


@pytest.mark.slow
def test_packages_are_byte_deterministic(
    packages: dict[str, Package], seed_config: SeedConfig
) -> None:
    world = seed_config.world()
    renderer = AcordRenderer(seed_config.maps, registry(), fake_blanks, seed=world.scenarios.seed)
    for sid, files in packages.items():
        fresh = inbox_package(world.by_id(sid), renderer, world.scenarios.as_of)
        assert {n: hashlib.sha256(d).hexdigest() for n, (d, _) in fresh.items()} == {
            n: hashlib.sha256(d).hexdigest() for n, (d, _) in files.items()
        }
