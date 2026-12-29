"""Precomputed pickup areas. Only valid for the exact mesh, item, anchor and actor size."""
from dataclasses import dataclass
import json
from math import dist, isfinite
from pathlib import Path

from .interaction_landing import _xyz
from .material_grab import MAX_RANGE_CM, SNAIL
from .material_index import IDENTITY, bundle_path

SAND = 41030002
HEIGHT_CM = 192.


@dataclass(frozen=True)
class SandStand:
    feet: tuple
    region: int
    remote: bool
    radius_cm: float
    tolerance_z_cm: float

    def contains(self, pos):
        return (_xyz(pos) and abs(pos[2]-self.feet[2]) <= self.tolerance_z_cm
                and dist(pos[:2],self.feet[:2]) <= self.radius_cm)


@dataclass(frozen=True)
class SandSite:
    xyz: tuple
    aim: tuple
    stands: tuple[SandStand, ...]
    item: int = SAND

    def area(self, feet, *, remote=True):
        return next((s for s in self.stands if s.remote is remote and s.contains(feet)), None)


def _stand(row, xyz, item):
    if not isinstance(row,dict) or not _xyz(row.get("feet")):
        raise ValueError("Invalid sand stance coordinates.")
    s = SandStand(tuple(row["feet"]),row["region"],row["remote"],row["radius_cm"],row["tolerance_z_cm"])
    if (type(s.remote) is not bool or type(s.region) is not int or s.region < 0
            or any(type(n) not in (int,float) or not isfinite(n) or n <= 0
                   for n in (s.radius_cm,s.tolerance_z_cm))
            or s.radius_cm > (100 if s.remote else 35) or s.tolerance_z_cm > 20):
        raise ValueError("Invalid sand collection area.")
    center = (*s.feet[:2],s.feet[2]+HEIGHT_CM/2)
    high = item != SNAIL and xyz[2] > s.feet[2] + HEIGHT_CM*6/5
    xy = dist(s.feet[:2],xyz[:2])
    if (high != s.remote or dist(center,xyz) > (MAX_RANGE_CM if s.remote else 200)
            or s.remote and (xy < 80 or abs(xyz[2]-center[2]-45) > 2*xy)):
        raise ValueError("Sand stance has the wrong interaction type or reach.")
    return s


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("Duplicate sand table key.")
    return result


def read_table(info, path=None, *, other=False):
    """Validate the entire file before permitting any of its entries."""
    try:
        if path is None:
            prefix = "material" if other else "sand"
            path = bundle_path(info["mesh_revision"]).with_name(f"{prefix}-stances-{info['mesh_revision']}.json")
        raw = json.loads(Path(path).read_bytes(), object_pairs_hook=_unique)
        if (type(raw["version"]) is not int or raw["version"] != 1
                or any(raw[k] != info[k] for k in IDENTITY)
                or raw["height_cm"] != HEIGHT_CM or raw["range_cm"] != MAX_RANGE_CM
                or not isinstance(raw["points"],dict)):
            raise ValueError("Incompatible sand stance table.")
        table = {}
        for key, row in raw["points"].items():
            if not isinstance(row,dict):
                raise ValueError("Invalid material entry.")
            item = row["item"] if other else row.get("item",SAND)
            if (type(item) is not int or item not in ((41030001,41030003,SNAIL) if other else (SAND,))
                    or not key.isdecimal() or str(int(key)) != key or int(key) < 1
                    or not _xyz(row["xyz"]) or not _xyz(row["aim"])
                    or not isinstance(row["stands"],list)):
                raise ValueError("Invalid material target.")
            xyz = tuple(row["xyz"])
            expected = (*xyz[:2], xyz[2]+20) if item==41030001 else xyz
            if tuple(row["aim"]) != expected:
                raise ValueError("Unexpected material aim point.")
            stands = tuple(_stand(s,xyz,item) for s in row["stands"])
            table[int(key)] = SandSite(xyz,tuple(row["aim"]),stands,item)
        return table
    except (OSError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise ValueError("采集区域数据缺失、损坏或与当前地图不符。") from exc
