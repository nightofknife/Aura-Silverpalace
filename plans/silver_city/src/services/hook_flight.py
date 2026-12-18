"""PC sliding hook observations and an optional, non-controlling touchdown forecast.

Use on a worker or in replay. Static walk surfaces do not model ceilings, side
collisions or moving obstacles. No predicted position grants travel permission.
"""
from math import dist, hypot, isfinite, sqrt
from statistics import median

from .interaction_landing import _xyz


def project_feet(points, feet):
    """Track XY against the line, measuring arc length in 3D. Hanging feet are below it."""
    if not points or len(points) < 2 or not _xyz(feet):
        return None
    offset, candidates = 0., []
    for a, b in zip(points, points[1:]):
        dx, dy, dz = b[0]-a[0], b[1]-a[1], b[2]-a[2]
        length = dist(a, b)
        if dx or dy:
            u = ((feet[0]-a[0])*dx + (feet[1]-a[1])*dy) / (dx*dx + dy*dy)
            u = min(1., max(0., u))
            error = hypot(feet[0]-a[0]-dx*u, feet[1]-a[1]-dy*u)
            candidates.append((error, offset+length*u, a[2]+dz*u-feet[2]))
        offset += length
    if not candidates:
        return None
    best, station, drop = min(candidates)
    if any(abs(s-station) > 4 and error <= best+1 for error, s, _ in candidates):
        # Distinct portions of the line overlap in plan view.
        return None
    return dict(station_cm=station, length_cm=offset, error_xy_cm=best, below_line_cm=drop)


def exit_ray(points, direction):
    """Horizontal tangent at a chosen exit. Neither direction nor range is assumed."""
    if not points or len(points) < 2 or direction not in ("A_to_B", "B_to_A"):
        return None
    last, previous = (points[-1], points[-2]) if direction == "A_to_B" else (points[0], points[1])
    dx, dy = last[0]-previous[0], last[1]-previous[1]
    length = hypot(dx, dy)
    if length < .01:
        return None
    return dict(endpoint_cm=list(last), unit_xy=[dx/length, dy/length])


def _body(state):
    sample = state.get("sample") or {}
    feet = (state.get("pose") or {}).get("feet_xyz_cm")
    if (state.get("quality") != "ready" or sample.get("source") != "live"
            or sample.get("duplicate") or sample.get("reset") or sample.get("error")
            or type(sample.get("ms")) not in (int, float) or not isfinite(sample["ms"])
            or (state.get("control") or {}).get("paused")
            or not (state.get("world") or {}).get("map_id")
            or (state.get("support") or {}).get("grounded") is not False
            or not _xyz(feet)):
        return None
    return feet


def _continuous(states):
    origin = states[0]
    identity = ("generation", "epoch")
    for a, b in zip(states, states[1:]):
        sa, sb = a["sample"], b["sample"]
        if (any(sa.get(k) != sb.get(k) for k in identity)
                or (b.get("world") or {}).get("map_id") != (origin.get("world") or {}).get("map_id")
                or not 0 < sb["ms"]-sa["ms"] <= 150):
            return False
    return True


def travel_direction(points, attach_station_cm, states):
    """Confirm direction from three in-flight observations, independently of look or gait."""
    if (not points or len(states) < 3 or type(attach_station_cm) not in (float, int)
            or not isfinite(attach_station_cm) or attach_station_cm < 0):
        return None
    window = states[-3:]
    stations = []
    for state in window:
        evidence = (state.get("interaction") or {}).get("evidence") or {}
        if evidence.get("busy") is not True or (state.get("support") or {}).get("falling") is not False:
            return None
        p = project_feet(points, _body(state))
        if (p is None or attach_station_cm > p["length_cm"] + .001
                or p["error_xy_cm"] > 10 or p["below_line_cm"] <= 0):
            return None
        stations.append(p["station_cm"])
    if not _continuous(window):
        return None
    # Require progress beyond the attachment, not just the initial pull toward it.
    for sign, label in ((1, "A_to_B"), (-1, "B_to_A")):
        if (sign*(stations[-1]-attach_station_cm) >= 50
                and all(sign*(b-a) > 0 for a, b in zip(stations, stations[1:]))):
            return label
    return None


def _ballistic_window(states):
    """Estimate gravity only from measurements already available before contact."""
    if len(states) < 4:
        return None
    window = states[-4:]
    samples = []
    for state in window:
        feet = _body(state)
        velocity = state.get("velocity") or {}
        v = velocity.get("xyz_cm_s")
        evidence = (state.get("interaction") or {}).get("evidence") or {}
        if (feet is None or state["support"].get("falling") is not True or evidence.get("busy") is not False
                or velocity.get("source") != "game" or not _xyz(v) or v[2] >= 0 or hypot(*v[:2]) < 1):
            return None
        samples.append((feet, v))
    if not _continuous(window):
        return None
    accelerations = []
    for (p, v), (q, w) in zip(samples, samples[1:]):
        speed = hypot(*v[:2])
        if dist(v[:2], w[:2]) > .03 * speed:
            return None
        # The game clock and the physics step can disagree by a rendered frame.
        # Under uniform XY velocity, horizontal displacement gives the step.
        dt = ((q[0]-p[0])*v[0] + (q[1]-p[1])*v[1]) / speed**2
        if not 0 < dt <= .15 or hypot(q[0]-p[0]-dt*v[0], q[1]-p[1]-dt*v[1]) > 1:
            return None
        if abs(q[2]-p[2]-.5*dt*(v[2]+w[2])) > 2:
            return None
        accelerations.append((v[2]-w[2])/dt)
    g = median(accelerations)
    if not isfinite(g) or g <= 0 or max(abs(a-g) for a in accelerations) > .05 * g:
        return None
    return (*samples[-1], g)


def predict_touchdown(states, planner, *, mesh_revision):
    """Estimate first ground contact, excluding braking. No post-impact sample is required."""
    window = _ballistic_window(states)
    if window is None:
        return None
    feet, (vx, vy, vz), gravity = window
    map_id = (states[-1].get("world") or {}).get("map_id")
    if not map_id or not mesh_revision:
        return None

    def position(t):
        return [feet[0]+vx*t, feet[1]+vy*t, feet[2]+vz*t-.5*gravity*t*t]

    def floor_at(p):
        column = planner.surfaces(p)
        if (not column or column.get("status") != "ok" or column.get("mesh_revision") != mesh_revision
                or column.get("map_id") != map_id):
            return None
        layers = [item for item in (column.get("candidates") or ()) if item.get("surface")
                  and _xyz(item.get("feet_cm")) and item["feet_cm"][2] < feet[2]]
        return max(layers, key=lambda c: c["feet_cm"][2], default=None)

    step = min(1/30, 12/hypot(vx, vy))
    last_z = feet[2]
    for index in range(1, 121):
        t = step * index
        if t > 2:
            return None
        p = position(t)
        floor = floor_at(p)
        if floor is None or floor["feet_cm"][2] > last_z:
            return None  # a gap or lateral impact needs a collision model
        if p[2] <= floor["feet_cm"][2]:
            # Refine the crossing against the local slope.
            start, end = t-step, t
            for _ in range(4):
                h = feet[2]-floor["feet_cm"][2]
                t = 2*h/(sqrt(vz*vz+2*gravity*h)-vz)
                if not start <= t <= end:
                    return None  # switched layers, or the crossing is not bracketed
                p = position(t)
                floor = floor_at(p)
                if floor is None:
                    return None
                if abs(floor["feet_cm"][2]-p[2]) <= .05:
                    return dict(expected_feet_cm=p, expected_surface=floor["surface"],
                                map_id=map_id, mesh_revision=mesh_revision, prediction_only=True,
                                gravity_cm_s2=gravity, time_to_contact_s=t,
                                last_sample_ms=states[-1]["sample"]["ms"])
            return None
        last_z = p[2]
    return None
