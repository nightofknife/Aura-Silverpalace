"""Only consume PC data here. Inferred movement equations still come from the V0.1 kernel."""

import json
import math
from dataclasses import replace
from pathlib import Path

from ..motion import GAITS, Catalog, MotionEnv, Settings, get_catalog
from ..motion.catalog import DEFAULT_DATA

DEFAULT_PC = DEFAULT_DATA.parents[1] / "pc-evidence" / "pc-motion-evidence.json"
VIEW_NAMES = {
    "explore": "普通探索",
    "speed": "速度混合端点",
    "indoor": "室内",
    "mid": "中景",
    "close": "近景",
    "observe": "观察",
    "strafe": "侧身状态",
    "strafe2": "侧身状态 2",
}


class PCReference:
    def __init__(self, path: Path = DEFAULT_PC, *, catalog: Catalog | None = None):
        self.path = Path(path)
        self.data = json.loads(self.path.read_text(encoding="utf8"))
        self.catalog = catalog or get_catalog()
        if self.data["platform"] != "WindowsClient" or self.data["schema"] != 1:
            raise ValueError("需要 WindowsClient 原始配置的校验文件")
        expected = self.catalog.source.parents[1].name
        if expected.startswith("pc-") and expected != self.data["source_version"]:
            raise ValueError("PC 配置版本不匹配")
        self.roles = {int(k): role for k, role in self.data["roles"].items()}
        if set(self.roles) != set(self.catalog.names):
            raise ValueError("PC 资料和仿真角色表不同步")
        if self.data.get("kernel_fingerprint") != self.catalog.fingerprint:
            raise ValueError("PC 数据指纹与基础配置不一致")
        for pid, r in self.roles.items():
            if (
                r["name"] != self.catalog.names[pid]
                or not r["views"]["explore"]["bIsDefaultRunning"]
            ):
                raise ValueError(f"请重新核对角色配置 {pid}")
            cfg = self.catalog.config(pid)
            for gait, mode in zip(GAITS, cfg.modes, strict=True):
                params = r["modes"][gait]
                checks = {
                    "MaxSpeed": "speed",
                    "MaxAcceleration": "acceleration",
                    "Friction": "friction",
                    "BrakingDeceleration": "deceleration",
                    "RotationYawRate": "yaw_rate",
                }
                for raw, field in checks.items():
                    if params[raw] != getattr(mode, field):
                        raise ValueError(f"{pid} {gait} {raw} 与当前仿真数据不同")
            for view in VIEW_NAMES:
                cam = self.camera(pid, view)
                lo, hi = cam["PitchLimit"]
                if not -90 <= lo < hi <= 90 or not all(
                    math.isfinite(cam[f]) and cam[f] >= 0
                    for f in ("RotLagSpeed", "RotLagSpeedMobile")
                ):
                    raise ValueError(f"{pid} {view} 镜头参数不合法")

    def camera(self, character, view="explore"):
        views = self.roles[self.catalog.resolve(character)]["views"]
        if view not in VIEW_NAMES:
            raise ValueError(f"未知 PC 镜头状态 {view}")
        if view in ("mid", "close"):
            return views["explore"]["zoom"][view.capitalize() + "Camera"]
        if view == "observe":
            return views["explore"]["observe"]["ObserveCamera"]
        return views[view]["camera"]

    def settings(self, character, view="explore", **overrides):
        """Apply only observed static clamps. Other hypotheses remain explicit."""
        lo, hi = self.camera(character, view)["PitchLimit"]
        return replace(Settings(pitch_min=lo, pitch_max=hi), **overrides)

    def env(self, character="Munin", *, view="explore", hz=60, **overrides):
        return MotionEnv(
            character,
            hz=hz,
            catalog=self.catalog,
            settings=self.settings(character, view, **overrides),
        )

    def speeds(self, character, view="explore"):
        cam = self.camera(character, view)
        if not cam["bEnableRotLag"]:
            return 0.0, 0.0
        return cam["RotLagSpeed"], cam["RotLagSpeedMobile"] if cam[
            "bOverrideRotLagSpeedMobile"
        ] else cam["RotLagSpeed"]

    def viewer_options(self, view="explore"):
        """Do not assume identical camera limits between characters or view states."""
        return {
            "version": self.data["source_version"],
            "view": view,
            "names": VIEW_NAMES,
            "limits": {
                str(pid): {key: self.camera(pid, key)["PitchLimit"] for key in VIEW_NAMES}
                for pid in self.roles
            },
            "sensitivity": self.data["common_camera"],
            "lags": {
                str(pid): {key: self.speeds(pid, key) for key in VIEW_NAMES} for pid in self.roles
            },
        }
