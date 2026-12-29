"""Offline game-controller tests. No desktop input or live game calls."""
from types import SimpleNamespace
from unittest.mock import Mock
import pytest

from plans.silver_city.src.services import menu_cursor, bridge_io
from plans.silver_city.src.services.growth.reader import Reader


@pytest.mark.parametrize("event", [
    "b.OnClicked:Broadcast()", "button.OnClicked:Broadcast()", "nav:ExecuteSystemJump(13404)",
    "a:JumpToTabUseIndex(index)",
])
def test_background_menu_guards_both_edges_of_dispatch(event):
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute("""
pc={bShowMouseCursor=false}
_SP={GetWorld=function()return {} end}
UE={UGameplayStatics={GetPlayerController=function()return pc end}}
calls=0
local function click()
 assert(pc.bShowMouseCursor)
 calls=calls+1
 pc.bShowMouseCursor=false
end
b={OnClicked={Broadcast=click}}
button=b
nav={ExecuteSystemJump=click}
a={JumpToTabUseIndex=click}
""")
    script = menu_cursor.protected("if blocked then return 'blocked' end "+event+" return 'sent'")
    lua.execute("blocked=true")
    assert lua.execute(script) == "blocked" and not lua.globals().pc.bShowMouseCursor
    lua.execute("blocked=false")
    assert lua.execute(script) == "sent" and lua.globals().pc.bShowMouseCursor
    lua.execute("pc=nil")
    assert lua.execute(script) == "X/cursor" and lua.globals().calls == 1


def test_transition_poll_never_resends_and_releases_world(monkeypatch):
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    lua.execute("""
pc={bShowMouseCursor=false}
state,mode=5,19
_SP={GetWorld=function()return {} end,NetWork={GetPlayerUID=function()return 98 end},
     WorldStateSystem={GetCurrentWorldState=function()return state end},
     ModuleManager={CurrentModule={SubModules={InputSystem={GetCurrentInputState=function()return mode end}}}}}
UE={EWorldState={EWS_Normal=1,EWS_Fight=2},UGameplayStatics={GetPlayerController=function()return pc end}}
""")
    monkeypatch.setattr(menu_cursor, "sleep", lambda _: None)
    values = []

    def request(query, *, write):
        assert write and "Broadcast" not in query and "ExecuteSystemJump" not in query
        if values:
            lua.execute("state,mode=1,1 pc.bShowMouseCursor=false")
        result = lua.execute(query)
        values.append(lua.globals().pc.bShowMouseCursor)
        return result

    menu_cursor.settle(SimpleNamespace(uid="98", request=request), "world")
    assert values == [True, False, False, False, False]


def test_reader_protects_menu_transitions_in_both_focus_states(monkeypatch):
    target = Mock(binding=SimpleNamespace(pid=42, hwnd=43))
    target.is_foreground.return_value = target.is_minimized.return_value = False
    bus = Mock(return_value=dict(ok=True, pid=42, generation=1, lua_ready=True, payload=dict(id="silver_city"),
                                 result="sent"))
    monkeypatch.setattr(bridge_io, "exchange", bus)
    settle = Mock()
    monkeypatch.setattr(menu_cursor, "settle", settle)
    reader = Reader(target, uid="98")
    body = "b.OnClicked:Broadcast() return 'sent'"
    reader.request("return 'read'")
    assert b"keepMenuCursor" not in bus.call_args.args[1]
    reader.request(body, write=True, transition="menu")
    assert b"keepMenuCursor" in bus.call_args.args[1]
    settle.assert_called_once_with(reader, "menu")
    target.is_foreground.return_value = True
    reader.request(body, write=True, transition="world")
    settle.assert_called_with(reader, "world")
    target.is_minimized.return_value = True
    reader.request(body, write=True, transition="menu")
    target.ensure_available.assert_called()
    target.binding.hwnd += 1
    with pytest.raises(ValueError):
        reader.request(body, write=True, transition="world")
    assert settle.call_count == 3
