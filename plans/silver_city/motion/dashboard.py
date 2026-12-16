"""Bundle the same native model, profile data, presets and UI into one offline file."""

import base64
import ctypes as ct
import json
from pathlib import Path

from ._native import BUILD, GAITS, HERE, Action, Config, State
from .catalog import get_catalog
from .trajectory import SCENARIOS


def export_html(path, catalog=None, *, pc_reference=None):
    catalog = catalog or get_catalog()
    wasm = (BUILD / "flat_motion.wasm").read_bytes()

    def field_names(t):
        return [k for k, _ in t._fields_]

    data = {
        "wasm": base64.b64encode(wasm).decode("ascii"),
        "profiles": [],
        "fingerprint": catalog.fingerprint,
        "states": field_names(State),
        "actions": field_names(Action),
        "configSize": ct.sizeof(Config),
        "options": field_names(Config)[:6],
        "gaits": GAITS,
        "cases": list(SCENARIOS.values()),
    }
    if pc_reference is not None:
        if pc_reference.catalog.fingerprint != catalog.fingerprint:
            raise ValueError("PC 角色与基准不匹配")
        data["pc"] = pc_reference.viewer_options()
        data["cases"].append(
            {
                "id": "pitch-limit",
                "title": "PC 俯仰限位",
                "segments": [
                    ["", 0.8, "Run", 0, 70],
                    ["", 0.4, "Run", 0, 0],
                    ["", 1.5, "Run", 0, -140],
                    ["", 0.4, "Run", 0, 0],
                ],
            }
        )
    for pid, name in catalog.names.items():
        c = catalog.config(pid)
        data["profiles"].append(
            {
                "id": pid,
                "name": name,
                "capsule": catalog.capsule(pid),
                "cfg": list(memoryview(c).cast("B").cast("d")),
                "speeds": [m.speed for m in c.modes],
                "delays": [a.yaw.delay for a in c.cameras],
                "friction": [a.friction for a in c.modes],
                "braking": [a.deceleration for a in c.modes],
            }
        )
    source = HERE / "viewer"
    text = (source / "index.html").read_text(encoding="utf8")
    for token, filename in (("/*STYLES*/", "style.css"), ("/*VIEWER*/", "viewer.js")):
        text = text.replace(token, (source / filename).read_text(encoding="utf8"))
    content = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    text = text.replace("/*PAYLOAD*/", content.replace("<", "\\u003c"))
    if not all(marker in text for marker in ("const DATA", "new WebAssembly.Module", "--mint")):
        raise ValueError("离线调试器模板缺少必要的脚本或样式")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf8")
    return path
