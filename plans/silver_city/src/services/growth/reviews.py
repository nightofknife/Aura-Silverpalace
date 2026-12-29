"""Opt-in weekly material source. A single confirmed copy per growth replan."""
from time import monotonic, sleep

from .. import case_review_query as case, daily_preparation_query as training, dungeon_query as guide
from .reader import check


ITEM = 11300001
# C_CharacterMaterialGuideTable rows 34 and 35. Only the first fight is supported.
GUIDE = {ITEM: case.PAID_GROUP, 11300002: 20202}


def _account(reader):
    check(reader.uid.isascii() and reader.uid.isdecimal())
    return f"if tostring(_SP.NetWork:GetPlayerUID())~='{reader.uid}' then return 'X/account' end "


def availability(reader):
    data = reader.request(_account(reader) + case._stage(case.PAID_GROUP) + """
local sp=_SP
local dt=sp.DataManager.DataTableMap
local row=dt.C_CharacterMaterialGuideTable[34]
local rep=sp.ModuleManager.CurrentModule.SubModules.RepeatableDungeonSystem
if not row or not row.IsDungeonGroupID or row.EntryID~=gid or #row.ItemList~=1
 or row.ItemList[1]~=11300001 or rep:GetDungeonTabIDByGroupID(gid)~=tab then return 'X/group' end
local energy=sp.ModuleManager.CurrentModule.SubModules.PlayerDetailDataModule:GetItemCount(770003)
local info=rep:GetWorldDungeonInfo(gid)
local state='ready'
if info and info.bPendingAward then state='pending'
elseif rep:IsDungeonGroupUnlock(gid)~=true or rep:IsWorldDungeonUnlock(gid)~=true then state='locked' end
return energy..','..state
""")
    amount, state = data.split(",")
    check(amount.isdecimal() and state in ("ready", "locked", "pending"))
    return int(amount), state


_CLOSE = """
local top=w.UMG_Common_Top
local group=top and top.WBP_Common_Btn_CloseGroup
local button=group and group.Btn_ClickArea
if not visible(group) or not visible(button) or button:GetVisibility()~=0
 or not button:IsA(UE.UButton:StaticClass()) then return 'X/close' end
button.OnClicked:Broadcast()
return 'sent'
"""


def return_to_world(reader, owner):
    """Dismiss only the verified selector and, when underneath it, the training guide."""
    from .resources import _world

    prefix = _account(reader)
    levels = (prefix + case._stage(case.PAID_GROUP) + "local owner=" + guide._id(owner) + " "
              + guide._BASE + training._PANEL)
    check(reader.request(levels + _CLOSE, write=True) == "sent", "未确认关闭重案选阶页，未重试")
    until = monotonic() + 10
    probe = prefix + guide._BASE + """
if page.side or page.map then return 'X/page' end
if page.levels then return 'wait' end
if page.guide then return 'guide' end
return page.hud and 'world' or 'wait'
"""
    while True:
        sleep(.2)
        page = reader.request(probe)
        if page == "world":
            break
        if page == "guide":
            book = prefix + "local owner=nil " + guide._BOOK
            check(reader.request(book + _CLOSE, write=True, transition="world") == "sent",
                  "未确认关闭历练目录，未重试")
            break
        check(page == "wait" and monotonic() < until, "未确认重案回顾返回界面")
    _world(reader)


def collect(run, budget, reserve, limit, difficulty):
    from ..daily_preparation import run_training
    from .resources import ENERGY, _session, _world, training_events

    tier = case.DEFAULT_TIER if difficulty is None else difficulty
    check(type(tier) is int and 1 <= tier <= len(training.TIERS), "重案回顾难度无效")
    rounds = []
    run.details.update(group_id=case.PAID_GROUP, name=case.PAID_STAGE, difficulty=tier, rounds=rounds,
                       max_energy=budget, reserve=reserve, max_reviews=limit, price=case.COST)
    while True:
        _world(run.reader)
        energy, access = availability(run.reader)
        run.details.update(energy=energy, access=access)
        if run.preview:
            return run.finish("preview")
        if access != "ready":
            return run.finish(access)
        if len(rounds) >= limit:
            return run.finish("review_limit")
        if (len(rounds)+1)*case.COST > budget:
            return run.finish("budget")
        if energy - reserve < case.COST:
            return run.finish("energy")
        previous = run.current.stock[ITEM]
        with _session(run.config, run.reader) as session:
            result = run_training(session, category=case.CATEGORY, stage=case.PAID_STAGE,
                                  difficulty=tier, target=1, reserve_energy=reserve,
                                  **training_events(run, case.PAID_STAGE))
        last = result["last"]
        if not result["copies"]:
            check(result["reason"] in ("weekly_limit", "insufficient_energy")
                  and not last and result["energy_spent"] == 0, "未确认重案回顾的剩余次数或精力")
            return_to_world(run.reader, result["selection_owner"])
            return run.finish(result["reason"])
        check(result["reason"] == "completed" and result["copies"] == result["rounds"] == 1
              and last["group_id"] == case.PAID_GROUP and last["difficulty"] == tier
              and last["claimed"] is True and last["claim_submitted"] is True
              and last["energy_spent"] == result["energy_spent"] == case.COST
              and last["energy_after"] >= reserve
              and 0 <= result["weekly_remaining"] == last["weekly_after"] == last["weekly_before"]-1 < case.WEEKLY_MAX,
              "重案回顾扣费或周次数未确认，停止")
        return_to_world(run.reader, result["selection_owner"])
        gains = run.refresh()
        gained = run.current.stock[ITEM] - previous
        rounds.append(dict(group_id=case.PAID_GROUP, difficulty=tier, weekly_before=last["weekly_before"],
                           weekly_after=last["weekly_after"], gained=gained))
        run.spent[ENERGY] = len(rounds)*case.COST
        if not gained:
            return run.finish("no_progress")
        if gains[ITEM] >= run.targets[ITEM]:
            return run.finish("completed")
        if last["weekly_after"] == 0:
            return run.finish("weekly_limit")
