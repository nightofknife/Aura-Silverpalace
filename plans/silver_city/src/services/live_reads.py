"""Shared PC readers. No key, command, click or action is accepted by this module."""
from __future__ import annotations

from time import monotonic_ns

import psutil

from . import bridge_io, read_queries as queries
from .environment_reader import EnvironmentReader
from .info_hook_backend import HookInfoController
from .interaction_state import interaction_state
from .motion_reader import FIELDS, MotionReader
from .motion_state import MotionEstimator
from .read_catalog_id import CATALOG, REQUEST_BYTES
from .read_service import BindingChanged, Identity, Observation, ReadService, Topic
from .read_transport import RegisteredReads


def _selection(data):
    return tuple(data.get(k) for k in ("selection", "selected_id", "usable", "kind", "reason"))


def _combat(data):
    return data["state"], data["reason"]


def _inventory(data):
    return data["pawn"], data["states"], data["bag"]


def _status(pid):
    status = bridge_io.exchange(pid, b"STATUS\n", operation="status", kind="telemetry",
                                timeout_ms=400, mutating=False)
    if (status.get("ok") is not True or status.get("pid") != pid
            or not isinstance(status.get("payload"), dict) or status["payload"].get("id") != "silver_city"
            or type(status.get("generation")) is not int or status["generation"] < 0):
        raise BindingChanged("Unrecognised Silver City reader.")
    return status


class PcReadSource:
    topics = {
        "player": Topic(queries.PLAYER, 150, priority=0, clock_group="pose"),
        "environment": Topic(queries.ENVIRONMENT, 320, clock_group="environment"),
        "combat": Topic(queries.COMBAT, 50, priority=0, change_key=_combat),
        "interaction": Topic(queries.INTERACTION, 150, change_key=_selection, clock_group="pose"),
        "materials": Topic(queries.MATERIALS, 1000, priority=2, change_key=_inventory),
        "ui": Topic(queries.UI, 250, priority=2, change_key=lambda v: v),
    }

    def __init__(self, pid, *, target=None, closed=None, extended=True, expected_generation=None, desktop_pid=None):
        if type(extended) is not bool:
            raise ValueError("Invalid scene profile.")
        self.motion = MotionReader(pid, target=target, closed=closed)
        self._process = psutil.Process(pid)
        self._extended = extended
        self._check_target()
        status = _status(pid)
        version = self.motion._info.version
        if not version or (expected_generation is not None and status["generation"] != expected_generation):
            raise BindingChanged("Missing client version or changed service.")
        self.identity = Identity(pid, status["generation"], version,
                                 int(self._process.create_time() * 1_000_000_000))
        self.transport = status.get("read_transport") or {"version": 1}
        self._initial = status
        if desktop_pid is not None:
            self._channel = RegisteredReads(self.identity, desktop_pid=desktop_pid)
        else:
            self._channel = (RegisteredReads(self.identity) if status.get("observation_protocol") == 2
                             and status.get("observation_catalog") == CATALOG else None)
        self.desktop_pid = desktop_pid
        self._origin = monotonic_ns()
        self._estimate = MotionEstimator()
        self._environment = None
        self._query = queries.SCENE_QUERY if extended else queries.LEGACY_SCENE

    def _check_target(self):
        if self.motion.closed and self.motion.closed():
            raise BindingChanged("Session closed.")
        if self.motion.target is not None:
            self.motion.target.ensure_alive()
            if self.motion.target.binding.pid != self.motion.pid:
                raise BindingChanged("Window target changed.")
        if not self._process.is_running():
            raise BindingChanged("Process ended or PID reused.")

    def select(self, due):
        return queries.select(due, self.topics, self._extended)

    def pace(self, ready, due, periods, now):
        if self.transport.get("version") != 1:
            return ready, 0
        return queries.pace(ready, due, periods, now, self.topics, self._extended)

    def transmission_ns(self, names):
        """Estimate only the V1 wire time before a poll reaches the game thread."""
        if self.transport.get("version") != 1:
            return 0
        ids = queries.selectors(self.topics[k].number for k in names)
        return REQUEST_BYTES.get(queries._number(ids, self._extended), 0) * 600

    def prepare(self, name):
        queries.registered(self.topics[name].number, self._extended)
        if name == "ui":
            from . import umg  # noqa: F401  (load the UI parser before timing the first read)

    def close(self):
        if self._channel:
            self._channel.close()

    def _motion(self, reply, started, ended, interaction):
        fields = HookInfoController.decode_pose(self.identity.pid, list(FIELDS), reply, motion=True,
                                                interaction=interaction)
        pose, raw = self.motion.unpack(fields)
        state = self._estimate.update(pose, ((started+ended)/2-self._origin)/1e6, (ended-started)/1e6,
                                      generation=self.identity.generation, raw=raw)
        sample = state["sample"]
        if (state["quality"] == "invalid" or sample.get("duplicate") or sample.get("game_time_s") is None
                or sample.get("reset") not in (None, "sample_gap") or raw.get("paused") is not False):
            return None, None, sample.get("reset") or "no_fresh_pose"
        # Low-rate passive readers (e.g. a one-off prompt) have no continuous
        # trajectory. Keep the gap on the motion sample. For the prompt require
        # all of the usual checks on an independent single-frame observation.
        prompt = None
        if interaction:
            single = state
            if sample.get("reset") == "sample_gap":
                single = MotionEstimator().update(pose, 0, (ended-started)/1e6, generation=self.identity.generation,
                                                  raw=raw)
            prompt = interaction_state(single, raw.get("interaction"))
        return state, prompt, None

    def _single(self, name, reply, status, started, game_s, level):
        pid, generation = self.identity.pid, self.identity.generation
        if name == "environment":
            if self._environment is None:
                self._environment = EnvironmentReader(pid, query=self._query, max_age_ms=320)
            scene = self._environment.accept(status, reply, started=started/1e9)
            issues = scene["issues"]
            valid = scene["components"] is not None
            complete = valid and not set(issues).difference(("bounds_only", "tram_parts_only"))
            wire = (reply["result"], self._query) if valid else None
            return Observation(scene, scene.get("game_s"), scene.get("map_id"), complete,
                               ",".join(issues) or None, wire)
        if name == "materials":
            from .material_collection import decode_snapshot
            data = decode_snapshot(reply, queries.material_points(), pid=pid, generation=generation)
            if level != "SP_OW_Main":
                raise BindingChanged("Main-world materials reported in a different map.")
            unknown = sum(code == "?" for code in data.states.values())
            return Observation(data, game_s, level, not unknown, f"unknown_points:{unknown}" if unknown else None)
        if name == "combat":
            from .combat.query import READ_SOLO, decode_observation
            text, frame = decode_observation(reply, READ_SOLO, pid=pid, generation=generation)
            reason = text[5:] if frame is None else None
            data = dict(state="active" if frame is not None else "stop", reason=reason, frame=frame)
            valid = frame is not None or reason == "outside_fight"
            return Observation(data, frame.time_ms / 1000 if frame else game_s,
                               frame.level if frame else level, valid, reason if not valid else None, text)
        if name == "ui":
            from .umg import _panels
            head, *rows = reply["result"].split("|")
            if head != "panels":
                raise ValueError("Missing panel inventory.")
            return Observation(_panels(rows), game_s, level)
        raise KeyError(name)

    def _decode(self, names, status, started, ended, context):
        game_s, level, raw = context
        result = {}
        for number, text in raw.items():
            group = [name for name in names if self.topics[name].number == number
                     or (number == queries.INTERACTION and name == "player")]
            reply = dict(ok=bool(text), pid=self.identity.pid, generation=self.identity.generation, result=text)
            try:
                if not text:
                    raise ValueError("Missing read record.")
                if number in (queries.PLAYER, queries.INTERACTION):
                    state, prompt, issue = self._motion(reply, started, ended, number == queries.INTERACTION)
                    if state and ((state["world"] or {}).get("map_id") != level
                                  or abs(state["sample"]["game_time_s"] - game_s) > .001):
                        raise BindingChanged("Motion context mismatch.")
                    if "player" in group:
                        result["player"] = Observation(state, game_s, level, state is not None, issue, text)
                    if "interaction" in group:
                        valid = prompt is not None and prompt.get("selection") not in ("unknown", "ambiguous")
                        reason = issue or (prompt.get("reason") if prompt else "no_prompt")
                        result["interaction"] = Observation(prompt, game_s, level, valid,
                                                            None if valid else reason, text)
                else:
                    name, = group
                    result[name] = self._single(name, reply, status, started, game_s, level)
            except BindingChanged:
                raise
            except (RuntimeError, ValueError, KeyError, TypeError, OverflowError) as exc:
                for name in group:
                    result[name] = Observation(None, game_s, level, False, getattr(exc, "code", type(exc).__name__))
        for record in result.values():
            if ((record.map_id and record.map_id != level)
                    or (record.game_s is not None and abs(record.game_s-game_s) > .005)):
                raise BindingChanged("Read records came from different world frames.")
        return result

    def collect(self, names):
        self._check_target()
        ids = queries.selectors(self.topics[k].number for k in names)
        data = queries.batch(ids, self._extended)
        if len(data) > queries.MAX_REQUEST:
            raise ValueError("Request group too large.")
        pid = self.identity.pid
        events = []
        try:
            with bridge_io.trace_io(events.append):
                started = monotonic_ns()
                reply = self._channel.read(ids, extended=self._extended) if self._channel else None
                if reply is None:
                    status = _status(pid)
                    if status["generation"] != self.identity.generation:
                        raise BindingChanged("Bridge generation changed.")
                    started = monotonic_ns()
                    reply = bridge_io.exchange(pid, data, operation="read_" + "_".join(map(str, ids)),
                                               kind="telemetry", timeout_ms=400, mutating=False)
                    ended = monotonic_ns()
                    # V1 has no per-reply identity. Bracket the read on the same PID.
                    after = _status(pid)
                else:
                    ended = monotonic_ns()
                    # V2 has already checked PID and generation on the response.
                    after = self._initial if self._initial.get("lua_ready") else _status(pid)
                    self._initial = after
                if (reply.get("pid", pid) != pid or reply.get("generation", self.identity.generation)
                        != self.identity.generation or after["generation"] != self.identity.generation):
                    raise BindingChanged("Read crossed service generations.")
                if after.get("lua_ready") is not True or reply.get("ok") is not True:
                    raise ValueError("Observation unavailable.")
            self._check_target()
            context = queries.split_reply(reply.get("result"), ids)
            return self._decode(names, after, started, ended, context), tuple(events)
        except BindingChanged:
            raise
        except (RuntimeError, ValueError) as exc:
            issue = getattr(exc, "code", type(exc).__name__)
            return {k: Observation(None, None, None, False, issue) for k in names}, tuple(events)


def open_reads(pid, **kwargs):
    """One owner per game session. No polling or input until a topic is requested."""
    service = ReadService(PcReadSource(pid, **kwargs), fence=lambda: bridge_io.write_fence(pid))
    bridge_io.register_reader(service)
    return service
