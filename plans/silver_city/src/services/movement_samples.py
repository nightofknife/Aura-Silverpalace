"""Measurements from actual pose samples, in world centimetres and degrees."""
from dataclasses import dataclass
from math import atan2, cos, degrees, dist, hypot, radians, sin

from .camera_controller import Pose, wrap


# On this PC build normal running sustained ~450–500 cm/s, sprint ~700.
# Require several windows. A single collision can briefly exceed either speed.
SPRINT_CM_S = 580.
SPRINT_SECONDS = .16


@dataclass(frozen=True)
class Sample:
    time: float
    pose: Pose
    read_ms: float

    @property
    def xyz(self):
        return self.pose.feet

    def summary(self, start):
        return {"ms": round((self.time - start) * 1000, 2), "read_ms": round(self.read_ms, 2),
                **self.pose.summary()}


def stationary(samples, since, window=.20):
    """Require a continuous, quiet 3D window, including after input release."""
    if len(samples) < 4 or samples[-1].time - since < window:
        return False
    last = previous = samples[-1]
    for count, sample in enumerate(reversed(samples), 1):
        if (sample.time < since or previous.time - sample.time > .15
                or dist(sample.xyz, last.xyz) > .4):
            return False
        if count >= 4 and last.time - sample.time >= window:
            return True
        previous = sample
    return False


def _speeds(samples):
    """Avoid treating a single frame boundary as a speed spike."""
    i = 0
    for j, current in enumerate(samples):
        while i + 1 < j and current.time - samples[i+1].time >= .085:
            i += 1
        previous = samples[i]
        dt = current.time - previous.time
        if .07 <= dt <= .20:
            yield current.time, dist(previous.xyz[:2], current.xyz[:2]) / dt


def _sprint_window(speeds, start, end):
    first = previous = None
    longest = 0.
    count = 0
    for time, speed in speeds:
        if not start <= time <= end or speed < SPRINT_CM_S:
            first = None
            continue
        if first is None or time - previous > .15:
            first, count = time, 0
        previous = time
        count += 1
        if count >= 3:
            longest = max(longest, time - first)
    return longest


def measure(samples, started, released, *, forward, right, jump_at=None, sprint_at=None):
    before, after = samples[0], samples[-1]
    dx, dy, dz = (b-a for a, b in zip(before.xyz, after.xyz))
    horizontal = hypot(dx, dy)
    axis_deg = degrees(atan2(right, forward))
    relative = wrap(degrees(atan2(dy, dx)) - before.pose.yaw) if horizontal >= 1 else None
    nearest = min(samples, key=lambda s: abs(s.time - released))
    path = along = side = yaw = concurrent = concurrent_pitch = 0.
    for a, b in zip(samples, samples[1:]):
        x, y = b.xyz[0] - a.xyz[0], b.xyz[1] - a.xyz[1]
        angle = wrap(b.pose.yaw - a.pose.yaw)
        theta = radians(a.pose.yaw + .5 * angle + axis_deg)
        path += hypot(x, y)
        along += x*cos(theta) + y*sin(theta)
        side += y*cos(theta) - x*sin(theta)
        yaw += angle
        if a.time <= released and hypot(x, y) > .1:
            concurrent += angle
            concurrent_pitch += b.pose.pitch - a.pose.pitch
    speeds = list(_speeds(samples))
    peak = max((v for _, v in speeds), default=None)
    result = {
        "before": before.pose.summary(), "after": after.pose.summary(), "samples": len(samples),
        "input_ms": round(1000 * (released - started), 2),
        "settle_ms": round(1000 * (after.time - released), 2),
        "delta_xyz_cm": [round(v, 3) for v in (dx, dy, dz)],
        "distance_xy_cm": round(horizontal, 3), "path_xy_cm": round(path, 3),
        "peak_speed_cm_s": round(peak, 2) if peak is not None else None,
        "release_sample_offset_ms": round(1000 * (nearest.time - released), 2),
        "after_release_xy_cm": round(dist(nearest.xyz[:2], after.xyz[:2]), 3),
        "relative_bearing": round(relative, 3) if relative is not None else None,
        "delta_yaw": round(yaw, 4), "delta_pitch": round(after.pose.pitch - before.pose.pitch, 4),
        "yaw_while_moving": round(concurrent, 4), "pitch_while_moving": round(concurrent_pitch, 4),
    }
    if forward or right:
        result.update(expected_bearing=round(axis_deg, 3), along_cm=round(along, 3), lateral_cm=round(side, 3))
    if jump_at is not None:
        start_z = max((s for s in samples if s.time <= jump_at), key=lambda s: s.time, default=before).xyz[2]
        top = max((s.xyz[2] for s in samples if s.time >= jump_at), default=start_z)
        result.update(jump_rise_cm=round(top - start_z, 3), jump_fall_cm=round(top - after.xyz[2], 3),
                      jump_observed=top - start_z >= 30 and top - after.xyz[2] >= 25)
    if sprint_at is not None:
        burst = [v for t, v in speeds if sprint_at <= t <= released]
        window = _sprint_window(speeds, sprint_at, released)
        result.update(sprint_peak_cm_s=round(max(burst), 2) if burst else None,
                      sprint_sustained_ms=round(1000 * window, 1), sprint_observed=window >= SPRINT_SECONDS)
    return result
