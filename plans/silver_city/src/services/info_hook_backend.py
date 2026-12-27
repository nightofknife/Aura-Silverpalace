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
__ATB_MOTION__
return table.concat(lines, "\n")
'''


# Fixed, read-only observations on the local player. Each optional getter may
# fail independently. No object reference or mutable game state is retained.
_MOTION_LUA = r'''
local function get(fn)
  local ok, value = pcall(fn)
  if ok then return value end
end
local function scalar(name, v)
  local kind = type(v)
  if kind == "boolean" or kind == "string" or kind == "number" then
    lines[#lines+1] = "M\t"..name.."\t"..clean(v)
  end
end
local function xyz(name, v)
  if not v then return end
  local x, y, z = fmt(v.X), fmt(v.Y), fmt(v.Z)
  if x and y and z then lines[#lines+1] = "M\t"..name.."\t"..x.."\t"..y.."\t"..z end
end
local function observe()
  local ctx = sp.CameraSystem.cppCameraSystem
  local gs = UE.UGameplayStatics
  if not ctx or not gs then return end
  scalar("clock_s", get(function() return gs.GetTimeSeconds(ctx) end))
  scalar("level", get(function() return gs.GetCurrentLevelName(ctx,true) end))
  scalar("paused", get(function() return gs.IsGamePaused(ctx) end))
  scalar("in_combat", get(function()
    local state = sp.WorldStateSystem:GetCurrentWorldState()
    local fight = UE.EWorldState.EWS_Fight
    if state ~= nil and fight ~= nil then return state == fight end
  end))
  local player = get(function() return gs.GetPlayerCharacter(ctx,0) end)
  if not player then return end
  __ATB_RESOURCES__
  xyz("center",get(function() return player:K2_GetActorLocation() end))
  xyz("velocity",get(function() return player:GetVelocity() end))
  scalar("local_pawn",get(function() return gs.GetPlayerPawn(ctx,0) == player and player:IsLocallyControlled() end))
  scalar("body_yaw",get(function() return player:K2_GetActorRotation().Yaw end))
  scalar("half_height",get(function() return player.CapsuleComponent:GetScaledCapsuleHalfHeight() end))
  scalar("player_controlled",get(function() return player:IsPlayerControlled() end))
  scalar("can_jump",get(function() return player:CanJump() end))
  local move = get(function() return player.CharacterMovement end)
  if move then
    xyz("body_feet",get(function() return move:GetActorFeetLocation() end))
    scalar("grounded",get(function() return move:IsMovingOnGround() end))
    scalar("falling",get(function() return move:IsFalling() end))
    scalar("walking",get(function() return move:IsWalking() end))
    local wc = get(function() return move.MaxWalkSpeed end)
    local cap = get(function() return move:GetMaxSpeed() end)
    scalar("max_walk_speed",wc)
    scalar("max_speed",cap)
    if type(wc) == "number" and wc > 0 and (wc < 150 or wc == 500) and wc == cap then
      scalar("walk_selected",get(function()
        local fc = UE.USPCharacterInfoFacade.StaticClass()
        local facade = sp.GetSPGameSystem(fc)
        if facade and facade:GetClass() == fc then return facade:GetCharacterWalkMode() end
      end))
    end
    scalar("flying",get(function() return move:IsFlying() end))
    scalar("swimming",get(function() return move:IsSwimming() end))
    scalar("mode",get(function() return move.MovementMode end))
    scalar("custom_mode",get(function() return move.CustomMovementMode end))
  end
  local pc = get(function() return gs.GetPlayerController(ctx,0) end)
  if pc then
    scalar("cursor_visible", get(function() return pc.bShowMouseCursor end))
    scalar("move_ignored", get(function() return pc:IsMoveInputIgnored() end))
    scalar("look_ignored", get(function() return pc:IsLookInputIgnored() end))
  end
end
pcall(observe)
'''

_RESOURCE_LUA = r'''
  local fc = get(function() return UE.USPCharacterInfoFacade.StaticClass() end)
  local facade = fc and get(function() return sp.GetSPGameSystem(fc) end) or nil
  local facade_matches = facade and get(function() return facade:GetClass() == fc end) or false
  if facade_matches then
    local ok, valid, value = pcall(function() return facade:GetCurrentCharacterPawnID() end)
    if ok and type(valid) == "boolean" then
      scalar("pawn_valid", valid)
      if valid then scalar("pawn_id", value) end
    end
    local hok, hvalid, hp = pcall(function() return facade:GetCharacterHealthInfo() end)
    if hok and type(hvalid) == "boolean" then
      scalar("health_valid", hvalid)
      if hvalid then scalar("health", hp) end
    end
    local sok, svalid, st = pcall(function() return facade:GetTeamResourcesStamina() end)
    if sok and type(svalid) == "boolean" then
      scalar("stamina_valid", svalid)
      if svalid then scalar("stamina", st) end
    end
  end
  scalar("capsule_radius", get(function() return player.CapsuleComponent:GetScaledCapsuleRadius() end))
  scalar("world_state", get(function() return sp.WorldStateSystem:GetCurrentWorldState() end))
'''


_OBJECTS_LUA = r'''
do
  local ox, oy, oz
  local origin_ok = false
  local origin = table.pack(pcall(function() return rm:GetCurrentCharacterFeetLocation() end))
  if origin[1] and origin.n >= 4
      and type(origin[2]) == "number" and type(origin[3]) == "number" and type(origin[4]) == "number" then
    ox, oy, oz = origin[2], origin[3], origin[4]
    origin_ok = true
  end
  local function finite_number(value)
    return type(value) == "number" and value == value and value ~= math.huge and value ~= -math.huge
  end
  local function in_window(x, y, z)
    if not origin_ok or not finite_number(x) or not finite_number(y) or not finite_number(z) then
      return false
    end
    local dx, dy, dz = x - ox, y - oy, z - oz
    return dx * dx + dy * dy <= 2500 * 2500 and math.abs(dz) <= 1000
  end

  local item_available, item_omitted, item_failed, item_truncated = false, 0, 0, false
  local npc_available, npc_omitted, npc_failed, npc_truncated = false, 0, 0, false
  local enemy_available, enemy_omitted, enemy_failed, enemy_truncated = false, 0, 0, false

  if origin_ok then
    local ok_items = pcall(function()
      local collection = mm:GetSubModule("CollectionObjectSystem")
      local world = collection and collection.SubSystems and collection.SubSystems.WorldCollectionSystem
      if not world or type(world.WorldCollectObjTable) ~= "table" then return end
      item_available = true
      local produced, scanned = 0, 0
      for id, row in pairs(world.WorldCollectObjTable) do
        scanned = scanned + 1
        if scanned > 4096 then
          item_truncated = true
          item_omitted = item_omitted + 1
        elseif row then
          local x, y, z = row.PosX, row.PosY, row.PosZ
          local template = row.TemplateID
          local config = world.CollectionObjectTable and world.CollectionObjectTable[template]
          local server = world.StaticServerItemMap and world.StaticServerItemMap[id]
          local status = world.CollectionStatisticsStatus and tonumber(world.CollectionStatisticsStatus[id])
          if config and server and row.CollectType == 0
              and tonumber(server.cfg_id) == template and tonumber(server.block_id) == row.BlockID
              and (status == nil or status == tonumber(server.status))
              and in_window(x, y, z) then
            if produced < 128 then
              lines[#lines + 1] = "J\t" .. clean(id) .. "\t" .. clean(template) .. "\t"
                .. string.format("%.6f\t%.6f\t%.6f", x, y, z)
              produced = produced + 1
            else
              item_truncated = true
              item_omitted = item_omitted + 1
            end
          end
        end
      end
    end)
    if not ok_items then item_failed = item_failed + 1 end

    local ok_npcs = pcall(function()
      local modules = mm.CurrentModule and mm.CurrentModule.SubModules
      local api = modules and modules.FunctionalNPCModule
      local system = api and api.SubSystems and api.SubSystems.FunctionalNPC
      local instances = system and system.FunctionalNPCInstances
      if type(instances) ~= "table" then return end
      npc_available = true
      local produced, scanned = 0, 0
      for id, npc in pairs(instances) do
        scanned = scanned + 1
        if scanned > 2048 then
          npc_truncated = true
          npc_omitted = npc_omitted + 1
        elseif npc and npc.ID == id
            and npc.bIsCreatedOver == true and npc.bIsLoadedOver == true and npc.bHide == false then
          local data = npc.InstanceData
          local position = data and data.Position
          if position and in_window(position.x, position.y, position.z) then
            if produced < 64 then
              lines[#lines + 1] = "K\t" .. clean(id) .. "\t" .. clean(data.TemplateID) .. "\t"
                .. string.format("%.6f\t%.6f\t%.6f", position.x, position.y, position.z)
              produced = produced + 1
            else
              npc_truncated = true
              npc_omitted = npc_omitted + 1
            end
          end
        end
      end
    end)
    if not ok_npcs then npc_failed = npc_failed + 1 end

    local state = get(function() return sp.WorldStateSystem:GetCurrentWorldState() end)
    if UE and UE.EWorldState and state == UE.EWorldState.EWS_Fight then
      local ok_enemies = pcall(function()
        local system = sp.GetSPGameSystem(UE.USPBattleMonsterSystem.StaticClass())
        if not system then return end
        local list = system:GetAllBattleMonsterUIDs()
        if not list then return end
        local count = list:Length()
        if type(count) ~= "number" or count < 0 then return end
        enemy_available = true
        for index = 1, count do
          if index > 32 then
            enemy_truncated = true
            enemy_omitted = enemy_omitted + 1
          else
            local uid = list:Get(index)
            local instance = get(function() return system:GetBattleMonsterInstanceIDByUID(uid) end)
            local position = get(function() return system:GetMonsterCurrentLocation(uid) end)
            if position and in_window(position.X, position.Y, position.Z) then
              local health = get(function() return system:GetMonsterHealthPercent(uid) end)
              local warning = get(function() return system:GetMonsterAttackWarningType(uid) end)
              local health_text = type(health) == "number" and string.format("%.6f", health) or "-"
              local warning_text = type(warning) == "number" and tostring(warning) or "-"
              lines[#lines + 1] = "E\t" .. clean(uid) .. "\t" .. clean(instance) .. "\t"
                .. string.format("%.6f\t%.6f\t%.6f", position.X, position.Y, position.Z)
                .. "\t" .. health_text .. "\t" .. warning_text
            elseif not position then
              enemy_failed = enemy_failed + 1
            end
          end
        end
      end)
      if not ok_enemies then enemy_failed = enemy_failed + 1 end
    end
  end

  local ctx = sp.CameraSystem and sp.CameraSystem.cppCameraSystem
  local gs = UE and UE.UGameplayStatics
  local world = get(function() return sp.GetWorld() end)
  local frame_value, frame_source = nil, nil
  local engine_frame = get(function() return world and world:GetFrameCounter() end)
  if type(engine_frame) == "number" and engine_frame >= 0 and engine_frame < 9007199254740992
      and engine_frame % 1 == 0 then
    frame_value, frame_source = math.floor(engine_frame), "engine"
  else
    local time = get(function() return gs.GetTimeSeconds(ctx) end)
    if type(time) == "number" and time == time and math.abs(time) < math.huge then
      frame_value, frame_source = math.floor(time * 1000000 + 0.5), "clock_us"
    end
  end
  if frame_value then
    lines[#lines + 1] = "M\tframe\t" .. string.format("%.0f", frame_value)
    lines[#lines + 1] = "M\tframe_source\t" .. frame_source
  end
  local world_text = get(function() return world and tostring(world) end)
  local unique = get(function() return world and world.GetUniqueID and world:GetUniqueID() end)
  if type(world_text) == "string" or type(unique) == "number" or type(unique) == "string" then
    local combined = tostring(world_text or "") .. "|" .. tostring(unique or "")
    local hash = 7
    for index = 1, #combined do
      hash = (hash * 131 + string.byte(combined, index)) % 2147483647
    end
    lines[#lines + 1] = "M\tworld_key\t" .. hash
  end

  lines[#lines + 1] = "G\titems\t" .. (item_available and 1 or 0) .. "\t"
    .. item_omitted .. "\t" .. item_failed .. "\t" .. (item_truncated and 1 or 0)
  lines[#lines + 1] = "G\tnpcs\t" .. (npc_available and 1 or 0) .. "\t"
    .. npc_omitted .. "\t" .. npc_failed .. "\t" .. (npc_truncated and 1 or 0)
  lines[#lines + 1] = "G\tenemies\t" .. (enemy_available and 1 or 0) .. "\t"
    .. enemy_omitted .. "\t" .. enemy_failed .. "\t" .. (enemy_truncated and 1 or 0)
end
'''


def _flatten_lua(text: str) -> str:
    return text.replace("\r\n", " ").replace("\n", " ").replace("\r", " ").strip()


def _build_pose_lua(fields: list[str], *, motion=False, interaction=False, resources=False) -> str:
    if type(interaction) is not bool or type(resources) is not bool or (interaction and not motion):
        raise ValueError("Interaction observations require the motion probe")
    if interaction and resources:
        raise ValueError("Interaction observations do not include the resource probe")
    unknown = [name for name in fields if name not in FIELD_ORDER]
    if unknown:
        raise ValueError(f"unsupported field name: {unknown[0]}")
    selected = list(fields) if fields else list(FIELD_ORDER)
    literal = "{" + ",".join(f'["{name}"]=true' for name in selected) + "}"
    source = _POSE_LUA_TEMPLATE.replace("__ATB_FIELDS__", literal)
    extra = _MOTION_LUA if motion else ""
    if motion:
        extra = extra.replace("__ATB_RESOURCES__", _RESOURCE_LUA) if resources else extra.replace(
            "  __ATB_RESOURCES__\n", "")
    if interaction:
        from .interaction_query import INTERACTION_LUA
        extra += INTERACTION_LUA
    return _flatten_lua(source.replace("__ATB_MOTION__", extra))


def _parse_motion_lua(result: Any) -> dict[str, Any]:
    """A missing getter is unknown, not a false flag or a zero vector."""
    if not isinstance(result, str):
        return {}
    values = {}
    for line in result.splitlines():
        parts = line.split("\t")
        if len(parts) < 3 or parts[0] != "M":
            continue
        name, value = parts[1:3]
        try:
            if name in ("velocity", "center", "body_feet") and len(parts) == 5:
                triple = tuple(map(float, parts[2:]))
                if all(math.isfinite(v) and abs(v) <= 1e12 for v in triple):
                    values[name] = triple
            elif len(parts) != 3:
                continue
            elif name in ("paused", "in_combat", "grounded", "walking", "walk_selected", "falling", "swimming", "flying",
                          "can_jump", "player_controlled", "local_pawn", "cursor_visible", "move_ignored", "look_ignored"):
                if value in ("true", "false"):
                    values[name] = value == "true"
            elif name in ("mode", "custom_mode") and value.isdecimal() and 0 <= int(value) <= 255:
                values[name] = int(value)
            elif name == "clock_s" and 0 <= float(value) < 1e12:
                values[name] = float(value)
            elif name == "half_height" and 0 < float(value) <= 10000:
                values[name] = float(value)
            elif name in ("max_walk_speed", "max_speed") and 0 <= float(value) <= 100000:
                values[name] = float(value)
            elif name == "body_yaw" and abs(float(value)) <= 360:
                values[name] = float(value)
            elif name == "level" and re.fullmatch(r"[\w./-]{1,160}", value) and value != "-":
                values[name] = value
        except (ValueError, OverflowError):
            continue
    return values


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

    def __init__(self, *, pid: int | None = None, timeout_ms: int = DEFAULT_TIMEOUT_MS, request=None) -> None:
        if not (100 <= timeout_ms <= 30000):
            raise ValueError("timeout_ms must be between 100 and 30000")
        self._explicit_pid = pid
        self._pid: int | None = pid
        self.timeout_ms = timeout_ms
        self._request = request or _PipeClient.request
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
            pong = self._request(pid, "PING 500")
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

    def pose(self, fields: list[str], *, motion: bool = False, interaction: bool = False) -> dict[str, Any]:
        pid, reason, detail = self._resolve_target()
        if pid is None:
            raise BridgeUnavailable(reason or "target_not_running", detail or "")
        script = _build_pose_lua(fields, motion=motion, interaction=interaction)
        payload = self._request(pid, f"E {self.timeout_ms} {script}")
        return self.decode_pose(pid, fields, payload, motion=motion, interaction=interaction)

    @staticmethod
    def decode_pose(pid, fields, payload, *, motion=False, interaction=False):
        """Use identical field validation for a direct read and a shared observation."""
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
        if motion and parsed["ok"]:
            parsed["motion"] = _parse_motion_lua(payload.get("result"))
            if interaction:
                from .interaction_state import parse_interaction
                parsed["motion"]["interaction"] = parse_interaction(payload.get("result"))
        return parsed
