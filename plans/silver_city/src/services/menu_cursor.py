"""Keep background UMG transitions in game cursor mode. Never move the desktop pointer."""
from time import monotonic, sleep


# Run inside the same game-thread operation as the UI event. In particular,
# world preflight must still see the original controller state before the event.
_GUARD = """
local function keepMenuCursor()
 local world=_SP.GetWorld()
 local pc=world and UE.UGameplayStatics.GetPlayerController(world,0)
 if not pc or type(pc.bShowMouseCursor)~='boolean' then return false end
 if not pc.bShowMouseCursor then pc.bShowMouseCursor=true end
 return pc.bShowMouseCursor==true
end
"""

# The bridge accepts a fixed set of actions in the growth and reward queries.
# The guard lives at transport time so read-only versions never write the flag.
_EVENTS = ("button.OnClicked:Broadcast()", "b.OnClicked:Broadcast()",
           "nav:ExecuteSystemJump(13404)", "nav:ExecuteSystemJump(21001)", "nav:ExecuteSystemJump(22001)",
           "a:JumpToTabUseIndex(index)")


def protected(script):
    if not any(event in script for event in _EVENTS):
        return script
    for event in _EVENTS:
        if event in script:
            script = script.replace(event, " if not keepMenuCursor() then return 'X/cursor' end "
                                    + event + " keepMenuCursor() ")
    return _GUARD + script


def settle(reader, destination):
    """Poll through the transition only. Never resend the triggering action."""
    if destination not in ("world", "menu") or not reader.uid.isdecimal():
        raise ValueError("无法确认菜单切换目标")
    query = _GUARD + f"local leaving={'true' if destination == 'world' else 'false'} " + f"""
if tostring(_SP.NetWork:GetPlayerUID())~='{reader.uid}' then return 'X/account' end
local state=_SP.WorldStateSystem:GetCurrentWorldState()
local mode=_SP.ModuleManager.CurrentModule.SubModules.InputSystem:GetCurrentInputState()
if state==UE.EWorldState.EWS_Fight then return 'X/combat' end
if leaving and state==UE.EWorldState.EWS_Normal and mode==1 then return 'done' end
if not keepMenuCursor() then return 'wait' end
if not leaving and state==9 and mode==13 then return 'done' end
return 'wait'
"""
    deadline = monotonic() + 2.0
    stable = 0
    while monotonic() < deadline:
        value = reader.request(query, write=True)
        stable = stable + 1 if value == "done" else 0
        if stable >= 4:
            return
        sleep(.006)
