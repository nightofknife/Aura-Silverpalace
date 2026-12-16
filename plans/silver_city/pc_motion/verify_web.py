"""Headless offline checks for the chart, input replay, limits and camera observations."""

import argparse
import csv
import json
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

from plans.silver_city.motion._native import ROOT
from plans.silver_city.motion.verify_web import parity, test_dashboard
from plans.silver_city.pc_motion.capture import PCRecorder
from plans.silver_city.pc_motion.evaluate import evaluate
from plans.silver_city.pc_motion.profile import VIEW_NAMES, PCReference
from plans.silver_city.pc_motion.velocity import read_curves


def main():
    ref = PCReference()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT / "dist/silver_city/pc-validation")
    parser.add_argument("--channel", default="chrome")
    args = parser.parse_args()
    root = args.root.resolve()
    with sync_playwright() as p, tempfile.TemporaryDirectory() as tmp:
        browser = p.chromium.launch(channel=args.channel or None, headless=True)
        page = browser.new_page(viewport=dict(width=1400, height=900))
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "request",
            lambda req: (
                errors.append(req.url) if not req.url.startswith(("file:", "blob:")) else None
            ),
        )
        page.goto((root / "pc-curves.html").as_uri())
        page.locator("#grid tr").first.wait_for()
        assert page.locator("#grid tr").count() == 21
        with page.expect_download() as grab:
            page.click("#export")
        dest = Path(tmp) / "raw.csv"
        grab.value.save_as(dest)
        expected = read_curves(ref)
        with dest.open(encoding="utf-8-sig") as f:
            raw = list(csv.DictReader(f))
        for name in ("Munin", "Susan"):
            curve = ref.roles[ref.catalog.resolve(name)]["velocity"]["phases"]["Start"]["RunStart"][
                "TranslationCurve"
            ]
            assert [
                [float(r["time_s"]), float(r["raw_value"])] for r in raw if r["character"] == name
            ] == expected[curve]["y"]
        count = page.evaluate("""()=>{
     let n=0;
     for (const role of roles){
      get('primary').value=role.id;
      for(const [clip,item] of Object.entries(role.clips)){
       get('clip').value=clip;
       refresh();
       for (const ch of Object.keys(item.channels)){
        get('channel').value=ch;
        refresh();
        if (axis!==ch||selected[0]!==role||!series[0]?.length||!Number.isFinite(mt)||get('read').textContent.includes("NaN"))throw Error("curve display mismatch");
        n++;
       }
      }
     }
     return n;
     }""")
        assert count == 21 * 20 * 3 + 21 * 12
        page.set_viewport_size(dict(width=390, height=850))
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        print("raw CSV verified, chart series", count)
        page.set_viewport_size(dict(width=1300, height=900))
        page.goto((root / "index.html").as_uri())
        page.locator(".runner").first.wait_for()
        page.select_option("#case", "pitch-limit")
        for view in VIEW_NAMES:
            page.click("#settings")
            page.select_option("#pcCam", view)
            page.click("#confirm")
            limits = page.evaluate(
                "()=>{const s=selected().list.map(x=>x[I.camera_pitch]);return [Math.min(...s),Math.max(...s)]}"
            )
            assert limits == ref.camera("Munin", view)["PitchLimit"], (view, limits)
        with page.expect_download() as grab:
            page.click("#download")
        dest = Path(tmp) / "export.csv"
        grab.value.save_as(dest)
        result = evaluate(dest, Path(tmp) / "report")
        assert (
            result["source"] == "simulation"
            and "not_declared_pc" in result["flags"]
            and not result["paired_pc_candidate"]
        ), result["flags"]
        assert result["open_loop"]["camera_pitch_deg"]["max"] < 0.0001
        page.click("#manual")
        page.keyboard.press("ControlLeft")
        page.keyboard.down("w")
        page.wait_for_function(
            "selected().list.at(-1)[I.gait]===0 && selected().list.at(-1)[I.speed]>50", timeout=3000
        )
        page.keyboard.press("ControlLeft")
        page.wait_for_function("selected().list.at(-1)[I.gait]===1", timeout=3000)
        page.keyboard.up("w")
        page.keyboard.press("Escape")
        print(
            "8 clamps, replay, manual Ctrl, pitch error",
            result["open_loop"]["camera_pitch_deg"]["max"],
        )
        path = Path(tmp) / "fixture.csv"
        env = ref.env("Munin")
        with PCRecorder(path, build="1.0.0.28", character="Munin", source="fixture") as rec:
            rec.record(10, 8.0, pose=env.state.as_dict(), focused=True)
            for i in range(1, 181):
                u = dict(
                    gait="Run",
                    forward=int(i <= 120),
                    right=0,
                    camera_dx=0,
                    camera_dy=0,
                    look_activity=0.0,
                )
                s = env.step_dt(1 / 60, **u)
                rec.record(
                    10 + i,
                    8.0 + i / 60,
                    pose=s.as_dict(),
                    action=u,
                    keys="W" if i <= 120 else "",
                    focused=True,
                )
        scores = evaluate(path, Path(tmp) / "test-scores", reference=ref)
        assert (
            "not_declared_pc" in scores["flags"]
            and scores["open_loop"]["position_cm"]["max"] < 1e-5
        )
        assert scores["raw_keyboard_segment"]["hold_seconds"] == 2
        page.set_input_files("#csv", path)
        page.wait_for_function("overlay!==null")
        page.locator("#refInfo").get_by_text("按输入重放").click()
        page.wait_for_function("cursor===total && timeline[0].initial !== undefined", timeout=4000)
        assert (
            page.evaluate("Math.abs(selected().list.at(-1)[I.x]-overlay.points.at(-1).x)") < 0.0001
        )
        assert page.evaluate("opt.view") == "explore"
        print("initial row without a command and fixture replay verified")
        assert not errors, errors
        test_dashboard(page, root / "index.html")
        page.set_viewport_size(dict(width=1440, height=900))
        summary = parity(page)
        summary.update(
            raw_channel_views=count,
            raw_export_test=["Munin", "Susan"],
            camera_limit_views=list(VIEW_NAMES),
            fixture_replay=True,
            validated_against_measured_pc_frames=False,
        )
        (root / "verification.json").write_text(json.dumps(summary, indent=2), encoding="utf8")
        browser.close()


if __name__ == "__main__":
    main()
