"""Write paired, post-update PC observations from an existing authorized data source.

This module has no dependency on the simulator or the game. Times are in seconds.
Never calculate a command from the pose that it produced.
"""

from __future__ import annotations

import csv
import math
from pathlib import Path

FIELDS = (
    "source",
    "build",
    "character",
    "view",
    "frame",
    "time",
    "x",
    "y",
    "z",
    "character_yaw",
    "camera_yaw",
    "camera_pitch",
    "control_yaw",
    "control_pitch",
    "vx",
    "vy",
    "feet_z",
    "yaw_idle",
    "forward",
    "right",
    "gait",
    "camera_dx",
    "camera_dy",
    "look_activity",
    "mouse_dx",
    "mouse_dy",
    "focused",
    "fov",
    "zoom",
    "w",
    "a",
    "s",
    "d",
    "shift",
    "ctrl",
)
REQUIRED = ("x", "y", "z", "character_yaw", "camera_yaw", "camera_pitch")
BUTTONS = ("w", "a", "s", "d", "shift", "ctrl")
COMMANDS = ("forward", "right", "gait", "camera_dx", "camera_dy", "look_activity")


class PCRecorder:
    """Append one row per completed update. No client hooks, input or sampling timer."""

    def __init__(self, path, *, build, character, view="explore", source="pc"):
        if source not in ("pc", "simulation", "fixture"):
            raise ValueError("source must be pc, simulation or fixture")
        if not str(build or "").strip() or not str(character or "").strip() or not view:
            raise ValueError("build and character are required")
        self.meta = dict(source=source, build=str(build), character=str(character), view=view)
        self.path = Path(path)
        self.start = None
        self.previous = None
        self._file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._file = self.path.open("x", newline="", encoding="utf-8-sig")
        self._writer = csv.DictWriter(self._file, fieldnames=FIELDS)
        self._writer.writeheader()
        return self

    def record(self, frame, time_s, *, pose, action=None, keys=None, **extra):
        """pose is either a flat set of fields or nested location and rotation dictionaries."""
        if self._file is None:
            raise RuntimeError("Use a with block")
        if type(frame) is not int or frame < 0 or not math.isfinite(time_s):
            raise ValueError("invalid frame or timestamp")
        if self.previous is not None and (self.previous[0] >= frame or self.previous[1] >= time_s):
            raise ValueError("capture needs increasing frame and time")
        if any(
            k not in FIELDS or k in self.meta or k in ("frame", "time", *REQUIRED, *COMMANDS)
            for k in extra
        ):
            raise ValueError("unexpected auxiliary field")
        record = dict(self.meta)
        if "character_location" in pose:
            xyz = pose["character_location"]
            camera = pose["camera_rotation"]

            def component(vector, k, i):
                if isinstance(vector, dict):
                    return vector[k] if k in vector else vector[k.title()]
                return vector[i]

            record.update({k: component(xyz, k, i) for i, k in enumerate("xyz")})
            record.update(
                character_yaw=component(pose["character_rotation"], "yaw", 1),
                camera_yaw=component(camera, "yaw", 1),
                camera_pitch=component(camera, "pitch", 0),
            )
            if "control_rotation" in pose:
                record.update(
                    control_yaw=component(pose["control_rotation"], "yaw", 1),
                    control_pitch=component(pose["control_rotation"], "pitch", 0),
                )
            if "feet_location" in pose:
                record["feet_z"] = component(pose["feet_location"], "z", 2)
        else:
            record.update({k: pose[k] for k in REQUIRED})
        for k in (
            "vx",
            "vy",
            "feet_z",
            "camera_yaw",
            "camera_pitch",
            "control_yaw",
            "control_pitch",
            "yaw_idle",
            "fov",
            "zoom",
        ):
            if k in pose:
                record[k] = pose[k]
        if action is not None:
            record.update({k: action[k] for k in COMMANDS})
            if record["gait"] not in ("Walk", "Run", "Sprint"):
                raise ValueError("gait must be Walk, Run or Sprint")
            if max(abs(record["forward"]), abs(record["right"])) > 1 or record["look_activity"] < 0:
                raise ValueError("invalid normalized command")
        if keys is not None:
            if isinstance(keys, str):
                keys = keys.replace("+", " ").split()
            keyset = {k.lower() for k in keys}
            if not keyset.issubset(BUTTONS):
                raise ValueError("only locomotion keys can be recorded")
            record.update({k: int(k in keyset) for k in BUTTONS})
        record.update(extra)
        if any(record[k] is None for k in REQUIRED):
            raise ValueError("missing pose field")
        if (record.get("vx") is None) != (record.get("vy") is None):
            raise ValueError("vx and vy require both components")
        for key in ("focused", *BUTTONS):
            if key in record:
                if record[key] not in (0, 1):
                    raise ValueError(f"invalid flag {key}")
                record[key] = int(record[key])
        for k, v in record.items():
            if k not in (*self.meta, "gait") and v is not None and not math.isfinite(float(v)):
                raise ValueError(f"nonfinite value for {k}")
        if self.start is None:
            self.start = time_s
        record.update(frame=frame, time=time_s - self.start)
        self._writer.writerow(record)
        self.previous = (frame, time_s)
        if frame % 120 == 0:
            self._file.flush()

    def __exit__(self, *args):
        if self._file is not None:
            self._file.close()
            self._file = None
