"""Learned impact windows. All times are in the playing clip's local clock.

Entries are checked against the full clip name AND expected length. Unknown
or changed clips retain the generic kinematic policy. See pc-combat-case-review.md.
"""
from dataclasses import dataclass
from math import dist


@dataclass(frozen=True, slots=True)
class Beat:
    impact: int
    lead: int
    reach: int
    color: str


def guard(at, lead=265, reach=510):
    return Beat(at, lead, reach, "yellow")


def evade(at, lead=255, reach=720):
    return Beat(at, lead, reach, "red")


# The entry and follow-up have different timings even on an unchanged colour.
_BLADE = {
    "Attack1": (2500, guard(1080, 340), guard(1470, 235)),
    "Attack2": (3600, guard(1070, 255), evade(1860, 255)),
    "Attack3_Start": (3017, guard(1290, 290, 860), evade(1510, 155)),
    "Attack4": (4783, evade(1760, 390)),
    "Attack5_Hit01": (2950, evade(1530, 200), evade(1980, 230), evade(2650, 250)),
    "Attack5_Hit02": (5683, evade(640, 225, 790), evade(2180, 245), evade(2490, 190, 545)),
    "Attack7": (2667, guard(930, 270, 720)),
    "Attack8": (2217, evade(790, 220)),
    "Attack9": (2750, guard(1120, 465, 650)),
    "Attack10": (3500, evade(1015, 225, 1950)),
    "SprintAttack": (2767, guard(1050, 240, 920)),
}
_GUN = {
    "JumpToGround": (4667, evade(1555, 355, 940)),
    "KnightKick": (5567, evade(2470, 250, 980)),
    "UltimateSkill": (5133, evade(1500, 285, 960), evade(2615, 355, 1310)),
    "ACTShoot1": (4567, evade(2160, 240, 3700)),
    "ACTShoot2": (5900, guard(1237, 245), guard(2035, 265), guard(2430, 195), evade(3670, 285, 2600)),
    "Combo": (6400, evade(965, 270, 710)),
}
_CARRIAGE = {
    "Drift_L": (6000, guard(2975, 280, 900)),
    "Drift_R": (6000, guard(2975, 280, 900)),
    "CarriageJump": (6167, guard(3440, 265, 1150)),
    "JumpCombo1": (3833, evade(3455, 280, 1120)),
    "JumpCombo2": (1600, evade(1210, 285, 1280)),
    "JumpCombo3": (3967, evade(1210, 255, 1280)),
    "RunToChar_Trample": (1833, evade(880, 270, 860)),
    "Trample_End": (1833, evade(490, 260, 800)),
    "Charge_AttackStart": (1717, evade(965, 260, 950)),
    "ComboLand": (5333, evade(2900, 285, 1220), evade(3500, 300, 3600)),
}
_WINDOWS = {
    f"AN_BossAshley_{rig}_C_A_{name}_Montage": entry
    for rig, group in (("Ground_Blade", _BLADE), ("Ground_Gun", _GUN),
                       ("Carriage_CarriageAll", _CARRIAGE))
    for name, entry in group.items()
}


_CHANNEL = "AN_MementoMori_Death_C_A_Attack03_Loop_Montage"

# A giant may have a parryable opening and a later damaging area in
# the same animation, with the opening hint bit set throughout.
_GIANT = {
    "AN_MementoMori_Death_C_A_Attack01_End1_Montage":
        (7833, guard(2915, 225, 1580), guard(4065, 205, 1580), guard(5860, 250, 1660)),
    "AN_MementoMori_Death_C_A_Attack02_Montage":
        (5183, guard(2085, 230, 1920), guard(4150, 240, 1910)),
    "AN_MementoMori_Death_C_A_Attack03_Start_Montage":
        (6133, guard(1150, 205, 1640), guard(2240, 200, 1640), guard(5700, 265, 1650)),
    _CHANNEL: (2000, evade(295, 285, 1380), evade(1490, 260, 1380), evade(2000, 230, 1380)),
    "AN_MementoMori_Death_C_A_Attack04_Montage":
        (12433, guard(1160, 215, 1640), evade(3260, 300, 2060),
         evade(5910, 295, 1720), guard(9790, 265, 1660)),
}
_WINDOWS.update(_GIANT)


def secondary_impact(frame):
    """A transformation can leave the previous attacker active but untargetable."""
    if (not frame.position or not frame.level.startswith("Dun_") or len(frame.enemies) > 1
            or any(e.warning != "none" for e in frame.enemies)):
        return None
    for actor in frame.secondary:
        if not actor.motion or actor.elapsed_ms is None or not actor.length_ms:
            continue
        if (actor.motion != "AN_BossAshley_Ground_Gun_C_A_Combo_Montage"
                or abs(actor.length_ms - 6400) > 24 or dist(frame.position, actor.position) > 710):
            continue
        eta = 965 - actor.elapsed_ms
        if -65 < eta <= 615:
            return actor.instance, round(actor.elapsed_ms), round(eta)
    return None


class MoveWatch:
    """Latch a phase once. A sampled impact overlay may briefly hide a cast."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.key = self.clip = self.hold = None
        self.position = self.rate = self.seen = 0.
        self.sent = set()
        self.repeated = False
        self.active = self.reserve = self.halt = False
        self.next_beat = None

    def observe(self, frame, previous, *, allow_dodge=True):
        self.active = self.reserve = self.halt = False
        self.next_beat = None
        if previous is None:
            self.reset()
        if (not frame.level.startswith("Dun_") or len(frame.enemies) != 1
                or not frame.enemies[0].health):
            self.reset()
            return
        e, now = frame.enemies[0], frame.time_ms
        p, key = e.pose, (e.uid, e.instance)
        if (not p or not p.montage or e.distance_cm is None or not e.position
                or e.warning != "none" and not (p.montage in _GIANT and e.warning == "yellow")):
            self.reset()
            return
        entry = _WINDOWS.get(p.montage)
        if entry and p.length_ms and abs(p.length_ms - entry[0]) <= 24 and p.rate and p.position_ms is not None:
            if self.key != key or self.clip != p.montage:
                self.sent.clear()
                self.repeated = False
            elif p.position_ms < self.position - 100:
                # The first tick of the second channel is already damaging.
                # A dodge just before the wrap covers that tick once.
                self.repeated = self.clip == _CHANNEL and self.position > 1550 and p.position_ms < 360
                self.sent = {295} if self.repeated and 2000 in self.sent else set()
            self.key, self.clip, self.hold = key, p.montage, e.position
            self.position, self.rate, self.seen = p.position_ms, p.rate, now
            phase = self.position
        elif (self.key == key and self.clip and "_H_" in p.montage and "Hit" in p.montage
              and 0 < now - self.seen <= 1500 and dist(self.hold, e.position) < 565):
            entry = _WINDOWS[self.clip]
            phase = self.position + (now - self.seen)*self.rate
        else:
            self.reset()
            return
        if phase > entry[0]:
            self.reset()
            return
        self.active = True
        for beat in entry[1:]:
            if (self.repeated and beat.impact == 2000) or e.distance_cm > beat.reach:
                continue
            impact = beat.impact
            if self.clip.endswith("_ComboLand_Montage") and impact == 3500:
                if e.distance_cm <= 1220 or 2900 in self.sent:
                    continue
                impact = 2903 + .4755 * e.distance_cm
            eta = (impact - phase) / self.rate
            color = beat.color
            if self.clip in _GIANT:
                if e.warning == "yellow" or p.hint_mask == 2:
                    color = "red" if p.hint_mask == 2 else "yellow"
            elif p.hint_mask in (1, 2):
                color = "yellow" if p.hint_mask == 1 else "red"
            if (p.hint_mask not in (1, 2) and frame.flash in ("yellow", "red") and frame.flash_age_ms is not None
                    and 0 <= frame.flash_age_ms <= min(500, phase/self.rate + 50)):
                color = frame.flash
            if color == "red" and not allow_dodge:
                continue
            if -65 < eta <= beat.lead + 355:
                self.reserve = True
                if eta <= beat.lead + 50:
                    self.halt = True
            if beat.impact in self.sent or not 45 <= eta <= beat.lead:
                continue
            if beat.impact == 2490 and self.clip.endswith("_Attack5_Hit02_Montage"):
                # A counter can be interrupted by the last cut if A is tapped
                # too soon. Preserve a confirmed perfect dodge across it.
                if frame.defense_cue == "perfect_dodge":
                    continue
                if (p.hint_mask != 1 and color == "yellow" and frame.flash_age_ms is not None
                        and frame.flash_age_ms > (phase - 2180) / self.rate):
                    color = "red"
                    if not allow_dodge:
                        continue
            self.next_beat = (beat.impact, color, round(phase), round(eta))
            break
