"""Hook backend for the unified player/camera information interface.

The already-injected ``auratab.dll`` bridge exposes the ``E`` Lua transport.
This backend sends a generated, allow-listed Lua probe through that transport
and converts its tab-separated result into the raw field shape consumed by
``SilverInfoService``. Only requested fields are queried in Lua.
"""
from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

try:
    import psutil
except ImportError:  # pragma: no cover - the project declares psutil
    psutil = None  # type: ignore[assignment]

from .info_controller import FIELD_ORDER
from .tab_hook_backend import BridgeUnavailable, _PipeClient, find_game_pids

DEFAULT_TIMEOUT_MS = 5000

_POSE_LUA_TEMPLATE = r'''
local REQUESTED = __ATB_FIELDS__
local sp = rawget(_G, "_SP")
if type(sp) ~= "table" then return "P\tmissing\t_SP_missing" end
local mm = rawget(sp, "ModuleManager")
if mm == nil then return "P\tmissing\tmodule_manager_missing" end
local okrm, rm = pcall(function() return mm:GetSubModule("RoleManager") end)
if not okrm or rm == nil then
  local oktry, other = pcall(function() return mm:GetOtherSubModule("RoleManager") end)
  if oktry and other ~= nil then rm = other end
end
if rm == nil then return "P\tmissing\trole_manager_unavailable" end
local lines = {"P\tok\t-"}
local function clean(s)
  if s == nil then return "-" end
  local t = tostring(s)
  t = t:gsub("[\t\r\n]+", " ")
  if t == "" then return "-" end
  return t
end
local function fmt(v)
  if type(v) ~= "number" or v ~= v or v == math.huge or v == -math.huge then
    return nil
  end
  return string.format("%.6f", v)
end
local function emit_error(name, detail)
  lines[#lines + 1] = "F\t" .. name .. "\terr\t-\t-\t-\t" .. clean(detail)
end
local function emit_values(name, values)
  local a, b, c = fmt(values[1]), fmt(values[2]), fmt(values[3])
  if a == nil or b == nil or c == nil then
    emit_error(name, "non_finite_value")
    return
  end
  lines[#lines + 1] = "F\t" .. name .. "\tok\t" .. a .. "\t" .. b .. "\t" .. c .. "\t-"
end
local function vector(name, method)
  local p = table.pack(pcall(function() return rm[method](rm) end))
  if not p[1] then
    emit_error(name, p[2])
    return
  end
  if p.n < 4 then
    emit_error(name, "insufficient_return_values")
    return
  end
  emit_values(name, {p[2], p[3], p[4]})
end
local function camera(need_location, need_rotation)
  local p = table.pack(pcall(function() return rm:GetCameraLocationRotation() end))
  if not p[1] then
    if need_location then emit_error("camera_location", p[2]) end
    if need_rotation then emit_error("camera_rotation", p[2]) end
    return
  end
  if p.n < 7 then
    if need_location then emit_error("camera_location", "insufficient_return_values") end
    if need_rotation then emit_error("camera_rotation", "insufficient_return_values") end
    return
  end
  if need_location then emit_values("camera_location", {p[2], p[3], p[4]}) end
  if need_rotation then emit_values("camera_rotation", {p[5], p[6], p[7]}) end
end
if REQUESTED.character_location then vector("character_location", "GetCharacterLocation") end
if REQUESTED.feet_location then vector("feet_location", "GetCurrentCharacterFeetLocation") end
if REQUESTED.character_rotation then vector("character_rotation", "GetCharacterRotation") end
if REQUESTED.character_direction then vector("character_direction", "GetCharacterDirection") end
if REQUESTED.camera_location or REQUESTED.camera_rotation then
  camera(REQUESTED.camera_location == true, REQUESTED.camera_rotation == true)
end
return table.concat(lines, "\n")
'''


def _flatten_lua(text: str) -> str:
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()


def _build_pose_lua(fields: list[str]) -> str:
    unknown = [name for name in fields if name not in FIELD_ORDER]
    if unknown:
        raise ValueError(f"unsupported field name: {unknown[0]}")
    selected = list(fields) if fields else list(FIELD_ORDER)
    literal = "{" + ",".join(f'["{name}"]=true' for name in selected) + "}"
    source = _POSE_LUA_TEMPLATE.replace("__ATB_FIELDS__", literal)
    return _flatten_lua(source)


def _raw_field(name: str, *, available: bool, values: Any = None,
               reason: str | None = None, detail: Any = None) -> dict[str, Any]:
    return {
        "available": available,
        "values": values if available else None,
        "reason": None if available else reason or "field_unavailable",
        "detail": None if available else (str(detail) if detail is not None else None),
    }


def _parse_pose_lua(fields: list[str], result: Any) -> dict[str, Any]:
    if not isinstance(result, str) or not result.strip():
        return {
            "ok": False,
            "connection_state": "connected",
            "reason": "lua_result_invalid",
            "detail": "empty Lua pose result",
            "fields": {},
        }
    lines = [line for line in result.replace("\r\n", "\n").split("\n") if line]
    head = lines[0].split("\t") if lines else []
    if len(head) < 2 or head[0] != "P":
        return {
            "ok": False,
            "connection_state": "connected",
            "reason": "lua_result_invalid",
            "detail": result[:300],
            "fields": {},
        }
    head_status = head[1]
    head_detail = head[2] if len(head) > 2 and head[2] != "-" else None
    if head_status != "ok":
        raw_fields = {
            name: _raw_field(
                name,
                available=False,
                reason="role_manager_unavailable",
                detail=head_detail,
            )
            for name in fields
        }
        return {
            "ok": True,
            "connection_state": "connected",
            "fields": raw_fields,
            "reason": "role_manager_unavailable",
            "detail": head_detail,
        }

    found: dict[str, dict[str, Any]] = {}
    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) < 7 or parts[0] != "F":
            continue
        name = parts[1]
        if name not in fields:
            continue
        if parts[2] != "ok":
            found[name] = _raw_field(
                name,
                available=False,
                reason="field_unavailable",
                detail=parts[6] if parts[6] != "-" else None,
            )
            continue
        try:
            values = [float(parts[index]) for index in (3, 4, 5)]
        except (TypeError, ValueError):
            found[name] = _raw_field(
                name,
                available=False,
                reason="invalid_field_value",
                detail="non-numeric Lua result",
            )
            continue
        if not all(math.isfinite(value) for value in values):
            found[name] = _raw_field(
                name,
                available=False,
                reason="invalid_field_value",
                detail="non-finite Lua result",
            )
            continue
        found[name] = _raw_field(name, available=True, values=values)

    raw_fields: dict[str, Any] = {}
    for name in fields:
        raw_fields[name] = found.get(name) or _raw_field(
            name,
            available=False,
            reason="field_unavailable",
            detail="Lua probe did not return this field",
        )
    return {
        "ok": True,
        "connection_state": "connected",
        "fields": raw_fields,
        "reason": None,
        "detail": None,
    }


class HookInfoController:
    """Read the early-injected bridge without attempting late injection."""

    backend_name = "hook"

    def __init__(self, *, pid: int | None = None, timeout_ms: int = DEFAULT_TIMEOUT_MS) -> None:
        if not (100 <= timeout_ms <= 30000):
            raise ValueError("timeout_ms must be between 100 and 30000")
        self._explicit_pid = pid
        self._pid: int | None = pid
        self.timeout_ms = timeout_ms
        self._version_cache: str | None = None

    def _resolve_target(self) -> tuple[int | None, str | None, str | None]:
        if self._explicit_pid is not None:
            pid = self._explicit_pid
            if psutil is not None:
                try:
                    if not psutil.pid_exists(pid):
                        return None, "target_not_running", f"PID {pid} is not running"
                except Exception:  # noqa: BLE001
                    pass
            return pid, None, None
        pids = find_game_pids()
        if not pids:
            return None, "target_not_running", "SilverPalaceClient-Win64-Shipping.exe was not found"
        if len(pids) > 1:
            return None, "target_ambiguous", "more than one SilverPalaceClient-Win64-Shipping.exe is running"
        return pids[0], None, None

    @property
    def version(self) -> str | None:
        if self._version_cache is not None:
            return self._version_cache
        pid, _reason, _detail = self._resolve_target()
        if pid is None or psutil is None:
            return None
        try:
            exe = Path(psutil.Process(pid).exe())
        except Exception:  # noqa: BLE001
            return None
        for parent in exe.parents:
            candidate = parent / "Saved" / "Version" / "Version.txt"
            try:
                if not candidate.is_file():
                    continue
                text = candidate.read_text(encoding="utf-8-sig").strip().splitlines()[0]
            except (OSError, IndexError):
                continue
            match = re.search(r"\d+(?:\.\d+)+", text)
            if match:
                self._version_cache = match.group(0)
                return self._version_cache
        return None

    def probe(self) -> dict[str, Any]:
        pid, reason, detail = self._resolve_target()
        if pid is None:
            return {
                "connection_state": "unavailable",
                "bridge_ready": False,
                "lua_ready": False,
                "eval": False,
                "protocol": None,
                "target_pid": None,
                "reason": reason,
                "detail": detail,
            }
        try:
            pong = _PipeClient.request(pid, "PING 500")
        except BridgeUnavailable as exc:
            code = "bridge_not_loaded" if exc.code == "pipe_unavailable" else exc.code
            return {
                "connection_state": "unavailable",
                "bridge_ready": False,
                "lua_ready": None,
                "eval": False,
                "protocol": None,
                "target_pid": pid,
                "reason": code,
                "detail": exc.detail,
            }
        if pong.get("bridge") is not True:
            return {
                "connection_state": "unavailable",
                "bridge_ready": False,
                "lua_ready": None,
                "eval": False,
                "protocol": pong.get("protocol"),
                "target_pid": pid,
                "reason": "bridge_incompatible",
                "detail": "bridge PING did not identify an aura_tab_bridge",
            }
        eval_supported = pong.get("eval") is True
        return {
            "connection_state": "connected",
            "bridge_ready": True,
            "lua_ready": pong.get("lua_ready") is True,
            "eval": eval_supported,
            "protocol": pong.get("protocol"),
            "target_pid": pid,
            "reason": None if eval_supported else "bridge_incompatible",
            "detail": None if eval_supported else "bridge does not expose the eval transport",
        }

    def pose(self, fields: list[str]) -> dict[str, Any]:
        pid, reason, detail = self._resolve_target()
        if pid is None:
            raise BridgeUnavailable(reason or "target_not_running", detail or "")
        script = _build_pose_lua(fields)
        payload = _PipeClient.request(pid, f"E {self.timeout_ms} {script}")
        if payload.get("ok") is not True:
            return {
                "ok": False,
                "connection_state": "connected",
                "reason": payload.get("reason") or "bridge_error",
                "detail": payload.get("detail"),
                "fields": {},
                "target_pid": pid,
            }
        parsed = _parse_pose_lua(fields, payload.get("result"))
        parsed["target_pid"] = pid
        return parsed
