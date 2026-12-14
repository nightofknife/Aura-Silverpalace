"""Aura 动作入口：通过环境变量选择注入 Hook 或独立模拟控制器。

AURA_TAB_BACKEND=hook|mock（默认 hook）
AURA_TAB_PID、AURA_TAB_DLL、AURA_TAB_TIMEOUT_MS 可选。
"""
from __future__ import annotations

import os
from pathlib import Path

from packages.aura_core.api import action_info

from ..services.tab_controller import MockTabController, SilverTabService
from ..services.tab_hook_backend import HookTabController


def build_tab_service() -> SilverTabService:
    backend = os.environ.get("AURA_TAB_BACKEND", "hook").strip().lower()
    if backend == "mock":
        return SilverTabService(MockTabController())
    pid = os.environ.get("AURA_TAB_PID", "").strip()
    timeout_text = os.environ.get("AURA_TAB_TIMEOUT_MS", "1500").strip()
    try:
        timeout_ms = int(timeout_text)
    except ValueError:
        timeout_ms = 1500
    controller = HookTabController(
        pid=int(pid) if pid.isdigit() else None,
        dll_path=Path(os.environ["AURA_TAB_DLL"]) if os.environ.get("AURA_TAB_DLL") else None,
        timeout_ms=timeout_ms,
        auto_inject=os.environ.get("AURA_TAB_NO_INJECT", "").strip() not in {"1", "true", "yes"},
    )
    return SilverTabService(controller)


@action_info(name="silver_tab_status", public=False, read_only=True, timeout=10,
             description="查询白银之城 PC 1.0.0.25 的页面、标签数量、选中项和 Hook 可用性。")
def silver_tab_status():
    return build_tab_service().status()


@action_info(name="silver_tab_tabs", public=False, read_only=True, timeout=10,
             description="查询当前页面的标签条目及选中、可见状态。")
def silver_tab_tabs():
    return build_tab_service().tabs()


@action_info(name="silver_tab_click_tab", public=False, read_only=False, timeout=10,
             description="校验并至多一次调用当前页面（侦探指南/通用工具栏）的 SimulateClickTab。")
def silver_tab_click_tab(index):
    return build_tab_service().click_tab(index)
