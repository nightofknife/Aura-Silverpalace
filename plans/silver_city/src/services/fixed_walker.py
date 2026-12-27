"""Deterministic ground tracking on the next twelve metres of an ordered PC route."""

from __future__ import annotations

from dataclasses import dataclass
from math import atan2, ceil, degrees, dist, hypot, inf, radians

from .drive_look import PROFILE, YAW_DPS, PITCH_DPS, quantize_look
from .forward_actor import ForwardAction
from .ground_path import wrap
from .pc_gaits import (
    STOP, WALK, RUN, SPRINT, NAMES, PERIOD, SHIFT_LATCH_MS, SPEED, TURN_DPS,
    ForwardGaits, change, traversal_time,
)
from .route_window import GROUND_STATIONS

_STEP = GROUND_STATIONS[1]
# Extra forward travel before entering the steady circle at 100 deg/s.
_ENTRY = (0., 6., 21., 55.)
# PC .41, 39 walk stops: median 97.16 cm at 150 cm/s. This scales
# distance, not time to rest. Decision latency is handled separately.
WALK_COAST_SECONDS = .65


@dataclass(frozen=True)
class WalkDecision:
    reason: str
    remaining_cm: float
    lookahead_cm: float
    yaw_error_deg: float
    turn_limit_cm_s: float
    release_cm: float
    gait: str
    requested: str
    shift_ms: float
    curvature: float
    turn_in_cm: float | None
    lead_cm: float


def _geometry(points, remaining, rate):
    """Measure signed curvature from headings one metre apart in horizontal cm.

    Use horizontal path length for the steering radius. The final partial
    chord is measured rather than treating repeated terminal samples as a bend.
    """
    edges = []
    near = 0.
    limit = SPEED[SPRINT]
    last = ceil(min(remaining/_STEP, len(points)-1))
    for i in range(1, last):
        # Compare two headings whose chord midpoints are one metre
        # apart. At a boundary the old, truncated chord shrank the
        # baseline to 75 cm and amplified every passing polyline vertex.
        gap = 0.
        if last >= 4 and i in (1, last-1):
            start = 0 if i == 1 else last-3
            a, b, c, d = points[start:start+4]
            gap = hypot(c[0]-b[0], c[1]-b[1])
        else:
            a, b, c, d = points[max(0, i-2)], points[i], points[i], points[min(i+2, last)]
        x, y = b[0]-a[0], b[1]-a[1]
        u, v = d[0]-c[0], d[1]-c[1]
        first, second = hypot(x, y), hypot(u, v)
        if min(first, second) < 5.:
            continue
        angle = atan2(x*v-y*u, x*u+y*v)
        if gap >= 5.:
            # Opposite corners inside the gap must not cancel one another.
            m, n = c[0]-b[0], c[1]-b[1]
            angle = max((angle, atan2(x*n-y*m, x*m+y*n), atan2(m*v-n*u, m*u+n*v)), key=abs)
        k = angle / (.5*(first+second)+gap)
        if i == 2:
            near = k
        if abs(k) < 1.e-6:
            continue
        vmax = rate / abs(k)
        limit = min(limit, vmax)
        if vmax < SPEED[SPRINT]:
            # A bend can start before the centre of the chord pair.
            edges.append((max(0., i*_STEP - .5*first), RUN if vmax >= SPEED[RUN] else WALK))
    return near, limit, edges


def _point(points, distance):
    step = min(distance/_STEP, len(points)-1)
    i = min(int(step), len(points)-2)
    a, b = points[i], points[i+1]
    return a[0]+(b[0]-a[0])*(step-i), a[1]+(b[1]-a[1])*(step-i)


def _select(source, ceiling, restrictions, horizon, period, pivot, short):
    """Compare the time spent upshifting, cruising and leaving each usable straight."""
    for candidate in range(ceiling, WALK, -1):
        room = horizon
        after = None
        for distance, gait in restrictions:
            if gait >= candidate:
                continue
            # Choose the most restrictive braking deadline, not just the
            # first sample (a shallow entrance may precede a sharper bend).
            cost = change(candidate, gait, short=short and candidate == source)
            at = distance - cost.room - SPEED[candidate]*max(0., period-PERIOD)
            if after is None or at < deadline:
                deadline, after, room = at, gait, distance
        if after is not None and deadline <= 0.:
            continue
        if candidate <= source:
            return candidate
        options = [(traversal_time(room, source, g, after if after and g > after else None,
                                   pivot=pivot, period=period), g)
                   for g in range(max(WALK, source, after or WALK), candidate+1)]
        if options[-1][0] < inf and min(options)[1] == candidate:
            return candidate
    return WALK


class FixedWalker:
    """Causal per-drive controller. A changing traffic snapshot never resets it."""

    name = "fixed-pc-100-v3"
    look_profile = PROFILE
    horizon_m = 12

    def __init__(self):
        self.reset()

    def reset(self):
        self.last = self.last_ms = None
        self.cadence = PERIOD
        self.request = STOP
        self.gaits = ForwardGaits()
        self.residual = 0.
        self.down_until = 0.

    def steering(self, dps):
        # Error diffusion matches 100 deg/s on the discrete 120 deg/s input
        # scale: a sustained turn gives .83, .84, .83 on successive ticks.
        if abs(dps) < .8:
            self.residual = 0.
            return 0.
        exact = max(-TURN_DPS, min(TURN_DPS, dps))/YAW_DPS + self.residual
        value = quantize_look(exact)
        self.residual = exact - value
        return value

    def decide(self, obs, points, pitch, remaining, *, precise=False):
        st = obs.motion
        if self.last_ms is not None:
            dt = (st.ms-self.last_ms)*.001
            if 0. < dt <= .15:
                self.cadence = .8*self.cadence+.2*dt
            else:
                self.reset()
        self.last_ms = st.ms
        period = max(PERIOD, self.cadence)
        speed = st.speed
        held = self.gaits.observe(st)
        # A dropped slot cannot be made up by a double camera command.
        rate = radians(TURN_DPS)*PERIOD/period
        near, limit, bends = _geometry(points, remaining, rate*.92)
        lookahead = min(245., max(80., 54.+speed*.22+max(0., period-PERIOD)*900.))
        dx, dy = _point(points, min(remaining, lookahead))
        yaw = degrees(atan2(dy, dx)) if hypot(dx, dy) > .5 else 0.
        # The bearing of a chord already includes half the angle it spans.
        # Remove this contribution before adding the feed-forward rate.
        expected = degrees(near*min(remaining, lookahead)*.5)
        feed = degrees(near*speed)
        gain = max(5.8, min(9.12, 2.*max(speed, 350.)/lookahead))
        turn = feed + gain*wrap(yaw-expected) if abs(yaw) < 50. and speed > 75. else yaw*9.12
        steer = self.steering(turn)
        a, b = points[0], points[8]
        run = hypot(b[0]-a[0], b[1]-a[1])
        grade = degrees(atan2(b[2]-a[2], run)) if run >= 100. else 0.
        tilt = quantize_look((max(-27., min(6., grade-11.))-pitch)*6./PITCH_DPS)

        gap = dist(obs.feet_cm[:2], obs.target_cm[:2])
        left = max(remaining, gap)
        actual = NAMES.index(st.gait)
        source = (self.request or actual) if st.forward else STOP
        short = held < SHIFT_LATCH_MS
        # Terminal release uses true feet and velocity, independent of the
        # end of the rolling window. Keep the entire glide on a straight.
        long_run = st.gait == "sprint" and st.shift and not short and speed >= 665.
        along, lateral = points[-1][:2]
        side = abs(st.vx*lateral-st.vy*along)/max(1., speed)
        straight = (not precise and obs.radius_cm >= 35. and left <= 1200. and
                    abs(obs.target_cm[2]-obs.feet_cm[2]) <= 30. and
                    abs(remaining-gap) < 5. and along > 0 and abs(yaw) < 5. and
                    side < .55*obs.radius_cm and not bends)
        glide = long_run and straight
        release = (192. if glide else min(107., max(72., WALK_COAST_SECONDS*st.avg_speed))) + speed*period*.5
        ceiling = SPRINT if obs.allow_sprint else RUN
        # A brief straight between consecutive curvature samples is not a
        # new acceleration lane. Complete a downshift before accelerating.
        # Tighter bends and a release can still lower the request immediately.
        if source and (st.ms < self.down_until or self.gaits.pending is not None):
            ceiling = min(ceiling, source)
        if abs(yaw)>32.:
            ceiling = WALK
        elif abs(yaw)>17.:
            ceiling = min(ceiling, RUN)
        lead = _ENTRY[max(source,actual)] if st.forward else 0.
        restrictions = [(d-lead, g) for d,g in bends]
        # Allow an already aligned sprint to finish naturally when the lock
        # will be established well before release. Otherwise leave room for
        # a measured walking approach.
        can_glide = straight and (long_run or (st.shift and held+1000.*(left-215.)/SPEED[SPRINT] > 1260.))
        if not can_glide:
            restrictions.append((left-125., WALK))
        if not st.shift and left < 215.+SPEED[SPRINT]*1.1:
            ceiling = min(ceiling, RUN)
        if obs.arrived:
            want, reason = STOP, "arrived"
        elif abs(yaw) > (6. if speed < 30. else 78.):
            want, reason = STOP, "align"
        elif left <= release and speed > 30. and (glide or st.gait=="walk"):
            want, reason = STOP, "coast"
        else:
            want = _select(source, ceiling, restrictions, min(left,1200.), period,
                           st.heading[0]<0., short)
            reason = "cruise" if want==SPRINT else "approach" if left < 430. else "turn"
        if STOP < want < source:
            self.down_until = st.ms + change(source, want, short=short).seconds*1000.
        elif not want or not st.forward:
            self.down_until = 0.
        output = self.gaits.dispatch(want, st, held, obs.allow_sprint)
        self.request = want
        self.last = WalkDecision(reason, left, lookahead, yaw, limit, release, NAMES[output],
                                 NAMES[want], held, near, bends[0][0] if bends else None, lead)
        return ForwardAction(NAMES[output], steer, tilt)
