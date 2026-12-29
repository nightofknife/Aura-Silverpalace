"""One-use desktop plan approval. No raw account identifier crosses the pipe."""
from dataclasses import asdict
from uuid import uuid4

from plans.silver_city.src.services.auto_play.options import Options
from plans.silver_city.src.services.auto_play.service import run_auto_play
from plans.silver_city.src.services.growth.reader import check


def validate(args, confirmed=False):
    check(isinstance(args, dict), "托管参数格式错误。")
    mode = args.get("mode")
    check(mode in ("inspect", "save", "plan", "execute", "continuous", "reconcile"), "请选择托管模式。")
    if mode in ("execute", "continuous", "reconcile"):
        check(confirmed is True, "请先确认托管设置及费用。")
    result = dict(mode=mode)
    if mode != "inspect":
        result["inspection"] = args.get("inspection")
    if mode in ("execute", "continuous"):
        result["approval"] = args.get("approval")
    for key in ("inspection", "approval"):
        if key in result:
            check(isinstance(result[key], str) and len(result[key]) == 32, "请重新读取并核对今日计划。")
    settings = {k: v for k, v in args.items() if k not in result}
    if mode in ("inspect", "reconcile"):
        check(not settings, "只读或解除暂停不接受计划参数。")
    else:
        result.update(asdict(Options.read(settings)))
    return result


class Session:
    def __init__(self):
        self.inspection = self.approval = None
        self.identity = self.last = None

    def execute(self, config, pid, request, send, *, guard=None):
        args = request.copy()
        mode = args.pop("mode")
        inspection = args.pop("inspection", None)
        approval = args.pop("approval", None)
        previous, self.approval = self.approval, None
        if mode == "inspect":
            self.inspection = None
        else:
            check(self.inspection and self.inspection == inspection, "账号查询已失效，请重新读取。")
        if mode in ("execute", "continuous"):
            check(previous and (approval, args) == previous[:2], "托管设置已改变，请重新计算。")

        def verify(identity, world, journal):
            if mode != "inspect":
                check(identity == self.identity and self.last == journal.token(),
                      "账号、会话或上次结算已变化，请重新读取。")
            if mode in ("execute", "continuous"):
                saved = previous[2]
                check(world.account == saved.account and world.access == saved.access and
                      world.energy >= saved.energy and world.status["stamina"] >= saved.status["stamina"] and
                      all(world.status[k] == saved.status[k] for k in ("houses", "coins", "securities")),
                      "角色、库存、余额或地产已变化，请重新计算。")
            self.identity = identity
            self.last = journal.token()
            if mode == "plan":
                self.approval = uuid4().hex, args, world

        try:
            result = run_auto_play(config, mode, pid=pid, authorize=verify, confirmed=True, guard=guard,
                                   progress=lambda row: send("progress", **row), **args)
        except BaseException:
            self.approval = None
            raise
        finally:
            if mode in ("execute", "continuous", "reconcile"):
                self.inspection = None
        if mode == "inspect":
            self.inspection = result["inspection"] = uuid4().hex
        if mode == "save":
            # Saving changes only the account journal, not the inspected roster.
            self.last = self.last[0]+1, None
        if mode == "plan":
            if result["pending"]:
                self.approval = None
            else:
                result["approval"] = self.approval[0]
        return result
