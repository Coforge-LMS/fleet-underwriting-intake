from pathlib import Path

import pytest
from typer.testing import CliRunner

from fleetuw import __version__
from fleetuw.cli import app
from tests.support.fakes import cli_object_store
from tests.support.paths import CONFIG, CONTRACTS, ROOT

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.stdout


def test_commands_are_registered() -> None:
    out = runner.invoke(app, ["--help"]).stdout
    for command in ("fetch-acord", "acord", "inbox", "extraction"):
        assert command in out
    for gone in ("seed", " llm "):
        assert gone not in out


def test_acord_inventory_check_needs_the_blanks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ACORD_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    result = runner.invoke(app, ["acord", "inventory", "--check"])
    assert result.exit_code == 1
    assert "make fetch-acord" in result.output


@pytest.mark.acord
def test_committed_inventories_match_the_blanks(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.support.acord import real_blank_cache

    if real_blank_cache() is None:
        pytest.skip("licensed ACORD blanks not in .cache/acord")
    monkeypatch.setenv("ACORD_CACHE_DIR", str(ROOT / ".cache" / "acord"))
    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    monkeypatch.setenv("CONTRACTS_DIR", str(CONTRACTS))
    result = runner.invoke(app, ["acord", "inventory", "--check"])
    assert result.exit_code == 0, result.output
    assert "up to date" in result.output


def test_fetch_acord_reports_a_sha_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    from fleetuw.documents.inventory import BlankMismatchError
    from fleetuw.seed import runner as seed_runner

    def boom(*_: object, **__: object) -> None:
        raise BlankMismatchError("ACORD 129 (2009/11): sha256 deadbeef")

    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    monkeypatch.setattr(seed_runner, "fetch_acord", boom)
    result = runner.invoke(app, ["fetch-acord"])
    assert result.exit_code == 1
    assert "sha256 deadbeef" in result.output


def test_inbox_drop_without_the_blanks_fails_clearly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cli_object_store(monkeypatch)
    monkeypatch.setenv("ACORD_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("CONFIG_DIR", str(CONFIG))
    result = runner.invoke(app, ["inbox", "drop", "SUB-2026-0001"])
    assert result.exit_code == 1
    assert "make fetch-acord" in result.output
