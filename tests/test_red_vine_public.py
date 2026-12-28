"""Offline AuraHost contract checks. No game, native input or live pipe."""
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services.red_vine import live, public_query as wire
from plans.silver_city.src.services.red_vine.modes import RedVineTask, SINGLE, FARM
from plans.silver_city.src.services import public_host


@pytest.fixture
def pair(monkeypatch):
    target = MagicMock()
    target.binding.pid = 111
    target.binding.hwnd = 222
    target.operation.side_effect = nullcontext
    target.is_foreground.return_value = target.is_minimized.return_value = False
    host = Mock(info=dict(read_methods=['red_vine.read'], write_methods=['red_vine.act'],
                          held_actions=[], control_active=False, write_ready=True, control_ready=True))
    factory = Mock(side_effect=lambda *_: nullcontext(host))
    monkeypatch.setattr(live, "PublicHost", factory)
    monkeypatch.setattr(live, "_host_pid", lambda: 333)
    return live.Live(target, Mock()), host, factory


def test_compatibility_and_method_registration():
    assert "2026-12-28.31" in public_host.SUPPORTED_SCHEMAS
    assert "2026-12-28.32" in public_host.SUPPORTED_SCHEMAS
    assert "red_vine.act" in public_host._WRITES and "red_vine.read" not in public_host._WRITES


@pytest.mark.parametrize("page,expected", [
    ("main|view|209|1|0|1|101|", True),
    ("wait/UMG_CoffeeMake_Main_C", False),
    ("wait/UMG_Balatro_Shop_C", True),
])
def test_check_host_is_read_only(pair, page, expected):
    from tools.play_red_vine import check_host
    client, host, _ = pair
    host.info["schema_version"] = "2026-12-28.32"
    host.request.side_effect = [dict(op="page", result=page),
                                dict(op="table", result="shop|view|10616|40710|19|")]
    result = check_host(client.target)
    assert result["recognized"] is expected
    assert result["schema"] == "2026-12-28.32"
    assert all(c.args[0] == "red_vine.read" for c in host.request.call_args_list)


@pytest.mark.parametrize("field,value", [("read_methods", []), ("write_methods", []),
                                         ("control_ready", False), ("control_active", True),
                                         ("held_actions", ["movement"]), ("write_ready", False)])
def test_missing_or_busy_host_cannot_start(pair, field, value):
    client, host, _ = pair
    host.info[field] = value
    with pytest.raises(TargetRuntimeError):
        with client.session():
            pytest.fail("unexpected session")
    host.request.assert_not_called()


def test_free_session_has_no_legacy_fallback_or_upgrade(pair):
    client, host, factory = pair
    with client.session(False), client.session():
        with pytest.raises(TargetRuntimeError):
            with client.session(True):
                pytest.fail("upgraded free session")
        for op in ("reduce", "claim"):
            for check in (True, False):
                with pytest.raises(TargetRuntimeError):
                    client._request(wire.nav("offer",op,1,check=check),write=not check)
        with pytest.raises(ValueError):
            client._request("arbitrary")
        with pytest.raises(ValueError):
            client._request(wire.Command("unknown"),write=True)
        host.request.assert_not_called()
    factory.assert_called_once_with(111,333)
    with pytest.raises(TargetRuntimeError):
        client._request(wire.TABLE)


def test_known_paid_mode_with_matching_receipt(pair):
    client, host, _ = pair
    host.request.return_value = dict(op="nav_claim",result="sent")
    raw = "offer|win|100|10520|148648|1|1|4|5"
    with client.session(True), client.session():
        client._request(wire.nav(raw,"claim",1),write=True)
        host.request.assert_called_once_with("red_vine.act",
            {"op":"nav_claim","mode":"paid","expected":raw.encode().hex(),"arg":1},timeout=2.)
    assert client._host is None and client._mode is None


@pytest.mark.parametrize("reply", [{"op":"hand_discard","result":"sent"}, {}, {"op":"hand_pick","result":None},
                                   TargetRuntimeError("input_result_unknown","timeout"),
                                   TargetRuntimeError("public_host_rejected","scene",{"reason":"SCENE_CHANGED"})])
def test_unknown_receipt_does_not_resend(pair,reply):
    client,host,_ = pair
    host.request.side_effect=[reply]
    with client.session(), pytest.raises(TargetRuntimeError):
        client._click("run","pick","0000",index=1)
    assert host.request.call_count == 1


@pytest.mark.parametrize("expired", [dict(op="table_transition",result="wait/transition_ended"),
                                      TargetRuntimeError("input_result_unknown","timeout")])
def test_expired_transition_does_not_keep_sending_writes(pair,expired):
    client,host,_ = pair
    host.request.side_effect=[expired,dict(op="table",result="wait/deal")]
    with client.session():
        client.transition()
        assert client._request(wire.TABLE).startswith("wait/")
        assert client._request(wire.TABLE) == "wait/deal"
    assert [c.args[0] for c in host.request.call_args_list] == ["red_vine.act","red_vine.read"]


def _source(catalog, cmd):
    entry = catalog[cmd.op]
    assert entry["paid"] == (cmd.op in wire.PAID)
    assert entry["write"] == (cmd.op in wire.WRITES)
    source = entry["source"]
    for key,v in cmd.args.items():
        marker = f"@{key}@"
        assert marker in source
        source = source.replace(marker,str(v))
    assert "@" not in source
    return "local function trainingStep() " + source + " end return trainingStep()"


def test_catalog_roundtrip_and_lua_compilation():
    lua=pytest.importorskip("lupa.lua54").LuaRuntime()
    catalog=wire.catalog()
    commands=[wire.PAGE, wire.TABLE, wire.MARKET, wire.REPORT, wire.SCALE,
              wire.Command("page_transition"), wire.Command("table_transition"),
              wire.geometry("raw",[("item",1),("joker",2)]),wire.speed("stamp",1)]
    for check in (True,False):
        commands.extend(wire.nav("page",op,1,check=check) for op in wire.NAV)
        commands.extend(wire.shop("market",op,0,1,check=check) for op in wire.SHOP)
        commands.extend(wire.hand("hand","010",op,1,("成对 1级",10,2),check=check) for op in wire.HAND)
        commands.append(wire.move("market",1,0,send=not check))
    assert set(catalog) == {c.op for c in commands} and len(commands)==61
    for cmd in commands:
        source = _source(catalog,cmd)
        assert len(source.encode()) < 32700
        lua.compile(source)
        if cmd.op in wire.READS:
            assert "Broadcast(" not in source and "bShowMouseCursor=true" not in source


def test_hand_snapshot_selection_preview_and_geometry_on_public_wire(pair):
    lua=pytest.importorskip("lupa.lua54").LuaRuntime()
    from test_red_vine_live import _LUA
    from test_red_vine_live_market import _INVENTORY
    # The shop fixture starts at level 1. Keep the table fixture's level 5
    # flush so the displayed preview and the controller refer to the same hand.
    lua.execute(_LUA+"\nlocal table_levels = g.GetHandLevels\n"+_INVENTORY+
                "\ng.GetHandLevels = table_levels")
    client,host,_ = pair
    catalog=wire.catalog()

    def reply(method,params,**kwargs):
        assert params["mode"] == "free"
        op=params["op"]
        assert method == ("red_vine.read" if op in wire.READS else "red_vine.act")
        cmd=wire.Command(op,{k:v for k,v in params.items() if k not in ("op","mode")})
        return dict(op=op,result=lua.execute(_source(catalog,cmd)))
    host.request.side_effect=reply
    with client.session():
        raw=client._request(wire.MARKET)
        coords=client._request(wire.geometry(raw,[("hand",0),("hand",4)]))
        assert len(coords.split(";"))==3
        stamp,mask=client._request(wire.TABLE).rsplit("|",1)
        assert mask=="00000"
        client._act(stamp,live._snapshot(stamp),"play",(0,1,2,3,4))
        assert lua.globals().last=="Btn_Play"
        with pytest.raises(TargetRuntimeError):
            client._click(stamp,"pick",mask,index=1)
    assert all("source" not in c.args[1] for c in host.request.call_args_list)


def test_menu_on_public_wire():
    lua=pytest.importorskip("lupa.lua54").LuaRuntime()
    from test_red_vine_live import _LUA
    from test_red_vine_navigation_query import _SETTLEMENT, _ENTRANCE
    catalog=wire.catalog()
    lua.execute(_LUA + _SETTLEMENT + _ENTRANCE)
    stamp=lua.execute(_source(catalog,wire.PAGE))
    assert stamp.startswith("main|")
    assert lua.execute(_source(catalog,wire.nav(stamp,"open",check=True)))=="ready"
    assert lua.execute(_source(catalog,wire.nav(stamp,"open")))=="sent"
    assert lua.globals().last=="open"
    lua.execute("levels()")
    assert lua.execute(_source(catalog,wire.nav(stamp,"open")))=="X/page_changed"


def test_shop_and_panel_movement_on_public_wire():
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    from test_red_vine_live import _LUA
    from test_red_vine_live_market import _INVENTORY
    catalog = wire.catalog()
    lua.execute(_LUA + _INVENTORY + "\nshop_page()")
    stamp = lua.execute(_source(catalog, wire.MARKET))
    assert lua.execute(_source(catalog, wire.shop(stamp, "buy", 2, 3))) == "sent"
    assert lua.eval("events[1]") == "buy"
    lua.execute("events={} panel_drag()")
    frame = lua.execute(_source(catalog, wire.MARKET))
    assert lua.execute(_source(catalog, wire.move(frame, 1, 0))) == "ready"
    assert lua.execute(_source(catalog, wire.move(frame, 1, 0, send=True))) == "sent"
    assert lua.eval("table.concat(events,',')") == "from537,to536,update"


def test_claim_rechecks_quote_in_embedded_template():
    lua = pytest.importorskip("lupa.lua54").LuaRuntime()
    from test_red_vine_live import _LUA
    from test_red_vine_navigation_query import _SETTLEMENT
    catalog = wire.catalog()
    lua.execute(_LUA + _SETTLEMENT + "\nquantity(1,4,5)")
    stamp = lua.execute(_source(catalog, wire.PAGE))
    claim = wire.nav(stamp, "claim", 1)
    lua.execute("quantity(4,4,20)")
    assert lua.execute(_source(catalog, claim)) == "X/page_changed"
    assert lua.globals().last is None
    lua.execute("quantity(1,4,5)")
    assert lua.execute(_source(catalog, claim)) == "sent"
    assert lua.globals().last == "Btn_Currency_Light"


@pytest.mark.parametrize("mode,scope",[(SINGLE,"free"),(FARM,"paid")])
def test_mode_scopes_use_the_correct_session(pair,mode,scope,monkeypatch):
    client,host,factory=pair
    monkeypatch.setattr("plans.silver_city.src.services.red_vine.modes.LiveCampaign",
                        lambda *args: Mock(live=client))
    game=RedVineTask(client.target)
    host.request.return_value=dict(op="page", result="main|panel|100|1|1|1|101|")
    assert game.run(mode,101)["reason"] == "unfinished"
    factory.assert_called_once_with(111,333)
    assert all(c.args[1] == {"op":"page","mode":scope} for c in host.request.call_args_list)
    assert client._host is None


def test_exit_scene_rebinds_same_host_and_drops_paid_mode(pair):
    client, host, factory = pair
    host.pid = 333
    with client.session(paid=True):
        client.transition()
        client.exit_scene()
        assert client._mode == "free" and client._cursor_until == 0
        with pytest.raises(TargetRuntimeError):
            client._request(wire.nav("offer", "claim", 1), write=True)
    assert client._host is client._sessions is None
    assert [c.args for c in factory.call_args_list] == [(111, 333), (111, 333)]
    host.request.assert_not_called()


def test_busy_cursor_poll_degrades_to_read_only_but_never_replays_clicks(pair):
    client, host, _ = pair
    busy = TargetRuntimeError("public_host_rejected", "busy", {"reason":"CONTROL_BUSY"})
    host.request.side_effect = [busy, dict(op="table", result="wait/deal"), busy]
    with client.session():
        client.transition()
        assert client._request(wire.TABLE) == "wait/loading"
        assert client._request(wire.TABLE) == "wait/deal"
        with pytest.raises(TargetRuntimeError):
            client._request(wire.nav("stamp", "start", 101), write=True)
    assert [c.args[1]["op"] for c in host.request.call_args_list] == ["table_transition", "table", "nav_start"]
