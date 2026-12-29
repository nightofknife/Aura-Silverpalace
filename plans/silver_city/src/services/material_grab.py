"""Hold the bound world grab action and steer the actual shoulder camera."""
from dataclasses import dataclass
from math import atan2, degrees, dist, hypot, isfinite
from time import monotonic, sleep

from ....aura_base.src.platform.contracts import TargetRuntimeError
from . import background_camera, bridge_io
from .camera_controller import Turn, wrap
from .drive_look import quantize_look
from .material_timing import current


# Conservative operating envelope, not a claim about the game's maximum.
# A PC sample from the street to an elevated chimney succeeded at 1171 cm.
MAX_RANGE_CM = 1200
SNAIL = 41030004
# Normal mode only sets up the turn. Focus has its own camera and aim feedback.
SETUP_TOLERANCE_DEG = 3.
FOCUS_LIMIT_DEG = 35.


def high_target(point, feet_z, height):
    """Use the pickup anchor, not the shoulder, aiming offset or absolute altitude."""
    if point.item == SNAIL:
        return False
    if not (isinstance(height, (float, int)) and isfinite(height) and height > 0 and isfinite(feet_z)):
        raise TargetRuntimeError("material_height", "无法确认角色脚底和身高。")
    return point.xyz[2] > feet_z + height*6/5


def aim_point(point):
    # Mistletoe anchors are at the roots, sometimes below the walking
    # surface. Use the same point above the soil for planning and aiming.
    x, y, z = point.xyz
    return (x, y, z+20) if point.item == 41030001 else point.xyz


# Focus is a different world/input mode. Never press again to "refresh" a hold.
# Both key edges use the game's non-override layer, as in KEY_CLICK.
_FRAME = """
local sp=_SP
local mm=sp.ModuleManager
local ctx=sp.CameraSystem.cppCameraSystem
local gs=UE.UGameplayStatics
local pc=gs.GetPlayerController(ctx,0)
local me=gs.GetPlayerCharacter(ctx,0)
local f=sp.GetSPGameSystem(UE.USPCharacterInfoFacade.StaticClass())
local battle=sp.GetSPGameSystem(UE.USPEnterExitBattleSystem.StaticClass())
local ok,pawn=f:GetCurrentCharacterPawnID()
local alive,hp=f:GetCharacterHealthInfo()
if not ok or pawn~=PAWN or not alive or not hp or hp<=0
 or not pc or pc.bShowMouseCursor~=false or not me or not me:IsLocallyControlled()
 or not me:IsPlayerControlled() or gs.GetPlayerPawn(ctx,0)~=me
 or gs.GetCurrentLevelName(ctx,true)~='SP_OW_Main' or gs.IsGamePaused(ctx)~=false
 or battle:IsRoleTransitioning()~=false or f:GetIsInFight()~=false or battle:IsInBattleProcess()~=false
 then return 'blocked' end
local inp=mm:GetSubModule('InputSystem')
local sys=inp.SubSystems.InputSystem
local states=sp.DataManager.DataEnumTypeConfig.InputState
local mode=inp:GetCurrentInputState()
local keys=sys.ActionNameToLogicKeyByInputStateMap[mode]
local left=UE.ELogicKey.LK_Key_Mouse0
local normal=mode==states.BigWorldNormal and keys and keys.EnterAbsorb==left
 and sp.WorldStateSystem:GetCurrentWorldState()==UE.EWorldState.EWS_Normal
local focus=mode==states.Focus and keys and keys.ExitAbsorb==left
if not left or not (normal or focus) then return 'blocked' end
local w=mm:GetSubModule('CollectionObjectSystem').SubSystems.WorldCollectionSystem
local id=TARGET
local cfg=w.WorldCollectObjTable[id]
local b=w.StaticServerItemMap[id]
local stat=tonumber(w.CollectionStatisticsStatus[id])
local n=mm.CurrentModule.SubModules.PlayerDetailDataModule:GetItemCount(ITEM)
local v=me:K2_GetActorLocation()
local cap=me.CapsuleComponent
local hh=cap and cap:GetScaledCapsuleHalfHeight()
if type(hh)~='number' or not (hh>0 and hh<math.huge) then return 'blocked' end
if not cfg or cfg.TemplateID~=TEMPLATE or cfg.BlockID~=BLOCK or not n or n<0
 or cfg.PosX~=PX or cfg.PosY~=PY or cfg.PosZ~=PZ
 or (b and (tonumber(b.cfg_id)~=cfg.TemplateID or tonumber(b.block_id)~=cfg.BlockID))
 then return 'blocked' end
local status=b and tonumber(b.status) or -1
local available=status==1 and (stat==nil or stat==1)
local phase=normal and 'normal' or 'focus'
local held=sys.IsAbsorbingState==true
local cam=gs.GetPlayerCameraManager(ctx,0)
local c=cam:GetCameraLocation()
local r=cam:GetCameraRotation()
local line=table.concat({phase,held and 1 or 0,n,status,stat or -1,v.X,v.Y,v.Z,c.X,c.Y,c.Z,r.Yaw,r.Pitch,2*hh},',')
ACTION
return line
"""
_PRESS = """
if ITEM==41030004 or not (cfg.PosZ>(v.Z-hh)+(2*hh)*6/5) then return 'contact_required' end
local obj=w.CollectionObjList[id]
if not normal or sys.IsAbsorbingState~=false or not available or pc:IsMoveInputIgnored()
 or pc:IsLookInputIgnored() or n~=BASE or (v.X-X0)^2+(v.Y-Y0)^2+(v.Z-Z0)^2>25 then return 'blocked' end
if not obj or obj.ServerID~=id or obj.TemplateID~=cfg.TemplateID or obj.BlockID~=cfg.BlockID
 or obj.IsCreated~=true or obj.IsDeActive~=false or obj.IsServerUnlocked~=true or obj.CollectStatus~=1
 then return 'not_ready' end
inp:SimulateLogicKeyInput(left,1,1,false,UE.ESPInputTriggerType.Pressed)
"""


@dataclass(frozen=True)
class Frame:
    mode: str
    held: bool
    count: int
    status: int
    stat: int
    position: tuple
    camera: tuple
    yaw: float
    pitch: float
    height: float

    def high(self, point):
        return high_target(point, self.position[2]-self.height/2, self.height)

    @property
    def idle(self):
        return self.mode == "normal" and not self.held

    @property
    def available(self):
        return self.status == 1 and self.stat in (-1, 1)

    def error(self, xyz):
        dx, dy, dz = (a-b for a, b in zip(xyz, self.camera))
        yaw = degrees(atan2(dy, dx)) - self.yaw
        pitch = degrees(atan2(dz, hypot(dx, dy))) - self.pitch
        return (pitch+180) % 360-180, (yaw+180) % 360-180


def _parse(text):
    fields = text.split(",") if isinstance(text, str) else []
    if (len(fields) != 14 or fields[0] not in ("normal", "focus") or fields[1] not in ("0", "1")):
        raise TargetRuntimeError("grab_state", "无法确认当前角色、抓取绑定或采集物状态。")
    try:
        n, status, stat = map(int, fields[2:5])
        values = tuple(map(float, fields[5:]))
        if n < 0 or values[-1] <= 0 or not all(isfinite(v) for v in values):
            raise ValueError
    except ValueError as exc:
        raise TargetRuntimeError("grab_state", "抓取观测无效。") from exc
    return Frame(fields[0], fields[1] == "1", n, status, stat, values[:3], values[3:6], *values[6:])


def _line(point, pawn, before=None):
    values = dict(PAWN=pawn, TARGET=point.id, ITEM=point.item, TEMPLATE=point.template, BLOCK=point.block)
    if any(type(n) is not int or n <= 0 for n in values.values()):
        raise ValueError("Invalid material identity")
    if len(point.xyz) != 3 or any(type(n) is not int for n in point.xyz):
        raise ValueError("Invalid material placement")
    values.update(zip(("PX", "PY", "PZ"), point.xyz))
    source = _FRAME.replace("ACTION", _PRESS if before else "")
    if before:
        values.update(BASE=before.count, X0=before.position[0], Y0=before.position[1], Z0=before.position[2])
    for name, value in values.items():
        source = source.replace(name, "(" + str(value) + ")")
    return ("E 300 " + " ".join(source.splitlines()) + "\n").encode("ascii")


class Grab:
    def __init__(self, guard, point, pawn):
        self.guard = guard
        self.point = point
        self.pawn = pawn
        self.read_line = _line(point, pawn)
        self.generation = guard.service["generation"]

    def _exchange(self, data, *, press):
        reply = bridge_io.exchange(self.guard.pid, data, operation="grab_press" if press else "grab_frame",
                                   kind="materials", timeout_ms=550, mutating=press)
        if (reply.get("ok") is not True or reply.get("generation", self.generation) != self.generation
                or reply.get("pid", self.guard.pid) != self.guard.pid):
            raise TargetRuntimeError("grab_session", "抓取会话已变化。")
        return reply.get("result")

    def frame(self):
        self.guard.check_manual_keys()
        return _parse(self._exchange(self.read_line, press=False))

    def bound(self):
        self.guard.bound()
        if background_camera._status(self.guard.pid)["generation"] != self.generation:
            raise TargetRuntimeError("grab_session", "抓取桥接已变化。")

    def release(self):
        # Cancellation must not suppress an owned release.
        failure = None
        rec = current()
        for attempt in (1, 2):
            try:
                self.bound()
                if rec is not None:
                    rec.mark("grab_release", release_attempt=attempt)
                reply = bridge_io.exchange(self.guard.pid, b"KEY_RELEASE LK_Key_Mouse0 450\n",
                                           operation="grab_release", kind="materials",
                                           timeout_ms=800, mutating=True)
                if (reply.get("ok") is True and reply.get("released") is True
                        and reply.get("command") == "key_release" and reply.get("key") == "LK_Key_Mouse0"):
                    if rec is not None:
                        rec.mark("grab_released", release_attempt=attempt)
                    return
            except TargetRuntimeError as exc:
                failure = exc
        raise TargetRuntimeError("grab_release_unknown", "未确认抓取左键已松开，停止后续输入。") from failure

    def _mark_changes(self, rec, baseline, frame):
        # Credit and disappearance can arrive in different frames, including after release.
        if not self._credit_seen and frame.count > baseline:
            self._credit_seen = True
            rec.mark("grab_credit", count=frame.count, gained=frame.count-baseline)
        if not self._instance_seen and not frame.available:
            self._instance_seen = True
            rec.mark("grab_instance_changed", status=frame.status, stat=frame.stat)

    def hold(self, before, trace=None):
        """Return a reason only. The caller must independently audit bag and instance."""
        if not before.high(self.point):
            return "contact_required"
        press = _line(self.point, self.pawn, before)
        moved_look = False
        active = False
        owned = False
        rec = current()
        self._credit_seen = self._instance_seen = False
        try:
            self.bound()
            self.guard.check_manual_keys()
            if rec is not None:
                rec.mark("grab_press", count=before.count, distance_cm=dist(before.position, self.point.xyz))
            started = monotonic()
            owned = True  # An unacknowledged press may already have been applied.
            result = self._exchange(press, press=True)
            if result in ("blocked", "not_ready", "contact_required"):
                owned = False
                if rec is not None:
                    rec.mark("grab_press_ack", accepted=False, reason=result)
                if result == "contact_required":
                    return result
                if result == "not_ready":
                    return "instance_not_ready"
                raise TargetRuntimeError("grab_changed", "按下前状态变化，未提交抓取。")
            _parse(result)
            if rec is not None:
                rec.mark("grab_press_ack", accepted=True)
            while True:
                sleep(.04)
                now = self.frame()
                elapsed = monotonic() - started
                dp, dy = now.error(aim_point(self.point))
                if rec is not None:
                    if not active and now.mode == "focus" and now.held:
                        rec.mark("grab_focus", yaw_error_deg=dy, pitch_error_deg=dp)
                    self._mark_changes(rec, before.count, now)
                if trace:
                    trace(elapsed, now, dp, dy)
                if now.count > before.count:
                    return "bag_increased"
                if not now.available:
                    return "instance_changed"
                if elapsed >= 4 or dist(now.position, before.position) > 15:
                    return "no_pickup"
                if now.mode != "focus" or not now.held:
                    if active or elapsed > .9:
                        return "focus_lost"
                    continue
                active = True
                error = max(abs(dp), abs(dy))
                if error < .65:
                    continue
                if error > FOCUS_LIMIT_DEG:
                    # A transient shoulder-camera transition may settle on its own.
                    # Do not steer a large discrepancy or delay a usable Focus frame.
                    if elapsed < .42:
                        continue
                    return "aim_changed"
                self.guard.check_manual_keys()
                if rec is not None and not moved_look:
                    rec.mark("grab_first_adjust", yaw_error_deg=dy, pitch_error_deg=dp)
                moved_look = True
                self.guard.send("look", (quantize_look(dp/6), quantize_look(dy/10)))
        finally:
            if owned:
                try:
                    self.release()
                finally:
                    if moved_look:
                        self.bound()
                        self.guard.send("look", (0., 0.))

    def run(self, session, trace=None):
        if self.point.item == SNAIL:
            return "contact_required"
        rec = current()
        if rec is not None:
            rec.mark("grab_observe")
        first = self.frame()
        if not first.idle:
            raise TargetRuntimeError("grab_busy", "进入采集前已有其他瞄准操作。")
        if not first.available:
            return "instance_changed"
        if not first.high(self.point):
            return "contact_required"
        x, y, z = aim_point(self.point)
        horizontal = dist(first.position[:2], (x, y))
        if horizontal < 80 or dist(first.position, self.point.xyz) > MAX_RANGE_CM:
            return "outside_range"
        pitch = degrees(atan2(z-first.position[2]-45, horizontal))
        if abs(pitch) > 65:
            return "outside_range"
        # Normal camera stops at +35 degrees. Fine aim in Focus can continue above it.
        pitch = min(34., max(-45., pitch))
        yaw = degrees(atan2(y-first.position[1], x-first.position[0]))
        aligned = max(abs(wrap(yaw-first.yaw)), abs(wrap(pitch-first.pitch))) <= SETUP_TOLERANCE_DEG
        skip_turn = aligned and self.guard.camera and max(map(abs, first.error((x, y, z)))) <= FOCUS_LIMIT_DEG
        if rec is not None:
            rec.mark("grab_aim_start", skipped=skip_turn, yaw_error_deg=wrap(yaw-first.yaw),
                     pitch_error_deg=wrap(pitch-first.pitch), distance_cm=dist(first.position, self.point.xyz))
        if skip_turn:
            # Keep the same compact-HUD, window and service checks even when we
            # can skip the precision controller and its extra camera settling reads.
            background_camera.BackgroundCamera(session, auto_release_alt=False).check()
        else:
            session.turn_camera(Turn(mode="point", x=x, y=y, pitch=pitch, tolerance=SETUP_TOLERANCE_DEG),
                                auto_release_alt=False)
        if rec is not None:
            rec.mark("grab_turn_end", skipped=skip_turn)
        before = self.frame()
        if rec is not None:
            rec.mark("grab_aim_end", skipped=skip_turn, yaw_error_deg=wrap(yaw-before.yaw),
                     pitch_error_deg=wrap(pitch-before.pitch))
            self._credit_seen = self._instance_seen = False
            self._mark_changes(rec, first.count, before)
        if not before.idle or dist(first.position, before.position) > 5:
            raise TargetRuntimeError("grab_changed", "瞄准时角色状态或位置已改变。")
        if not before.available or before.count != first.count:
            return "instance_changed"
        if skip_turn and max(map(abs, before.error((x, y, z)))) > FOCUS_LIMIT_DEG:
            return "aim_changed"
        reason = self.hold(before, trace)
        deadline = monotonic()+1.2
        while monotonic() < deadline:
            frame = self.frame()
            if rec is not None:
                self._mark_changes(rec, before.count, frame)
            if frame.idle:
                if rec is not None:
                    rec.mark("grab_idle", count=frame.count, reason=reason)
                return reason
            sleep(.04)
        raise TargetRuntimeError("grab_not_idle", "释放后未确认退出瞄准，停止后续输入。")
