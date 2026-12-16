"""Evaluate independent CSV segments and summarize capture quality without filtering failures."""

from __future__ import annotations

import csv
import hashlib
import json
from pathlib import Path

from .evaluate import evaluate
from .profile import PCReference

COLUMNS = (
    "file",
    "role",
    "source",
    "paired_pc_candidate",
    "flags",
    "duration_s",
    "frame_gaps",
    "p95_dt_ms",
    "w_1s_cm",
    "w_2s_cm",
    "release_extra_cm",
    "predicted_1s_cm",
    "predicted_2s_cm",
    "predicted_release_extra_cm",
    "p95_position_cm",
    "p95_camera_yaw_deg",
    "no_look_first_0_1deg_s",
    "error",
)


def batch(folder, output, *, reference=None):
    ref = reference or PCReference()
    folder = Path(folder)
    output = Path(output)
    if not folder.is_dir():
        raise ValueError("找不到采集目录")
    if folder.resolve() == output.resolve():
        raise ValueError("报告目录需要与输入目录分开")
    output.mkdir(exist_ok=True, parents=True)
    rows = []
    for path in sorted(folder.glob("*.csv")):
        item = {"file": path.name, "paired_pc_candidate": False}
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()[:12]
            r = evaluate(path, output / (path.stem + "-" + digest), reference=ref)

            def w_only(seg):
                return seg if seg and seg["forward"] == 1 and seg["right"] == 0 else {}

            seg = w_only(r.get("raw_keyboard_segment") or r.get("observed_input_segment"))
            prediction = w_only(r.get("predicted_input_segment"))
            scores = r.get("open_loop", {})
            item.update(
                role=ref.catalog.names[r["role"]],
                source=r["source"],
                paired_pc_candidate=r["paired_pc_candidate"],
                flags=" | ".join(r["flags"]),
                duration_s=r["duration_s"],
                frame_gaps=r["frame_gaps"],
                p95_dt_ms=r["dt_ms"]["p95"],
                w_1s_cm=seg.get("displacement_1s_cm"),
                w_2s_cm=seg.get("displacement_2s_cm"),
                release_extra_cm=seg.get("release_extra_cm"),
                predicted_1s_cm=prediction.get("displacement_1s_cm"),
                predicted_2s_cm=prediction.get("displacement_2s_cm"),
                predicted_release_extra_cm=prediction.get("release_extra_cm"),
                p95_position_cm=scores.get("position_cm", {}).get("p95"),
                p95_camera_yaw_deg=scores.get("camera_yaw_deg", {}).get("p95"),
                no_look_first_0_1deg_s=(r.get("no_look_camera_yaw") or {}).get("first_0_1deg_s"),
            )
        except (ValueError, OSError, csv.Error, OverflowError) as e:
            item["error"] = str(e)
        rows.append(item)
    with (output / "summary.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        for item in rows:
            # Do not let a CSV filename or invalid user input become a spreadsheet formula.
            writer.writerow(
                {
                    k: "'" + v
                    if isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@"))
                    else v
                    for k, v in item.items()
                }
            )
    status = dict(
        files=len(rows),
        invalid_files=sum("error" in row for row in rows),
        paired_pc_candidates=sum(row["paired_pc_candidate"] for row in rows),
        source_version=ref.data["source_version"],
    )
    status["status"] = "review_required" if status["paired_pc_candidates"] else "no_paired_pc_data"
    (output / "status.json").write_text(json.dumps(status, indent=2), encoding="utf8")
    return status
