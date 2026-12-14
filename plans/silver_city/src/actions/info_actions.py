"""Aura 动作入口：读取角色坐标、角色朝向与镜头姿态。

AURA_INFO_BACKEND=hook|mock（默认 hook）
AURA_INFO_PID、AURA_INFO_TIMEOUT_MS 可选。
Hook 模式读取已提前注入的 aura_tab_bridge；不会在游戏运行后期再注入 DLL。
"""
from __future__ import annotations

import os

from packages.aura_core.api import action_info

from ..services.info_controller import MockInfoController, SilverInfoService
from ..services.info_hook_backend import DEFAULT_TIMEOUT_MS, HookInfoController


def build_info_service() -> SilverInfoService:
    backend = os.environ.get("AURA_INFO_BACKEND", "hook").strip().lower()
    if backend == "mock":
        return SilverInfoService(MockInfoController())
    pid_text = os.environ.get("AURA_INFO_PID", "").strip()
    try:
        timeout_ms = int(os.environ.get("AURA_INFO_TIMEOUT_MS", str(DEFAULT_TIMEOUT_MS)))
    except ValueError:
        timeout_ms = DEFAULT_TIMEOUT_MS
    if not (100 <= timeout_ms <= 30000):
        timeout_ms = DEFAULT_TIMEOUT_MS
    controller = HookInfoController(
        pid=int(pid_text) if pid_text.isdigit() else None,
        timeout_ms=timeout_ms,
    )
    return SilverInfoService(controller)


@action_info(name="silver_info_status", public=False, read_only=True, timeout=10,
             description="查询白银之城当前客户端的连接状态、Lua Hook 状态和支持的信息字段。")
def silver_info_status():
    return build_info_service().status()


@action_info(name="silver_info_pose", public=False, read_only=True, timeout=15,
             description="按需读取角色位置、脚底位置、角色旋转与方向、镜头位置与旋转；fields 省略时返回全部字段。")
def silver_info_pose(fields=None):
    return build_info_service().pose(fields)
