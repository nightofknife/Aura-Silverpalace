"""One bounded episode. Input timestamps and sample midpoints share one clock."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict
from datetime import datetime, timezone
import json
from math import dist
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import uuid4

from ....aura_base.src.platform.contracts import TargetRuntimeError
from .drive_look import PITCH_DPS, YAW_DPS, look_profile
from .forward_axis import PROFILE as AXIS_PROFILE


SCHEMA = "silver_drive.v1"


def _write_rows(stream, rows):
    for row in rows:
        stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n")


class DriveLog:
    """Short trials flush after release. Long feedback runs spool off the control thread."""

    def __init__(self, clock_ms, *, hz, duration_ms, service, record, directory=None, forward_axis=False):
        self.now = clock_ms
        self._lock = Lock()
        self._rows = []
        self._writer = self._write_error = None
        self._events = 0
        self.frames = self.active = self.decisions = self.dropped = 0
        self.gaits = Counter()
        self.path_cm = self.max_speed = 0.
        self.first = self.last = None
        self.id = uuid4().hex
        self.path = None
        self.header = dict(kind="header", schema=SCHEMA, episode=self.id, hz=hz,
                           started_utc=datetime.now(timezone.utc).isoformat(), duration_ms=duration_ms,
                           service=service, clock="monotonic_ms", units="cm", sprint_mode="hold_left_shift",
                           gait_control="character_walk_mode", look_response=look_profile(hz))
        if forward_axis:
            self.header.update(gait_control=AXIS_PROFILE, sprint_mode="full_axis_action")
        if service.get("control_transport") == "desktop_v1":
            self.header.update(gait_control="desktop_axis" if forward_axis else "desktop_gait_toggle",
                               sprint_mode="desktop_shift", look_response=dict(
                                   profile="desktop_look.v1", calls=1, gain=1., scale=1., measured=False))
        if service.get("control_transport") == "public_host_v1":
            self.header.update(gait_control="public_forward_axis",
                               sprint_mode="host_continuous_forward"
                               if service.get("move_mode") == "continuous_forward" else "public_shift_edge")
            if service.get("look_mode") == "rate":
                self.header["look_response"] = dict(profile="public_look_rate.v1", yaw_dps=YAW_DPS,
                                                    pitch_dps=PITCH_DPS, measured=False)
            else:
                self.header["look_response"] = dict(profile="public_look.v2", max_calls=2 if hz == 20 else 1,
                                                    gain=look_profile(hz)["gain"], measured=False)
        if record:
            root = Path(directory or "logs/silver_city/drive")
            root.mkdir(exist_ok=True, parents=True)
            self.path = (root / f"{self.id}.jsonl").resolve()
            self._partial = self.path.with_suffix(".partial")
            with self._partial.open("x", encoding="utf8") as f:
                f.write(json.dumps(self.header, allow_nan=False) + "\n")
            if duration_ms > 60000:
                self._done = Event()
                self._writer = Thread(target=self._spool, name="SilverDriveLog", daemon=False)
                self._writer.start()

    def _spool(self):
        try:
            with self._partial.open("a", encoding="utf8") as stream:
                while not self._done.wait(1):
                    with self._lock:
                        batch, self._rows = self._rows, []
                    _write_rows(stream, batch)
                    stream.flush()
        except (OSError, TypeError, ValueError) as exc:
            self._write_error = exc

    def _add(self, row):
        if self.path:
            with self._lock:
                self._rows.append(row)

    @property
    def event_count(self):
        with self._lock:
            return self._events

    def event(self, name, value, started, result, *, decision):
        # posted = window accepted a message. Only a game observation can prove its effect.
        with self._lock:
            self._events += 1
            if self.path:
                self._rows.append(dict(kind="input", event_id=self._events, decision=decision,
                                       operation=name, value=value, sent_ms=round(started, 3),
                                       end_ms=round(self.now(), 3), result=result))

    def frame(self, phase, state, held, prior_events):
        if self._write_error or self._writer and len(self._rows) > 8192:
            raise TargetRuntimeError("drive_record_failed", "Recording stalled or failed.") from self._write_error
        self.frames += 1
        self.active += phase == "active"
        self.gaits[(state.get("support") or {}).get("gait") or "unknown"] += 1
        sample = state["sample"]
        if state["pose"] and state["quality"] != "invalid" and not sample.get("duplicate"):
            xyz = state["pose"]["feet_xyz_cm"]
            if self.first is None:
                self.first = state["pose"]
            if self.last and not sample["reset"]:
                self.path_cm += dist(self.last["feet_xyz_cm"][:2], xyz[:2])
            self.last = state["pose"]
            if state["velocity"]:
                self.max_speed = max(self.max_speed, state["velocity"]["xy_cm_s"])
        if self.path:
            with self._lock:
                changed = prior_events != self._events
                usable = (not changed and state["quality"] == "ready" and not sample.get("duplicate")
                          and not sample["reset"] and sample.get("game_time_s") is not None
                          and (state["velocity"] or {}).get("source") == "game"
                          and (state["control"] or {}).get("can_move") is True)
                self._rows.append(dict(kind="frame", phase=phase, state=state, held=held, after_event=prior_events,
                                       overlaps_input=changed, usable=usable))

    def decide(self, state, command, status="accepted", *, walk_release=False, requested_forward=None):
        self.decisions += 1
        self.dropped += status != "accepted"
        if self.path:
            self._add(dict(kind="decision", decision=self.decisions, based_on=state["sample"]["seq"],
                           ms=round(self.now(), 3), status=status, command=asdict(command),
                           **({"requested_forward": requested_forward} if requested_forward is not None else {}),
                           **({"walk_release": True} if walk_release else {})))
        return self.decisions

    def finish(self, error, **result):
        if self._writer:
            self._done.set()
            self._writer.join()
        result = dict(result, episode=self.id, frames=self.frames, active_frames=self.active,
                      input_events=self.event_count, decisions=self.decisions, discarded=self.dropped,
                      gaits=dict(self.gaits), path_xy_cm=round(self.path_cm, 3),
                      peak_speed_cm_s=round(self.max_speed, 3), before=self.first, after=self.last,
                      recording=str(self.path) if self.path else None)
        if self.path:
            footer = dict(kind="end", ms=round(self.now(), 3), completed=error is None,
                          error=getattr(error, "code", type(error).__name__) if error else None,
                          summary={k:v for k,v in result.items() if k != "recording"})
            try:
                if self._write_error:
                    raise self._write_error
                with self._partial.open("a", encoding="utf8") as f:
                    _write_rows(f, self._rows)
                    _write_rows(f, (footer,))
                self._partial.rename(self.path)
            except (OSError, ValueError, TypeError) as exc:
                if error is not None:
                    error.add_note(f"Incomplete episode: {self._partial} ({exc})")
                    self.path = self._partial
                else:
                    raise TargetRuntimeError("drive_record_failed", "Could not finish the episode.",
                                             {"partial": str(self._partial)}) from exc
        if error is not None:
            if self.path and isinstance(error, TargetRuntimeError):
                error.detail = {**(error.detail or {}), "recording": str(self.path)}
            return
        return result
