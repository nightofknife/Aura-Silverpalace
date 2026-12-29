"""Desktop material stance checks without opening a host, game or planner."""
import json
from types import SimpleNamespace

import pytest

from desktop import materials, release
from plans.silver_city.src.services.material_grab import aim_point


def test_changed_mesh_never_picks_up_stale_stance_tables(monkeypatch, tmp_path):
    revision = "a" * 64
    (tmp_path / "navigation-index.json").write_text(json.dumps({"mesh_revision": revision}), "utf8")
    monkeypatch.setattr(release, "DEFAULT_PC_NAVIGATION", tmp_path)
    atlas = release.PLAN / "data/collection-atlas"
    names = release.navigation_sources()[atlas]
    assert sorted(name for name in names if "-stances-" in name) == [
        f"material-stances-{revision}.json", f"sand-stances-{revision}.json"]


def test_release_selects_only_the_active_stance_tables():
    info = json.loads((release.DEFAULT_PC_NAVIGATION / "navigation-index.json").read_bytes())
    atlas = release.PLAN / "data/collection-atlas"
    catalog = materials.collection.selected_points(dict.fromkeys(materials.collection.NAMES, 0))
    for prefix, other, count in (("sand", False, 81), ("material", True, 240)):
        names = [name for name in release.navigation_sources()[atlas] if name.startswith(f"{prefix}-stances-")]
        assert names == [f"{prefix}-stances-{info['mesh_revision']}.json"]
        points = json.loads((atlas / names[0]).read_bytes())["points"]
        items = {str(p.id): p.item for p in catalog if (p.item != materials.collection.SAND) == other}
        assert len(items) == count and points.keys() == items.keys()
        if other:
            assert {key: value["item"] for key, value in points.items()} == items
            assert all(str(p.id) in points for p in materials.collection.EXTRA_CONTACTS)
    assert materials.verify() == len(materials.collection.catalog()) == 319


@pytest.fixture(params=[False, True], ids=["sand", "other"])
def sites(monkeypatch, request):
    from plans.silver_city.src.services import material_sand_sites

    tables = {False: {}, True: {}}
    for p in materials.collection.selected_points(dict.fromkeys(materials.collection.NAMES, 0)):
        tables[p.item != materials.collection.SAND][p.id] = SimpleNamespace(
            item=p.item, xyz=p.xyz, aim=aim_point(p), stands=(object(),))
    monkeypatch.setattr(material_sand_sites, "read_table", lambda info, *, other=False: tables[other])
    return tables[request.param]


@pytest.mark.parametrize("fault", ["missing", "unexpected", "wrong_id", "item", "xyz", "aim", "empty"])
def test_worker_rejects_inconsistent_material_catalog(sites, fault):
    key = next(iter(sites))
    label = "白砂" if sites[key].item == materials.collection.SAND else "其他材料"
    if fault == "missing":
        sites.pop(key)
    elif fault == "unexpected":
        sites[-1] = sites[key]
    elif fault == "wrong_id":
        sites[-1] = sites.pop(key)
    elif fault == "item":
        sites[key].item = next(item for item in materials.collection.NAMES
                               if item not in (sites[key].item, materials.collection.SAND))
    elif fault == "empty":
        for site in sites.values():
            site.stands = ()
    else:
        setattr(sites[key], fault, (0, 0, 0))
    with pytest.raises(ValueError, match=label + "站位表"):
        materials.verify()


def test_one_unreachable_point_is_valid(sites):
    next(iter(sites.values())).stands = ()
    assert materials.verify() == len(materials.collection.catalog())


@pytest.mark.parametrize("condition", ["missing", "damaged"])
@pytest.mark.parametrize("damaged_other", [False, True], ids=["sand", "other"])
def test_worker_does_not_silently_replace_invalid_table(tmp_path, monkeypatch, condition, damaged_other):
    from plans.silver_city.src.services import material_sand_sites

    path = tmp_path / "stances.json"
    if condition == "damaged":
        path.write_text("{", encoding="utf8")
    read_table = material_sand_sites.read_table

    def load(info, *, other=False):
        return read_table(info, path=path if other == damaged_other else None, other=other)

    monkeypatch.setattr(material_sand_sites, "read_table", load)
    with pytest.raises(ValueError):
        materials.verify()
