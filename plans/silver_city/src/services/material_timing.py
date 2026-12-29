"""Per-harvest monotonic event timeline. No additional game reads or writes during a drive."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
import json
import logging
from math import dist, isfinite
from time import perf_counter_ns
from uuid import uuid4

from .runtime_paths import cache_dir

_active = ContextVar("material_timing", default=None)
LOG = logging.getLogger(__name__)


def current():
    return _active.get()


def mark(event, **data):
    recorder = current()
    if recorder is not None:
        recorder.mark(event, **data)


class Recorder:
    def __init__(self, directory, *, clock=perf_counter_ns):
        self.clock = clock
        self.start = clock()
        now = datetime.now().astimezone()
        self.path = directory / (now.strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:10] + ".jsonl")
        self.rows = []
        self.failed = False
        self.point = self.goal = self.reach = None
        self.attempt = self.leg = 0
        self.inside = set()
        self.last_sample = -1000
        self.mark("run_start", wall=now.isoformat(timespec="milliseconds"), version=1)

    def elapsed(self):
        return round((self.clock()-self.start)/1_000_000, 3)

    def mark(self, event, **data):
        if self.failed:
            return
        if event == "walk_leg_start":
            self.leg += 1
            self.last_sample = -1000
        self.rows.append(dict(data, event=event, ms=self.elapsed(), point_id=self.point,
                              attempt=self.attempt, leg=self.leg))

    def begin(self, point, attempt):
        self.point, self.attempt, self.leg = point.id, attempt + 1, 0
        self.goal = self.reach = None
        self.inside.clear()
        self.last_sample = -1000
        self.mark("visit_start", item=point.item, anchor=point.xyz)

    def target(self, goal, reach):
        self.goal, self.reach = goal, reach
        self.inside.clear()

    def sample(self, state):
        # Only geometric range here. Line of sight and full grab authorization
        # are checked by the real task later, after releasing control.
        if self.failed or self.goal is None:
            return
        pose = state.get("pose") or {}
        feet = pose.get("feet_xyz_cm")
        if not feet or len(feet) != 3 or not all(isinstance(v, (float, int)) and isfinite(v) for v in feet):
            return
        gap = dist(feet[:2], self.goal[:2])
        dz = abs(feet[2]-self.goal[2])
        now = self.elapsed()
        if now - self.last_sample >= (49 if gap < 350 else 250):
            speed = (state.get("velocity") or {}).get("xy_cm_s")
            self.mark("pose", feet=[round(v, 2) for v in feet], distance_xy_cm=round(gap, 2),
                      delta_z_cm=round(dz, 2), still=state.get("stationary"), speed_cm_s=speed)
            self.last_sample = now
        for zone, inside in (("near_goal", gap <= 120 and dz <= 35),
                             ("goal_35cm", gap <= 35 and dz <= 35),
                             ("grab_range", self.reach is not None and self.reach(feet))):
            if bool(inside) != (zone in self.inside):
                if inside:
                    self.inside.add(zone)
                else:
                    self.inside.discard(zone)
                self.mark(zone + ("_enter" if inside else "_exit"), distance_xy_cm=round(gap, 2),
                          delta_z_cm=round(dz, 2), feet=feet)

    def flush(self):
        # Called between points or after release, never from the movement loop.
        if self.failed or not self.rows:
            return
        try:
            lines = "".join(json.dumps(r, allow_nan=False, ensure_ascii=False, separators=(",", ":"))+"\n"
                            for r in self.rows)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf8") as stream:
                stream.write(lines)
        except (OSError, TypeError, ValueError):
            self.failed = True
            LOG.warning("采集计时记录写入失败，采集继续", exc_info=True)
        finally:
            self.rows.clear()


@contextmanager
def recording(directory=None):
    recorder = Recorder(directory if directory is not None else cache_dir("material_timing"))
    token = _active.set(recorder)
    try:
        yield recorder
    except BaseException as exc:
        recorder.mark("run_interrupted", code=getattr(exc, "code", type(exc).__name__))
        raise
    else:
        recorder.mark("run_end")
    finally:
        _active.reset(token)
        recorder.flush()
