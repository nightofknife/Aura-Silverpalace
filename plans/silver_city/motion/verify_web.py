"""Optional end-to-end smoke test for the standalone HTML and WebAssembly runtime."""

import argparse
import json
import math
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

from ._native import ROOT
from .engine import MotionEnv
from .trajectory import SCENARIOS, compare, read_csv, timeline


def test_dashboard(page, path):
    problems = []
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.on(
        "request",
        lambda r: problems.append(r.url) if not r.url.startswith(("file:", "blob:")) else None,
    )
    page.goto(path.resolve().as_uri())
    page.locator(".runner").first.wait_for(timeout=5000)
    assert page.locator(".runner").count() == 4
    page.click("#play")
    page.wait_for_function("cursor > 412")
    page.click("#play")
    page.click("#rewind")
    page.click("#next")
    assert page.evaluate("cursor") == 1
    page.keyboard.press("ArrowLeft")
    assert page.evaluate("cursor") == 0
    page.click("#tilt")
    page.click("#plus")
    page.click("#fit")
    page.click("#plan")
    page.click("#pick")
    page.locator(".choice").filter(has_text="Lisa").click()
    page.click("#confirm")
    page.locator(".runner").filter(has_text="Lisa").click()
    assert page.evaluate("focus") == 1009
    page.select_option("#case", "follow")
    page.click("#settings")
    page.uncheck("#assist")
    page.click("#confirm")
    assert page.evaluate("selected().list.at(-1)[I.camera_yaw]") == 0
    page.click("#settings")
    page.check("#assist")
    page.click("#confirm")
    page.wait_for_function("selected().list.at(-1)[I.camera_yaw] !== 0")
    with TemporaryDirectory() as tmp:
        with page.expect_download() as grab:
            page.click("#download")
        track = Path(tmp) / "test.csv"
        grab.value.save_as(track)
        data = read_csv(track)
        _, stats = compare(data, MotionEnv())
        assert stats["position_cm"]["max"] < 1.0e-4, stats
        page.set_input_files("#csv", track)
        page.wait_for_function("overlay !== null")
        page.locator("#refInfo").get_by_text("按输入重放").click()
        page.wait_for_function("cursor===total && timeline[0].initial !== undefined")
        assert page.evaluate("Math.abs(selected().list.at(-1)[I.x]-overlay.points.at(-1).x)") < 1e-5
        page.locator("#refInfo").get_by_text("×").click()
        page.click("#edit")
        page.click("#new")
        page.click("#confirm")
        page.wait_for_function("playing && timeline.length>751")
        page.click("#manual")
        page.keyboard.down("w")
        page.wait_for_function("selected().list.at(-1)[I.speed] > 150")
        box = page.locator("#map").bounding_box()
        page.mouse.move(box["x"] + 200, box["y"] + 150)
        page.mouse.down()
        page.mouse.move(box["x"] + 280, box["y"] + 140)
        page.mouse.up()
        page.wait_for_function("selected().list.at(-1)[I.camera_yaw]>1")
        page.keyboard.up("w")
        page.keyboard.press("Escape")
        assert page.evaluate("!live && runtimeMode && total>0")
        page.click("#rewind")
        page.click("#play")
        page.wait_for_function("cursor===total")
        page.select_option("#case", "straight")
        page.click("#help")
        page.click("#close")
        page.set_viewport_size(dict(width=390, height=844))
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert not problems, problems


def parity(page):
    """Compare the exact input stream used by the viewer against native Python output."""
    ids = page.evaluate("DATA.profiles.map(p=>p.id)")
    max_err = {"position_cm": 0.0, "camera_deg": 0.0, "speed_cm_s": 0.0, "body_deg": 0.0}
    count = 0
    for hz, (key, scenario) in product((30, 60, 120), SCENARIOS.items()):
        for i in range(0, len(ids), 6):
            group = ids[i : i + 6]
            frames = page.evaluate(
                """([group,key,hz])=>{
              opt.hz=hz;ids=group;focus=group[0];$('case').value=key;loadCase();
              return runs.map(r=>r.list.map(s=>[s[I.x],s[I.y],s[I.speed],s[I.character_yaw],s[I.camera_yaw],s[I.camera_pitch]]))
            }""",
                [group, key, hz],
            )
            for pid, points in zip(group, frames, strict=True):
                env = MotionEnv(pid, hz=hz)
                steps = list(timeline(env, scenario["segments"]))
                assert len(points) == len(steps)
                for (x, y, s, body, yaw, pitch), r in zip(points, steps, strict=True):
                    dx = x - r["x"]
                    dy = y - r["y"]
                    max_err["position_cm"] = max(max_err["position_cm"], math.hypot(dx, dy))
                    max_err["speed_cm_s"] = max(max_err["speed_cm_s"], abs(s - r["speed"]))
                    max_err["body_deg"] = max(
                        max_err["body_deg"], abs((body - r["character_yaw"] + 180) % 360 - 180)
                    )
                    max_err["camera_deg"] = max(
                        max_err["camera_deg"],
                        abs((yaw - r["camera_yaw"] + 180) % 360 - 180),
                        abs(pitch - r["camera_pitch"]),
                    )
                count += len(steps) - 1
    result = {
        "frame_count": count,
        "hz": [30, 60, 120],
        "native_vs_web_max_abs": max_err,
        "interactive_smoke_test": True,
    }
    print(json.dumps(result, indent=2))
    assert max(max_err.values()) < 1.0e-4, max_err
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--page", type=Path, default=ROOT / "dist/silver_city/motion-v0.1/index.html"
    )
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, channel=args.channel or None)
        page = browser.new_page(viewport=dict(width=1440, height=900))
        test_dashboard(page, args.page)
        print("Interactive checks passed")
        page.set_viewport_size(dict(width=1440, height=900))
        report = parity(page)
        if args.report:
            args.report.write_text(json.dumps(report, indent=2), encoding="utf8")
        browser.close()
