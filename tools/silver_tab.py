#!/usr/bin/env python3
"""白银之城 PC 1.0.0.25 SimulateClickTab CLI.

命令：
  status
  tabs
  click-tab --index N
  request --json '{"command":"click-tab","index":2}'

默认后端是 native/tab_hook 的注入 Hook；--backend mock 使用独立模拟控制器。
所有命令只输出 JSON；查询命令没有接口时返回 available=false/reason。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import click

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plans.silver_city.src.services.tab_controller import (  # noqa: E402
    GUIDE_PAGE,
    MockTabController,
    SilverTabService,
    parse_json_request,
)
from plans.silver_city.src.services.tab_hook_backend import HookTabController  # noqa: E402


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _emit(payload: dict[str, Any], compact: bool) -> None:
    click.echo(json.dumps(payload, ensure_ascii=False, separators=(",", ":") if compact else None,
                          indent=None if compact else 2))


def _make_service(ctx: click.Context) -> SilverTabService:
    backend_name = ctx.obj["backend"]
    if backend_name == "mock":
        missing: set[int] = set()
        for item in ctx.obj["mock_missing"]:
            for piece in str(item).split(","):
                if piece.strip().isdigit():
                    missing.add(int(piece.strip()))
        backend = MockTabController(
            tab_count=ctx.obj["mock_count"],
            selected_index=ctx.obj["mock_selected"],
            missing_indices=missing,
            handle_events=not ctx.obj["mock_no_event"],
            click_timeout=ctx.obj["mock_timeout"],
            connected=not ctx.obj["mock_unavailable"],
            page=ctx.obj["mock_page"],
        )
    else:
        backend = HookTabController(
            pid=ctx.obj["pid"],
            dll_path=ctx.obj["dll"],
            timeout_ms=ctx.obj["timeout_ms"],
            auto_inject=not ctx.obj["no_inject"],
        )
    return SilverTabService(backend)


def _dispatch(service: SilverTabService, command: str, index: Any) -> dict[str, Any]:
    if command == "status":
        return service.status()
    if command == "tabs":
        return service.tabs()
    return service.click_tab(index)


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--backend", type=click.Choice(["hook", "mock"]),
              default=lambda: os.environ.get("AURA_TAB_BACKEND", "hook"), show_default="hook",
              help="hook=注入客户端；mock=独立模拟控制器。")
@click.option("--pid", type=int, default=lambda: int(os.environ["AURA_TAB_PID"]) if os.environ.get("AURA_TAB_PID", "").isdigit() else None,
              help="目标进程号；缺省时只匹配唯一的白银之城客户端。")
@click.option("--dll", type=click.Path(dir_okay=False, path_type=Path),
              default=lambda: Path(os.environ["AURA_TAB_DLL"]) if os.environ.get("AURA_TAB_DLL") else None,
              help="aura_tab_bridge DLL 路径。")
@click.option("--timeout-ms", type=click.IntRange(100, 30000),
              default=lambda: _env_int("AURA_TAB_TIMEOUT_MS", 1500), show_default=1500,
              help="等待游戏线程处理请求的时限；超时不重试。")
@click.option("--no-inject", is_flag=True, help="只连接已加载的 Hook，不注入。")
@click.option("--compact", is_flag=True, help="输出单行 JSON。")
@click.option("--mock-count", type=click.IntRange(1, 64), default=2, show_default=True)
@click.option("--mock-selected", type=click.IntRange(1, 64), default=1, show_default=True)
@click.option("--mock-missing", multiple=True, help="缺失条目的 1 起始序号，可重复或用逗号分隔。")
@click.option("--mock-no-event", is_flag=True, help="模拟控制器收到调用但不改变选中项。")
@click.option("--mock-timeout", is_flag=True, help="模拟控制器返回超时且不执行调用。")
@click.option("--mock-unavailable", is_flag=True, help="模拟控制器报告接口不可用。")
@click.option("--mock-page", type=click.Choice([GUIDE_PAGE, "general_toolbar", "unknown"]),
              default=GUIDE_PAGE, show_default=True)
@click.pass_context
def cli(ctx: click.Context, backend: str, pid: int | None, dll: Path | None, timeout_ms: int,
        no_inject: bool, compact: bool, mock_count: int, mock_selected: int,
        mock_missing: tuple[str, ...], mock_no_event: bool, mock_timeout: bool,
        mock_unavailable: bool, mock_page: str) -> None:
    ctx.obj = {
        "backend": backend, "pid": pid, "dll": dll, "timeout_ms": timeout_ms,
        "no_inject": no_inject, "compact": compact, "mock_count": mock_count,
        "mock_selected": mock_selected, "mock_missing": mock_missing,
        "mock_no_event": mock_no_event, "mock_timeout": mock_timeout,
        "mock_unavailable": mock_unavailable, "mock_page": mock_page,
    }


@cli.command("status")
@click.pass_context
def status_command(ctx: click.Context) -> None:
    """查询版本、连接、当前页面、标签数、已选序号和可用性。"""
    _emit(_make_service(ctx).status(), ctx.obj["compact"])


@cli.command("tabs")
@click.pass_context
def tabs_command(ctx: click.Context) -> None:
    """查询标签列表及选中/可见状态。"""
    _emit(_make_service(ctx).tabs(), ctx.obj["compact"])


@cli.command("click-tab")
@click.option("--index", type=int, required=True, help="SimulateClickTab 的 1 起始序号。")
@click.pass_context
def click_tab_command(ctx: click.Context, index: int) -> None:
    """校验并最多调用一次 SimulateClickTab。"""
    payload = _make_service(ctx).click_tab(index)
    _emit(payload, ctx.obj["compact"])
    if not payload.get("ok"):
        raise click.exceptions.Exit(1)


@cli.command("request")
@click.option("--json", "json_text", default=None, help="JSON 请求对象；缺省时从标准输入读取。")
@click.option("--json-file", "json_file", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              default=None, help="从 UTF-8 JSON 文件读取请求。")
@click.pass_context
def request_command(ctx: click.Context, json_text: str | None, json_file: Path | None) -> None:
    """统一 JSON 入口，供 Aura 子进程集成。"""
    if json_file is not None and json_text is not None:
        raise click.ClickException("--json 与 --json-file 二选一。")
    if json_file is not None:
        json_text = json_file.read_text(encoding="utf-8-sig")
    elif json_text is None:
        if sys.stdin.isatty():
            raise click.ClickException("请用 --json、--json-file 或标准输入提供 JSON。")
        json_text = sys.stdin.read()
    try:
        payload = json.loads(json_text)
        request = parse_json_request(payload)
    except (json.JSONDecodeError, ValueError) as exc:
        detail = f"{type(exc).__name__}: {exc}"
        _emit({
            "ok": False, "available": False, "command": None,
            "error_reason": "invalid_request", "detail": detail,
        }, ctx.obj["compact"])
        raise click.exceptions.Exit(2) from exc
    result = _dispatch(_make_service(ctx), request.command, request.index)
    _emit(result, ctx.obj["compact"])
    if request.command == "click-tab" and not result.get("ok"):
        raise click.exceptions.Exit(1)


if __name__ == "__main__":
    cli()
