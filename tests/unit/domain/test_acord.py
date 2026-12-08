"""ACORD form edition parsing and the form registry (config/acord/forms.yaml)."""

import pytest

from fleetuw.domain.acord import (
    AcordFormRegistry,
    FormEdition,
    parse_edition_identifier,
    parse_printed_editions,
)
from tests.support.paths import CONFIG


@pytest.mark.parametrize(
    ("raw", "form", "edition"),
    [
        ("ACORD 0125 2016-03r2 Acroform", "125", "2016/03"),
        ("ACORD 0127 2015-12r2 Acroform", "127", "2015/12"),
        ("ACORD 0129 2009-11 Acroform", "129", "2009/11"),
        ("ACORD 0163 2012-06 Acroform", "163", "2012/06"),
    ],
)
def test_parse_acroform_edition_identifier(raw: str, form: str, edition: str) -> None:
    assert parse_edition_identifier(raw) == FormEdition(form=form, edition=edition)


def test_unparseable_identifier_returns_none() -> None:
    assert parse_edition_identifier("Some other form") is None


def test_parse_printed_editions_from_page_text() -> None:
    text = "... ACORD 125 (2016/03) Page 1 of 4 ... ACORD 129 (2009/11)\nACORD 125 (2016/03)"
    assert parse_printed_editions(text) == [
        FormEdition(form="125", edition="2016/03"),
        FormEdition(form="129", edition="2009/11"),
    ]


def test_slug_matches_map_file_names() -> None:
    assert FormEdition(form="125", edition="2016/03").slug == "acord125_2016-03"


def test_edition_format_is_validated() -> None:
    with pytest.raises(ValueError, match="edition"):
        FormEdition(form="125", edition="2016-03")


@pytest.fixture(scope="module")
def registry() -> AcordFormRegistry:
    return AcordFormRegistry.from_yaml(CONFIG / "acord" / "forms.yaml")


def test_registry_has_the_pinned_editions(registry: AcordFormRegistry) -> None:
    assert {(f.form, f.edition) for f in registry.active()} >= {
        ("125", "2016/03"),
        ("127", "2015/12"),
        ("129", "2009/11"),
        ("163", "2012/06"),
    }


def test_registry_lookup_by_identifier(registry: AcordFormRegistry) -> None:
    f = registry.match_identifier("ACORD 0129 2009-11 Acroform")
    assert f is not None
    assert f.rows_per_page == {"vehicles": 5}
    assert f.map_file == "acord129_2009-11.yaml"


def test_pages_needed_for_a_large_fleet(registry: AcordFormRegistry) -> None:
    f129 = registry.get("129", "2009/11")
    assert f129.pages_needed("vehicles", 48) == 10  # Titan Carriers (E2E-5)
    assert f129.pages_needed("vehicles", 5) == 1
    assert f129.pages_needed("vehicles", 0) == 1


def test_unknown_edition_raises(registry: AcordFormRegistry) -> None:
    with pytest.raises(KeyError, match="125"):
        registry.get("125", "1999/01")
