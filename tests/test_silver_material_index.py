"""Only the distributed V9 material package is available in these tests."""
from dataclasses import replace
import json
from types import SimpleNamespace

import numpy as np
import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import material_index as index
from plans.silver_city.src.services.material_collection import catalog
from plans.silver_city.src.services.material_sight import Scene
from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION


def current():
    return json.loads((DEFAULT_PC_NAVIGATION / "navigation-index.json").read_bytes())


def test_bundled_sight_matches_every_anchor_and_rejects_new_coordinates(tmp_path):
    nav = SimpleNamespace(_data=tmp_path, info=current())
    scene = Scene.open(nav, lambda: None)
    points = catalog()
    assert scene.anchors == {(p.id, p.item, *p.xyz) for p in points}
    assert len(scene.faces) < nav.info["collision_triangles"]
    point = next(p for p in points if p.id == 1103008)
    with pytest.raises(TargetRuntimeError) as error:
        scene.target(replace(point, xyz=(point.xyz[0] + 1, *point.xyz[1:])))
    assert error.value.code == "material_collision"


def test_components_and_surfaces_are_bound_to_the_mesh():
    info = current()
    with index.index(info) as data:
        rows = data["surfaces"]
        info["regions"] = len(data["regions"])
    sample = dict(rows[::997].tolist())
    regions, surfaces = index.components(info, set(sample))
    assert surfaces == sample and len(regions) == info["regions"]
    assert set(sample.values()) <= set(regions.values())
    with pytest.raises(TargetRuntimeError):
        index.components(info, {int(rows[-1, 0]) + 1})
    with pytest.raises(TargetRuntimeError):
        index.components(dict(info, map_version="different"), set(sample))


def test_corrupt_or_wrong_bundle_is_not_replaced_with_a_local_export(monkeypatch, tmp_path):
    info = current()
    monkeypatch.setattr(index, "DIRECTORY", tmp_path)
    path = index.bundle_path(info["mesh_revision"])
    for content in (None, b"bad"):
        if content is not None:
            path.write_bytes(content)
        with pytest.raises(TargetRuntimeError):
            Scene.open(SimpleNamespace(info=info), lambda: None)
    np.savez(path, version=1, map_id=info["map_id"], map_version=info["map_version"], mesh_revision="wrong")
    with pytest.raises(TargetRuntimeError):
        Scene.open(SimpleNamespace(info=info), lambda: None)
