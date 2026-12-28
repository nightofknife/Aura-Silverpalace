"""The weekly encounter owns three distinct scenes per round. No game is opened."""
from contextlib import nullcontext
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest
import win32api

from desktop import training, worker
from plans.aura_base.src.platform.contracts import TargetRuntimeError
from plans.silver_city.src.services import case_review as review, case_review_ui as screen
from plans.silver_city.src.services import daily_preparation as daily, training_public
from plans.silver_city.src.services.combat import SoloOptions


ARGS = dict(category="重案回顾", stage="告别与焚毁", target=3, difficulty=2)
LEVEL_COST = '消耗：<img id="icon_item_770003"/><S_White20>60</>'
PROMPT = dict(unique=True, entries=[dict(selected=True, bound=True, leaving=False, state=2,
                                         label="领取奖励", action="1")])


def selection(tier=2, balance=180):
    levels = "|".join(f"20201{i},{int(i <= 2)}" for i in range(1, 7))
    return (f"case|44665|20201|{balance}|{tier}|20201{tier}|1|60|告别与焚毁·{'一二'[tier-1]}阶"
            f"|{LEVEL_COST}|{levels}")


class Game:
    """Replay the public read/activation contract with changing scene epochs."""
    def __init__(self):
        self.phase = "levels"
        self.epoch = 14
        self.tier = 2
        self.balance = 180
        self.remaining = 3
        self.price = '消耗<img id="icon_item_770003"/> x60获取奖励'
        self.spend = 60
        self.decrement = 1
        self.fail_claim = None
        self.chosen = []
        self.actions = []
        self.calls = []
        self.walk = False
        self.assists = False
        self.reward = PROMPT
        self.windows = []
        self.report = dict(reason="outside_fight", seen=True, frames=5300, health_after=6210,
                           sent={"parry": 15, "dodge": 26, "attack": 225, "ultimate": 2}, released=True)
        self.session = MagicMock()
        t = self.session.target
        t.binding.pid, t.binding.hwnd = 313, 119
        t.is_foreground.return_value = t.is_minimized.return_value = False
        t.operation.side_effect = nullcontext
        self.info = dict(schema_version="2026-12-27.30",
                         write_methods=["input.tap", "training.act", "control.start", "control.update", "control.stop"],
                         input_tap=dict(version=1, supported=True, action_ids=[1, 2, 3, 4, 5, 6]),
                         continuous_move=dict(version=1, mode="continuous_move", supported=True, unchanged="renew_only",
                                              owns_sprint=False, min_lease_ms=20, max_lease_ms=150))

    def connect(self, game, pid):
        assert (game, pid) == (313, 177)
        self.windows.append((self.epoch, self.phase))
        return nullcontext(self)

    def read(self, *queries):
        page = dict(levels=screen.LEVELS, team=screen.TEAM, offer=screen.OFFER, won=screen.VICTORY).get(self.phase)
        values = {"scene.get":dict(map=screen.WORLD if self.phase in ("levels","team","world") else screen.ARENA,
                                  world_state={"fight":7,"reward":1,"world":1}.get(self.phase,9),
                                  in_combat=self.phase == "fight"),
                  "player.get":dict(center_cm=[300 if self.walk else 80,0,98],cursor_visible=False),
                  "camera.get":dict(rotation_deg=[0,180,0]),
                  "input.bindings":dict(game_state=dict(assist_attack=self.assists, assist_defense=False)),
                  "interaction.list":dict(entries=[]) if self.walk else self.reward,
                  "ui.panels":dict(complete=True,panels=[dict(kind=page,oid=self.phase,visible=True)] if page else [])}
        return {}, [values[n] for n in queries]

    def widget(self, params):
        assert self.phase == params["panel_oid"]
        path = params["path"]
        name = path[-1]
        text = dict(LimitCountTips=f"本周可收取奖励次数：<S_Red20>{self.remaining}</><S_White20>/3</>",
                    Txt_System="告别与焚毁", TextBlock_Title="领取奖励", Txt_Content=self.price,
                    Txt_Magnification="1").get(name)
        if name == "Text_Info":
            text = {"team":"开始战斗","offer":"领取奖励","won":"确认"}[self.phase]
        if name in ("Text_Info", "Btn_ClickArea"):
            assert path[:-1] == {"team":["Btn_StartFight"],"offer":screen.PRIMARY,"won":["Btn_Exit"]}[self.phase]
        single = name != "UMG_Popup_Slot_2"
        return dict(visible=single, enabled=True, geometry_ready=True, rect_px=[10,10,100 if single else 0,32],
                    text=text, name=name, button=name=="Btn_ClickArea", panel_oid=self.phase,
                    oid=self.phase+"-button")

    def request(self, method, params, **kw):
        if method == "session.status":
            return dict(write_ready=True, control_owned=False, control_active=False, control_faulted=False,
                        held_actions=[])
        if method == "data.batch":
            output = []
            for req in params["items"]:
                if req["method"] == "ui.widget":
                    output.append(self.widget(req["args"]))
                elif req["method"] == "scene.get":
                    output.extend(self.read("scene.get")[1])
                else:
                    assert req["method"] == "entity.nearby" and self.phase == "reward"
                    output.append(dict(rows=[dict(class_name=screen.AWARD, active=True, hidden=False,
                                                  live_position=True, position_cm=[0,0,0])]))
            return dict(sample_age_ms=1),output
        if method in ("training.read", "training.act"):
            op = params["op"]
            assert params["mode"] == "practice"
            if op == "review_levels":
                assert self.phase == "levels" and params["group"] == 20201
                value = selection(self.tier, self.balance)
            elif op == "review_session":
                value = f"session|{self.balance}|-|-"
            else:
                assert method == "training.act" and self.phase == "levels" and params["owner"] == 44665
                self.actions.append(op)
                assert params["group"] == 20201
                if op == "review_choose":
                    self.tier = params["tier"]
                    self.chosen.append(self.tier)
                    value = "picked"
                else:
                    assert op == "review_enter" and params["tier"] == self.tier
                    self.phase = "team"
                    value = "entered"
            return dict(op=op,result=value)
        if method == "input.tap":
            assert self.phase == "reward" and params == dict(action_id=1,hold_ms=60)
            self.actions.append("interact")
            self.phase = "offer"
            return dict(action_id=1,key="LK_Key_F",pressed=True,released=True,active=False,held_actions=[])
        assert method == "ui.activate" and params["widget_oid"] == self.phase+"-button"
        old = self.phase
        self.actions.append(old)
        if old == "team":
            self.epoch += 1
            self.phase = "fight"
        elif old == "offer":
            self.balance -= self.spend
            self.remaining -= self.decrement
            self.phase = "won"
            if self.fail_claim:
                raise self.fail_claim
        else:
            assert old == "won"
            self.epoch += 1
            self.phase = "levels"
        return dict(executed=True,delivered=True,widget_oid=params["widget_oid"],page_oid=old)

    def fight(self, target, options, **kwargs):
        assert self.phase == "fight" and target is self.session.target
        assert kwargs["host"] is self and kwargs["expected_epoch"] == self.epoch
        kwargs["check"]()
        self.calls.append(options)
        self.phase = "reward"
        return self.report.copy()

    def run(self, **args):
        return daily.run_training(self.session, **{**ARGS,**args})


@pytest.fixture
def game(monkeypatch):
    g = Game()
    monkeypatch.setattr(training_public, "PublicHost", g.connect)
    monkeypatch.setattr(review, "_host_pid", lambda:177)
    monkeypatch.setattr(screen, "sleep", lambda _:None)
    monkeypatch.setattr(review, "sleep", lambda _:None)
    monkeypatch.setattr(win32api, "GetAsyncKeyState", lambda _:0)
    monkeypatch.setattr(review, "_observe", lambda host:g.read("scene.get","player.get","camera.get",
                                                               "player.get","interaction.list","input.bindings"))
    monkeypatch.setattr(review, "_decode", lambda rows:NS(enemies=[1]))
    monkeypatch.setattr(review, "run_combat", g.fight)
    return g


def test_weekly_three_single_rewards_rebind_each_time(game):
    game.tier = 1
    progress = []
    result = game.run(progress=progress.append)
    assert game.chosen == [2]
    assert game.calls == [SoloOptions.basic_ultimate_only()]*3
    assert game.windows == [(14,"levels"),(15,"fight"),(16,"levels"),(17,"fight"),
                            (18,"levels"),(19,"fight"),(20,"levels")]
    assert game.actions == ["review_choose"]+["review_enter","team","interact","offer","won"]*3
    assert (result["reason"],result["rounds"],result["copies"],result["energy_spent"]) == ("completed",3,3,180)
    assert result["last"]["weekly_after"] == 0 and result["last"]["level_id"] == 202012
    assert [x["copies"] for x in progress if x["phase"]=="settled"] == [1,2,3]
    assert all(x["multiplier"]==1 for x in progress)
    assert "60 精力" in training.progress(next(x for x in progress if x["phase"]=="paid"))
    assert not game.session.key_down.called


@pytest.mark.parametrize("remaining,balance,count,reason",[
    (0,240,0,"weekly_limit"),(1,240,1,"weekly_limit"),(2,240,2,"weekly_limit"),
    (3,59,0,"insufficient_energy"),(3,60,1,"insufficient_energy"),(3,119,1,"insufficient_energy"),
    (3,120,2,"insufficient_energy"),(3,180,3,"completed")])
def test_use_only_available_weekly_rewards_and_energy(game,remaining,balance,count,reason):
    game.remaining,game.balance = remaining,balance
    result = game.run()
    assert result["reason"] == reason and result["rounds"] == result["copies"] == count
    assert game.actions.count("review_enter") == game.actions.count("offer") == count
    assert game.balance == balance-60*count
    if not count:
        assert not game.actions


def test_reject_locked_tier_without_downgrade(game):
    with pytest.raises(TargetRuntimeError,match="未解锁"):
        game.run(difficulty=3)
    assert not game.actions


def test_full_world_entry_and_walk_release(game,monkeypatch):
    game.phase,game.walk = "world",True
    def travel(page,target):
        assert game.phase == "world" and target == "20201"
        game.phase = "levels"
        return dict(status="level_select",tab_id=7,category=ARGS["category"],name=ARGS["stage"])
    monkeypatch.setattr(screen.DungeonTrip,"run",travel)
    def step(key):
        assert key=="w"
        game.walk=False
    game.session.key_down.side_effect=step
    cfg=SoloOptions(auto_dodge=False,auto_skill=True,auto_ultimate=False,auto_interrupt=True)
    result=game.run(target=1,difficulty=1,options=cfg)
    assert game.chosen == [1] and result["last"]["level_id"] == 202011
    assert game.calls==[SoloOptions(auto_dodge=False,auto_skill=False,auto_ultimate=False,cast_interval_ms=0)]
    game.session.release_all.assert_called_once()


def test_bad_reward_selection_does_not_send_f(game):
    game.reward=dict(unique=False,entries=PROMPT['entries']*2)
    with pytest.raises(TargetRuntimeError,match="其他互动项"):
        game.run(target=1)
    game.session.release_all.assert_called_once()
    assert game.actions == ["review_enter","team"]


@pytest.mark.parametrize("report",[dict(released=False),dict(health_after=0),dict(seen=False),
                                  dict(reason="menu"),dict(frames=0),dict(sent={"skill":1})])
def test_never_pay_for_unfinished_or_mismatched_battle(game,report):
    game.report.update(report)
    with pytest.raises(TargetRuntimeError,match="未核实本场"):
        game.run()
    assert "interact" not in game.actions


def test_refuse_wrong_price_even_if_claim_is_enabled(game):
    game.price=game.price.replace("60","120")
    with pytest.raises(TargetRuntimeError,match="60 精力"):
        game.run()
    assert game.balance == 180 and "offer" not in game.actions


@pytest.mark.parametrize("change",[dict(spend=0),dict(spend=120),dict(decrement=0),dict(decrement=2),
                                   dict(fail_claim=TargetRuntimeError("input_result_unknown","unknown"))])
def test_uncertain_spend_stops_without_repeating(game,change):
    vars(game).update(change)
    with pytest.raises(TargetRuntimeError) as e:
        game.run()
    assert game.actions.count("offer")==game.actions.count("review_enter")==1
    assert "claim_submitted" in e.value.detail["daily_preparation"]
    assert e.value.detail["training_progress"]["rounds"]==0


def test_stop_and_return_keys_after_walking_error(game):
    game.walk=True
    game.session.key_down.side_effect=TargetRuntimeError("interrupted","停止")
    with pytest.raises(TargetRuntimeError,match="停止"):
        game.run()
    game.session.release_all.assert_called_once()
    assert not game.actions.count("interact")


def test_natural_regeneration_at_receipt_does_not_reduce_cost(game):
    game.spend=59
    result=game.run(target=1)
    assert result["energy_spent"]==60 and game.balance==121


@pytest.mark.parametrize("text",["","剩余 1/3","本周可收取奖励次数：4/3","本周可收取奖励次数：1/4",
                                 "本周可收取奖励次数：1/3 领取",None])
def test_unexpected_limit_cannot_be_misread_as_allowance(text):
    with pytest.raises(TargetRuntimeError):
        screen.weekly_count(text)


@pytest.mark.parametrize("bad",[dict(stage="永恒与瞬息"),dict(stage="英雄的道路"),dict(difficulty=True),
                                dict(target=4),dict(target=0),dict(auto_skill=True),dict(multiplier=2)])
def test_desktop_rejects_unsupported_variants(bad):
    with pytest.raises(ValueError):
        worker.check_input("training",{**ARGS,**bad},True)


def test_desktop_passes_confirmation_and_allows_defense_choices(game,monkeypatch):
    with pytest.raises(ValueError):
        worker.check_input("training",ARGS,False)
    game.remaining=1
    monkeypatch.setattr(training.SilverCityBridgeAdapter,"open_session",lambda *a:game.session)
    result=worker.execute(dict(command="training",args=dict(ARGS,auto_parry=False),confirmed=True))
    assert result["reason"]=="weekly_limit" and "1/3" in result["message"] and "60 精力" in result["message"]
    assert game.calls==[SoloOptions(auto_parry=False,auto_skill=False,cast_interval_ms=0)]
