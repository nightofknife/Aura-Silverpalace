"""Offline checks for building the desktop app from a source checkout."""
import gzip
import hashlib
import json

import pytest

from desktop.release import DEFAULT_PC_NAVIGATION, PLAN, copy_navigation_file, navigation_sources


def test_desktop_navigation_inputs(tmp_path):
    # The mesh digest covers the exact anchor bytes, including line endings.
    nav = DEFAULT_PC_NAVIGATION
    index = json.loads((nav / "navigation-index.json").read_bytes())
    revision = index["mesh_revision"]
    inputs = {directory / name for directory, names in navigation_sources().items() for name in names}
    assert PLAN / "data/traffic/sp_ow_main.npz" in inputs
    assert PLAN / "data/terrain" / (revision + ".json.gz") in inputs
    assert PLAN / "data/collection-atlas" / f"materials-{revision}.npz" in inputs
    assert PLAN / "data/collection-atlas/coordinates.json" in inputs
    for name in ("walk-main.detour", "navigation-vaults.json"):
        inputs.remove(nav / name)
        copy_navigation_file(nav / name, tmp_path / name)
    assert not [p for p in inputs if not p.is_file()]
    digest = hashlib.sha256(index["map_version"].encode())
    with (tmp_path / "walk-main.detour").open("rb") as mesh:
        for block in iter(lambda: mesh.read(1024 * 1024), b""):
            digest.update(block)
    digest.update((nav / "navigation-anchors.json").read_bytes())
    assert digest.hexdigest() == revision


@pytest.mark.parametrize("name", ["walk-main.detour", "navigation-vaults.json"])
def test_local_export_wins_over_compressed_copy(tmp_path, name):
    source, target = tmp_path / name, tmp_path / "out"
    (tmp_path / (name + ".gz")).write_bytes(gzip.compress(b"checkout"))
    copy_navigation_file(source, target)
    assert target.read_bytes() == b"checkout"
    source.write_bytes(b"new export")
    copy_navigation_file(source, target)
    assert target.read_bytes() == b"new export"
