"""One window's growth workflow. No account IDs or complete inventories cross the pipe."""
from __future__ import annotations

from dataclasses import asdict
from uuid import uuid4

from plans.silver_city.src.services.background_window import SilverCityWindow
from plans.silver_city.src.services.growth import service, skills
from plans.silver_city.src.services.growth.coins import validate_funding
from plans.silver_city.src.services.growth.reader import Reader, check
from plans.silver_city.src.services.growth.supply_flow import Limits
from desktop import materials, training

REASONS = {
    "complete": "库存可满足", "world_level": "世界等级不足", "skill_gate": "技能尚未解锁",
    "materials": "缺突破材料", "skill_materials": "缺技能材料", "experience": "经验书不足",
    "currency": "盎司不足", "book_size": "现有经验书会超过目标等级",
}
SOURCES = {
    "daily_rewards": "领取免费奖励", "collect_materials": "采集材料", "hunt_materials": "狩猎材料",
    "farm_dungeon_materials": "关卡历练", "farm_case_review": "重案回顾",
    "synthesize_materials": "合成材料", "convert_materials": "转化材料", "shop_exchange": "购买材料",
}
BUDGET = ("energy_spent", "coins_spent", "stamina_spent", "hunts_completed", "reviews_completed")


def validate(args, fields, confirmed):
    check(isinstance(args, dict), "养成参数须为对象。")
    mode = args.get("mode", "inspect")
    check(mode in service.MODES, "养成模式无效。")
    if mode in ("execute", "reconcile"):
        check(confirmed is True, "请先确认养成操作。")
    tokens = set() if mode == "inspect" else {"inspection"}
    if mode in ("execute", "preview"):
        tokens.add("approval")
    allowed = {"mode"} if mode in ("inspect", "reconcile") else set(fields)
    check(not args.keys() - allowed - tokens, "养成参数包含未知字段。")
    result = {"mode": mode}
    for key in tokens:
        value = args.get(key)
        check(isinstance(value, str) and len(value) == 32, "请重新读取角色并计算计划。")
        result[key] = value
    if mode in ("inspect", "reconcile"):
        return result
    for key, field in fields.items():
        value = args.get(key, field["default"])
        kind = field["type"]
        if kind == "boolean":
            valid = type(value) is bool
        elif kind == "number":
            valid = type(value) is int and field.get("min", 0) <= value <= field.get("max", 2**31 - 1)
        else:
            valid = isinstance(value, str) and len(value) <= 4096 and (
                "enum" not in field or value in field["enum"])
        check(valid, f"养成参数 {key} 超出允许范围。")
        result[key] = value
    goals = service.parse_goals(result["goals"])
    ids = {k for k, _ in goals}
    check(goals and len(ids) == len(goals), "请按优先级设置目标，不可重复选择角色。")
    check(skills.parse_targets(result["skills"], goals).keys() <= ids, "请先选择要提升技能的角色。")
    limits = Limits(**{k: result[k] for k in Limits.__annotations__})
    validate_funding(limits.max_stamina, limits.coin_source)
    check(result["auto_supply"] or not (limits.max_energy or limits.claim_rewards or limits.max_reviews),
          "请先启用自动补料。")
    check(limits.max_coins or not limits.max_stamina, "允许用空闲行程补币前，请设置古董币上限。")
    return result


def changes(step):
    before, after = step["before"], step["after"]
    if step["kind"] == "skill":
        i = step["node"] - 1
        name, start, end = step["skill_name"], before["skill_levels"][i], after["skill_levels"][i]
    elif step["kind"] == "breakthrough":
        name, start, end = "突破等级上限", before["cap"], after["cap"]
    else:
        name, start, end = "角色等级", before["level"], after["level"]
    return f"{before['name']} · {name}  {start} → {end}"


def describe(items, names, xp=0):
    labels = [f"{names.get(k, k)} × {n}" for k, n in items.items() if n]
    if xp:
        labels.append(f"经验 {xp:,}")
    return "、".join(labels)


def summarize(report, immediate=None):
    rows, first_step = [], None
    verified = report["completed"]
    names = report["items"]
    for row in report["goals"]:
        text = REASONS.get(row["reason"], "尚需核对")
        if row["required_world"] is not None:
            text = f"需要世界等级 {row['required_world']}"
        if row["reason"] == "complete" and not row["steps"]:
            text = "已达成"
        if first_step is None and row["steps"]:
            first_step = row["steps"][0]
        nodes = row.get("skills", ())
        skill_text = ""
        if nodes:
            def levels(field):
                return "/".join(str(node[field]) for node in nodes)
            skill_text = f"技能 {levels('level')} → {levels('target')}，库存可达 {levels('reachable')}"
        rows.append(dict(name=row["name"], level=row["level"], target=row["target"],
                         reachable=row["reachable"], reason_text=text, skills=skill_text))
    done = report["reason"] == "complete" and first_step is None
    next_action = "目标已达成。" if done else "暂无可执行步骤，请核对缺口、解锁条件与本次预算。"
    if immediate:
        next_action = "下一步 · " + SOURCES[immediate["source"]]
        params = immediate["params"]
        targets = describe(params.get("targets", {}), names, params.get("target_xp", 0))
        if targets:
            next_action += "，" + targets
    elif first_step:
        next_action = "下一步 · " + changes(first_step)
    elif not done and not report.get("limits") and report["mode"] != "execute":
        next_action = "库存不足或条件未满足。若允许使用古董币，执行时将按预算核对可购买的材料。"
    missing = report["missing"]
    needs = describe(missing["items"], names, missing["xp"]) or "当前库存无缺口"
    required = report["required"]
    costs = describe(required["items"], names, required["xp"]) or "无"
    first = rows[0]
    subtitle = f"Lv.{first['level']} → Lv.{first['target']}"
    if len(rows) > 1:
        subtitle += f"  ·  共 {len(rows)} 名角色"
    if report.get("limits"):
        subtitle += "  ·  自动补料"
    growth = dict(title=first["name"]+"养成计划", goal=subtitle, missing=needs, next=next_action,
                  completed=len(verified), supplies=len(report.get("supplies", report["purchases"])),
                  last_change=changes(verified[-1]) if verified else "")
    budget = {key: report.get(key, 0) for key in BUDGET}
    return dict(goals=rows, growth=growth, budget=budget, costs="剩余目标总需求 · " + costs, complete=done)


class Events:
    """Translate the service's callbacks without dispatching another worker command."""
    def __init__(self, send, mode):
        self.send, self.mode = send, mode
        self.summary = self.collection = None
        self.source = ""
        self.supplies = self.steps = 0

    def report(self, report, immediate):
        self.summary = summarize(report, immediate)
        if self.mode != "execute":
            return
        plan = self.summary["growth"]
        message = "已核对角色与库存，正在按优先级规划。"
        if plan["supplies"] > self.supplies:
            message = "已复查补料结果与背包，重新计算缺口。"
        if plan["completed"] > self.steps:
            message = "已核对 · " + plan["last_change"]
        self.steps, self.supplies = plan["completed"], plan["supplies"]
        self.send("progress", step="growth", phase="verified", message=message, **self.summary)

    def upgrade(self, step):
        change = changes(asdict(step))
        self.send("progress", step=step.kind, phase="upgrade", change=change,
                  message=("正在预览 · " if self.mode == "preview" else "准备执行 · ") + change)

    def supply(self, request):
        self.source = request["source"]
        self.collection = None
        self.send("progress", step=self.source, phase="supply",
                  message="正在补料 · " + SOURCES[self.source])

    def resource(self, kind, event, context):
        if kind == "training":
            data = training.snapshot(event)
            data["training"]["name"] = context
            self.send("progress", step=self.source, **data)
        elif kind in ("materials", "map"):
            if self.collection is None:
                self.collection = materials.Run(
                    lambda kind, **payload: self.send(kind, step=self.source, **payload), map_enabled=True)
                self.collection.targets = context
            if kind == "materials":
                self.collection.progress(event)
            else:
                self.collection.route(event)


class Session:
    """The worker owns one session. A restart or re-inspection invalidates all confirmations."""
    def __init__(self, directory=service.DEFAULT_DIR):
        self.directory = directory
        self.identity = self.inspected = self.pending = None
        self.inspection = ""
        self.approved = None

    def execute(self, config, pid, args, send):
        check(config.provider == "bridge", "养成任务需要连接游戏。")
        target = SilverCityWindow.create(config.target)
        with target.operation():
            check(target.binding.pid == pid, "游戏进程发生变化，请重新读取角色。")
            if args["mode"] in ("execute", "preview"):
                check(not target.is_minimized() and not target.is_foreground(), "请让游戏保持失焦且未最小化。")
            return self.run(Reader(target), config, args, send)

    def run(self, reader, config, args, send):
        options = dict(args)
        mode = options.pop("mode")
        inspection = options.pop("inspection", None)
        approval = options.pop("approval", None)
        previous = self.approved
        self.approved = None
        if mode == "inspect":
            self.inspection = ""
        else:
            check(self.inspection and inspection == self.inspection, "角色查询已失效，请重新读取。")
        if mode in ("execute", "preview"):
            check(previous and (approval, options) == previous[:2], "计划已变化，请重新计算并确认。")

        state = None
        identity = None
        pending = None

        def verify(snapshot, outstanding):
            nonlocal state, identity, pending
            identity = (reader.pid, reader.generation, snapshot.account)
            state, pending = snapshot, outstanding
            if mode == "inspect":
                return
            check(identity == self.identity, "游戏或账号已切换，请重新读取角色与库存。")
            check(self.pending == outstanding, "上次结算状态已变化，请重新读取角色与库存。")
            if mode == "reconcile":
                return
            check(not outstanding or mode == "plan", "存在未核对的操作，请先检查游戏中的实际结果。")
            for key, role in snapshot.roles.items():
                old = self.inspected.roles.get(key)
                check(old and role.level == old.level and role.stage == old.stage and
                      (not role.skill_levels or role.skill_levels == old.skill_levels),
                      "角色等级、突破或技能已变化，请重新读取。")
            if mode in ("preview", "execute"):
                check(snapshot == previous[2] and reader.catalog == previous[3],
                      "角色、库存或养成条件已变化，请重新计算计划。")

        events = Events(send, mode)
        try:
            report = service.run(reader, mode, service.parse_goals(options.pop("goals", "")),
                                 config=config, directory=self.directory, on_snapshot=verify,
                                 on_report=events.report, notify=events.upgrade, on_supply=events.supply,
                                 on_resource=events.resource, **options)
        finally:
            if mode in ("execute", "reconcile"):
                self.inspection = ""
        if mode == "inspect":
            same = self.identity == identity
            self.identity, self.inspected, self.pending = identity, state, pending
            self.inspection = uuid4().hex
            roles = [{k: r[k] for k in ("id", "name", "level", "skill_levels")} for r in report["roles"]]
            message = "上次操作尚未核对。请在游戏内确认实际结果后，再手动解除暂停。" if pending else (
                f"已读取 {len(roles)} 名角色与库存，世界等级 {report['world']}。")
            return dict(mode=mode, message=message, inspection=self.inspection, same_account=same,
                        roles=roles, pending=pending is not None, saved=report["saved"],
                        saved_skills=report["saved_skills"])
        if mode == "reconcile":
            message = "本次变更与记录一致。" if report["verified"] else "已按人工核对解除暂停，未自动匹配全部结果。"
            return dict(mode=mode, verified=report["verified"], pending=False, message=message+"请重新读取并规划。")

        # The service can terminate a purchase before the next round of planning.
        result = events.summary
        if mode == "execute":
            result["budget"].update({key: report.get(key, 0) for key in BUDGET})
            message = "本次养成目标已达成。" if result["complete"] else "本次养成已停止，仍有未完成目标。请重新读取并核对缺口。"
        elif mode == "save":
            message = "目标与优先级已保存。预算仅用于本次操作，执行前请重新计算。"
        elif mode == "preview":
            message = "已预览第一步并返回大世界，未确认消耗。" if "previewed" in report else "暂无可预览的升级步骤，已返回大世界。"
        else:
            message = "已按当前库存计算，未进行游戏操作。"
        if mode in ("plan", "preview") and pending is None and not result["complete"]:
            result["approval"] = uuid4().hex
            self.approved = (result["approval"], {k: args[k] for k in args if k not in
                             ("inspection", "approval", "mode")}, state, reader.catalog)
        return dict(result, mode=mode, message=message, pending=pending is not None)
