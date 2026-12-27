"""One background map operation, bound to the running navigation session."""
from __future__ import annotations

from math import dist
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import background_camera, bridge_io, fast_travel_query as query
from .device_navigation import controlled, feet
from .fast_travel import atlas, project, unpack
from .motion_sampler import check_navigation_combat

# M and the side panel both temporarily attach a full-screen input shield.
# Poll fresh observations while it is visible, never repeat a map command.
_WAIT = ("wait", "X/root", "X/disabled", "X/bounds", "X/blocked")


def _fail(code, message, **detail):
    raise TargetRuntimeError("fast_travel_" + code, message, detail)


def _request(pid, data, step, *, write=False):
    reply = bridge_io.exchange(pid, data, operation="fast_travel_" + step, kind="fast_travel",
                               timeout_ms=1400, mutating=write)
    text = reply.get("result") if reply.get("ok") is True else None
    if not isinstance(text, str) or reply.get("pid", pid) != pid:
        if write:
            raise TargetRuntimeError("input_result_unknown", "No map action receipt. Do not resubmit.",
                                     {"operation": step})
        _fail("unavailable", "Could not read the world map.", step=step)
    return text


def read_pins(pid):
    pins = atlas()
    reply = _request(pid, query.catalog([(p.id, p.block_id) for p in pins]), "catalog")
    try:
        return unpack(reply, pins)
    except ValueError as exc:
        raise TargetRuntimeError("fast_travel_catalog", "No reliable point list.") from exc


def status(session, planner=None):
    """Read-only. No map, key press or transfer is needed to check unlocks."""
    session.ensure_ready()
    pid = session.target.binding.pid
    generation = background_camera._status(pid)["generation"]
    ready, pins = read_pins(pid)
    ready = ready and _request(pid, query.world(read_only=True), "world") == "world"
    session.target.ensure_valid()
    if (session.target.binding.pid != pid or generation is None
            or background_camera._status(pid)["generation"] != generation):
        _fail("binding", "Client changed while reading points.")
    if planner is not None:
        pins = [project(planner, p) or p for p in pins]
    return dict(map_id="SP_OW_Main", generation=generation, ready=ready,
                points=[p.summary() for p in pins])


class MapTravel:
    """After the first click, observe only. Never retry or walk from a predicted location."""

    def __init__(self, trip):
        self.trip = trip
        self.session = trip.session
        self.pid = self.session.target.binding.pid
        self.generation = trip.generation
        self.pin = None
        self.attempted = False

    def check(self, *, binding=False):
        self.trip.check()
        self.trip.check_keys()
        if (self.session.target.binding.pid != self.pid or self.generation is None or
                binding and background_camera._status(self.pid)["generation"] != self.generation):
            _fail("binding", "Game or bridge changed during travel.")

    def _ui(self, step):
        write = step in ("select", "submit")
        data = query.world() if step == "world" else query.panel(self.pin, step)
        self.check(binding=write)
        if step == "submit":
            if self.attempted:
                _fail("duplicate", "One Quick Move per trip.")
            self.attempted = True
            self.trip.teleport = dict(point_id=self.pin.id, status="unknown")
        text = _request(self.pid, data, step, write=write)
        if step == "submit" and (text.startswith("X/") or text == "wait"):
            self.trip.teleport["status"] = "rejected"
        if text.startswith("X/") and (write or text not in _WAIT):
            _fail("rejected", "The map rejected this point or action.", step=step, reason=text)
        return text

    def _wait(self, step, expected, seconds=6):
        deadline = monotonic() + seconds
        result = None
        while monotonic() < deadline:
            result = self._ui(step)
            if result == expected:
                return
            if result not in _WAIT:
                break
            sleep(.06)
        _fail("not_ready", "The expected map state was not reached.", step=step, result=result)

    def _restore(self):
        # Only close panels we opened, with the original identity. Never
        # dismiss a loading screen, another pin, a prompt or a user's overlay.
        if self._ui("inspect") == "pin":
            self.check(binding=True)
            self.session.press_key("esc")
            deadline = monotonic() + 3
            while monotonic() < deadline:
                if self._ui("world") == "world":
                    return
                if self._ui("inspect") == "map":
                    break
                sleep(.08)
        if self._ui("inspect") == "map":
            self.check(binding=True)
            self.session.press_key("esc")
            self._wait("world", "world", 3)

    def _land(self, origin):
        sampler = self.session.motion_sampler(interaction=True, timeout_ms=500)
        stable = 0
        previous = None
        for state in sampler.stream(hz=15, duration_ms=40000):
            self.check()
            sample = state["sample"]
            generation = sample.get("generation")
            if generation is not None and generation != self.generation:
                _fail("binding", "Bridge changed while loading.")
            check_navigation_combat(state, "fast_travel_landing")
            if (not controlled(state) or generation != self.generation
                    or dist(feet(state), origin) <= 50):
                stable, previous = 0, None
                continue
            actual = feet(state)
            stable = stable + 1 if previous is not None and dist(previous, actual) < 3 else 1
            previous = actual
            if stable < 3 or self._ui("world") != "world":
                continue
            self.check(binding=True)
            expected = self.pin.feet_cm
            xy, dz = dist(actual[:2], expected[:2]), actual[2] - expected[2]
            landed = self.trip.nav.locate(actual)
            if (xy > 150 or abs(dz) > 45 or landed["status"] != "ok"
                    or abs(landed["feet_cm"][2] - expected[2]) > 45):
                _fail("landing_mismatch", "Unexpected floor or landing after Quick Move.",
                      expected_cm=list(expected), actual_cm=actual, point_id=self.pin.id)
            if landed["surface"] != self.pin.surface:
                # Rounding can put feet on the other side of a shared edge.
                # Do not accept an adjacent, disconnected strip across a wall.
                edge = self.trip.nav.locate(actual, surface=self.pin.surface, snap_xy_cm=1)
                if (edge.get("status") != "ok" or edge["surface"] != self.pin.surface
                        or abs(edge["feet_cm"][2] - landed["feet_cm"][2]) > 5):
                    _fail("landing_mismatch", "Landing did not match the selected ground surface.",
                          expected_surface=self.pin.surface, actual_surface=landed["surface"])
            self.trip.sampler = sampler
            self.trip.resume_sampler = None
            return state, dict(actual_cm=actual, surface=landed["surface"], delta_z_cm=dz, error_xy_cm=xy)
        _fail("unconfirmed", "Quick Move was sent but no settled landing was confirmed.")

    def run(self, pin, origin):
        self.pin = pin
        if self.trip.teleport is not None:
            _fail("duplicate", "The trip already attempted Quick Move.")
        if pin.unlocked is not True or pin.feet_cm is None or dist(origin, pin.feet_cm) <= 150:
            _fail("ineligible", "Expected a distinct, unlocked, walkable world pin.")
        self.check(binding=True)
        state = self.trip.stand()
        if dist(feet(state), origin) > 10:
            _fail("origin_changed", "Player moved before opening the world map.")
        if self._ui("world") != "world":
            _fail("busy", "Only the normal world HUD may open the map.")
        self.trip.emit("teleport_start", point=pin.summary())
        self.check(binding=True)
        start = monotonic()
        self.session.press_key("m")
        try:
            self._wait("inspect", "map")
            opened = monotonic()
            if self._ui("select") != "selected":
                _fail("selection", "The desired map pin was not selected.")
            self._wait("ready", "ready")
            selected = monotonic()
            if self._ui("submit") != "submitted":
                _fail("not_submitted", "No Quick Move confirmation.")
        except TargetRuntimeError as exc:
            if not self.attempted or self.trip.teleport["status"] == "rejected":
                try:
                    self._restore()
                except TargetRuntimeError as cleanup:
                    exc.detail["map_cleanup"] = cleanup.code
            raise
        sent = monotonic()
        self.trip.teleport.update(status="submitted")
        self.trip.emit("teleport_submitted", point_id=pin.id)
        settled, receipt = self._land(origin)
        end = monotonic()
        self.trip.teleport.update(status="landed", **receipt, expected_cm=list(pin.feet_cm),
                                  spawn_cm=list(pin.spawn_cm), map_s=opened-start, selection_s=selected-opened,
                                  click_s=sent-selected, loading_s=end-sent, elapsed_s=end-start)
        self.trip.emit("teleport_landed", receipt=self.trip.teleport)
        return settled
