"""Offline boundaries for the coffee PC host client."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import coffee_public as wire, coffee_controls as cc, coffee_query


@pytest.fixture
def pair(monkeypatch):
    target = Mock(binding=SimpleNamespace(pid=11, hwnd=22))
    target.is_minimized.return_value = target.is_foreground.return_value = False
    host = Mock(info=dict(read_methods=["coffee.read"], write_methods=["coffee.act"],
                          control_ready=True, write_ready=True, held_actions=[], control_active=False))
    monkeypatch.setattr(wire, "_host_pid", lambda: 7)
    monkeypatch.setattr(wire, "PublicHost", lambda game, owner: nullcontext(host))
    return wire.CoffeeUI(target), host


def test_free_session_refuses_claim_and_arbitrary_operation(pair):
    ui, host = pair
    with ui.session(False):
        with pytest.raises(TargetRuntimeError):
            ui.send("claim_daily")
        with pytest.raises(ValueError):
            ui.send("script")
        with pytest.raises(ValueError):
            ui.send("beans", owner="13")
    host.request.assert_not_called()


@pytest.mark.parametrize("field,bad", [("write_ready", False), ("write_methods", []),
                                        ("held_actions", [1]), ("control_active", True)])
def test_no_input_when_host_not_ready(pair, field, bad):
    ui, host = pair
    host.info[field] = bad
    with pytest.raises(TargetRuntimeError), ui.session(True):
        pytest.fail("Unexpected session")
    host.request.assert_not_called()


def test_start_once_exact_panel_without_sending_paths_or_script(pair):
    ui, host = pair
    host.request.side_effect = [
        dict(op="panels", result=f"panels|Layer,{cc.MENU},{cc.MENU}_123,14,1"),
        dict(op="start_daily", result="dispatched"),
    ]
    with ui.session(True):
        panel = ui.panel(cc.MENU)
        ui.target.is_foreground.return_value = True
        ui._request(panel, (cc.DAILY,), label="开始制作", click=True)
        host.request.assert_called_with("coffee.act", dict(mode="paid", op="start_daily", owner=123), timeout=7.)
    with ui.session(False), pytest.raises(TargetRuntimeError):
        ui.send("to_daily", panel)
    assert host.request.call_count == 2


def test_missing_claim_receipt_never_retries(pair):
    ui, host = pair
    host.request.side_effect = [
        dict(op="panels", result=f"panels|Layer,{cc.RESULT},{cc.RESULT}_123,15,1"),
        dict(op="wrong", result="dispatched"),
    ]
    with ui.session(True):
        view = ui.panel(cc.RESULT)
        with pytest.raises(TargetRuntimeError) as exc:
            cc.claim_reward(ui, view, dict(passed=True, mode="daily", stage_id=33671007,
                                          matched=12, score=2778), 20, 300)
        assert exc.value.code == "input_result_unknown"
        assert host.request.call_count == 2


@pytest.mark.parametrize("case", ["ok", "title", "page", "disabled", "lost"])
def test_close_checks_selector_button_and_receipt(pair, case):
    ui, host = pair
    name = cc.MENU + "_123"
    page = dict(kind=cc.MENU, name=name, oid="selector")
    host.read.return_value = ({}, [dict(complete=True, panels=[page])])
    widget = dict(panel_oid="selector", visible=True, enabled=True, geometry_ready=True)
    title = dict(widget, text="其他活动" if case == "title" else "咖啡工坊")
    close = dict(widget, button=True, name="Btn_ClickArea", oid="close", enabled=case != "disabled",
                 panel_oid="other" if case == "page" else "selector")
    host.request.side_effect = [
        dict(op="panels", result=f"panels|Layer,{cc.MENU},{name},14,1"),
        (dict(sample_age_ms=10), [title, close]),
        dict(executed=True, delivered=case != "lost", widget_oid="close", page_oid="selector"),
    ]
    with ui.session(False):
        if case == "ok":
            ui.close_menu()
        else:
            with pytest.raises(TargetRuntimeError):
                ui.close_menu()
    clicks = [c.args[1] for c in host.request.call_args_list if c.args[0] == "ui.activate"]
    assert clicks == ([dict(widget_oid="close")] if case in ("ok", "lost") else [])


def test_catalog_and_client_match():
    table = coffee_query.catalog()
    assert {k for k,v in table.items() if not v["write"]} == wire._READ
    assert {k for k,v in table.items() if v["write"] and not v["internal"]} == wire._WRITE
    assert {k for k,v in table.items() if v["paid"]} == {"claim_peak", "claim_daily"}
    assert all("Broadcast(" not in x["source"] for x in table.values() if not x["write"])
