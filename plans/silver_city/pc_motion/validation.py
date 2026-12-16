"""Offline, hash-checked playback of explicitly released PC audit reports.

This module never enumerates the live drive folder. The measured trace is used
for scoring and plotting only, after an initial reset. Each model retains its
own motion history until the end of the 3.5 s release forecast.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import re
from pathlib import Path
from statistics import median

from ..motion import GAITS
from . import command, cadence, continuity, markers
from .posture import rotate
from .sensitivity import release_window
from .validate_posture import ROOT, DIST, read, digest

MODELS = {
    mod.MODEL_VERSION: mod.CommandEnv for mod in (command, cadence, continuity, markers)
}
SCORING = ("final_cm", "peak_cm", "coast_history_cm", "settled_full_cm")
TEMPLATE = Path(__file__).resolve().parents[1] / "map-viewer/src/motion-accuracy.html"


def checked_bytes(path, expected):
    value = path.read_bytes()
    if digest(value) != expected:
        raise ValueError(f"Fingerprint mismatch for {path.name}")
    return value


def records(drive, entry):
    eid = entry["episode"]
    if not re.fullmatch("[a-f0-9]{32}", eid):
        raise ValueError("Invalid episode")
    rows = list(
        map(
            json.loads,
            checked_bytes(drive / f"{eid}.jsonl", entry["sha256"]).splitlines(),
        )
    )
    if rows[0]["episode"] != eid or rows[0]["hz"] != 20 or not rows[-1]["completed"]:
        raise ValueError("Incomplete or mismatched capture")
    if not all(rows[-1]["summary"][k] for k in ("stationary", "released")):
        raise ValueError("No verified settled endpoint")
    return rows


def extract(rows):
    sections = {"active": [], "coast": []}
    actions = {}
    for row in rows:
        if (
            row["kind"] == "frame"
            and row["phase"] in sections
            and not row["state"]["sample"].get("duplicate")
        ):
            sections[row["phase"]].append(row)
        elif row["kind"] == "decision" and row["status"] == "accepted":
            if row["based_on"] in actions:
                raise ValueError("Multiple accepted actions for one sample")
            actions[row["based_on"]] = row["command"]
    active = sections["active"]
    if len(active) < 2 or not active[0]["usable"] or not active[-1]["usable"]:
        raise ValueError("Invalid endpoint frames")
    return (
        active,
        sections["coast"],
        [actions[r["state"]["sample"]["seq"]] for r in active[:-1]],
    )


def seconds(frame):
    return frame["state"]["sample"]["ms"] / 1000


def xy(frame):
    return frame["state"]["pose"]["feet_xyz_cm"][:2]


def action_text(action):
    f, r = action["forward"], action["right"]
    k = ("W" if f > 0 else "S" if f < 0 else "") + (
        "D" if r > 0 else "A" if r < 0 else ""
    )
    g = "sprint" if action["sprint"] else action["gait"]
    return (
        (k or "松键")
        + " · "
        + g
        + (f" · {action['look_yaw'] * 0.75:+.2f}°" if action["look_yaw"] else "")
    )


def replay(env, active, actions, engine_times, stop, ticks=None, window=None):
    state = active[0]["state"]
    pose = state["pose"]
    first = env.reset(
        position=pose["feet_xyz_cm"],
        velocity=state["velocity"]["xyz_cm_s"][:2],
        camera_yaw=pose["yaw"],
        camera_pitch=pose["pitch"],
        character_yaw=pose["character_yaw"],
        gait=state["support"]["gait"].capitalize(),
    )
    predictions = [first]
    if ticks is not None:
        ticks.append(first)
    errors = []
    for a, b, cmd in zip(active[:-1], active[1:], actions, strict=True):
        dt = seconds(b) - seconds(a)
        if not 0 < dt <= 0.15:
            raise ValueError("Broken input cadence")
        if window is not None and b is active[-1]:
            window.update(
                {x.frames: round(x.coast_cm, 3) for x in release_window(env, cmd, dt)}
            )
        if ticks is None:
            s = env.advance(cmd, dt)
        else:
            segment = env.advance(cmd, dt, record=True)
            ticks.extend(segment)
            s = segment[-1]
        predictions.append(s)
        if b["usable"]:
            errors.append(math.dist(xy(b), s.position[:2]))
    release = predictions[-1]
    tail = [release, *env.wait(3.5, gait=GAITS[int(release.gait)], record=True)]
    if ticks is not None:
        ticks.extend(tail[1:])
    end = tail[-1].position[:2]
    predictions.extend(
        tail[min(len(tail) - 1, round(t * env.hz))] for t in engine_times
    )
    predictions.append(tail[-1])
    delta = [end[i] - release.position[i] for i in range(2)]
    real_delta = [stop[i] - xy(active[-1])[i] for i in range(2)]
    measures = dict(
        final_cm=errors[-1],
        peak_cm=max(errors),
        settled_full_cm=math.dist(end, stop),
        coast_history_cm=math.dist(delta, real_delta),
    )
    return predictions, {k: round(x, 3) for k, x in measures.items()}


def series(rows, models, expected, *, label=None):
    active, coast, actions = extract(rows)
    begin, finish = seconds(active[0]), seconds(active[-1])
    settled = rows[-1]["summary"]["after"]["feet_xyz_cm"][:2]
    samples = [
        r for r in coast if 0 < seconds(r) - finish < 3.5 and r["state"].get("pose")
    ]
    tail_times = [seconds(r) - finish for r in samples]
    outputs = []
    ticks = []
    verified = []
    window = {}
    for i, env in enumerate(models):
        trace, actual = replay(
            env,
            active,
            actions,
            tail_times,
            settled,
            ticks if i == len(models) - 1 else None,
            window if i == len(models) - 1 else None,
        )
        verified.append(actual)
        for key, value in actual.items() if expected else ():
            metrics = expected[i]
            if not math.isclose(value, metrics[key], abs_tol=0.002):
                raise ValueError(
                    f"{env.version} {metrics['case']} {key}: {value} vs {metrics[key]}"
                )
        outputs.append(trace)

    x, y = xy(active[0])
    yaw = active[0]["state"]["pose"]["yaw"]

    def relative(pos):
        return [round(v, 4) for v in rotate(pos[0] - x, pos[1] - y, -yaw)]

    points = []
    for j, frame in enumerate([*active, *samples, None]):
        position = settled if frame is None else xy(frame)
        stamp = finish - begin + 3.5 if frame is None else seconds(frame) - begin
        point = [round(stamp, 5), *relative(position)]
        for seq in outputs:
            point.extend(relative(seq[j].position))
        points.append(point)
    dynamic = outputs[-1]
    return dict(
        case=label or expected[-1]["case"],
        seconds=round(finish - begin, 3),
        release=len(active) - 1,
        points=points,
        valid=[bool(f.get("usable")) for f in active + samples] + [True],
        controls=["起点", *[action_text(a) for a in actions]],
        clips=[s.clip or s.phase for s in dynamic],
        velocities=[round(s.speed, 2) for s in dynamic],
        observed=[round(r["state"]["velocity"]["xy_cm_s"], 2) for r in active + samples]
        + [0],
        camera_drift=expected[-1].get("camera_drift") if expected else None,
        trajectory=world_trace(
            label or expected[-1]["case"], active, samples, ticks, finish - begin
        ),
        errors=verified,
        real_coast=round(math.dist(xy(active[-1]), settled), 3),
        sensitivity=window,
    )


def aggregate(runs):
    scores = {}
    for k in SCORING:
        arr = sorted(r[k] for r in runs)
        scores[k] = dict(
            median=round(median(arr), 3),
            p95=arr[math.ceil(0.95 * len(arr)) - 1],
            peak=arr[-1],
            within=sum(x <= 35 for x in arr),
        )
    return scores


def audit(path, drive, seen):
    report = read(path)
    if (
        not report.get("schema", "").startswith("silver_actor.audit.")
        or report["character_proxy"] != "Munin"
    ):
        raise ValueError("Expected a completed PC audit for the Munin proxy")
    name = report["input_index"]
    if Path(name).name != name or not name.endswith("-inputs.json"):
        raise ValueError("Expected a local input index next to the report")
    index = json.loads(checked_bytes(path.with_name(name), report["index_sha256"]))
    selected = [report]
    if report.get("baseline"):
        selected.insert(0, report["baseline"])
    predicted = []
    lookups = []
    for source in selected:
        model = MODELS[source["backend"]]()
        if (
            source["kernel"] != model.catalog.fingerprint
            or source["curve_sha256"] != model.table.vector_id
        ):
            raise ValueError("Motion source changed after the audit")
        predicted.append(model)
        lookup = {r["episode"]: r for r in source["runs"]}
        if len(lookup) != len(source["runs"]) or len(lookup) != report["counts"]:
            raise ValueError("Paired audits need one result per complete input")
        lookups.append(lookup)
    rejected = {r["episode"] for r in report["excluded"] if r.get("episode")}
    results = []
    for item in index:
        eid = item["episode"]
        if eid in seen or item["sha256"] in seen:
            raise ValueError("Audits overlap")
        seen.update([eid, item["sha256"]])
        if eid in rejected:
            if eid in lookups[-1]:
                raise ValueError("An excluded capture appeared in the scores")
            continue
        expected = [q[eid] for q in lookups]
        if expected[-1].get("sha256", item["sha256"]) != item["sha256"]:
            raise ValueError("Reported capture changed")
        results.append(series(records(drive, item), predicted, expected))
    if len(results) != report["counts"]:
        raise ValueError("Index count mismatch")
    scores = [aggregate(a["runs"]) for a in selected]
    for source, metrics in zip(selected, scores, strict=True):
        for key, v in metrics.items():
            for k in ("median", "p95", "peak"):
                if abs(v[k] - source["measures"][key][k]) > 0.002:
                    raise ValueError(f"Aggregate mismatch in {key} {k}")
    return dict(
        version=report["backend"],
        labels=[m.version.removeprefix("pc-command-") for m in predicted],
        scores=scores,
        series=results,
        count=len(results),
        attempts=len(index),
        planned=report.get("planned", len(index)),
        excluded=len(report["excluded"]),
        index_sha256=report["index_sha256"],
        report_sha256=digest(path.read_bytes()),
        inputs=report.get("calibration_count"),
    )


def development(freeze, drive):
    """Non-blind comparison using exactly the indexed calibration captures."""
    spec = read(freeze)
    for mod in (command, cadence, continuity, markers):
        checked_bytes(Path(mod.__file__), spec["sources"][mod.__name__])
    from . import posture

    checked_bytes(Path(posture.__file__), spec["sources"][posture.__name__])
    models = [continuity.CommandEnv(), markers.CommandEnv()]
    if (
        models[-1].version != spec["model"]
        or models[-1].catalog.fingerprint != spec["kernel"]
        or models[-1].table.vector_id != spec["vector"]
        or spec["character"] != "Munin"
    ):
        raise ValueError("Wrong frozen model or local motion configuration")
    seen = set()
    included = []
    skipped = []
    for entry in spec["indices"]:
        path = (ROOT / entry["path"]).resolve()
        if not path.is_relative_to(ROOT) or path.suffix != ".json":
            raise ValueError("Expected a local index under the project root")
        group = json.loads(checked_bytes(path, entry["sha256"]))
        if len(group) != entry["count"]:
            raise ValueError("Invalid group size")
        for r in group:
            eid = r["episode"]
            if eid in seen or r["sha256"] in seen:
                raise ValueError("Repeated calibration data")
            seen.update((eid, r["sha256"]))
            if not r.get("completed", True):
                skipped.append(
                    dict(
                        case=r["case"],
                        group=r["group"],
                        reason=r.get("note", "incomplete"),
                    )
                )
                continue
            rows = records(drive, r)
            tag = f"{r['group']} / {r['case']}"
            item = series(rows, models, None, label=tag)
            item["group"] = path.stem
            included.append(item)
    if (
        len(included) != spec["complete"]
        or len(included) + len(skipped) != spec["indexed"]
    ):
        raise ValueError("Calibration partition mismatch")

    def scores(items):
        return [aggregate([q["errors"][i] for q in items]) for i in range(len(models))]

    groups = {}
    for key in dict.fromkeys(q["group"] for q in included):
        subset = [q for q in included if q["group"] == key]
        groups[key] = dict(count=len(subset), scores=scores(subset))
    return dict(
        version=spec["model"],
        labels=[m.version.removeprefix("pc-command-") for m in models],
        scores=scores(included),
        series=included,
        count=len(included),
        attempts=spec["indexed"],
        planned=spec["indexed"],
        excluded=len(skipped),
        index_sha256=digest(freeze.read_bytes()),
        inputs=spec["indexed"],
        development=True,
        groups=groups,
        skipped=skipped,
    )


def world_trace(tag, active, samples, ticks, release_s):
    if any(s["state"].get("world", {}).get("map_id") != "SP_OW_Main" for s in active):
        raise ValueError("A replay references a different world")
    start = seconds(active[0])
    actual = []
    for r in active + samples:
        obs = r["state"]
        t = round(seconds(r) - start, 6)
        a, b, c = obs["pose"]["feet_xyz_cm"]
        actual.append(
            [
                t,
                round(a, 4),
                round(b, 4),
                round(c, 4),
                round(obs["velocity"]["xy_cm_s"], 3),
            ]
        )
    predicted = []
    for s in ticks:
        predicted.append(
            [
                round(s.time, 6),
                round(s.x, 4),
                round(s.y, 4),
                round(s.z, 4),
                round(s.speed, 3),
                round(s.character_yaw, 5),
                round(s.camera_yaw, 5),
                int(s.gait),
                s.phase,
                s.clip,
            ]
        )
    return dict(case=tag, release=round(release_s, 6), real=actual, sim=predicted)


def export_traces(batches, folder):
    """Pack only kinematics, without identifiers, filenames or controller logs."""
    bundle = []
    for b in batches:
        stage = "dev" if b.get("development") else "audit"
        for j, r in enumerate(b["series"]):
            item = r.pop("trajectory")
            r["trace"] = f"{stage}-{b['labels'][-1]}-{j + 1}"
            item.update(
                key=r["trace"],
                version=b["version"],
                stage=stage,
                final_cm=r["errors"][-1]["final_cm"],
                settled_cm=r["errors"][-1]["settled_full_cm"],
            )
            bundle.append(item)
    ref = markers.CommandEnv().table
    content = dict(
        map_id="SP_OW_Main",
        source_version=ref.reference.data["source_version"],
        vector_id=ref.vector_id,
        model_character="Munin",
        tracks=bundle,
    )
    raw = json.dumps(
        content, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).encode("utf8")
    (folder / "map-replays.json.gz").write_bytes(
        gzip.compress(raw, compresslevel=6, mtime=0)
    )


def write_cases(batches, folder):
    columns = [
        "partition",
        "model",
        "case",
        "release_cm",
        "peak_cm",
        "coast_delta_cm",
        "settled_cm",
        "actual_coast_cm",
        "predicted_coast_early_cm",
        "predicted_coast_cm",
        "predicted_coast_late_cm",
    ]
    with (folder / "validation-cases.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as file:
        writer = csv.writer(file)
        writer.writerow(columns)
        for b in batches:
            for row in b["series"]:
                key = row["case"]
                if key.lstrip().startswith(("=", "+", "-", "@")):
                    key = "'" + key
                writer.writerow(
                    [
                        "development" if b.get("development") else "blind",
                        b["version"],
                        key,
                        *(row["errors"][-1][k] for k in SCORING),
                        row["real_coast"],
                        *(row["sensitivity"].get(k, "") for k in (-1, 0, 1)),
                    ]
                )


def main(args=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("reports", type=Path, nargs="+")
    p.add_argument("--development", type=Path, help="0.2.3 calibration freeze manifest")
    p.add_argument("--drive", type=Path, default=ROOT / "logs/silver_city/drive")
    p.add_argument("--out", type=Path, default=DIST / "motion28-research")
    a = p.parse_args(args)
    seen = set()
    batches = [audit(path, a.drive, seen) for path in a.reports]
    if a.development:
        batches.append(development(a.development, a.drive))
    a.out.mkdir(parents=True, exist_ok=True)
    export_traces(batches, a.out)
    write_cases(batches, a.out)
    rows = [{k: v for k, v in b.items() if k != "series"} for b in batches]
    (a.out / "validation.json").write_text(
        json.dumps(rows, ensure_ascii=False, allow_nan=False, indent=2),
        encoding="utf-8",
    )
    template = TEMPLATE.read_text(encoding="utf-8-sig")
    if template.count("/*REPORT*/") != 1:
        raise ValueError("Invalid template")
    data = json.dumps(
        batches, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    (a.out / "accuracy.html").write_text(
        template.replace("/*REPORT*/", data.replace("<", r"\u003c")), encoding="utf-8"
    )
    count = sum(b["count"] for b in batches if not b.get("development"))
    print(
        f"Verified {count} complete captures from {len(a.reports)} independent audits."
    )
    if a.development:
        print(
            f"Replayed {batches[-1]['count']} development captures separately. These sets overlap."
        )


if __name__ == "__main__":
    main()
