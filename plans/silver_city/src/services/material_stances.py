"""Local standing positions around a box that rejected a released approach."""
from dataclasses import dataclass
from math import dist, hypot, isfinite

from .interaction_landing import _xyz


@dataclass(frozen=True)
class BlockedStance:
    feet: tuple
    center: tuple
    extent: tuple
    pad: float

    @classmethod
    def from_contact(cls, feet, height, contact):
        if not isinstance(contact, dict):
            return None
        pad, center, extent = (contact.get(k) for k in ("stationary_box_pad_cm", "center_cm", "extent_cm"))
        if (not _xyz(center) or not _xyz(feet) or type(pad) not in (float, int) or not 0 < pad <= 200
                or not isinstance(extent, (list, tuple)) or len(extent) != 4
                or not all(type(v) in (int, float) and isfinite(v) for v in extent)
                or min(extent[:2]) <= 0 or extent[2] >= extent[3]):
            return None
        box = cls(tuple(feet), tuple(center), tuple(extent), pad)
        # A failed intermediate stop may refer to an unrelated blocker.
        return box if box.margin(feet, height) < 0 else None

    def margin(self, pos, height):
        x, y, z = self.center
        w, d, low, high = self.extent
        if pos[2] >= z + high or pos[2] + height <= z + low:
            return float("inf")
        return hypot(max(0., abs(pos[0]-x)-w), max(0., abs(pos[1]-y)-d)) - self.pad

    def nearby(self, nav, height, check):
        """Sample the free side of each nearby face on the rejected floor only."""
        anchor = nav.locate(self.feet)
        if anchor.get("status") != "ok":
            return
        for axis in (0, 1):
            for sign in (-1, 1):
                face = self.center[axis] + sign*(self.extent[axis]+self.pad)
                if abs(face-self.feet[axis]) > 240:
                    continue
                for reserve in (35, 27, 15, 5):
                    for step in range(-15, 16):
                        if step % 6 == 0:
                            check()
                        sample = list(self.feet)
                        sample[axis] = face + sign*reserve
                        sample[1-axis] += step*15
                        hit = nav.locate(sample, snap_xy_cm=.5, snap_z_cm=25)
                        pos = hit.get("feet_cm")
                        if (hit.get("status") == "ok" and hit.get("region") == anchor["region"]
                                and _xyz(pos) and dist(pos[:2], sample[:2]) <= .5
                                and abs(pos[2]-sample[2]) <= 25 and self.margin(pos, height) > 0):
                            yield tuple(pos), anchor["region"]
