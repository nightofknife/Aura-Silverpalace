"""Validate recorded Silver City episodes and export action-conditioned responses.

Offline only. Input events are part of the action over the interval; no future
motion, chosen route, or observed target appears in the feature vector.
"""
from __future__ import annotations

import argparse
from bisect import bisect_left
from collections import Counter
import json
from math import cos, isfinite, radians, sin
from pathlib import Path
import sys

import fastjsonschema


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.drive_look import PROFILE, recording_gain, valid_look  # noqa: E402
from plans.silver_city.src.services.forward_axis import PROFILE as AXIS_GAIT, WALK_RELEASE  # noqa: E402
from plans.silver_city.src.services.motion_state import ground_speed_profile  # noqa: E402

SCHEMA = ROOT / "docs/pre-design/movement-state.schema.json"
validate = fastjsonschema.compile(json.loads(SCHEMA.read_text("utf8")))
ALLOWED_KEYS = {"w", "a", "s", "d", "ctrl", "space", "left_shift"}
DIRECT_GAIT = "character_walk_mode"
LEGACY_GAIT = "ctrl"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def _ms(value):
    require(type(value) in (int, float) and isfinite(value) and value >= 0, "Invalid timestamp")
    return value


def _leaving_sprint(decision, frames, inputs, decisions):
    """Prove an intermediate walk request for a still-active sprint from the log."""
    if len(frames) < 2 or decision["based_on"] != frames[-1]["state"]["sample"]["seq"]:
        return False
    boundary = next((e for e in reversed(inputs) if e["operation"] != "look"), None)
    if not boundary or boundary["operation"] != "sprint_release" or boundary["value"] != "left_shift":
        return False
    release = boundary["decision"]
    end = decision["decision"]
    if not (1 <= release < end == len(decisions)):
        return False
    # Require both the posted key-up and its acknowledged release. A normal
    # walk/run mismatch without a complete release history remains invalid.
    if not any(e["operation"] == "up" and e["value"] == "left_shift" and e["decision"] == release
               for e in reversed(inputs)):
        return False
    # A keep request or a new model output can precede the sustained run.
    start = end
    while start > release:
        prev = decisions[start - 1]
        cmd = prev["command"]
        if prev["status"] != "accepted" or cmd["sprint"] or cmd["gait"] != "run" or cmd["forward"] <= 0:
            break
        start -= 1
    if start == end:
        return False
    observed = [f for f in frames if f["state"]["sample"]["seq"] >= decisions[start]["based_on"]
                and f["usable"]]
    if len(observed) != end - start + 1:
        return False
    for i, row in enumerate(observed, start):
        step = decisions[i]
        cmd = step["command"]
        if (step["based_on"] != row["state"]["sample"]["seq"] or step["status"] != "accepted"
                or cmd["sprint"] is not False or cmd["gait"] != "run" or cmd["forward"] <= 0):
            return False
    duration = observed[-1]["state"]["sample"]["ms"] - observed[0]["state"]["sample"]["ms"]
    return duration >= 234.999 and all(
        r["state"]["support"]["gait"] == "sprint"
        and r["state"]["command"]["sprint_requested"] is False
        for r in observed[-2:]
    )


def read_episode(path):
    """Reject interrupted, truncated, mixed-generation or inconsistent streams."""
    rows = [json.loads(line) for line in Path(path).read_text("utf-8-sig").splitlines()]
    require(len(rows) >= 3 and all(isinstance(r, dict) for r in rows), "Incomplete episode")
    head, end = rows[0], rows[-1]
    require(head["kind"] == "header" and head["schema"] == "silver_drive.v1"
            and head["units"] == "cm" and head["clock"] == "monotonic_ms", "Unknown recording")
    gait_control = head.get("gait_control", LEGACY_GAIT)
    require(gait_control in (DIRECT_GAIT, LEGACY_GAIT, AXIS_GAIT), "Unknown gait control")
    if gait_control == AXIS_GAIT:
        require(head.get("sprint_mode") == "full_axis_action", "Unknown forward-axis sprint mode")
    recording_gain(head)
    hundredths = head.get("look_response", {}).get("profile") == PROFILE
    require(end["kind"] == "end" and end["completed"] is True and end["error"] is None,
            "Incomplete or failed episode")
    meta = end["summary"]
    require(meta["episode"] == head["episode"] and meta["released"] is True
            and meta["stationary"] is True, "Unconfirmed end state")
    held, frames, inputs, decisions = set(), [], [], {}
    gait_requests = set()
    active_axes = {"move": False, "look": False}
    previous = None
    for r in rows[1:-1]:
        if r["kind"] == "frame":
            s = r["state"]
            validate(s)
            sample = s["sample"]
            _ms(sample["ms"])
            require(sample["source"] == "live" and sample["coordinate_frame"] == "world"
                    and sample["generation"] == head["service"]["generation"], "Invalid frame source")
            if previous:
                require(sample["seq"] == previous["seq"]+1 and sample["ms"] > previous["ms"],
                        "Missing or reordered samples")
            if not r["overlaps_input"]:
                require(r["after_event"] == len(inputs), "Frame references the wrong input boundary")
                require(set((r["held"] or {}).get("keys_since_ms", {})) == held, "Held-key mismatch")
            snapshot = r["held"] or {}
            decision = decisions.get(snapshot.get("decision"))
            if decision and decision.get("walk_release") and snapshot.get("forward") == WALK_RELEASE:
                r["walk_release"] = True
            frames.append(r)
            previous = sample
        elif r["kind"] == "decision":
            require(previous and previous["seq"] == r["based_on"] and _ms(r["ms"]) >= previous["ms"],
                    "Decision must follow its observation")
            require(r["decision"] == len(decisions)+1, "Missing or duplicate decision")
            if hundredths:
                require(all(valid_look(r["command"].get(k)) for k in ("look_yaw", "look_pitch")),
                        "Off-grid camera decision")
            if gait_control == AXIS_GAIT:
                cmd = r["command"]
                require(cmd.get("right") == 0 and cmd.get("sprint") is False
                        and cmd.get("gait") == "keep" and cmd.get("jump_id") is None
                        and type(cmd.get("forward")) in (float, int) and 0 <= cmd["forward"] <= 1,
                        "Invalid forward-axis decision")
            if "walk_release" in r:
                require(r["walk_release"] is True and gait_control == AXIS_GAIT and r["status"] == "accepted"
                        and r["command"]["forward"] == WALK_RELEASE, "Invalid walk release")
            decisions[r["decision"]] = r
        elif r["kind"] == "input":
            op, value = r["operation"], r["value"]
            d = decisions.get(r["decision"])
            require(d and d["status"] == "accepted" and d["ms"] <= _ms(r["sent_ms"]) <= _ms(r["end_ms"]),
                    "Input lacks a prior accepted decision")
            require(r["event_id"] == len(inputs)+1, "Input sequence gap")
            if gait_control == AXIS_GAIT:
                require(op in ("move", "look"), "Key or gait input in forward-axis recording")
                if op == "move":
                    require(isinstance(value, list) and len(value) == 2 and value[0] == 0
                            and value[1] in (0, d["command"]["forward"]), "Mismatched forward axis")
                    if d.get("walk_release") and value[1] == WALK_RELEASE:
                        r["walk_release"] = True
            if op in ("up", "down"):
                require(r["result"] == "posted" and value in ALLOWED_KEYS and (value in held) == (op=="up"),
                        "Unmatched or duplicate key")
                require(value != "ctrl" or gait_control == LEGACY_GAIT,
                        "Unexpected Ctrl in direct walk-mode recording")
                (held.add if op == "down" else held.remove)(value)
            else:
                require(r["result"] == "acknowledged", "Unconfirmed input")
                if op == "sprint_release":
                    require(value == "left_shift", "Invalid sprint release")
                elif op == "set_gait":
                    matches = value == d["command"]["gait"]
                    if not matches and value == "walk" and "w" in held:
                        matches = _leaving_sprint(d, frames, inputs, decisions)
                    require(gait_control == DIRECT_GAIT and value in ("walk", "run")
                            and r["decision"] not in gait_requests and "left_shift" not in held
                            and matches and d["command"]["sprint"] is False,
                            "Invalid walk-mode request")
                    gait_requests.add(r["decision"])
                else:
                    require(op in active_axes and len(value)==2 and all(
                        type(v) in (int,float) and -1 <= v <= 1 for v in value), "Invalid control axis")
                    if hundredths and op == "look":
                        require(all(valid_look(v) for v in value), "Off-grid camera input")
                    active_axes[op] = any(value)
            inputs.append(r)
        else:
            raise ValueError("Unsupported record")
    require(not held and not any(active_axes.values()), "Inputs are still held")
    require(len(frames)==meta["frames"] and len(inputs)==meta["input_events"]
            and len(decisions)==meta["decisions"], "Inconsistent record counts")
    require(frames and frames[-1]["state"]["stationary"] is True, "Missing final stop evidence")
    return head, frames, inputs


def _local(vector, yaw):
    x,y,z = vector
    return [round(x*cos(yaw)+y*sin(yaw),5), round(y*cos(yaw)-x*sin(yaw),5), round(z,5)]


def _usable(row):
    s = row["state"]
    t = s["sample"]
    return (row["usable"] is True and not row["overlaps_input"] and not t.get("duplicate")
            and not t["reset"] and s["quality"]=="ready" and s["control"]["can_move"] is True
            and s["velocity"]["source"]=="game" and t.get("game_time_s") is not None)


def _gait(s):
    # The first sprint was recorded before its cap was calibrated. Resolve
    # only from that same observation, without rewriting the original file.
    support = s["support"]
    if (s["control"].get("local_pawn") is True and s["control"].get("player_controlled") is True
            and s["world"]["map_id"] == "SP_OW_Main" and s["sample"]["center_source"] == "player"
            and support["grounded"] is True and support["mode"] == "walking"):
        return ground_speed_profile(support.get("max_walk_speed_cm_s"), support.get("max_speed_cm_s"))
    return None


def _segments(frames):
    """Never bridge a discarded frame, reset, or long sampling gap."""
    block = []
    for row in frames:
        usable = _usable(row)
        if block:
            s, t = block[-1]["state"], row["state"]
            f, g = s["sample"], t["sample"]
            if (not usable or g["ms"]-f["ms"] > 150 or f["epoch"] != g["epoch"]
                    or f["game_time_s"] >= g["game_time_s"] or s["world"]["map_id"] != t["world"]["map_id"]):
                yield block
                block = []
        if usable:
            block.append(row)
    if block:
        yield block


def _windows(frames, horizons):
    for block in _segments(frames):
        times = [r["state"]["sample"]["ms"] for r in block]
        for i, start in enumerate(block[:-1]):
            if not horizons:
                yield start, block[i+1], None
            for h in horizons:
                target = times[i]+h
                j = bisect_left(times, target, lo=i+1)
                k = min((k for k in (j-1,j) if i < k < len(block)), key=lambda k:abs(times[k]-target))
                if abs(times[k]-target) <= min(30, h/4):
                    yield start, block[k], h


def responses(episode, horizons=()):
    """Use one fixed camera frame per pair, keep signed changes and real elapsed time."""
    head, frames, inputs = episode
    look_gain = recording_gain(head)
    for a,b,h in _windows(frames, horizons):
        s,t = a["state"], b["state"]
        f,g = s["sample"], t["sample"]
        dt = g["ms"] - f["ms"]
        events = inputs[a["after_event"]:b["after_event"]]
        # Skip any interval containing a request with ambiguous ordering.
        if any(not f["ms"] <= e["sent_ms"] <= e["end_ms"] <= g["ms"] for e in events):
            continue
        yaw = radians(s["pose"]["yaw"])
        held = a["held"] or {}
        p,q = s["pose"],t["pose"]
        yield {
            "schema": "silver_response.v1", "episode": head["episode"], "seq": f["seq"],
            "gait_control": head.get("gait_control", LEGACY_GAIT),
            "look_gain": look_gain,
            "end_seq": g["seq"], "horizon_ms": h, "ms": f["ms"], "dt_ms": round(dt,3), "phase": a["phase"],
            "state": {
                "velocity_cm_s": _local(s["velocity"]["xyz_cm_s"],yaw),
                "heading_deg": round((p["character_yaw"]-p["yaw"]+180)%360-180,4),
                "yaw_rate": s["velocity"]["camera_yaw_deg_s"], "pitch": p["pitch"],
                "gait": _gait(s), "max_speed_cm_s": s["support"]["max_speed_cm_s"],
                "grounded": s["support"]["grounded"],
                "keys_ms": {k:round(f["ms"]-v,3) for k,v in held.get("keys_since_ms",{}).items()},
                "axes": [held.get(k,0.) for k in ("right","forward","look_pitch","look_yaw")],
                **({"walk_release": True} if a.get("walk_release") else {}),
            },
            "actions": [{"at_ms":round(e["sent_ms"]-f["ms"],3), "operation":e["operation"], "value":e["value"],
                         **({"walk_release": True} if e.get("walk_release") else {})}
                        for e in sorted(events, key=lambda e:e["sent_ms"])],
            "target": {
                "delta_cm": _local([y-x for x,y in zip(p["feet_xyz_cm"],q["feet_xyz_cm"])],yaw),
                "velocity_cm_s": _local(t["velocity"]["xyz_cm_s"],yaw),
                "yaw_change": round((q["yaw"]-p["yaw"]+180)%360-180,5),
                "pitch_change": round(q["pitch"]-p["pitch"],5),
                "gait": _gait(t), "grounded": t["support"]["grounded"],
                "stationary": t["stationary"],
            },
        }

def export(paths, destination=None, horizons=()):
    require(len(horizons) == len(set(horizons)) and all(h in (100, 250, 500, 1000) for h in horizons),
            "Select distinct horizons from 100, 250, 500, 1000 ms")
    seen = set()
    totals = Counter()
    reports = []
    partial = Path(str(destination)+".partial") if destination else None
    if destination and Path(destination).exists():
        raise FileExistsError(f"Output already exists: {destination}")
    out = partial.open("x", encoding="utf8") if partial else None
    try:
        for path in paths:
            episode = read_episode(path)
            head, frames, events = episode
            require(head["episode"] not in seen, "Duplicate episode")
            seen.add(head["episode"])
            pairs = 0
            for sample in responses(episode, horizons):
                if out:
                    out.write(json.dumps(sample, ensure_ascii=False, allow_nan=False, separators=(",",":"))+"\n")
                pairs += 1
            counts = dict(frames=len(frames), usable=sum(map(_usable,frames)), inputs=len(events), pairs=pairs)
            totals.update(counts)
            reports.append(dict(episode=head["episode"], gait_control=head.get("gait_control", LEGACY_GAIT),
                                look_gain=recording_gain(head), **counts))
        require(totals["pairs"] > 0, "No usable response pairs")
    except BaseException:
        if out:
            out.close()
            partial.unlink(missing_ok=True)
        raise
    if out:
        out.close()
        partial.rename(destination)
    return dict(episodes=reports, totals=dict(totals))


def main():
    cli = argparse.ArgumentParser(description="检查连续移动实机记录，可选导出运动响应训练样本。")
    cli.add_argument("episodes", nargs="+", type=Path, help="完整的 silver_drive.v1 JSONL 文件")
    cli.add_argument("--output", type=Path, help="新建 silver_response.v1 JSONL，默认只检查")
    cli.add_argument("--horizons-ms", nargs="+", type=int, default=[], choices=(100,250,500,1000),
                     help="目标时距，省略时导出相邻帧")
    args = cli.parse_args()
    try:
        print(json.dumps(export(args.episodes, args.output, args.horizons_ms), ensure_ascii=False, indent=2))
    except (OSError, KeyError, TypeError, ValueError, fastjsonschema.JsonSchemaException) as exc:
        cli.error(str(exc))


if __name__ == "__main__":
    main()
