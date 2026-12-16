"""Read only the local Windows exports. Never uses the Android library or a live client."""

import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import re
import struct
import sys
from pathlib import Path, PurePosixPath

import read_tagged_properties as tags

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "data" / "extracted" / "pc-1.0.0.28"
os.environ.setdefault("GRAYBOX_ASSET_ROOT", str(DEFAULT_ROOT / "motion"))
from scan_navigation_objects import load_exports, name_batch

ENTRY_POINTS = {
    "EP_EXPLORE_VELOCITY_STATE": "explore",
    "EP_EXPLORE_SPEED_MODIFY": "speed",
    "EP_EXPLORE_INDOOR": "indoor",
    "EP_EXPLORE_STRAFE_VELOCITY_STATE": "strafe",
    "EP_EXPLORE_STRAFE_VELOCITY_2_STATE": "strafe2",
    "EP_EXPLORE_LOOK_INPUT": "look",
    "EP_EXPLORE_STRAFE_LOOK_INPUT": "strafe_look",
}
NORMAL = ("Walk", "Run", "Sprint")


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def tagged(data, names, pos=0):
    fields, end = tags.tagged(data, names, pos)
    if end != len(data):
        raise ValueError("tag length mismatch")
    return fields


def nested(prop, names):
    if prop.kind != "StructProperty":
        raise ValueError(prop.name)
    if prop.nodes[1] == "InstancedStruct":
        # An instanced struct has a signed type reference followed by its byte count.
        ref, size = struct.unpack_from("<ii", prop.data)
        if not ref or size + 8 != len(prop.data):
            raise ValueError("invalid instanced struct length")
        return tagged(prop.data, names, 8)
    return tagged(prop.data, names)


def instance(data, ns, pos):
    ref, n = struct.unpack_from("<ii", data, pos)
    pos += 8
    if not ref or n < 8 or pos + n > len(data):
        raise ValueError(f"invalid instance size {ref} / {n}")
    return tagged(data[pos : pos + n], ns), pos + n


def named_map(prop, names):
    removed, n = struct.unpack_from("<ii", prop.data)
    if removed or not 0 <= n < 10000:
        raise ValueError(prop.name)
    pos = 8
    result = {}
    for _ in range(n):
        key = tags.fname(prop.data, pos, names).split("::")[-1]
        if key in result:
            raise ValueError(f"duplicate {key}")
        result[key], pos = tags.tagged(prop.data, names, pos + 8)
    if pos != len(prop.data):
        raise ValueError(f"map size mismatch: {prop.name}")
    return result


def flat(fields, names):
    out = {}
    for key, prop in fields.items():
        if prop.kind in ("ObjectProperty", "SoftObjectProperty"):
            continue
        val = tags.basic(prop, names)
        if val is not None:
            out[key] = val
    return out


class Asset:
    def __init__(self, path):
        self.path = path
        self.raw = path.read_bytes()
        self.names, self.exports = load_exports(self.raw)
        self.fields = next(self.decode(e) for e in self.exports if e["name"] == path.stem)
        h = struct.unpack_from("<13I", self.raw)
        imports = (
            name_batch(self.raw, h[12], h[1])[0]
            if h[12] < h[1] and self.raw[h[12] : h[12] + 4] != bytes(4)
            else []
        )
        self.script_ids = {
            -i - 1: u
            for i, (u,) in enumerate(struct.iter_unpack("<Q", self.raw[h[7] : h[8]]))
            if u >> 62 == 1
        }
        self.refs = {
            -i - 1: imports[(u >> 32) & 0x3FFFFFFF]
            for i, (u,) in enumerate(struct.iter_unpack("<Q", self.raw[h[7] : h[8]]))
            if u >> 62 == 2
        }

    def decode(self, obj):
        pos = obj["offset"]
        return tags.from_object(self.raw[pos : pos + obj["size"]], self.names)[0]

    def link(self, prop):
        ref = tags.basic(prop, self.names)
        return self.refs[ref] if ref else None

    def points(self):
        raw = nested(self.fields["FloatCurve"], self.names)["Keys"].data
        if len(raw) != 4 + struct.unpack_from("<i", raw)[0] * 27:
            raise ValueError("curve length mismatch")
        return [
            dict(
                zip(
                    (
                        "interp_mode",
                        "tangent_mode",
                        "tangent_weight_mode",
                        "time",
                        "value",
                        "arrive_tangent",
                        "arrive_weight",
                        "leave_tangent",
                        "leave_weight",
                    ),
                    v,
                    strict=True,
                )
            )
            for v in struct.iter_unpack("<BBBffffff", raw[4:])
        ]


class Evidence:
    def __init__(self, version_root):
        self.path = version_root
        self.motion = version_root / "motion"
        self.aux = version_root / "pc-evidence"
        self.source_index = {}
        self.sources = {}
        self.cache = {}
        self.curves = {}
        self.modes_checked = 0
        self.fields_checked = 0
        self.machines = {}
        self.script_names = {}
        self.velocity_vectors = {}
        with (self.motion / "asset-index.csv").open(encoding="utf-8-sig") as stream:
            for row in csv.DictReader(stream):
                if row["state"] == "verified":
                    self.source_index[row["asset"]] = (
                        self.motion / row["asset"],
                        row["archive"],
                        int(row["bytes"]),
                    )
        for label in ("input", "posture", "velocity"):
            base = self.aux / "velocity" if label == "velocity" else self.aux
            for row in read(self.aux / (label + "-index.json")):
                self.source_index[row["path"]] = (
                    base / Path(row["path"]).name,
                    row["source"],
                    row["bytes"],
                )

    def load(self, ref):
        if not ref.startswith("/Game/") or ".." in PurePosixPath(ref).parts:
            raise ValueError(ref)
        if ref not in self.cache:
            rel = "SilverPalace/Content/" + ref[6:] + ".uasset"
            path, archive, size = self.source_index[rel]
            asset = Asset(path)
            if len(asset.raw) != size:
                raise ValueError(f"size changed for {path.name}")
            self.sources[ref] = {
                "package": archive,
                "bytes": size,
                "sha256": hashlib.sha256(asset.raw).hexdigest(),
            }
            self.cache[ref] = asset
        return self.cache[ref]

    def curve(self, ref):
        if ref:
            self.curves[ref] = self.load(ref).points()
        return ref

    def camera_state(self, field, ns):
        obj = nested(field, ns)
        result = flat(obj, ns)
        for name in ("LagX", "LagY", "LagZ"):
            if name in obj:
                result[name] = flat(nested(obj[name], ns), ns)
        return result

    def camera(self, ref):
        ep = self.load(ref)
        ns = ep.names
        result = {}
        for item in tags.struct_array(ep.fields["EPConfigs"], ns):
            ep_id = tags.basic(nested(item["EPID"], ns)["ID"], ns)
            if ep_id not in ENTRY_POINTS:
                continue
            name = ENTRY_POINTS[ep_id]
            q = nested(item["EPConfig_V2"], ns)
            info = {"entry": ep_id, **flat(q, ns)}
            if "DefaultCamera" in q:
                info["camera"] = self.camera_state(q["DefaultCamera"], ns)
            if "ZoomCfg" in q:
                zoom = nested(q["ZoomCfg"], ns)
                info["zoom"] = flat(zoom, ns)
                for k in ("MidCamera", "CloseCamera"):
                    if k in zoom:
                        info["zoom"][k] = self.camera_state(zoom[k], ns)
                if "ZoomCurve" in zoom:
                    info["zoom"]["ZoomCurve"] = self.curve(ep.link(zoom["ZoomCurve"]))
            if "ObserveCfg" in q:
                ob = nested(q["ObserveCfg"], ns)
                info["observe"] = flat(ob, ns)
                info["observe"]["ObserveCamera"] = self.camera_state(ob["ObserveCamera"], ns)
            for field in (
                "SpeedModifyBlendRatio",
                "YawRotSensitivityCurve",
                "PitchRotSensitivityCurve",
            ):
                if field in q:
                    info[field] = self.curve(ep.link(q[field]))
            result[name] = info
        if "explore" not in result or "speed" not in result:
            raise ValueError(f"unresolved camera for {ref}")
        return result

    def motion_params(self, profile):
        ref = profile["components"]["CommonMove"]
        asset = self.load(ref)
        ns = asset.names
        data = nested(asset.fields["CommonMoveConfigData"], ns)
        modes = named_map(data["NormalMoveParamMap"], ns)
        parsed = {}
        for gait in NORMAL:
            fields = flat(modes[gait], ns)
            fields["RotYawRateCurve"] = self.curve(asset.link(modes[gait]["RotYawRateCurve"]))
            prior = profile["move"]["NormalMoveParamMap"][gait]
            for key, value in fields.items():
                if key not in prior or prior[key] != value:
                    raise ValueError(f"{profile['id']} / {gait} / {key} differs")
                self.fields_checked += 1
            self.modes_checked += 1
            parsed[gait] = fields
        avatar = self.load(profile["components"]["PawnAvatar"])
        mesh = nested(avatar.fields["CharacterDefaultMeshConfig"], avatar.names)
        return dict(
            modes=parsed,
            async_trace_interval=flat(data, ns).get("AsyncTraceInterval"),
            explicit_capsule_fields=sorted(
                (set(data) | set(mesh))
                & {"DefaultCapsuleSize", "CharacterCapsuleRadius", "CharacterCapsuleHalfHeight"}
            ),
            platform_names=sorted(
                [
                    v
                    for v in ns
                    if any(
                        s in v.lower()
                        for s in ("mobile", "android", "tickinterval", "framerate", "substep")
                    )
                ]
            ),
        )

    def inputs(self):
        root = "/Game/LogicRes/"
        cfg = self.load(root + "Configs/DataAsset/DA_PlayerInputInterpretationConfig")
        defs = named_map(cfg.fields["FeatureDefinitions"], cfg.names)
        controls = {}
        for name in ("PlayerSprint", "PlayerWalk"):
            props = defs[name]
            controls[name] = {
                "key": tags.basic(props["ExplicitInputKey"], cfg.names),
                **flat(nested(props["InputModeConfig"], cfg.names), cfg.names),
                **flat(nested(props["InterpretationConfig"], cfg.names), cfg.names),
            }
        imc = self.load(root + "Input/IMC_BaseMove")
        mapping = []
        triggers = {}
        for row in tags.struct_array(imc.fields["Mappings"], imc.names):
            ref = imc.link(row["Action"])
            if not ref or ref.split("/")[-1] not in (
                "IA_LeftStickAxis",
                "IA_RightStickAxis",
                "IA_LeftCtrl",
                "IA_LeftShift",
                "IA_W",
                "IA_A",
                "IA_S",
                "IA_D",
            ):
                continue
            key = flat(nested(row["Key"], imc.names), imc.names)["KeyName"]
            if key == "None":
                continue
            act = self.load(ref)
            triggers[ref] = [
                dict(type=o["name"], **flat(act.decode(o), act.names))
                for o in act.exports
                if "Trigger" in o["name"]
            ]
            modifier_bytes = row["Modifiers"].data
            (length,) = struct.unpack_from("<i", modifier_bytes)
            if len(modifier_bytes) != 4 + length * 4:
                raise ValueError("bad modifier count")
            modifiers = []
            for (idx,) in struct.iter_unpack("<i", modifier_bytes[4:]):
                if not 1 <= idx <= len(imc.exports):
                    raise ValueError("modifier export index")
                o = imc.exports[idx - 1]
                modifiers.append(dict(type=o["name"], **flat(imc.decode(o), imc.names)))
            mapping.append(dict(key=key, action=ref, modifiers=modifiers))
        return dict(features=controls, bindings=mapping, triggers=triggers)

    def assist(self, ref):
        obj = self.load(ref)
        ns = obj.names
        records = {}
        for e in tags.struct_array(obj.fields["CameraViewAutoResetParametersConfig"], ns):
            arr = e["CameraViewStateEnum"].data
            (n,) = struct.unpack_from("<I", arr)
            if len(arr) != 4 + n * 8:
                raise ValueError("view-state array")
            states = [tags.fname(arr, 4 + 8 * i, ns).split("::")[-1] for i in range(n)]
            if not set(states).intersection(("Locomotion", "Sprint")):
                continue
            props = nested(e["ParametersCollection"], ns)
            r = flat(props, ns)
            for k in ("PitchParameterCollection", "YawParameterCollection"):
                d = nested(props[k], ns)
                r[k] = flat(d, ns)
                for field, v in d.items():
                    if v.kind == "ObjectProperty":
                        r[k][field] = self.curve(obj.link(v))
            for key in states:
                records[key] = r
        original = read(self.motion / "parsed/camera-assist.json")[ref]
        for k in ("Locomotion", "Sprint"):
            old = next(
                row["ParametersCollection"]
                for row in original
                if any(s.endswith("::" + k) for s in row["CameraViewStateEnum"])
            )
            if records[k] != old:
                raise ValueError("different assist settings for " + k)
        return records

    def machine(self, ref):
        if ref in self.machines:
            return
        a = self.load(ref)
        ns = a.names
        script_table = self.path / "pc-evidence" / "script-objects.txt"
        if not script_table.is_file():
            script_table = DEFAULT_ROOT.parents[4] / "work/motion28/script-objects.txt"
        if not self.script_names:
            self.script_names = {
                int(i): name
                for name, i in re.findall(
                    r"(?m)^([^\r\n]+):\s+global_index:\s+Some\((\d+)\)",
                    script_table.read_text(encoding="utf-8-sig"),
                )
            }

        def class_name(prop):
            return self.script_names[a.script_ids[tags.basic(prop, ns)]]

        def state(prop):
            return tags.basic(nested(prop, ns)["ID"], ns)

        def literal(prop):
            return tags.fname(prop.data, 0, ns).split("::")[-1]

        nodes = {}
        for node in tags.struct_array(a.fields["PostureNodes"], ns):
            name = state(node["StateID"])
            nodes[name] = {
                "class": class_name(node["PostureStateType"]),
                "loop": tags.basic(node["bLoop"], ns),
                "motion": state(node["MotionID"]),
            }
        raw = a.fields["PostureBlendFlowsConfig"].data
        deleted, count = struct.unpack_from("<ii", raw)
        if deleted or not 0 < count <= len(nodes):
            raise ValueError("unexpected posture state count")
        pos = 8
        flows = []
        for _ in range(count):
            key, pos = tags.tagged(raw, ns, pos)
            value, pos = tags.tagged(raw, ns, pos)
            origin = tags.basic(key["ID"], ns)
            blob = value["FlowTransitions"].data
            q = 4
            for _ in range(struct.unpack_from("<I", blob)[0]):
                fields, q = instance(blob, ns, q)
                dest = state(fields["BlendTo"])
                if origin not in nodes or dest not in nodes:
                    raise ValueError("unknown posture node")
                conditions = [
                    {"operator": literal(p["eOPT"]), "type": class_name(p["FlowConditionType"])}
                    for p in tags.struct_array(fields["FlowConditionWrapperAry"], ns)
                ]
                flows.append(
                    dict(
                        origin=origin,
                        destination=dest,
                        priority=literal(fields["Priority"]),
                        blend_time=tags.basic(fields["BlendTime"], ns),
                        conditions=conditions,
                    )
                )
            if q != len(blob):
                raise ValueError("flow size mismatch")
        if pos != len(raw):
            raise ValueError("posture map length mismatch")
        self.machines[ref] = dict(nodes=nodes, transitions=flows)

    def velocity_curve(self, ref):
        if ref is None or ref in self.velocity_vectors:
            return ref
        a = self.load(ref)
        result = {}
        for key, r in a.fields.items():
            axis = {"FloatCurves": "x", "FloatCurves[1]": "y", "FloatCurves[2]": "z"}[key]
            obj = nested(r, a.names)
            if set(obj) != {"Keys"}:
                raise ValueError("unexpected vector attributes")
            raw = obj["Keys"].data
            (n,) = struct.unpack_from("<i", raw)
            if n < 1 or len(raw) != 4 + n * 27:
                raise ValueError("bad vector length")
            pairs = []
            for im, tm, tw, t, v, *_ in struct.iter_unpack("<BBBffffff", raw[4:]):
                if (im, tm, tw) != (0, 0, 0) or not math.isfinite(v) or not math.isfinite(t):
                    raise ValueError("only linear finite vectors are supported")
                if pairs and t <= pairs[-1][0]:
                    raise ValueError("unordered time keys")
                pairs.append([t, v])
            result[axis] = pairs
        if set(result) != ({"x", "y", "z"} if ref.endswith("_Vec") else {"z"}):
            raise ValueError("unexpected velocity channels")
        self.velocity_vectors[ref] = result
        return ref

    def posture(self, profile):
        pda = self.load(profile["instance"])
        components = pda.fields["InstanceComponentData"].data
        (n,) = struct.unpack_from("<I", components)
        if len(components) != 4 + 20 * n:
            raise ValueError("PDA reference size")
        links = [tags.fname(components, i, pda.names) for i in range(4, len(components), 20)]
        for f in ("CommonMove", "CameraProxy", "InputHub", "PawnAvatar"):
            if profile["components"][f] not in links:
                raise ValueError("PDA mismatch " + f)
        (posture,) = [ref for ref in links if ref.split("/")[-1].startswith("CDA_PostureCtrl_")]
        ctrl = self.load(posture)
        motions_ref = ctrl.link(ctrl.fields["MotionDataAsset"])
        machines = ctrl.fields["PSMDataAssets"].data
        if len(machines) != 4 + struct.unpack_from("<i", machines)[0] * 4:
            raise ValueError("PSM array size")
        (psm,) = [
            ctrl.refs[i]
            for (i,) in struct.iter_unpack("<i", machines[4:])
            if i and ctrl.refs[i].split("/")[-1].startswith("DA_PSM_N_Velocity_")
        ]
        self.machine(psm)
        a = self.load(motions_ref)
        ns = a.names
        raw = a.fields["CharacterMotionConfigs"].data
        removed, count = struct.unpack_from("<ii", raw)
        if removed or not 0 < count < 500:
            raise ValueError("unexpected motion count")
        pos = 8
        modes = {}
        for _ in range(count):
            field, pos = tags.tagged(raw, ns, pos)
            mid = tags.basic(field["ID"], ns)
            fields, pos = instance(raw, ns, pos)
            if not mid.startswith("MT_N_Velocity"):
                continue
            phase = mid.removeprefix("MT_N_Velocity")
            if self.machines[psm]["nodes"]["PS." + phase]["motion"] != mid:
                raise ValueError("state / motion mismatch")
            # In the PC profiles the outer map key is populated and the inner ID is None.
            if tags.basic(nested(fields["MotionID"], ns)["ID"], ns) not in ("None", mid):
                raise ValueError("mismatched motion identifier")
            out = flat(fields, ns)
            for name, prop in fields.items():
                if name.startswith("SpecialGaitPendingDurations_"):
                    out[name] = [flat(x, ns) for x in tags.struct_array(prop, ns)]
                if prop.kind != "StructProperty" or name == "MotionID":
                    continue
                props = nested(prop, ns)
                block = flat(props, ns)
                if "OverrideMotionSchedule" in props:
                    block["schedule"] = flat(nested(props["OverrideMotionSchedule"], ns), ns)
                if "AuthoredSyncMarkers" in props:
                    block["markers"] = [
                        flat(x, ns) for x in tags.struct_array(props["AuthoredSyncMarkers"], ns)
                    ]
                for k in ("TranslationCurve", "RotationCurve"):
                    if k in props:
                        block[k] = self.velocity_curve(a.link(props[k]))
                out[name] = block
            modes[phase] = out
        if pos != len(raw) or set(modes) != {"Start", "Moving", "Pivot", "Stop"}:
            raise ValueError("incomplete ordinary velocity motions")
        return dict(control=posture, machine=psm, source=motions_ref, phases=modes)

    def collect(self):
        global_cam = self.load("/Game/LogicRes/Configs/DataAsset/DA_CameraSystemConfig")
        cam = flat(global_cam.fields, global_cam.names)
        decoded = {}
        assists = {}
        original = read(self.motion / "parsed/characters.json")
        for profile in original:
            if not profile["camera_assist"]:
                continue
            comp = profile["components"]
            proxy = self.load(comp["CameraProxy"])
            entry = proxy.link(proxy.fields["CameraEntryPointData"])
            hub = self.load(comp["InputHub"])
            if "/Game/LogicRes/Input/IMC_BaseMove" not in hub.refs.values():
                raise ValueError("Input context differs")
            assist = profile["camera_assist"][0]
            if assist not in hub.refs.values():
                raise ValueError("Assist source missing")
            if assist not in assists:
                assists[assist] = self.assist(assist)
            a = dict(
                id=profile["id"],
                name=profile["internal_name"],
                camera_entry=entry,
                input=comp["InputHub"],
                assist=assist,
                movement=comp["CommonMove"],
                avatar=comp["PawnAvatar"],
                **self.motion_params(profile),
                views=self.camera(entry),
                velocity=self.posture(profile),
            )
            decoded[str(a["id"])] = a
        if len(decoded) != 21:
            raise ValueError(f"expected 21 regular profiles, got {len(decoded)}")
        old_curves = read(self.motion / "parsed/curves.json")
        checks = 0
        for k, v in self.curves.items():
            if k in old_curves:
                if v != old_curves[k]["keys"]:
                    raise ValueError(k)
                checks += 1
        return dict(
            schema=1,
            source_version=self.path.name,
            platform="WindowsClient",
            common_camera=cam,
            input=self.inputs(),
            roles=decoded,
            assist=assists,
            curves=self.curves,
            velocity_machines=self.machines,
            game_settings=read(self.aux / "pc-settings.json"),
            sources=self.sources,
            validation={
                "profiles": len(decoded),
                "state_rows": self.modes_checked,
                "param_fields": self.fields_checked,
                "matched_assist_profiles": len(assists),
                "matched_curves": checks,
                "assets": len(self.sources),
                "velocity_machines": len(self.machines),
                "velocity_transitions": sum(len(m["transitions"]) for m in self.machines.values()),
                "velocity_vectors": len(self.velocity_vectors),
                "velocity_keys": sum(
                    len(c) for v in self.velocity_vectors.values() for c in v.values()
                ),
            },
        )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--version-root", type=Path, default=DEFAULT_ROOT)
    p.add_argument("--out", type=Path)
    args = p.parse_args()
    src = Evidence(args.version_root)
    bundle = src.collect()
    sys.path.insert(0, str(DEFAULT_ROOT.parents[4]))
    from plans.silver_city.motion.catalog import Catalog

    bundle["kernel_fingerprint"] = Catalog(src.motion / "parsed").fingerprint
    out = args.out or src.aux
    out.mkdir(exist_ok=True, parents=True)
    (out / "pc-velocity-curves.json.gz").write_bytes(
        gzip.compress(
            json.dumps(src.velocity_vectors, separators=(",", ":"), allow_nan=False).encode(),
            mtime=0,
        )
    )
    bundle["vector_sha256"] = hashlib.sha256(
        (out / "pc-velocity-curves.json.gz").read_bytes()
    ).hexdigest()
    (out / "pc-motion-evidence.json").write_text(
        json.dumps(bundle, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf8"
    )
    print(bundle["validation"])
    print("views", list(next(iter(bundle["roles"].values()))["views"]))
    print(
        "capsule override",
        sum(bool(k["explicit_capsule_fields"]) for k in bundle["roles"].values()),
    )


if __name__ == "__main__":
    main()
