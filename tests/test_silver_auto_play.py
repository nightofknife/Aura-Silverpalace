"""Service-level acceptance with deterministic world state and no attached client."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from desktop import auto_play, worker
from plans.silver_city.src.services import house_purchase
from plans.silver_city.src.services.auto_play import service as api
from plans.silver_city.src.services.auto_play.journal import Journal
from plans.silver_city.src.services.growth.planner import Catalog, Role, Snapshot

ROOT = Path(__file__).resolve().parents[1]
CASES = yaml.safe_load((ROOT/"docs/pre-design/auto-play-cases.yaml").read_text(encoding="utf8"))


class Sim:
    def __init__(self, path):
        self.path = path
        self.config = SimpleNamespace(provider="bridge", target="client")
        self.key = "acct"
        self.energy = 0
        self.events = []
        self.depth = 0
        self.fault = ""
        self.state = dict(stamina=0, coins=0, securities=0, houses={}, income=False, dispatch=False,
                          daily=False, battle_pass=False, daily_points=20, daily_claimed=[11], daily_tiers=[20])
        self.target = SimpleNamespace(binding=SimpleNamespace(pid=100), operation=self.operation)
        self.reader = SimpleNamespace(target=self.target, snapshot=self.snapshot, generation=33, pid=100, hwnd=1,
                                      catalog=Catalog(1, {1001: 5000}, {}, {(4, 1): (50, 10)}, (2,), (), {}))
        self.reward_increment = 0
        self.income_increment = 0
        self.available = {20101: "ready", 20103: "ready"}

    @contextmanager
    def operation(self):
        self.depth += 1
        try:
            yield
        finally:
            self.depth -= 1

    def snapshot(self):
        return Snapshot(self.key, 1, {1: Role(1,"甲",1,0,0,2,4,1)}, {1: 10, 1001: 0})

    def open_activities(self, reader, *, before, confirmed):
        self.before, self.confirmed = before, confirmed
        return self

    def status(self):
        assert self.depth
        for h in self.state["houses"].values():
            if h["state"] == "owned":
                continue
            if h.get("requires") and self.state["houses"][h["requires"]]["state"] != "owned":
                h["state"] = "locked"
            else:
                k = "coins" if h["currency"] == 17 else "securities"
                h["state"] = "ready" if self.state[k] >= h["price"] else "funds"
        return deepcopy(self.state)

    def rewards(self, steps):
        groups = {}
        for group, actions in steps.items():
            receipts = []
            for a in actions:
                if a == "buy_property":
                    while h := house_purchase._next_house(self.status()):
                        k = "coins" if h["currency"] == 17 else "securities"
                        row = dict(action=a, id=h["id"], price=h["price"], currency=h["currency"])
                        self.before(row)
                        self.events.append(h["id"])
                        self.state[k] -= h["price"]
                        if self.fault == "title":
                            raise ValueError("产权未确认")
                        self.state["houses"][h["id"]]["state"] = "owned"
                        self.confirmed(row)
                else:
                    self.events.append(a)
                    if a == "income":
                        self.state["securities"] += self.income_increment
                    self.state[group if group != "property_income" else a] = False
                    if a == "mission":
                        self.state["daily_points"] += 10
                        self.state["daily_claimed"].append(12)
                    receipts.append(a)
            groups[group] = dict(receipts=receipts)
        return dict(groups=groups, message="已领取")

    def play(self, game, stage, cost, copies=1):
        assert self.depth and cost <= self.state["stamina"]
        self.events.append(game)
        self.state["stamina"] -= cost
        self.state["coins"] += self.reward_increment
        self.confirmed(dict(action=game, stamina_spent=cost, copies=copies))
        if self.fault == "exit":
            raise ValueError("退场未确认")
        if self.fault == "rollover":
            self.state.update(daily_points=0, daily_claimed=[], daily_tiers=[])
        if self.fault == "daily":
            self.state["daily"] = True
        return dict(claims=1, stamina_spent=cost, reason="count_reached")

    def run(self, mode="execute", **kwargs):
        return api.run_auto_play(self.config, mode, directory=self.path, confirmed=True, **kwargs)

    def book(self):
        return Journal(self.key, self.path)


@pytest.fixture
def game(tmp_path, monkeypatch):
    actor = Sim(tmp_path/"auto_play")
    monkeypatch.setattr(api.SilverCityWindow, "create", lambda target: actor.target)
    monkeypatch.setattr(api, "Reader", lambda target: actor.reader)
    monkeypatch.setattr(api, "Activities", actor.open_activities)
    monkeypatch.setattr(api, "_world", lambda r: None)
    monkeypatch.setattr(api, "sleep", lambda _: None)
    monkeypatch.setattr(api, "cache_dir", lambda k: tmp_path/k)
    monkeypatch.setattr(api.manual, "DEFAULT_DIR", tmp_path/"growth")
    monkeypatch.setattr(api.Growth, "availability", lambda g: (actor.energy, actor.available))
    def stock(g, action, *, reserve_energy):
        assert action["kind"] == "stock" and actor.energy-reserve_energy >= 30
        actor.energy -= 30
        actor.events.append("stock")
        g.on_paid(30)
        return dict(message="储备成功", energy_spent=30, blocked=False)
    monkeypatch.setattr(api.Growth, "execute", stock)
    monkeypatch.setattr(auto_play, "run_auto_play", lambda *a, **kw: api.run_auto_play(*a, directory=actor.path, **kw))
    return actor


@pytest.mark.parametrize("case", CASES["estate_cases"], ids=lambda c:c["id"])
def test_property_lifecycle(game, case):
    game.state.update(**case["initial"])
    game.income_increment = case.get("income", {}).get("securities", 0)
    game.state["income"] = bool(game.income_increment)
    game.reward_increment = case.get("after_arcade", {}).get("coins", 0)
    game.state["stamina"] = 4 if game.reward_increment else 0
    for entry in case["houses"]:
        game.state["houses"][entry["id"]] = dict(entry, state="locked", name="住宅",
                                                 currency=6 if entry["currency"] == "securities" else 17)
    game.run("plan")
    assert not game.events and not game.book().path.exists()
    report = game.run()
    expect = case["expected"]
    assert game.events == (["income"] if game.income_increment else []) + expect["opening"] + (
        ["coffee"] if game.reward_increment else []) + expect["follow_up"]
    for k in ("securities", "coins"):
        assert report[k] == expect[k]
    assert report["purchases"] == len(expect["opening"]+expect["follow_up"])
    assert not game.book().pending
    game.run()
    assert game.book().totals["purchases"] == report["purchases"]


def test_all_owned_no_target_still_runs_both_queues(game):
    game.energy = 60
    game.state.update(stamina=8, coins=400)
    game.reward_increment = 20
    result = game.run()
    assert result["complete"] and result["coins"] == 440
    assert game.events == ["stock", "coffee", "stock", "coffee"]
    assert result["coffee_claims"] == 2 and result["energy_spent"] == 60
    assert result["stamina_spent"] == 8 and result["purchases"] == 0


def test_rewards_earned_while_playing(game):
    game.state.update(stamina=4, dispatch=True, coins=900)
    game.state["houses"] = {1:dict(id=1, price=10, currency=17, name="A", state="ready")}
    game.fault = "daily"
    result = game.run(buy_property=False)
    assert game.events == ["dispatch","coffee","mission","tier"]
    assert result["coins"] == 900 and result["purchases"] == 0
    assert result["complete"] and result["rewards"] == 3


def test_unloaded_pass_after_every_coffee_is_only_opened_at_round_end(game):
    game.state.update(stamina=8, battle_pass=None)
    result = game.run(games="coffee")
    assert game.events == ["coffee","coffee","events","levels"]
    assert result["complete"]


def test_opening_realty_does_not_count_as_an_attempt_to_read_unloaded_pass(game):
    game.state.update(income=True,stamina=4,battle_pass=None)
    result = game.run()
    assert game.events == ["income","coffee","events","levels"]
    assert result["complete"] and result["stamina_spent"] == 4


def test_fresh_coffee_hud_defers_new_reward_until_remaining_games_end(game):
    game.state.update(stamina=8)
    game.fault = "daily"
    result = game.run(games="coffee")
    assert game.events == ["coffee","coffee","mission","tier"]
    assert result["complete"]


def test_confirmed_pass_reward_still_precedes_coffee(game):
    game.state.update(stamina=4, battle_pass=True)
    result = game.run()
    assert game.events == ["events","levels","coffee"]
    assert result["complete"]


def test_watch_recovers_releases_control_and_stops(game, monkeypatch):
    game.energy = 29
    game.state["stamina"] = 3
    pauses = []
    def wait():
        assert game.depth == 0
        if pauses:
            raise KeyboardInterrupt
        pauses.append(1)
        game.energy += 1
        game.state["stamina"] += 1
    monkeypatch.setattr(api,"wait_for_check",wait)
    with pytest.raises(KeyboardInterrupt):
        game.run("continuous")
    assert game.events == ["stock","coffee"]
    assert game.book().totals["coffee_claims"] == 1 and not game.book().pending
    game.state["stamina"] = 4
    assert game.events == ["stock","coffee"]


def test_unknown_day_preserves_counts_then_real_reset(game):
    game.state["stamina"] = 4
    game.run(coffee_min=1)
    game.state.update(daily_points=None)
    assert game.run(coffee_min=1)["coffee_claims"] == 1
    game.state.update(daily_points=0,daily_claimed=[],daily_tiers=[])
    r = game.run(coffee_min=1)
    assert not r["complete"] and r["coffee_claims"] == 0
    assert game.book().data["previous"][0]["totals"]["coffee_claims"] == 1


def test_rollover_mid_round_counts_receipt_once(game):
    game.state["stamina"] = 5
    game.fault = "rollover"
    result = game.run()
    assert result["game_day"] == 2 and result["vine_claims"] == 1
    assert game.book().data["previous"][0]["totals"]["stamina_spent"] == 0


@pytest.mark.parametrize("fault",["exit","title"])
def test_pending_survives_overnight_and_new_settings(game, fault):
    game.fault = fault
    if fault == "exit":
        game.state["stamina"] = 5
    else:
        game.state.update(coins=20,houses={7:dict(id=7, name="A", price=10, currency=17, state="ready")})
    with pytest.raises(ValueError, match="未确认"):
        game.run()
    before = game.book()
    assert before.pending
    if fault == "exit":
        assert before.totals["vine_claims"] == 1 and before.totals["stamina_spent"] == 5
    else:
        assert before.pending["intent"]["id"] == 7 and not before.totals["purchases"]
    game.state.update(daily_points=0,daily_claimed=[],daily_tiers=[])
    for mode in ("execute","save"):
        with pytest.raises(ValueError,match="请先核对"):
            game.run(mode, buy_property=False)
    assert game.run("plan")["pending"]
    assert game.book().token() == before.token() and len(game.events)==1
    game.run("reconcile")
    assert not game.book().pending and len(game.events)==1


def test_cli_confirmation_and_saving_are_independent(game):
    for mode in ("execute","continuous","reconcile"):
        with pytest.raises(ValueError, match="确认"):
            api.run_auto_play(game.config,mode)
    game.run("save",goals="1=2",games="off")
    assert game.run("plan",use_saved=True)["goals"][0]["id"] == 1
    assert not game.run("plan")["goals"]
    assert game.run("inspect")["saved"]["goals"] == "1=2"
    assert not game.events


def test_worker_approval_consumed_and_bound_to_identity(game):
    session = auto_play.Session()
    def run(**args):
        request = worker.check_input("auto_play",args,True)
        return session.execute(game.config, 100, request, Mock())
    inspect = run(mode="inspect")
    args = {"inspection":inspect["inspection"]}
    run(mode="save",**args)
    token = run(mode="plan",**args)["approval"]
    with pytest.raises(ValueError, match="设置已改变"):
        run(mode="execute",approval=token,buy_property=False,**args)
    with pytest.raises(ValueError):
        run(mode="execute",approval=token,**args)
    token = run(mode="plan",**args)["approval"]
    game.key = "other"
    with pytest.raises(ValueError,match="账号"):
        run(mode="execute",approval=token,**args)
    assert not game.events


def test_worker_runs_once_and_propagates_real_balances(game):
    session = auto_play.Session()
    send=Mock()
    game.energy = 47
    def run(**args):
        req = worker.check_input("auto_play",args,True)
        return session.execute(game.config,100,req,send)
    settings = {"inspection":run(mode="inspect")["inspection"], "reserve_energy":17}
    planned = run(mode="plan",**settings)
    report = run(mode="execute",approval=planned["approval"],**settings)
    assert report["energy"] == 17 and report["complete"]
    assert [call.kwargs["phase"] for call in send.call_args_list] == ["starting","submitting","verified"]
    assert not send.call_args_list[-1].kwargs["pending"]
    with pytest.raises(ValueError):
        run(mode="execute",approval=planned["approval"],**settings)


def test_one_shot_does_not_expand_on_regeneration(game):
    game.energy = 30
    game.state["stamina"] = 9
    def progress(row):
        if row["phase"] == "verified":
            game.energy += 30
            game.state["stamina"] += 5
    result = game.run(progress=progress)
    assert game.events == ["stock","coffee","red_vine"]
    assert (result["energy_spent"],result["stamina_spent"]) == (30,9)


def test_verified_resume_is_limited_to_pre_interruption_budget(game):
    # The first confirmed 30/20 debit is already reflected in the account.
    # Regenerated points cannot extend the original 220/204 one-shot budget.
    game.energy, game.state["stamina"] = 212, 196
    book = game.book()
    book.begin("stock","历练",{})
    book.confirm(dict(action="training",energy_spent=30))
    book.finish("verified")
    book.begin("coffee","咖啡",{})
    book.confirm(dict(action="coffee",stamina_spent=20,copies=1))
    with pytest.raises(ValueError, match="请先核对"):
        game.run(remaining_budget=(190,184))
    game.run("reconcile")
    result = game.run(remaining_budget=(190,184))
    assert result["complete"] and (result["energy_spent"],result["stamina_spent"]) == (210,204)
    assert (result["energy"],result["stamina"]) == (32,12)
    assert result["coffee_claims"] == 11
    assert game.events.count("stock") == 6


@pytest.mark.parametrize("bad", [(-1, 0), (True, 1), (4, None), (1,), [1,2]])
def test_bad_resume_limits_rejected_before_actions(game, bad):
    with pytest.raises(ValueError, match="续跑"):
        game.run(remaining_budget=bad)
    assert not game.events


def test_journal_deduplicates_callbacks_and_saves_exact_stock(game):
    book = game.book()
    book.begin("stock","合成测试",{})
    row = {"action":"training","energy_spent":30}
    book.confirm(row)
    book.confirm(row)
    book.confirm(dict(action="stock",xp=5000,money=210))
    book.finish("已收取")
    assert game.book().totals["energy_spent"] == 30
    assert game.book().totals["stock_xp"] == 5000
    assert game.book().totals["stock_money"] == 210


def test_ui_settings_saved_with_canonical_goals(game):
    assert api.Options(goals="1501=20, 1502=40").goals=="1501=20 1502=40"


def test_live_replacement_during_wait_stops_before_spending(game,monkeypatch):
    def wait():
        assert game.depth == 0
        game.key = "new"
        game.energy = 60
    monkeypatch.setattr(api,"wait_for_check",wait)
    with pytest.raises(ValueError,match="账号"):
        game.run("continuous")
    assert not game.events


def test_other_pending_never_cleared_by_controller(game):
    path = game.path.parent/"convert_materials"/"acct.json"
    path.parent.mkdir()
    path.write_text("{}")
    report = game.run("inspect")
    assert report["pending_tasks"] == ["转化"] and not report["can_reconcile"]
    with pytest.raises(ValueError):
        game.run("execute")
    assert path.exists()


@pytest.mark.parametrize("bad", [dict(coffee_min=True),dict(games="off",vine_min=1),dict(goals="1=2 1=3"),
                                 dict(buy_property=1),dict(reserve_energy=-1),dict(unknown=3)])
def test_invalid_options_never_touch_game(bad):
    with pytest.raises(ValueError):
        api.Options.read(bad)


@pytest.mark.parametrize("bad", [dict(target=True), dict(max_energy=-1), dict(multiplier=3),
                                 dict(difficulty=7), dict(stage="实战锻炼"), dict(auto_parry=1),
                                 dict(category="潜质探索",stage="实战锻炼"), dict(category="重案回顾", stage="狼王"),
                                 dict(mistletoe=-1), dict(core=False), dict(sand=0.5), dict(snail=10000)])
def test_reject_invalid_farming_settings(bad):
    with pytest.raises(ValueError):
        api.Options.read(bad)


def test_locked_explicit_stage_never_falls_back_to_xp(game):
    game.energy = 240
    opt = dict(category="手法积累", stage="英雄的道路")
    assert game.run("plan", **opt)["planned_copies"] == 0
    result = game.run(**opt)
    assert not game.events and not result["complete"] and result["energy"] == 240
    assert "英雄的道路未解锁" in result["summary"]


def test_snapshot_retry_after_a_paid_step_never_resubmits(game):
    game.energy = 60
    snapshot = game.reader.snapshot
    game.reader.verify = Mock()
    remaining = [1, 2]
    def transient():
        if game.events and remaining:
            remaining.pop()
            raise api.ReadUnavailable("切图")
        return snapshot()
    game.reader.snapshot = transient
    result = game.run(target=1)
    assert result["complete"] and game.events == ["stock"]
    assert result["run_energy_spent"] == 30 and game.reader.verify.call_count == 2


def test_account_error_is_not_a_transient_read(game):
    game.energy = 30
    game.reader.verify = Mock()
    game.reader.snapshot = Mock(side_effect=[game.snapshot(), game.snapshot(), ValueError("账号发生变化")])
    with pytest.raises(ValueError, match="账号"):
        game.run()
    assert game.events == ["stock"] and game.book().pending and not game.reader.verify.called


@pytest.mark.parametrize("persistent", [True, False])
def test_deferred_claim_isolated_then_rechecked_after_other_tasks(game, persistent):
    game.state.update(daily=True, battle_pass=True, stamina=4)
    original = game.rewards
    def claim(steps):
        assert len(steps) == 1
        if "daily" in steps and (persistent or not game.events):
            game.events.append("wait")
            raise api.TargetRuntimeError("rewards_deferred", "尚未加载",
                                         dict(submitted=False, returned_to_world=True, group="daily"))
        return original(steps)
    game.rewards = claim
    result = game.run()
    assert not game.book().pending and result["complete"] is not persistent
    assert game.events == ["wait", "events", "levels", "coffee"] + (["wait"] if persistent else ["mission", "tier"])


@pytest.mark.parametrize("key", ["submitted", "returned_to_world", "group"])
def test_never_retry_when_claim_evidence_is_missing(game, key):
    game.state.update(daily=True, stamina=4)
    evidence = dict(submitted=False, returned_to_world=True, group="daily")
    evidence.pop(key)
    game.rewards = Mock(side_effect=api.TargetRuntimeError("rewards_deferred", "未知", evidence))
    with pytest.raises(api.TargetRuntimeError):
        game.run()
    assert game.book().pending and not game.events and game.rewards.call_count == 1


def test_continuous_limit_survives_reentry_and_resets_only_on_game_day(game, monkeypatch):
    game.energy = 240
    game.run(max_energy=60)
    pauses = []
    def wait():
        if len(pauses) == 2:
            raise KeyboardInterrupt
        assert game.events == ["stock"] * 2
        game.energy += 30
        if pauses:
            game.state.update(daily_points=0, daily_claimed=[], daily_tiers=[])
        pauses.append(True)
    monkeypatch.setattr(api, "wait_for_check", wait)
    with pytest.raises(KeyboardInterrupt):
        game.run("continuous", target=2)
    assert game.book().totals["energy_spent"] == 60 and game.events == ["stock"] * 4


def test_previous_journal_loads_without_forgetting_daily_spending_or_rewriting_on_preview(game):
    import json
    game.energy = 30
    game.run()
    book = game.book()
    data = book.data
    data["totals"] = {k: v for k,v in data["totals"].items() if not k.startswith("collected_")}
    data["options"] = dict(goals="", reserve_energy=20, games="auto", coffee_min=0, vine_min=0, buy_property=True)
    book.path.write_text(json.dumps(data), encoding="utf8")
    saved = book.path.read_bytes()
    result = game.run("inspect")
    assert result["energy_spent"] == 30 and result["collected_core"] == 0
    assert result["saved"]["multiplier"] == 2 and result["saved"]["reserve_energy"] == 20
    assert book.path.read_bytes() == saved


def test_task_registration_and_safe_defaults():
    base = ROOT/"plans/silver_city"
    manifest = yaml.safe_load((base/"manifest.yaml").read_bytes())["exports"]
    task = yaml.safe_load((base/"tasks/auto_play.yaml").read_bytes())
    assert next(row for row in manifest["tasks"] if row["id"]=="auto_play")["domain"] == task["meta"]["domain"] == "自动游戏"
    fields = {f["name"]: f["default"] for f in task["meta"]["inputs"]}
    assert fields == dict(mode="plan",confirmed=False,use_saved=False,**asdict(api.Options()))
    assert task["steps"]["play"]["params"] == {k:"{{ inputs."+k+" }}" for k in fields}
    assert fields == {p["name"]:p["default"] for a in manifest["actions"] if a["name"]=="auto_play" for p in a["parameters"]}
