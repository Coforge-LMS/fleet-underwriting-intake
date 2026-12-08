"""Every hand-authored map against its committed field inventory.

No ACORD PDF is needed: the inventories in contracts/acord/ are the oracle (ADR-006).
"""

import pytest

from fleetuw.documents.fieldmap import FieldMap
from fleetuw.documents.package import AcordMaps, PackageLayout
from fleetuw.domain.acord import AcordFormSpec
from tests.support.acord import inventory, registry
from tests.support.paths import CONFIG

SPECS = [pytest.param(s, id=s.slug) for s in registry().active()]


@pytest.fixture(scope="module")
def maps() -> AcordMaps:
    return AcordMaps.load(CONFIG / "acord", registry())


@pytest.mark.parametrize("spec", SPECS)
def test_inventory_matches_the_registry(spec: AcordFormSpec) -> None:
    inv = inventory(spec.form, spec.edition)
    assert inv.blank_sha256 == spec.blank_sha256
    assert inv.field_count == spec.field_count == len(inv.fields)
    assert inv.page_count == spec.page_count
    assert inv.edition_identifier == spec.edition_identifier


@pytest.mark.parametrize("spec", SPECS)
def test_every_mapped_field_exists_in_the_form(spec: AcordFormSpec) -> None:
    fmap = FieldMap.from_yaml(CONFIG / "acord" / spec.map_file)
    assert (fmap.form, fmap.edition) == (spec.form, spec.edition)
    assert fmap.check_inventory(inventory(spec.form, spec.edition).fields, spec.rows_per_page) == []


def test_every_required_domain_field_is_mapped(maps: AcordMaps) -> None:
    assert maps.unmapped_required() == []


def test_layout_uses_registered_editions_only() -> None:
    layout = PackageLayout.from_yaml(CONFIG / "acord" / "package.yaml")
    for doc in layout.documents:
        registry().get(doc.form, doc.edition)  # raises if unknown


def test_row_capacity_comes_from_the_maps(maps: AcordMaps) -> None:
    caps = {d.form: maps.capacity(d) for d in maps.layout.documents if d.group}
    assert caps == {"127": 13, "163": 24, "129": 5}
