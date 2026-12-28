"""Build a compact material index from the verified inputs of the active PC mesh."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from plans.silver_city.src.services.material_collection import catalog
from plans.silver_city.src.services.material_grab import MAX_RANGE_CM
from plans.silver_city.src.services.material_index import IDENTITY, bundle_path
from plans.silver_city.src.services.material_sight import Scene
from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION


def source_scene(root, geometry, info):
    """Validate the actual bake inputs before retaining any triangles."""
    build = json.loads((root / "walk-main-build.json").read_bytes())
    src = json.loads((geometry / "navigation-index.json").read_bytes())
    stage = geometry / ".work/recast"
    meta = json.loads((stage / "geometry-info.json").read_bytes())
    inputs = build["inputs"]
    parent = inputs["geometry_source"]
    if (parent["parent_mesh_revision"] != src["mesh_revision"]
            or any(parent[k] != src[k] or src[k] != info[k] for k in IDENTITY[:2])
            or meta != build["geometry"] or meta["triangles"] != info["collision_triangles"]):
        raise ValueError("Collision source mismatch")
    for name, key in [("geometry-info.json", "geometry_sha256"), ("positions.f32", "positions_sha256"),
                      ("triangle-indices.u32", "triangles_sha256")]:
        with (stage / name).open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != inputs[key]:
                raise ValueError(f"Unexpected geometry file: {name}")
    vertices = np.memmap(stage / "positions.f32", mode="r", dtype="<f4")
    faces = np.memmap(stage / "triangle-indices.u32", mode="r", dtype="<u4")
    parts = np.memmap(stage / "solid-ranges.u32", mode="r", dtype="<u4")
    if hashlib.sha256(parts).hexdigest() != meta["solid_ranges_hash"]:
        raise ValueError("Unexpected convex parts")
    return Scene(vertices.reshape(meta["vertices"], 3), faces.reshape(meta["triangles"], 3),
                 parts.reshape(meta["convex_parts"], 2), lambda: None)


def crop(scene, points):
    mask = np.zeros(len(scene.faces), dtype=bool)
    for point in points:
        ids, _ = scene.nearby(point)
        mask[ids] = True
    # Keep each intersecting convex body complete. The terminal allowance
    # uses all of its planes even when some are outside the point's cube.
    cumulative = np.concatenate(([0], np.cumsum(mask, dtype=np.int64)))
    solids = scene.solids
    kept = solids[cumulative[solids[:, 1]] != cumulative[solids[:, 0]]]
    for start, end in kept:
        mask[start:end] = True
    offsets = np.empty(len(mask) + 1, dtype="<u4")
    offsets[0] = 0
    np.cumsum(mask, dtype="<u4", out=offsets[1:])
    unique, inverse = np.unique(scene.faces[mask].ravel(), return_inverse=True)
    return dict(vertices=scene.vertices[unique], faces=inverse.reshape(-1, 3).astype("<u4"), solids=offsets[kept])


def build(root, geometry, output):
    info = json.loads((root / "navigation-index.json").read_bytes())
    regions = json.loads((root / "navigation-regions.json").read_bytes())
    identity = {key: info[key] for key in IDENTITY}
    if any(regions[k] != v for k, v in identity.items()):
        raise ValueError("Wrong navigation regions")
    points = catalog()
    source = source_scene(root, geometry, info)
    subset = crop(source, points)
    packed = Scene(**subset, check=lambda: None)
    for point in points:
        full, local = source.target(point), packed.target(point)
        if not (np.array_equal(full.edges, local.edges) and np.array_equal(full.allowance, local.allowance)):
            raise ValueError(f"Sight mismatch at pickup {point.id}")
    rows = regions["regions"]
    surfaces = sorted((ref, r["component"]) for r in rows for ref in r["surfaces"])
    destination = output or bundle_path(info["mesh_revision"])
    with destination.open("xb") as file:
        np.savez_compressed(file, **identity, **subset, version=1, range_cm=MAX_RANGE_CM,
                            points=np.array([(p.id, p.item, *p.xyz) for p in points], dtype="<i8"),
                            regions=np.array([(r["region"], r["component"]) for r in rows], dtype="<u4"),
                            surfaces=np.array(surfaces, dtype="<u4"))
    print(f"{destination}  {destination.stat().st_size} bytes  {len(subset['faces'])} faces  "
          f"{len(rows)} regions  {len(points)} exact sight matches")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mesh", type=Path, default=DEFAULT_PC_NAVIGATION)
    parser.add_argument("--geometry", type=Path, required=True, help="Parent export containing .work/recast")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    build(args.mesh, args.geometry, args.output)
