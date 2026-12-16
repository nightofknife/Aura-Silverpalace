"""Inspect the PC velocity posture graph and numerical curves. No dynamics assumed."""

from __future__ import annotations

import gzip
import hashlib
import json
import math
from bisect import bisect_left
from pathlib import Path

PHASES = ("Start", "Moving", "Pivot", "Stop")
CURVE_FILE = "pc-velocity-curves.json.gz"


def read_curves(ref):
    raw = ref.path.with_name(CURVE_FILE).read_bytes()
    if hashlib.sha256(raw).hexdigest() != ref.data["vector_sha256"]:
        raise ValueError("PC vector fingerprint mismatch")
    curves = json.loads(gzip.decompress(raw))
    keys = 0
    for name, channels in curves.items():
        expected = {"x", "y", "z"} if name.endswith("_Vec") else {"z"}
        if set(channels) != expected:
            raise ValueError(f"invalid channels for {name}")
        for pairs in channels.values():
            if not pairs:
                raise ValueError("empty curve")
            last = -math.inf
            for t, v in pairs:
                if t <= last or not math.isfinite(t) or not math.isfinite(v):
                    raise ValueError("unordered or invalid velocity keys")
                last = t
            keys += len(pairs)
    limits = ref.data["validation"]
    if (len(curves), keys) != (limits["velocity_vectors"], limits["velocity_keys"]):
        raise ValueError("PC vector count mismatch")
    return curves


def sample(pairs, t):
    """Evaluate a single linear raw channel. Outside the authored time range return None."""
    if not math.isfinite(t):
        raise ValueError("invalid time")
    if t < pairs[0][0] or t > pairs[-1][0]:
        return None
    i = bisect_left(pairs, t, key=lambda pair: pair[0])
    t1, v1 = pairs[i]
    if t1 == t:
        return v1
    t0, v0 = pairs[i - 1]
    return v0 + (v1 - v0) * (t - t0) / (t1 - t0)


def role_clips(role):
    for phase in PHASES:
        cfg = role["velocity"]["phases"][phase]
        for key, clip in cfg.items():
            if isinstance(clip, dict) and "schedule" in clip:
                yield phase, key, clip


def transition_table(ref):
    out = []
    for name, machine in ref.data["velocity_machines"].items():
        nodes = machine["nodes"]
        for edge in machine["transitions"]:
            src = edge["origin"]
            dst = edge["destination"]
            checks = [
                ("!" if c["operator"] == "eNot" else "") + c["type"] for c in edge["conditions"]
            ]
            if any(c["operator"] not in ("eAND", "eNot") for c in edge["conditions"]):
                raise ValueError("unknown flow condition")
            out.append(
                dict(
                    machine=name.rsplit("/", 1)[-1],
                    origin=src,
                    destination=dst,
                    from_motion=nodes[src]["motion"],
                    to_motion=nodes[dst]["motion"],
                    priority=edge["priority"],
                    blend_s=edge["blend_time"],
                    conditions=" & ".join(checks),
                )
            )
    return out


def timing_table(ref):
    rows = []
    for pid, role in ref.roles.items():
        phase = role["velocity"]["phases"]
        p = phase["Moving"]

        def override(kind, p=p):
            return next(
                (
                    a["Duration"]
                    for a in p["SpecialGaitPendingDurations_" + kind]
                    if a["FromGait"] == "ESPMoveState::Run" and a["ToGait"] == "ESPMoveState::Walk"
                ),
                None,
            )

        def duration(mode, key, phase=phase):
            sched = phase[mode][key]["schedule"]
            return sched["OverrideDuration"] if sched["bOverrideDuration"] else None

        rows.append(
            dict(
                id=pid,
                name=role["name"],
                max_run_cm_s=role["modes"]["Run"]["MaxSpeed"],
                run_start_schedule_s=duration("Start", "RunStart"),
                walk_start_schedule_s=duration("Start", "WalkStart"),
                run_pivot_schedule_s=duration("Pivot", "RunPivot"),
                run_stop_lu_schedule_s=duration("Stop", "RunStopLU"),
                run_stop_ru_schedule_s=duration("Stop", "RunStopRU"),
                run_sync_cycle_s=p["RunSyncMarkerConfig"]["AnimationDuration"],
                time_for_run_s=p["TimeForRun"],
                sprint_hold_need_s=p["SprintHoldNeedTime"],
                input_persist_s=p["InputPersistTime"],
                gait_pending_s=p["GaitPendingDuration"],
                keyboard_run_to_walk_override_s=override("KeyBoard"),
                gamepad_run_to_walk_override_s=override("GamePad"),
                sprint_start_min_s=p["SprintStartMinDuration"],
                forward_threshold=phase["Start"]["FwdStartThreshold"],
                backward_threshold=phase["Start"]["BwdStartThreshold"],
                min_pivot_angle=phase["Pivot"]["MinPivotAngle"],
                slope_stop_threshold=phase["Stop"]["SlopeStopThreshold"],
            )
        )
    return rows


def clip_table(ref, curves):
    out = []
    used = set()
    for pid, role in ref.roles.items():
        for phase, key, clip in role_clips(role):
            sch = clip["schedule"]

            def timing(k, sch=sch):
                return sch["Override" + k] if sch["bOverride" + k] else None

            translation = clip.get("TranslationCurve")
            rotation = clip.get("RotationCurve")
            used.update(s for s in (translation, rotation) if s)
            track = curves[translation]["y"] if translation else []
            angles = curves[rotation]["z"] if rotation else []
            out.append(
                dict(
                    id=pid,
                    name=role["name"],
                    phase=phase,
                    variant=key,
                    schedule_s=timing("Duration"),
                    transform_in_s=timing("TransformInTime"),
                    transform_out_s=timing("TransformOutTime"),
                    override_yaw_rate=clip.get("OverrideYawRate"),
                    turn_interrupt_alpha=clip.get("TurnInterruptAlpha"),
                    marker_count=len(clip.get("markers", [])),
                    translation_y_keys=len(track),
                    rotation_z_keys=len(angles),
                    translation_y_end_s=track[-1][0] if track else None,
                    rotation_z_end_s=angles[-1][0] if angles else None,
                    y_raw_start=track[0][1] if track else None,
                    y_raw_end=track[-1][1] if track else None,
                    y_raw_min=min((p[1] for p in track), default=None),
                    y_raw_max=max((p[1] for p in track), default=None),
                )
            )
    if used != set(curves):
        raise ValueError("unmatched vector references")
    return out


def render_curves(ref, curves, path):
    """Render a self-contained numeric inspector, with no external requests or assets."""
    roles = []
    for pid, r in ref.roles.items():
        clips = {}
        for phase, key, clip in role_clips(r):
            duration = clip["schedule"]
            channels = {}
            for field, prefix in [("TranslationCurve", "T"), ("RotationCurve", "R")]:
                if link := clip.get(field):
                    channels.update(
                        {prefix + k.upper(): pairs for k, pairs in curves[link].items()}
                    )
            if not channels:
                continue
            clips[key] = dict(
                phase=phase,
                channels=channels,
                schedule=duration["OverrideDuration"] if duration["bOverrideDuration"] else None,
            )
        camera = ref.camera(pid)
        roles.append(
            dict(
                id=pid,
                name=r["name"],
                speed=r["modes"]["Run"]["MaxSpeed"],
                pitch=camera["PitchLimit"],
                lag=ref.speeds(pid),
                clips=clips,
            )
        )
    data = dict(version=ref.data["source_version"], roles=roles, validation=ref.data["validation"])
    template = Path(__file__).with_name("curves.html").read_text(encoding="utf-8")
    raw = json.dumps(data, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    Path(path).write_text(
        template.replace("/*DATA*/", raw.replace("<", r"\u003c")), encoding="utf8"
    )
