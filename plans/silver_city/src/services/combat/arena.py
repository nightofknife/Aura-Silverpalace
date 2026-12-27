"""Return to previously occupied ground in a long-running instance fight.

Most encounters use the entry position. A verified shrinking arena can
supply its own centre. This watcher never sends input. The movement owner
still handles defensive actions, movement locks and the actual camera heading.
"""
from math import dist, isfinite


_CREMATORIUM = "Dun_Crematorium01_Week_P"
_OUTER_LAVA = "AN_BossAshley_Carriage_CarriageAll_C_A_JumpToGoAround_Montage"


def _point(p):
    return (isinstance(p, (list, tuple)) and len(p) == 2
            and all(type(n) in (float, int) and isfinite(n) for n in p))


def _phases(frame):
    # A repeated direct attack can also take exactly a second. If its
    # animation repeats at the same phase on both hits, it is ambiguous.
    phases = {(str(a.instance), a.motion): a.elapsed_ms for a in frame.secondary
              if a.motion and a.elapsed_ms is not None}
    for e in frame.enemies:
        pose = e.pose
        if pose and pose.montage and pose.position_ms is not None:
            phases[str(e.instance), pose.montage] = pose.position_ms
    return phases


class ArenaWatch:
    """One per encounter. step() returns a world-space XY goal in centimetres."""

    def __init__(self, origin=None):
        self.reset()
        if origin is not None:
            self.set_origin(origin)

    def set_origin(self, origin):
        """Restore a known safe XY point when resuming the same encounter."""
        if not _point(origin):
            raise ValueError("Expected a finite world-space XY origin in centimetres.")
        if self._anchor != tuple(origin):
            self._anchor = tuple(origin)
            self._lost = self._pulse = self._returning = self._launch = None
            self._edge = None
            self._retry = self._expires = 0

    def reset(self):
        self._key = self._anchor = self._last = None
        self._lost = self._pulse = self._returning = self._launch = None
        self._edge = None
        self._retry = self._expires = 0
        self._peak_hp = 0
        self._engaged = False
        self.outer_lava = False

    def _landed(self, frame, previous, radius, contiguous):
        """Follow a confirmed impact through a long, uncontrolled displacement."""
        if (not contiguous or frame.defense_cue or frame.skill not in (None, -1, 0)
                or frame.hits is None or previous.hits is None or frame.hits < previous.hits
                or frame.health > previous.health or frame.can_move is None
                or dist(frame.position, previous.position) > 800):
            self._launch = None
            return False
        now = frame.time_ms
        if self._launch is None:
            # A voluntary dash, a landing or an attack lunge alone never arms
            # this path. The actor must lose movement at the same time as HP.
            if (frame.can_move is False and previous.can_move is True
                    and frame.hits > previous.hits and frame.health < previous.health
                    and not previous.defense_cue and not frame.blocked):
                self._launch = now, tuple(previous.position)
            return False
        start, origin = self._launch
        elapsed = now - start
        if elapsed > 2200:
            self._launch = None
            return False
        if frame.can_move is False:
            return False
        self._launch = None
        # Measure from the original hit point even if another damage tick
        # arrives in the air. A moving enemy cannot change this measurement.
        travel = dist(frame.position, origin)
        return (elapsed >= 160 and travel >= max(900., elapsed * 1.15)
                and radius >= 1700 and radius >= dist(origin, self._anchor) - 100)

    def _observe(self, frame, previous, radius, contiguous):
        now = frame.time_ms
        if not contiguous:
            self._pulse = self._lost = None
            return False
        distance = dist(previous.position, frame.position)
        if frame.enemies:
            self._engaged = True
            self._lost = None
        elif self._engaged and radius >= 2400 and frame.can_move is True and not frame.blocked:
            # A distant hero can stand still under fire when the boss
            # temporarily disappears from the list of targetable actors.
            if self._lost is None or dist(self._lost[1], frame.position) > 100:
                self._lost = now, tuple(frame.position)
        else:
            self._lost = None
        if radius < 1800:
            self._pulse = None
            return False
        if (frame.hits is None or previous.hits is None or not frame.health or not previous.health
                or frame.health > previous.health or frame.hits < previous.hits):
            self._pulse = None
            return False
        loss = previous.health - frame.health
        if (0 < loss <= self._peak_hp * .05 and frame.hits == previous.hits + 1
                and frame.can_move is True and not frame.blocked
                and distance <= max(45, (now - previous.time_ms) * .95)):
            last = self._pulse
            phases = _phases(frame)
            self._pulse = now, loss, radius, phases
            if last and loss == last[1] and 820 <= now - last[0] <= 1180:
                if any(k in last[3] and abs(last[3][k] - v) < 95 for k, v in phases.items()):
                    return False
                # Protect an inner band, without treating the first observed
                # damage radius as the precise border of the affected area.
                self._edge = min(1750., min(radius, last[2]) * .65)
                self._expires = now + 25_000
                return True
        if self._lost is not None and now - self._lost[0] >= 1500:
            # A single precautionary trip per disappearance. Do not keep
            # retrying a speculative route when a target never returns.
            self._engaged = False
            self._lost = None
            return True
        return False

    def step(self, frame, previous):
        now = frame.time_ms
        key = frame.level, frame.pawn
        if (not isinstance(frame.level, str) or not frame.level.startswith("Dun_")
                or not _point(frame.position) or not isfinite(now) or not frame.health
                or frame.health <= 0):
            self.reset()
            return None
        if self._key is not None and (self._key != key or now < self._last):
            self.reset()
        if (not self.outer_lava and frame.level == _CREMATORIUM
                and (any(e.pose and e.pose.montage == _OUTER_LAVA for e in frame.enemies)
                     or any(a.motion == _OUTER_LAVA for a in frame.secondary))):
            # At the second carriage transition the safe floor is a disc
            # around the arena centre, ~7 m away from the entry point.
            self.set_origin((0., 0.))
            self.outer_lava = True
        if self._key is None:
            if frame.can_move is True and not frame.blocked:
                self._key, self._last = key, now
                if self._anchor is None:
                    self._anchor = tuple(frame.position)
                self._peak_hp = frame.health
                self._engaged = bool(frame.enemies)
            return None
        if now == self._last:
            return self._anchor if self._returning and frame.can_move and not frame.blocked else None
        contiguous = (previous is not None and (previous.level, previous.pawn) == key
                      and previous.time_ms == self._last and 0 < now - self._last <= 150
                      and _point(previous.position))
        self._last = now
        self._peak_hp = max(self._peak_hp, frame.health)
        radius = dist(self._anchor, frame.position)
        if self._landed(frame, previous, radius, contiguous):
            # Even a new hit during the stall cooldown needs an immediate
            # recovery. Do not classify the entire floor as hazardous yet.
            self._returning = now, now, radius
            self._retry = 0
        risk = self._observe(frame, previous, radius, contiguous)
        # In this arena repeated HP ticks have been observed at ~44 m
        # from spawn. A single knockback can cross the whole outer band
        # between usable samples. Use the current position, never a held key.
        if (frame.level == _CREMATORIUM and radius >= (1830 if self.outer_lava else 3300)
                and (self._engaged or self.outer_lava) and frame.can_move is True and not frame.blocked):
            risk = True
        if now >= self._expires:
            self._edge = None
        if radius <= 800:
            self._returning = self._lost = None
            return None
        if not self._returning:
            if now < self._retry or not (risk or self._edge and radius >= self._edge):
                return None
            self._returning = now, now, radius
        start, progress, best = self._returning
        if now - start >= 8500 or (now - progress >= 2200 and radius >= best - 40):
            self._returning = self._lost = None
            self._retry = now + 3000
            return None
        if radius < best - 40:
            self._returning = start, now, radius
        if frame.can_move is not True or frame.blocked:
            self._returning = start, now, min(radius, best)
            return None
        return self._anchor
