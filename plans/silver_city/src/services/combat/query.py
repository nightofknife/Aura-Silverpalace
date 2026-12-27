"""One bounded observation of local combat. Never consume a battle event."""
import math
import re

from .....aura_base.src.platform.contracts import TargetRuntimeError
from .defense import Enemy, Frame


# GetIsWarningYellow/Red/Blue are global and can go true more than a second
# before the per-attacker signal. GetMonsterAttackWarningType takes a UID.
# PC 1.0.0.36: the Detective's short E was observed as 10011051.
_OBSERVE = r"""
local sp = rawget(_G, "_SP")
local ctx = sp and sp.CameraSystem and sp.CameraSystem.cppCameraSystem
if not ctx then return "stop|loading" end
local gs = UE.UGameplayStatics
local state = sp.WorldStateSystem:GetCurrentWorldState()
if not state or state ~= UE.EWorldState.EWS_Fight then return "stop|outside_fight" end
local inp = sp.ModuleManager:GetSubModule("InputSystem")
local mode = inp:GetCurrentInputState()
local states = sp.DataManager.DataEnumTypeConfig.InputState
if not mode or (mode ~= states.Fighting and mode ~= states.NewPlayerGuideInFight) then return "stop|menu" end
local pc = gs.GetPlayerController(ctx,0)
local player = gs.GetPlayerCharacter(ctx,0)
if not player or not pc or gs.GetPlayerPawn(ctx,0) ~= player or not player:IsLocallyControlled()
   or not player:IsPlayerControlled() or gs.IsGamePaused(ctx) ~= false or pc.bShowMouseCursor ~= false then
    return "stop|no_control"
end
local f = sp.GetSPGameSystem(UE.USPCharacterInfoFacade.StaticClass())
local battle = sp.GetSPGameSystem(UE.USPEnterExitBattleSystem.StaticClass())
if not f:GetIsInFight() or not battle:IsInBattleProcess() or battle:IsRoleTransitioning() ~= false then
    return "stop|transition"
end
local valid,pawn = f:GetCurrentCharacterPawnID()
local hpok,hp = f:GetCharacterHealthInfo()
local stok,st = f:GetTeamResourcesStamina()
if not valid or not hpok or hp <= 0 or not stok then return "stop|no_player" end
local function optional(get)
    local ok,value = pcall(get)
    if ok and type(value) == "number" then return value end
    return "-"
end
local hits = optional(function()
    return sp.GetSPGameSystem(UE.USPBattleRecorder.StaticClass()):GetPlayerTakenMonsterDamageHitCount()
end)
local skill = optional(function()
    return sp.GetSPGameSystem(UE.USPPlayerTutorialSystem.StaticClass()):GetPlayerRunningSkill()
end)
local allowed = pc:IsMoveInputIgnored() == false and f:IsCharacterInExecuteSkill() == false
    and f:IsHeroDuringUltimateSkillPlayingSequence() == false
local map = inp.SubSystems.InputSystem.ActionNameToLogicKeyByInputStateMap[states.Fighting]
local k = UE.ELogicKey
local function bound(action, key)
    return (key and key > 0 and action == key) and "1" or "0"
end
local keys = bound(map.StrafeSkill,k.LK_Key_Mouse1)..bound(map.Dodge,k.LK_Key_LeftShift)
    ..bound(map.Attack,k.LK_Key_Mouse0)
local yaw
if solo then
    local assist = sp.GetSPGameSystem(UE.USPAdaptiveDifficultySystem.StaticClass())
    if not assist or assist:IsOffensiveAssistEnabled() ~= false or assist:IsDefenseAssistEnabled() ~= false then
        return "stop|assist_not_off"
    end
    local function ready(binding,key,get)
        if bound(binding,key) ~= "1" then return "0" end
        local ok,value = pcall(get)
        if not ok or type(value) ~= "boolean" then return "-" end
        return value and "1" or "0"
    end
    local e = ready(map.SelfSkill,k.LK_Key_E,function()
        if pawn == 1001 then return f:CheckCurrentCharacterCanCastSkill(10011051) end
        return f:CheckCurrentCharacterCanCastSkillGroup(UE.ESPSkillGroupType.SkillGroup_B)
    end)
    local q = ready(map.UltimateSkill,k.LK_Key_Q,function()
        local capacity,current = f:GetUltimateAmmoDepot()
        if type(capacity)=="number" and capacity>0 and type(current)=="number" then
            return current >= capacity
        end
        return sp.GetSPGameSystem(UE.USPRoleManagerSystem.StaticClass()):IsUltimateFullyCharged()
    end)
    yaw = optional(function() return pc:GetControlRotation().Yaw end)
    keys = keys..e..q..bound(map.DirectionMove,k.LK_Move)
end
local b = sp.GetSPGameSystem(UE.USPBattleMonsterSystem.StaticClass())
local list = b:GetAllBattleMonsterUIDs()
local n = list:Length()
if n > 32 then return "stop|too_many_enemies" end
local out = {solo and "C2" or "C1",gs.GetTimeSeconds(ctx),gs.GetCurrentLevelName(ctx,true),pawn,st,hp,hits,skill,
    allowed and "1" or "0",keys,n}
local p = player:K2_GetActorLocation()
local colors = UE.ESPAttackWarningType
local positions = {}
for i=1,n do
    local uid = list:Get(i)
    local id = b:GetBattleMonsterInstanceIDByUID(uid)
    local w = b:GetMonsterAttackWarningType(uid)
    if type(w) ~= "number" or w < 0 then return "stop|unknown_warning" end
    local color = w == colors.None and "none" or w == colors.AttackWarningYellow and "yellow"
        or w == colors.AttackWarningRed and "red" or w == colors.AttackWarningBlue and "blue"
    if not color then return "stop|unknown_warning" end
    local distance,health,bearing,height = "-", "-", "-", "-"
    if solo or color ~= "none" then
        local q = b:GetMonsterCurrentLocation(uid)
        if q then
            local x,y = q.X-p.X,q.Y-p.Y
            distance = math.sqrt(x*x + y*y)
            if color ~= "none" then
                positions[#positions+1] = string.format("%d,%.1f,%.1f",uid,q.X,q.Y)
            end
            if solo then
                if yaw ~= "-" then bearing = (math.deg(math.atan(y,x))-yaw+180)%360-180 end
                height = optional(function()return q.Z-p.Z end)
            end
        end
        health = optional(function() return b:GetMonsterHealthPercent(uid) end)
    end
    local fields = {uid,id,color,distance,health}
    if solo then fields[6],fields[7] = bearing,height end
    out[#out+1] = table.concat(fields,",")
end
if #positions > 0 then
    out[#out+1] = string.format("P,%.1f,%.1f,",p.X,p.Y)..table.concat(positions,",")
end
return table.concat(out,"|")
"""


def _query(solo):
    mode = "true" if solo else "false"
    return (f"E 250 local solo={mode} " + " ".join(_OBSERVE.splitlines()) + "\n").encode("ascii")


READ = _query(False)
READ_SOLO = _query(True)


def _number(value, limit):
    x = float(value)
    if not math.isfinite(x) or not 0 <= x <= limit:
        raise ValueError("Invalid combat measurement")
    return x


def _point(x, y):
    pos = float(x), float(y)
    if not all(-1e8 <= v <= 1e8 for v in pos):
        raise ValueError("Invalid combat position")
    return pos


def parse_frame(raw: str) -> Frame:
    tag, ts, level, pawn, st, hp, hits, skill, allowed, keys, count, *rows = raw.split("|")
    solo = tag == "C2"
    # Pre-motion C1/C2 logs lack the optional position trailer. Camera
    # rotation and the player's own dash must not look like enemy movement.
    player, positions = None, {}
    if rows and rows[-1].startswith("P,"):
        _, x, y, *points = rows.pop().split(",")
        if not 3 <= len(points) <= 96 or len(points) % 3:
            raise ValueError("Invalid combat positions")
        player = _point(x, y)
        for i in range(0, len(points), 3):
            uid = int(points[i])
            if uid in positions:
                raise ValueError("Duplicate enemy position")
            positions[uid] = _point(*points[i+1:i+3])
    if (tag not in ("C1", "C2") or len(rows) != int(count) or len(rows) > 32 or int(pawn) <= 0 or int(hp) <= 0
            or not re.fullmatch(r"[\w./-]{1,160}", level) or allowed not in ("0", "1")
            or not re.fullmatch("[01]{3}[01-]{2}[01]" if solo else "[01]{3}", keys)):
        raise ValueError("Invalid combat observation")
    enemies = []
    seen = set()
    for row in rows:
        bearing = height = None
        if solo:
            uid, instance, color, distance, health, angle, dz = row.split(",")
            bearing = None if angle == "-" else float(angle)
            height = None if dz == "-" else float(dz)
            if ((bearing is not None and not -180 <= bearing <= 180)
                    or (height is not None and not -1e7 <= height <= 1e7)):
                raise ValueError("Invalid enemy position")
        else:
            uid, instance, color, distance, health = row.split(",")
        uid, instance = int(uid), int(instance)
        if uid in seen or uid <= 0 or instance <= 0 or color not in ("none", "yellow", "red", "blue"):
            raise ValueError("Invalid combat target")
        seen.add(uid)
        dist = None if distance == "-" else _number(distance, 1e7)
        pos = positions.pop(uid, None)
        if pos is not None and (color == "none" or dist is None or abs(math.dist(player, pos) - dist) > .25):
            raise ValueError("Inconsistent enemy position")
        enemies.append(Enemy(uid, instance, color, dist, None if health == "-" else _number(health, 1),
                             bearing, height, pos))
    if positions:
        raise ValueError("Missing combat target")
    stamina = _number(st, 1e6)
    # Observed cost on the PC training character. A missing binding cannot
    # authorize a press on a different key.
    actions = {}
    if solo:
        flags = {"1": True, "0": False, "-": None}
        actions = dict(can_attack=flags[keys[2]], can_skill=flags[keys[3]],
                       can_ultimate=flags[keys[4]], can_move=flags[keys[5]])
    return Frame(_number(ts, 1e12) * 1000, level, int(pawn), tuple(enemies),
                 keys[0] == "1" and stamina >= 5, keys[1] == "1" and stamina >= 20, keys[2] == "1",
                 None if allowed == "1" else "action_locked", stamina, int(hp),
                 None if hits == "-" else int(hits), None if skill == "-" else int(skill),
                 position=player, **actions)


def decode_observation(reply, query, *, pid, generation):
    """Decode the actual combat stream, preserving the explicit out-of-combat state."""
    raw = reply.get("result")
    if (reply.get("ok") is not True or reply.get("pid", pid) != pid
            or reply.get("generation", generation) != generation or not isinstance(raw, str)):
        raise TargetRuntimeError("combat_read_failed", "未读到当前战斗状态。")
    if raw.startswith("stop|") and raw[5:] and "|" not in raw[5:]:
        return raw, None
    if not raw.startswith("C2|" if query == READ_SOLO else "C1|"):
        raise TargetRuntimeError("combat_bad_frame", "战斗数据版本不匹配，已停止。")
    try:
        return raw, parse_frame(raw)
    except (ValueError, OverflowError) as exc:
        raise TargetRuntimeError("combat_bad_frame", "无法确认战斗状态，已停止。") from exc
