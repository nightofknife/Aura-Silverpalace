"""Build the offline motion lab with a versioned SP_OW_Main Detour mesh."""

import argparse
import base64
import ctypes as ct
import hashlib
import gzip
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from ..motion._native import Action, BUILD, Config, GAITS, State
from .posture import default_table
from . import look

PLAN = Path(__file__).resolve().parents[1]
DEFAULT_NAV = PLAN / "data/extracted/pc-1.0.0.28/navigation"
DEFAULT_OUT = PLAN.parents[1] / "dist/silver_city/motion28-research/world.html"


def payload(nav):
    table = default_table()
    ref = table.reference
    index = json.loads((nav / "navigation-index.json").read_text(encoding="utf-8"))
    if (
        index["map_id"] != "SP_OW_Main"
        or "pc-" + index["map_version"] != ref.data["source_version"]
    ):
        raise ValueError("Version or map mismatch")
    check = hashlib.sha256(index["map_version"].encode())
    for name in ("walk-main.detour", "navigation-anchors.json"):
        check.update((nav / name).read_bytes())
    if check.hexdigest() != index["mesh_revision"]:
        raise ValueError("Navigation data fingerprint mismatch")
    examples = json.loads(
        (nav / "navigation-examples.json").read_text(encoding="utf-8")
    )
    presets = {
        name: val["request"] for name, val in examples.items() if "request" in val
    }
    presets["plaza"] = dict(
        feet_cm=[174231, 36341, 32125], goal_cm=[174960, 36381, 32125]
    )
    profiles = []
    for pid, name in ref.catalog.names.items():
        cfg = ref.catalog.config(pid, ref.settings(pid))
        profiles.append(
            dict(
                id=pid,
                name=name,
                cfg=list(memoryview(cfg).cast("B").cast("d")),
                phases=ref.roles[pid]["velocity"]["phases"],
                pitchBounds=[cfg.pitch_min, cfg.pitch_max],
                modes=[m.speed for m in cfg.modes],
                accel=[m.acceleration for m in cfg.modes],
            )
        )
    camera = look.CommandEnv().profile
    return dict(
        look=dict(
            hz=camera.control_hz,
            gain=camera.gain,
            profile=look.PROFILE,
            v1Gain=look.look_profile(camera.control_hz, look.LEGACY_PROFILE)["gain"],
            v1Profile=look.LEGACY_PROFILE,
            v1Version=look.LEGACY_MODEL_VERSION,
            delay=camera.delay_s,
            rate=camera.lag_rate_s,
            legacyDelay=look.CommandEnv.from_header({}).profile.delay_s,
            yaw=look.YAW_DEGREES,
            pitch=look.PITCH_DEGREES,
            grid=look.GRID,
            version=look.MODEL_VERSION,
        ),
        map=index,
        presets=presets,
        profiles=profiles,
        curves=table.curves,
        gaits=GAITS,
        states=[k for k, _ in State._fields_],
        actions=[k for k, _ in Action._fields_],
        configSize=ct.sizeof(Config),
        kernel=ref.catalog.fingerprint,
        vectors=table.vector_id,
        wasm=base64.b64encode((BUILD / "flat_motion.wasm").read_bytes()).decode(
            "ascii"
        ),
    )


def check_vectors(data, folder):
    from .posture import PostureEnv
    from .command import CommandEnv
    from .cadence import CommandEnv as CadenceEnv

    from .continuity import CommandEnv as ContinuityEnv

    from .markers import CommandEnv as MarkerEnv

    vectors = []
    sequences = [
        [
            (40, 1, 0, 1, 0),
            (39, -1, 0, 1, 0),
            (120, 0, 0, 1, 0),
            (40, 0, -1, 0, 0),
            (170, 0, 0, 0, 0),
        ],
        [
            (100, 0, 1, 1, 0),
            (60, 1, 0, 1, 0),
            (35, -1, 0, 1, 0),
            (15, 1, 0, 2, 0.1),
            (180, 0, 0, 2, 0),
        ],
        [
            (47, -0.8, -0.6, 0, 0),
            (51, 0.8, 0.6, 0, 0),
            (110, 0, 0, 0, 0),
            (180, 1, 0, 2, 0),
            (180, -1, 0, 2, 0),
            (200, 0, 0, 2, 0),
        ],
        [
            (3, 0.95, 0, 0, 0),
            (180, 0, 0, 0, 0),
            (130, 0, -1, 1, 0),
            (80, 0.707, -0.707, 1, 0),
            (70, 1, 0, 0, -0.15),
        ],
    ]
    sequences.extend(
        [
            [(9, -1, 0, 1, 0), (175, 0, 0, 1, 0), (3, -1, 0, 0, 0), (190, 0, 0, 0, 0)],
            [
                (78, 1, 0, 1, 0),
                (9, 1, 0, 0, 0),
                (63, -1, 0, 0, 0),
                (90, -1, 0, 1, 0),
                (45, -1, 0, 0, 0),
                (27, 1, 0, 0, 0),
                (155, 1, 0, 1, 0),
            ],
        ]
    )
    sequences.extend(
        [
            [(78, 1, 0, 1, 0), (43, 1, 0, 2, 0), (21, 1, 0, 1, 0), (150, 0, 0, 1, 0)],
            [(62, 1, 0, 1, 0), (54, 0, -1, 1, 0), (170, 0, 0, 1, 0)],
            [(113, -1, 0, 0, 0), (130, 0, 0, 0, 0)],
        ]
    )
    interruptions = [
        [(67, -1, 0, 1, 0), (gap, 0, 0, 1, 0), (27, -1, 0, 1, 0), (100, 0, 0, 1, 0)]
        for gap in (3, 6, 9, 12, 18, 27)
    ]
    interruptions.extend(
        [
            [
                (60, 1, 0, 1, 0),
                (21, -1, side, 1, 0),
                (54, 1, 0, 1, 0),
                (120, 0, 0, 1, 0),
            ]
            for side in (-1, 1)
        ]
    )
    interruptions.extend(
        [
            [
                (87, -1, 0, 1, 0),
                (60, -1, 0, 0, 0),
                (12, 1, 0, 0, 0),
                (150, 1, 0, 1, 0),
                (95, -1, 0, 1, 0),
                (175, 0, 0, 1, 0),
            ],
            [
                (67, -1, 0, 1, 0),
                (60, -1, 0, 0, 0),
                (12, 1, 0, 0, 0),
                (60, 1, 0, 1, 0),
                (54, -1, 0, 1, 0),
                (125, 0, 0, 1, 0),
            ],
            [
                (60, 1, 0, 1, 0),
                (18, 0, 1, 1, 0.1),
                (21, -1, 1, 1, -0.2),
                (70, 1, 0, 1, 0),
                (145, 0, 0, 1, 0),
            ],
            [(90, 1, 0, 1, 0), (10, 1, 0, 0, 0), (46, 1, 0, 1, 0), (90, 0, 0, 1, 0)],
        ]
    )
    marker_sequences = [
        [
            (run, -1, side, 1, 0),
            (walk, -1, 0, 0, 0),
            (back, 1, 0, 0, 0),
            (push, 1, 0, 1, 0),
            (54, -1, 0, 1, 0),
            (210, 0, 0, 1, 0),
        ]
        for run, walk, back, push in [(58, 55, 16, 52), (74, 47, 26, 48)]
        + [(66, n, 18, 54) for n in (21, 33, 45, 54, 69, 84)]
        for side in (0, -0.001)
    ]
    marker_sequences.extend(
        [
            [
                (k, -1, 0, 1, 0),
                (gap, 0, 0, 1, 0),
                (hold, -1, axis, 1, 0),
                (210, 0, 0, 1, 0),
            ]
            for k, gap, hold, axis in [
                (43, 30, 60, 0),
                (57, 12, 36, 1),
                (57, 12, 36, -1),
            ]
        ]
    )
    for role in data["profiles"]:
        for cls, axis in [
            (PostureEnv, False),
            (CommandEnv, False),
            (CadenceEnv, False),
            (ContinuityEnv, False),
            (MarkerEnv, False),
        ] + ([(PostureEnv, True)] if role["id"] == 1001 else []):
            extra = interruptions if cls is ContinuityEnv and role["id"] == 1001 else []
            if cls is MarkerEnv and role["id"] == 1001:
                extra = interruptions + marker_sequences
            for commands in sequences + extra:
                env = cls(role["id"], transport="axis" if axis else "keys")
                camera_idle = 8 if cls is MarkerEnv and commands is sequences[1] else 0
                env.reset(camera_idle=camera_idle)
                values = []
                for n, f, r, gait, yaw_step in commands:
                    frames = env.step(
                        f,
                        r,
                        camera_dx=n * yaw_step,
                        duration=n / 60,
                        gait=GAITS[gait],
                        record=True,
                    )
                    values.extend(
                        [s.x, s.y, s.character_yaw, s.camera_yaw, s.clip]
                        for s in frames
                    )
                vectors.append(
                    dict(
                        id=role["id"],
                        axis=axis,
                        command=cls is CommandEnv,
                        cadence=cls is CadenceEnv,
                        continuity=cls is ContinuityEnv,
                        markers=cls is MarkerEnv,
                        cameraIdle=camera_idle,
                        commands=commands,
                        values=values,
                    )
                )
    checks = []
    movements = [
        [
            (24, "run", 0, 0),
            (10, "run", 1, 0.55),
            (6, "run", -1, 0),
            (5, "walk", 0, -0.85),
            (18, "walk", -0.75, 0),
            (16, "sprint", 0.2, 0.05),
            (18, "run", 0, 0),
            (70, "stop", 0, 0),
        ],
        [
            (120, "stop", -1, 0),
            (10, "stop", 0, 0),
            (40, "stop", 0.05, 1),
            (80, "stop", 0, -1),
            (8, "stop", 1, 0.8),
            (9, "stop", 0, 0),
        ],
        [
            (1, "stop", 1, 0.5),
            (2, "stop", 0, -0.5),
            (4, "stop", 1, 0),
            (8, "stop", 0, 1),
            (12, "stop", 0, 0),
            (41, "run", -0.75, 0.25),
            (18, "run", 0.95, 0),
            (70, "stop", 0, 0),
        ],
        [(1, "stop", i / 100, -i / 100) for i in range(-100, 101)],
        [(20, "run", 0.01, -0.13), (24, "run", -0.37, 0.01), (70, "stop", 0, 0)],
    ]
    for role in data["profiles"]:
        for rate, opts in (
            ("fast", {}),
            ("v1", {"profile": look.LEGACY_PROFILE}),
            ("slow", {"gain": 1}),
        ):
            for response in ("instant", "lagged"):
                env = look.CommandEnv(role["id"], response=response, **opts)
                for commands in movements if role["id"] == 1001 else movements[:1]:
                    env.reset()
                    poses = []
                    for repeats, gait, yaw, pitch in commands:
                        for _ in range(repeats):
                            for s in env.drive(gait, yaw, pitch, record=True):
                                poses.append(
                                    [
                                        s.x,
                                        s.y,
                                        s.character_yaw,
                                        s.camera_yaw,
                                        s.camera_pitch,
                                        s.control_yaw,
                                        s.control_pitch,
                                        s.speed,
                                        s.clip,
                                    ]
                                )
                    checks.append(
                        dict(
                            id=role["id"],
                            rate=rate,
                            profile=env.rate_profile,
                            gain=env.gain,
                            version=env.version,
                            response=response,
                            commands=commands,
                            values=poses,
                        )
                    )
    (folder / "look-vectors.json").write_text(
        json.dumps(checks, allow_nan=False), encoding="utf8"
    )
    result = folder / "vectors.json"
    result.write_text(json.dumps(vectors, allow_nan=False), encoding="utf8")
    return result


def build(nav, target, check=False, *, replays=None):
    data = payload(nav)
    if replays:
        pack = json.loads(gzip.decompress(replays.read_bytes()))
        if (
            pack["map_id"] != data["map"]["map_id"]
            or pack["source_version"] != "pc-" + data["map"]["map_version"]
            or pack["vector_id"] != data["vectors"]
            or pack["model_character"] != "Munin"
        ):
            raise ValueError("Motion and map records do not match")
        data["recordings"] = pack
    target.parent.mkdir(exist_ok=True, parents=True)
    script = PLAN / "map-viewer/scripts/build-motion-world.mjs"
    with TemporaryDirectory() as tmp:
        src = Path(tmp) / "model.json"
        src.write_text(
            json.dumps(data, separators=(",", ":"), allow_nan=False), encoding="utf-8"
        )
        if check:
            report = subprocess.check_output(
                [
                    "node",
                    str(script.with_name("check-motion-world.mjs")),
                    str(src),
                    str(nav / "walk-main.detour"),
                    str(check_vectors(data, Path(tmp))),
                    str(Path(tmp) / "look-vectors.json"),
                ]
            )
            json.loads(report)
            (target.parent / "engine-parity.json").write_bytes(report)
        subprocess.run(
            ["node", str(script), str(nav.resolve()), str(src), str(target.resolve())],
            check=True,
        )
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replays",
        type=Path,
        help="Optional map-replays.json.gz from pc_motion.validation",
    )
    parser.add_argument("--nav", type=Path, default=DEFAULT_NAV)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Also compare JS and Python and test map routes",
    )
    args = parser.parse_args()
    print(build(args.nav, args.out, args.check, replays=args.replays))
