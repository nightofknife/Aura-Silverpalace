"""Red vine activity entry point."""
from datetime import datetime
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

from packages.aura_core.api import action_info, requires_services
from packages.aura_core.observability.logging.log_session import get_log_session
from tools.red_vine_native.runtime import runtime
from ....aura_base.src.platform.contracts import TargetRuntimeError
from ....aura_base.src.platform.runtime_config import resolve_runtime_config
from ..services.background_window import SilverCityWindow
from ..services.red_vine.modes import RedVineTask


@action_info(name="red_vine", public=False,
             description="从大世界或红藤秘弈活动页启动，自动通关、单局挑战或按次数领奖，可开启自动续打。")
@requires_services(config="core/config")
def red_vine(config, mode="通关模式", stage=101, times=1, copies=1, auto_retry=False):
    resolved = resolve_runtime_config(config)
    if resolved.provider != "bridge":
        raise TargetRuntimeError("red_vine_invalid", "需要白银之城桥接器。")
    runtime()  # Avoid leaving a new save if the native market library cannot load.
    target = SilverCityWindow.create(resolved.target)
    session = get_log_session()
    directory = (session.root if session else Path("logs")) / "redvine"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"task-{datetime.now():%Y%m%d-%H%M%S-%f}-{uuid4().hex[:8]}.jsonl"
    started = monotonic()
    with path.open("x", encoding="utf-8", buffering=1) as stream:
        def log(event):
            row = dict(elapsed=round(monotonic() - started, 3), **event)
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")

        log(dict(event="start", mode=mode, stage=stage, times=times, copies=copies, auto_retry=auto_retry))
        try:
            result = RedVineTask(target, log).run(mode, stage, times, copies, auto_retry=auto_retry)
        except Exception as exc:
            detail = exc.detail if isinstance(exc, TargetRuntimeError) else {}
            log(dict(event="stop", reason=str(exc), code=getattr(exc, "code", type(exc).__name__),
                     host_reason=detail.get("reason"), result=detail.get("red_vine")))
            raise
        log(dict(event="stop", reason=result["reason"], retries=result.get("retries", 0),
                 state=result.get("state"),
                 claims=result.get("claims", 0),
                 stamina_spent=result.get("stamina_spent", 0)))
        return dict(result, log_path=str(path))
