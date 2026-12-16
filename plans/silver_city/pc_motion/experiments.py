"""Generate PC-only parameter tables and clearly labeled numerical sensitivity tests."""

import csv
import json
import math
from pathlib import Path

from ..motion import GAITS, MotionEnv
from ..motion.dashboard import export_html
from .capture import FIELDS
from .evaluate import lag_update, wrap
from .profile import VIEW_NAMES, PCReference
from .velocity import (
    clip_table,
    read_curves,
    render_curves,
    timing_table,
    transition_table,
)


def write_csv(path, rows):
    if not rows:
        raise ValueError("no report rows")
    with Path(path).open("w", encoding="utf-8-sig", newline="") as stream:
        w = csv.DictWriter(stream, fieldnames=rows[0].keys())
        w.writeheader()
        w.writerows(rows)


def tables(ref):
    cameras, profiles = [], []
    for pid, role in ref.roles.items():
        blend = role["views"]["speed"]
        points = ref.data["curves"][blend["SpeedModifyBlendRatio"]]
        for view, label in VIEW_NAMES.items():
            cam = ref.camera(pid, view)
            pc, mob = ref.speeds(pid, view)
            cameras.append(
                dict(
                    id=pid,
                    name=role["name"],
                    view=view,
                    description=label,
                    min_pitch=cam["PitchLimit"][0],
                    max_pitch=cam["PitchLimit"][1],
                    fov=cam["DefaultFOV"],
                    spring_length=cam["SpringLength"],
                    lag_enabled=cam["bEnableRotLag"],
                    rot_lag_default=pc,
                    mobile_override=cam["bOverrideRotLagSpeedMobile"],
                    rot_lag_mobile=mob,
                    actor_z=cam["ActorOffset"][2],
                    socket_y=cam["SocketOffset"][1],
                    socket_z=cam["SocketOffset"][2],
                    split_xy=cam["bSplitXY"],
                    horizontal_lag_enabled=cam["bEnableHorizontalLag"],
                    vertical_lag_enabled=cam["bEnableVerticalLag"],
                    horizontal_lag=cam["HorizontalLagSpeed"],
                    vertical_lag=cam["VerticalLagSpeed"],
                    explore_speed_curve_points=json.dumps(
                        [[key["time"], key["value"]] for key in points], separators=(",", ":")
                    ),
                    explore_speed_accel_interp=blend["SpeedAccInterpSpeed"],
                    explore_speed_decel_interp=blend["SpeedDccInterpSpeed"],
                    speed_curve=role["views"]["speed"]["SpeedModifyBlendRatio"].split("/")[-1],
                )
            )
        for gait in GAITS:
            p = role["modes"][gait]
            profiles.append(
                dict(
                    id=pid,
                    name=role["name"],
                    gait=gait,
                    speed_cm_s=p["MaxSpeed"],
                    acceleration_cm_s2=p["MaxAcceleration"],
                    deceleration_cm_s2=p["BrakingDeceleration"],
                    friction=p["Friction"],
                    max_step_cm=p["MaxStepHeight"],
                    walkable_angle=p["WalkableFloorAngle"],
                    yaw_rate=p["RotationYawRate"],
                    static_rotation=p["bStaticRotRate"],
                    turn_curve=(p["RotYawRateCurve"] or "").split("/")[-1],
                    gravity_scale=p["GravityScale"],
                    dedicated_capsule_override=bool(role["explicit_capsule_fields"]),
                )
            )
    return cameras, profiles


def sensitivity(ref):
    """Compare hypothetical output filters, with identical commanded rotation.

    Only the timestamps/rotation schedule are generated here. These values do not
    determine which filter is present in the PC client.
    """
    dt_cap = ref.data["common_camera"]["LagSubSteppingSize"]
    pc, mobile = ref.speeds("Munin")
    result = []
    for hz in [30, 60, 120]:
        for method in ["per_frame", "substep_ramp", "exponential"]:
            a = b = 0.0
            for i in range(hz):
                before = 90 * i / hz
                after = 90 * (i + 1) / hz
                a = lag_update(a, before, after, 1 / hz, pc, algorithm=method, substep=dt_cap)
                b = lag_update(b, before, after, 1 / hz, mobile, algorithm=method, substep=dt_cap)
            result.append(
                dict(
                    hz=hz,
                    filter=method,
                    pc_coefficient=pc,
                    mobile_coefficient=mobile,
                    commanded_yaw=90,
                    candidate_pc=a,
                    candidate_mobile=b,
                    absolute_difference_deg=abs(wrap(a - b)),
                )
            )
    return result


def validate(ref):
    cases = []
    for pid in ref.roles:
        for view in VIEW_NAMES:
            e = ref.env(pid, view=view)
            c = ref.camera(pid, view)
            high = e.move_camera(pitch=100, duration=0.3).camera_pitch
            low = e.move_camera(pitch=-200, duration=0.5).camera_pitch
            if [low, high] != c["PitchLimit"]:
                raise AssertionError((pid, view))
        for hz in (30, 60, 120):
            pc = ref.env(pid, hz=hz)
            legacy = MotionEnv(pid, catalog=ref.catalog, hz=hz)
            a = pc.press("W", 1)
            b = pc.press("W", 1)
            d = legacy.press("W", 2)
            if bytes(b) != bytes(d):
                raise AssertionError("Flat ground compatibility changed")
            stop = pc.wait(0.5)
            pc.reset()
            side = pc.press("D", 12, record=True)
            first = next(s.time for s in side if s.yaw_step)
            cases.append(
                dict(
                    id=pid,
                    name=pc.character,
                    physics_hz=hz,
                    predicted_w_1s_cm=a.x,
                    predicted_w_2s_cm=b.x,
                    predicted_release_cm=stop.x - b.x,
                    predicted_d_first_turn_s=first,
                    predicted_d_x_12s_cm=side[-1].x,
                    predicted_d_y_12s_cm=side[-1].y,
                )
            )
    return cases


def frame_pacing(ref):
    """Same frame count and real duration. Change only the order of adjacent step lengths."""
    pairs = {
        "even": (1 / 60, 1 / 60),
        "short-long": (1 / 120, 1 / 40),
        "long-short": (1 / 40, 1 / 120),
    }
    rows = []
    for pid in ref.roles:
        for key, pair in pairs.items():
            env = ref.env(pid)
            for i in range(150):
                s = env.step_dt(pair[i % 2], forward=float(i < 120))
                if i == 59:
                    x1 = s.x
                if i == 119:
                    x2 = s.x
            if abs(s.time - 2.5) > 1e-8:
                raise AssertionError("elapsed time mismatch")
            after = s.x - x2
            env.reset()
            first = None
            for i in range(720):
                s = env.step_dt(pair[i % 2], right=1.0)
                if first is None and s.yaw_step:
                    first = s.time
            if first is None or abs(s.time - 12) > 1e-8:
                raise AssertionError("invalid side test")
            if key == "even":
                base_x = x1
                base_extra = after
                end = (s.x, s.y)
            rows.append(
                dict(
                    source="simulation",
                    id=pid,
                    name=env.character,
                    pattern=key,
                    average_updates_per_s=60,
                    dt1_ms=pair[0] * 1000,
                    dt2_ms=pair[1] * 1000,
                    predicted_w_1s_cm=x1,
                    predicted_w_2s_cm=x2,
                    predicted_release_cm=after,
                    delta_1s_vs_even_cm=x1 - base_x,
                    delta_release_vs_even_cm=after - base_extra,
                    predicted_d_first_yaw_step_s=first,
                    d_12s_separation_vs_even_cm=math.dist((s.x, s.y), end),
                )
            )
    return rows


def generate(out, reference=None):
    ref = reference or PCReference()
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    with (out / "columns.csv").open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerow(FIELDS)
    cam, movement = tables(ref)
    curves = read_curves(ref)
    clips = clip_table(ref, curves)
    render_curves(ref, curves, out / "pc-curves.html")
    schedule = timing_table(ref)
    edges = transition_table(ref)
    write_csv(out / "pc-schedules.csv", schedule)
    write_csv(out / "pc-velocity-clips.csv", clips)
    write_csv(out / "pc-transitions.csv", edges)
    write_csv(out / "pc-camera.csv", cam)
    write_csv(out / "simulated-frame-pacing.csv", frame_pacing(ref))
    write_csv(out / "pc-locomotion.csv", movement)
    write_csv(out / "sensitivity-only.csv", sensitivity(ref))
    write_csv(out / "simulated-baseline.csv", validate(ref))
    diagnostics = {
        "version": ref.data["source_version"],
        "validation": ref.data["validation"],
        "role_count": len(ref.roles),
        "clip_count": len(clips),
        "posture_curves_applied": False,
        "camera_checks": len(cam),
        "kernel_fingerprint": ref.catalog.fingerprint,
        "config_source": "WindowsClient",
        "dynamics_status": "candidate_model",
        "validated_against_measured_pc_frames": False,
        "pc_rotation_lag_applied": False,
        "input_features": ref.data["input"]["features"],
        "camera_globals": ref.data["common_camera"],
        "views_Munin": {
            k: {
                p: ref.camera("Munin", k)[p]
                for p in [
                    "PitchLimit",
                    "DefaultFOV",
                    "RotLagSpeed",
                    "RotLagSpeedMobile",
                    "bOverrideRotLagSpeedMobile",
                ]
            }
            for k in VIEW_NAMES
        },
    }
    (out / "pc-checks.json").write_text(
        json.dumps(diagnostics, indent=2, ensure_ascii=False), encoding="utf8"
    )
    export_html(out / "index.html", ref.catalog, pc_reference=ref)
    return diagnostics
