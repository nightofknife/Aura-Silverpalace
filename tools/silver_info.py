#!/usr/bin/env python3
"""白银之城角色/镜头信息接口。

命令：
  status
  pose [--fields character_location,camera_rotation] [--field ...]
  motion [--hz 20] [--duration-ms 1000] [--stream | --follow]
  interaction [--hz 20] [--follow | --duration-ms 1000] [--changes-only]
  request --json '{"command":"pose","fields":["camera_rotation"]}'

默认连接已提前注入的 aura_tab_bridge，不在运行期重新注入 DLL。
所有命令只输出 JSON；字段可单选、多选或省略请求全部。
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

from plans.silver_city.src.services.info_controller import (  # noqa: E402
    MockInfoController,
    SilverInfoService,
    parse_json_request,
)
from plans.silver_city.src.services.info_hook_backend import HookInfoController  # noqa: E402


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except ValueError:
        return default


def _emit(payload: dict[str, Any], compact: bool) -> None:
    click.echo(json.dumps(payload, ensure_ascii=True, separators=(",", ":") if compact else None,
                          indent=None if compact else 2))


def _make_service(ctx: click.Context) -> SilverInfoService:
    if ctx.obj["backend"] == "mock":
        missing: set[str] = set()
        for item in ctx.obj["mock_missing"]:
            for piece in str(item).split(","):
                if piece.strip():
                    missing.add(piece.strip().lower())
        backend = MockInfoController(
            connected=not ctx.obj["mock_unavailable"],
            timeout=ctx.obj["mock_timeout"],
            missing_fields=missing,
            eval_supported=not ctx.obj["mock_no_eval"],
        )
        return SilverInfoService(backend)
    backend = HookInfoController(
        pid=ctx.obj["pid"],
        timeout_ms=ctx.obj["timeout_ms"],
    )
    return SilverInfoService(backend)


def _combine_fields(fields_text: str | None, field_items: tuple[str, ...]):
    if fields_text is None and not field_items:
        return None
    if not field_items:
        return fields_text
    raw: list[str] = []
    if fields_text is not None:
        if fields_text.strip().lower() == "all":
            raw.append("all")
        else:
            raw.extend(piece.strip() for piece in fields_text.split(","))
    for item in field_items:
        raw.extend(piece.strip() for piece in str(item).split(","))
    return [piece for piece in raw if piece]


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.option("--backend", type=click.Choice(["hook", "mock"]),
              default=lambda: os.environ.get("AURA_INFO_BACKEND", "hook"), show_default="hook",
              help="hook=连接已提前注入的桥接；mock=独立模拟后端。")
@click.option("--pid", type=int,
              default=lambda: int(os.environ["AURA_INFO_PID"]) if os.environ.get("AURA_INFO_PID", "").isdigit() else None,
              help="目标进程号；缺省时只匹配唯一的白银之城客户端。")
@click.option("--timeout-ms", type=click.IntRange(100, 30000),
              default=lambda: _env_int("AURA_INFO_TIMEOUT_MS", 5000), show_default=5000,
              help="游戏线程处理请求的时限；超时不重试。")
@click.option("--compact", is_flag=True, help="输出单行 JSON。")
@click.option("--mock-unavailable", is_flag=True, help="模拟后端报告不可连接。")
@click.option("--mock-timeout", is_flag=True, help="模拟后端报告请求超时。")
@click.option("--mock-missing-field", multiple=True,
              help="模拟缺失字段，可重复或用逗号分隔。")
@click.option("--mock-no-eval", is_flag=True, help="模拟不支持 eval 的桥接。")
@click.pass_context
def cli(ctx: click.Context, backend: str, pid: int | None, timeout_ms: int, compact: bool,
        mock_unavailable: bool, mock_timeout: bool, mock_missing_field: tuple[str, ...],
        mock_no_eval: bool) -> None:
    ctx.obj = {
        "backend": backend, "pid": pid, "timeout_ms": timeout_ms, "compact": compact,
        "mock_unavailable": mock_unavailable, "mock_timeout": mock_timeout,
        "mock_missing": mock_missing_field, "mock_no_eval": mock_no_eval,
    }


@cli.command("status")
@click.pass_context
def status_command(ctx: click.Context) -> None:
    """查询连接、Lua Hook 状态、支持字段及单位元数据。"""
    _emit(_make_service(ctx).status(), ctx.obj["compact"])


@cli.command("pose")
@click.option("--fields", default=None,
              help="逗号分隔字段名；省略时返回全部，传 all 也返回全部。")
@click.option("--field", "field_items", multiple=True,
              help="可重复指定字段，例如 --field camera_rotation --field feet_location。")
@click.pass_context
def pose_command(ctx: click.Context, fields: str | None, field_items: tuple[str, ...]) -> None:
    """按需读取角色位置、脚底、角色旋转/方向和镜头位置/旋转。"""
    payload = _make_service(ctx).pose(_combine_fields(fields, field_items))
    _emit(payload, ctx.obj["compact"])
    if not payload.get("ok"):
        raise click.exceptions.Exit(1)


@cli.command("motion")
@click.option("--interaction", is_flag=True, help="同次读取互动目标、可用性与证据。")
@click.option("--hz", type=click.IntRange(1, 60), default=20, show_default=True, help="目标采样频率。")
@click.option("--duration-ms", type=click.IntRange(100, 60000), default=1000, show_default=True)
@click.option("--read-timeout-ms", type=click.IntRange(100, 2000), default=250, show_default=True,
              help="移动状态的单次读取时限，单位毫秒。")
@click.option("--samples", is_flag=True, help="在汇总 JSON 中保留逐次观测。")
@click.option("--stream", is_flag=True, help="每次观测立即输出一行 JSON。")
@click.option("--follow", is_flag=True, help="持续逐行输出，按 Ctrl+C 结束。")
@click.pass_context
def motion_command(ctx, hz, duration_ms, read_timeout_ms, samples, stream, follow, interaction):
    """实时移动状态。仅读取现有桥接，不发送游戏输入。"""
    from plans.aura_base.src.platform.contracts import TargetRuntimeError
    from plans.silver_city.src.actions.motion_actions import build_motion_sampler

    if samples and (stream or follow):
        raise click.UsageError("--samples is for summary output only.")
    mock = _make_service(ctx).backend if ctx.obj["backend"] == "mock" else None
    try:
        sampler = build_motion_sampler(pid=ctx.obj["pid"], mock=mock, timeout_ms=read_timeout_ms,
                                       interaction=interaction)
        if stream or follow:
            ok = False
            for state in sampler.stream(hz=hz, duration_ms=None if follow else duration_ms):
                _emit(state, True)
                ok = state["quality"] != "invalid"
        else:
            result = sampler.collect(hz=hz, duration_ms=duration_ms, include_samples=samples)
            _emit(result, ctx.obj["compact"])
            ok = result["ok"]
    except TargetRuntimeError as exc:
        _emit({"ok": False, **exc.to_dict()}, True)
        raise click.exceptions.Exit(1) from exc
    if not ok:
        raise click.exceptions.Exit(1)


@cli.command("interaction")
@click.option("--hook-map", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              help="可选的钩索静态索引。匹配结果单列，不能替代实时许可。")
@click.option("--hz", type=click.IntRange(1, 60), default=20, show_default=True)
@click.option("--read-timeout-ms", type=click.IntRange(100, 2000), default=250, show_default=True)
@click.option("--duration-ms", type=click.IntRange(100, 60000), help="持续读取指定毫秒数，默认只读一次。")
@click.option("--follow", is_flag=True, help="持续观察，Ctrl+C 停止。")
@click.option("--changes-only", is_flag=True, help="相同读数只输出第一次。")
@click.pass_context
def interaction_command(ctx, hz, read_timeout_ms, duration_ms, follow, changes_only, hook_map):
    """只读当前互动目标和可用性。候选与实际选中分列，不发送互动输入。"""
    from plans.aura_base.src.platform.contracts import TargetRuntimeError
    from plans.silver_city.src.actions.motion_actions import build_motion_sampler

    if follow and duration_ms is not None:
        raise click.UsageError("--follow and --duration-ms are mutually exclusive.")
    if hook_map is not None:
        from plans.silver_city.src.services.interaction_map import HookMap
        try:
            hook_map = HookMap(hook_map)
        except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
            raise click.ClickException("Invalid hook map") from exc
    mock = _make_service(ctx).backend if ctx.obj["backend"] == "mock" else None
    streaming = follow or duration_ms is not None
    previous = None
    read_ok = False
    try:
        sampler = build_motion_sampler(pid=ctx.obj["pid"], mock=mock, timeout_ms=read_timeout_ms,
                                       interaction=True)
        states = sampler.stream(hz=hz, duration_ms=duration_ms) if streaming else [sampler.sample()]
        for state in states:
            value = state["interaction"]
            read_ok = state["quality"] != "invalid" and value["reason"] != "interaction_read_failed"
            if not changes_only or value != previous:
                row = dict(ok=read_ok, **value, sample=state["sample"], pose=state["pose"])
                if hook_map is not None:
                    row["map_match"] = hook_map.match(state)
                _emit(row, streaming or ctx.obj["compact"])
            previous = value
    except TargetRuntimeError as exc:
        _emit({"ok": False, **exc.to_dict()}, True)
        raise click.exceptions.Exit(1) from exc
    if not read_ok:
        raise click.exceptions.Exit(1)


@cli.command("request")
@click.option("--json", "json_text", default=None, help="JSON 请求对象；缺省时从标准输入读取。")
@click.option("--json-file", "json_file", type=click.Path(exists=True, dir_okay=False, path_type=Path),
              default=None, help="从 UTF-8 JSON 文件读取请求。")
@click.pass_context
def request_command(ctx: click.Context, json_text: str | None, json_file: Path | None) -> None:
    """统一 JSON 入口，供 Aura 或外部子进程集成。"""
    if json_file is not None and json_text is not None:
        raise click.ClickException("--json 与 --json-file must be used separately.")
    if json_file is not None:
        json_text = json_file.read_text(encoding="utf-8-sig")
    elif json_text is None:
        if sys.stdin.isatty():
            raise click.ClickException("Provide JSON with --json, --json-file, or stdin.")
        json_text = sys.stdin.read()
    try:
        payload = json.loads(json_text)
        request = parse_json_request(payload)
    except (json.JSONDecodeError, ValueError) as exc:
        _emit({
            "ok": False, "available": False, "command": None,
            "reason": "invalid_request", "detail": f"{type(exc).__name__}: {exc}",
        }, ctx.obj["compact"])
        raise click.exceptions.Exit(2) from exc

    service = _make_service(ctx)
    if request.command == "status":
        result = service.status()
    else:
        result = service.pose(request.fields)
    _emit(result, ctx.obj["compact"])
    if request.command == "pose" and not result.get("ok"):
        raise click.exceptions.Exit(1)


if __name__ == "__main__":
    cli()
