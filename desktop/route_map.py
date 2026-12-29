"""Draw the world we can verify. Display data never feeds back into navigation."""
from functools import lru_cache
import json
from math import isfinite
from time import monotonic

from plans.silver_city.src.services import material_collection as collection
from plans.silver_city.src.services.navigation_planner import DEFAULT_PC_NAVIGATION

MAP = "SP_OW_Main"


def map_points():
    return [[p.id, p.item, *p.xyz[:2]] for p in collection.selected_points(dict.fromkeys(collection.NAMES, 1))]


def base_map():
    """Build a small WPF-readable 2D road layer from the same offline game data."""
    from plans.silver_city.src.services.traffic_map import TrafficMap

    traffic = TrafficMap()
    lines = []
    for lane in traffic.lanes.values():
        # One vertex every ~two metres, preserving both endpoints.
        step = max(1, round(200 * (len(lane.xyz)-1) / max(1, lane.length)))
        path = lane.xyz[:-1:step, :2].round().astype(int).tolist()
        path.append(lane.xyz[-1, :2].round().astype(int).tolist())
        lines.append(path)
    points = map_points()
    return dict(map_id=traffic.map_id, revision=revision(), roads=lines, points=points)


@lru_cache(maxsize=1)
def revision():
    return json.loads((DEFAULT_PC_NAVIGATION / "navigation-index.json").read_bytes())["mesh_revision"]


def xy(position):
    if (isinstance(position, (list, tuple)) and len(position) in (2, 3)
            and all(type(v) in (float, int) and isfinite(v) and abs(v)<10**8 for v in position[:2])):
        return [round(v, 1) for v in position[:2]]
    return None


class RouteStream:
    """Reduce high-rate navigation events to world centimetres; no raw frames, account or actor identifiers."""
    def __init__(self, send):
        self.send = send
        self.last = 0
        self.point = None
        self.epoch = 0
        self.path = []
        self.player = None

    def observe(self, report):
        self.player = xy(report.get("player_cm"))
        point = report.get("point_id")
        if point != self.point or report["stage"] in ("planning", "finished", "interrupted"):
            self.point = point
            self.path = []
        return self.snapshot()

    def snapshot(self):
        return dict(map_id=MAP, revision=revision(), player=self.player, point=self.point,
                    epoch=self.epoch, path=self.path)

    def __call__(self, event):
        stage = event.get("stage")
        if stage == "start":
            self.path = []
            self.epoch += 1
            self.player = xy((event.get("state", {}).get("pose") or {}).get("feet_xyz_cm"))
        elif stage == "plan":
            route = event.get("route") or {}
            self.path = []
            self.epoch += 1
            if (route.get("status") == "ok" and route.get("map_id", MAP) == MAP
                    and route.get("mesh_revision", revision()) == revision()):
                self.player = xy((route.get("start") or {}).get("feet_cm")) or self.player
                # Never connect a walk segment across a device or teleport.
                for segment in (route.get("segments") or [])[:16]:
                    if segment.get("kind", "walk") != "walk":
                        continue
                    pts = segment.get("corners_cm")
                    if not isinstance(pts, (list, tuple)) or len(pts) < 2 or len(pts)>1024:
                        continue
                    line = [xy(v) for v in pts]
                    if all(line):
                        self.path.append(line)
        elif stage in ("walking", "acquiring", "walk_replanned", "walk_resumed", "landed", "walk_interrupted"):
            if stage not in ("walking", "acquiring"):
                self.epoch += 1
                self.path = []
            elif monotonic()-self.last < .2:
                return
            pos = event.get("feet_cm")
            if stage == "landed":
                state = (event.get("receipt") or {}).get("settled") or {}
                pos = (state.get("pose") or {}).get("feet_xyz_cm")
            self.player = xy(pos)
            if not self.player and stage in ("walking", "acquiring"):
                return
        else:
            return
        self.last = monotonic()
        self.send("progress", phase="position", map=self.snapshot(), message="")
