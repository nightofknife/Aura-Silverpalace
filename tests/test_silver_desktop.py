"""Desktop boundaries: no window creation, live calls, input or account access."""
import json
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

import pytest

from desktop import atlas, training, worker
from plans.silver_city.src.services.combat.solo import SoloOptions
from packages.aura_core.scheduler.operation_scope import OperationScope
from plans.silver_city.src.services.coffee_public import CoffeeUI


@pytest.mark.parametrize("name,mode,expected", [
    ("coffee","自动打关",False), ("coffee","自动刷任务",True), ("coffee","峰值营业刷分",False),
    ("vine","通关模式",False), ("vine","单局模式",False), ("vine","领奖模式",True),
])
def test_modes_require_explicit_cost_confirmation(name, mode, expected):
    args = {"mode":mode}
    if expected:
        with pytest.raises(ValueError):
            worker.check_input(name, args)
    assert worker.check_input(name, args, expected)["mode"] == mode


@pytest.mark.parametrize("name,args", [
    ("coffee",{"stage":True}), ("coffee",{"times":-1}), ("coffee",{"target":0}),
    ("vine",{"stage":200}), ("vine",{"auto_retry":1}), ("vine",{"copies":101}),
    ("resume",{"copies":1}), ("check",{"code":"x"}), ("unknown",{}),
])
def test_reject_bad_request_before_connection(name, args):
    with patch.object(worker,"probe",side_effect=AssertionError), pytest.raises(ValueError):
        worker.execute(dict(command=name,args=args,confirmed=True))


def test_peak_claim_needs_boolean_approval():
    args={"mode":"峰值营业刷分","settlement":"领取","metric":"分数","target":3000}
    with pytest.raises(ValueError):
        worker.check_input("coffee",args,1)
    assert worker.check_input("coffee",args,True)["target"]==3000


@pytest.mark.parametrize("foreground", [True, False])
def test_coffee_uses_public_session_without_legacy_probe(foreground):
    window = MagicMock()
    window.is_foreground.return_value = foreground
    window.is_minimized.return_value = False
    args = {"mode": "自动刷任务", "stage": 7, "times": 10}
    with patch.object(worker, "probe", side_effect=AssertionError("legacy probe")), \
            patch.object(worker.SilverCityWindow, "create", return_value=window), \
            patch.object(worker, "runtime", side_effect=AssertionError("unrelated runtime")), \
            patch.object(worker, "CoffeeTask") as task:
        task.return_value.run.return_value = dict(reason="count_reached", rounds=10, claims=10, stamina_spent=200)
        result = worker.execute(dict(command="coffee", args=args, confirmed=True))
    assert result["stamina_spent"] == 200 and result["claims"] == 10
    assert task.call_args.args[0].target is window
    assert task.return_value.run.call_args.kwargs["times"] == 10


TRAINING = dict(category="手法积累",stage="英雄的道路",difficulty=3,target=3)


def test_combat_catalog_and_consumption_confirmation():
    catalog = training.catalog()
    assert [len(stages) for stages in catalog["categories"].values()] == [3,7,8,6,1]
    assert catalog["categories"]["重案回顾"] == ["告别与焚毁"] and catalog["price"] == 30
    assert catalog["rules"] == {"重案回顾":dict(price=60, multiplier=1, limit=3, difficulty=2, autoSkill=False)}
    assert catalog["tiers"][2] == "三阶"
    for confirmed in (None, False, 1, "true"):
        with pytest.raises(ValueError):
            worker.check_input("training",TRAINING,confirmed)
    assert worker.check_input("training",TRAINING,True) == dict(TRAINING, options=SoloOptions())


@pytest.mark.parametrize("changes", [
    {"category":"日常筹备"}, {"category":"重案回顾"}, {"stage":"永恒与瞬息"}, {"stage":1},
    {"target":0}, {"target":True}, {"target":"3"}, {"target":3.0}, {"target":2**31},
    {"difficulty":True}, {"difficulty":0}, {"difficulty":7}, {"auto_parry":1}, {"auto_dodge":"false"},
    {"multiplier":2}, {"times":3}, {"auto_interrupt":True}, {"node":"other"},
])
def test_training_rejects_invalid_values_before_connection(changes):
    with patch.object(worker,"probe",side_effect=AssertionError), pytest.raises(ValueError):
        worker.execute(dict(command="training",args={**TRAINING,**changes},confirmed=True))


@pytest.mark.parametrize("foreground,minimized", [(True, False), (False, False), (False, True)])
def test_current_fight_cannot_enter_or_claim_a_training_stage(foreground, minimized):
    with pytest.raises(ValueError):
        worker.check_input("combat",TRAINING,True)
    session=MagicMock()
    session.target.binding.pid=17
    session.target.is_minimized.return_value=minimized
    session.target.is_foreground.return_value=foreground
    with patch.object(worker,"probe",side_effect=AssertionError("legacy status")), \
            patch.object(training.SilverCityWindow,"create",return_value=session.target), \
            patch.object(training.SilverCityBridgeAdapter,"open_session",side_effect=AssertionError), \
            patch.object(training,"run_training",side_effect=AssertionError), \
            patch.object(training,"run_combat",return_value=dict(reason="outside_fight",frames=13,sent={})) as solo:
        result=worker.execute(dict(command="combat",args=dict(auto_dodge=False)))
    assert "未操作领奖" in result["message"]
    assert solo.call_args.args[1] == SoloOptions(auto_dodge=False)
    assert solo.call_args.args[0] is session.target
    session.target.focus.assert_not_called()


def test_current_fight_rejects_changed_client():
    target=MagicMock()
    target.binding.pid=28
    with patch.object(training.SilverCityWindow,"create",return_value=target), \
            patch.object(training,"run_combat") as solo, pytest.raises(RuntimeError,match="游戏进程已变化"):
        training.execute("combat",worker.config(),17,dict(options=SoloOptions()),None)
    solo.assert_not_called()


@pytest.mark.parametrize("foreground", [True, False])
def test_worker_reports_partial_rewards_and_does_not_require_vine_runtime(foreground):
    session=MagicMock()
    session.target.binding.pid=73
    session.target.is_minimized.return_value=False
    session.target.is_foreground.return_value=foreground
    def run(s, **kw):
        assert s is session and kw["options"]==SoloOptions(auto_ultimate=False)
        assert kw["target"]==3 and kw["stage"]=="英雄的道路" and kw["difficulty"]==3
        kw["progress"](dict(phase="settled",copies=2,target=3,energy_spent=60,rounds=1,multiplier=2))
        return dict(reason="insufficient_energy",rounds=1,energy_spent=60,copies=2,target=3)
    with patch.object(worker,"probe",return_value=dict(connected=True,pid=73)), \
            patch.object(training.SilverCityBridgeAdapter,"open_session",return_value=session), \
            patch.object(worker,"runtime",side_effect=AssertionError), \
            patch.object(training,"run_training",side_effect=run),patch.object(worker,"send") as emit:
        result=worker.execute(dict(command="training",args=dict(TRAINING,auto_ultimate=False),confirmed=True))
    assert "2/3" in emit.call_args.kwargs["message"]
    assert "精力不足" in result["message"] and "60 精力" in result["message"]
    session.close.assert_called_once()


def test_status_includes_bridge_denial():
    probe=MagicMock()
    probe.return_value.status.return_value={"target_pid":123,"reason":"bridge_access_denied",
                                           "version":"1.0.0.36","available":False}
    with patch.object(worker,"SilverInfoService",probe):
        s=worker.execute(dict(command="status"))
        assert s["pid"]==123 and not s["connected"] and s["reason"]=="bridge_access_denied"


def test_stop_before_start_and_in_coffee():
    stop=Event()
    stop.set()
    with patch.object(worker,"probe",side_effect=AssertionError):
        assert worker.run_one(dict(command="coffee"),stop)[0]=="stopped"
    stop.clear()
    client = CoffeeUI(MagicMock())
    with OperationScope(cancel_check=stop.is_set).activate():
        stop.set()
        with pytest.raises(worker.asyncio.CancelledError):
            client.send("balance")


@pytest.fixture
def vine_worker():
    game=MagicMock()
    target=MagicMock()
    target.binding.pid=32
    target.is_minimized.return_value=target.is_foreground.return_value=False
    with patch.object(worker,"probe",side_effect=AssertionError("legacy status")), \
            patch.object(worker,"runtime") as preflight,patch.object(worker.SilverCityWindow,"create",return_value=target), \
            patch.object(worker,"RedVineTask",return_value=game):
        yield game, target, preflight


def test_resume_only_skips(vine_worker):
    game, target, preflight = vine_worker
    row = {"round_id": 10106}
    session = game.session.return_value
    def resume():
        session.__enter__.assert_called_once()
        session.__exit__.assert_not_called()
        return [{"round_id": 10105}, row]
    game.resume_saved.side_effect = resume
    def finish(*_):
        session.__exit__.assert_not_called()
        return "confirmed activity", 0
    game.finish.side_effect = finish
    assert worker.execute({"command":"resume", "confirmed":True})["claims"] == 0
    preflight.assert_called_once()
    target.operation.assert_called_once()
    game.session.assert_called_once_with(paid=False)
    game.resume_saved.assert_called_once_with()
    game.finish.assert_called_once_with(row, 0)
    game.return_to_world.assert_called_once_with("confirmed activity")
    session.__exit__.assert_called_once_with(None, None, None)
    game.run.assert_not_called()


def test_failed_resume_closes_session_without_settling(vine_worker):
    game, _, _ = vine_worker
    game.resume_saved.side_effect = RuntimeError("unconfirmed")
    with pytest.raises(RuntimeError, match="unconfirmed"):
        worker.execute({"command":"resume"})
    game.session.assert_called_once_with(paid=False)
    game.session.return_value.__exit__.assert_called_once()
    game.resume_saved.assert_called_once()
    game.finish.assert_not_called()


@pytest.mark.parametrize("mode", ["通关模式", "单局模式", "领奖模式"])
def test_vine_uses_task_session_without_legacy_probe(vine_worker, mode):
    game, _, preflight = vine_worker
    args = dict(mode=mode, stage=101, times=1, copies=2, auto_retry=True)
    paid = mode == "领奖模式"
    game.run.return_value = dict(reason="count_reached" if paid else "completed", rounds=1,
                                 claims=int(paid), stamina_spent=10 if paid else 0, retries=0)
    summary = worker.execute(dict(command="vine", args=args, confirmed=paid))
    preflight.assert_called_once()
    game.run.assert_called_once_with(**args)
    game.resume_saved.assert_not_called()
    assert summary["claims"] == int(paid) and summary["stamina_spent"] == (10 if paid else 0)


def test_vine_rejects_payment_before_preflight(vine_worker):
    game, _, preflight = vine_worker
    with pytest.raises(ValueError, match="空闲行程"):
        worker.execute(dict(command="vine", args={"mode":"领奖模式"}, confirmed=1))
    preflight.assert_not_called()
    game.run.assert_not_called()


def test_chests_ambiguous_sizes_and_conflicts_stay_visible():
    rows = [dict(id=i,block_id=10,kind=k,source="箱体") for i,k in enumerate(["a","a","b","c"])]
    progress={(10,11):(1,2),(10,13):(1,1),(10,14):(1,1)}
    report=atlas.annotate_boxes(rows,"3133",progress)
    assert report["opened_ids"]==[0] and report["unknown_ids"]==[2,3]
    assert atlas.annotate_boxes(rows,"3?33",progress)["excluded"]==0
    assert atlas.annotate_boxes(rows,"3333",progress)["excluded"]==0
    assert atlas.annotate_boxes(rows,"3133",{})["excluded"]==0


def test_maps_roundtrip_from_bundled_coordinates(tmp_path):
    source=json.loads((worker.PLAN/"data/collection-atlas/coordinates.json").read_text("utf8"))
    folder=tmp_path/"地图"
    folder.mkdir()
    for key,title in atlas.NAMES.items():
        payload=atlas.static_data(source,key)
        (folder/(title+".html")).write_text(atlas.PREFIX+atlas.encode(payload)+"</script>",encoding="utf8")
    def read_collections(_,items,rumors):
        return ["A"]*len(items)+["N"]*len(rumors),{}
    with patch.object(atlas.silver_collections,"capture",read_collections):
        info=atlas.refresh(tmp_path,"collections",0)
        assert info["total"]==info["remaining"]==3052
    with patch.object(atlas.silver_chests,"read_snapshot",return_value=("1"*416,{})):
        info=atlas.refresh(tmp_path,"chests",0)
        assert info["remaining"]==416 and info["unknown"]==0
    current=tmp_path/"本地数据/宝箱地图·当前进度.html"
    snapshot=current.read_bytes()
    with patch.object(atlas.silver_chests,"read_snapshot",return_value=("?"*416,{})),pytest.raises(ValueError):
        atlas.refresh(tmp_path,"chests",0)
    assert current.read_bytes()==snapshot
    assert all("snapshot" not in atlas.load(f)[1] for f in folder.glob("*.html"))


def test_vine_reports_travel_and_confirmed_settlement_on_return_error():
    from plans.aura_base.src.platform.contracts import TargetRuntimeError

    with patch.object(worker, "send") as send:
        for event in ("vine_travel", "vine_landed", "vine_entered", "vine_returning", "vine_world_returned"):
            worker.vine_event({"event": event})
        assert send.call_count == 5
        assert "已恢复大世界控制" in send.call_args.kwargs["message"]
    stats = dict(rounds=3, claims=2, stamina_spent=10, state="return_unconfirmed")
    error = TargetRuntimeError("red_vine_return", "未确认", {"red_vine": stats})
    with patch.object(worker, "execute", side_effect=error):
        status, reply = worker.run_one(dict(command="vine"), Event())
    assert status == "error"
    assert "已完成 3 局" in reply["message"] and "领奖 2 次" in reply["message"]
    assert "消耗 10 点" in reply["message"]
