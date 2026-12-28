"""Offline material geometry and component IDs bound to one walking mesh."""
from contextlib import contextmanager
from pathlib import Path
from zipfile import BadZipFile

import numpy as np

from ....aura_base.src.platform.contracts import TargetRuntimeError


DIRECTORY = Path(__file__).resolve().parents[2] / "data/collection-atlas"
IDENTITY = ("map_id", "map_version", "mesh_revision")


def bundle_path(revision):
    if (not isinstance(revision, str) or len(revision) != 64
            or any(c not in "0123456789abcdef" for c in revision)):
        raise ValueError("Invalid material map revision")
    return DIRECTORY / f"materials-{revision}.npz"


@contextmanager
def index(info):
    try:
        with np.load(bundle_path(info["mesh_revision"]), allow_pickle=False) as data:
            if (data["version"].item() != 1 or
                    any(data[key].item() != info[key] for key in IDENTITY)):
                raise ValueError("Wrong material index")
            yield data
    except (OSError, EOFError, BadZipFile, ValueError, IndexError, KeyError, TypeError) as exc:
        raise TargetRuntimeError("material_collision", "未找到与当前步行地图匹配的采集数据。") from exc


def components(info, refs):
    with index(info) as data:
        regions, surfaces = data["regions"], data["surfaces"]
        if (regions.shape != (info["regions"], 2) or surfaces.ndim != 2 or surfaces.shape[1] != 2
                or np.any(surfaces[1:, 0] <= surfaces[:-1, 0])):
            raise ValueError("Invalid material components")
        keys = sorted(refs)
        rows = surfaces[np.searchsorted(surfaces[:, 0], keys)]
        if rows[:, 0].tolist() != keys:
            raise ValueError("Missing device surface")
        return dict(regions.tolist()), dict(rows.tolist())
