"""Continue the current red vine game from the table, opponent or shop. Never claim."""
import argparse
import json
from datetime import datetime
from pathlib import Path
import sys
from time import monotonic

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.aura_base.src.platform.runtime_config import resolve_runtime_config
from plans.silver_city.src.services.background_window import SilverCityWindow
from plans.silver_city.src.services.red_vine.modes import RedVineTask
from tools.red_vine_native.runtime import runtime


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resume-saved", action="store_true",
                        help="Resume an existing save from the activity or difficulty page. Never start a new run.")
    parser.add_argument("--return-to-activity", action="store_true",
                        help="Skip the reward and exit to the activity after the last hand.")
    args = parser.parse_args()
    config = resolve_runtime_config(yaml.safe_load(
        (ROOT / 'plans/silver_city/config.yaml').read_text(encoding='utf-8')))
    if config.provider != "bridge":
        raise ValueError("需要已连接的本机桥接器。")
    runtime()  # Check native inference before any game input.
    target = SilverCityWindow.create(config.target)
    started = monotonic()
    path = ROOT / "logs/redvine" / datetime.now().strftime("live-%Y%m%d-%H%M%S.jsonl")
    path.parent.mkdir(exist_ok=True, parents=True)
    print(path, flush=True)
    with path.open('x', encoding='utf-8', buffering=1) as stream:
        def log(event):
            stream.write(json.dumps(dict(elapsed=round(monotonic()-started, 3), **event),
                                    ensure_ascii=False) + "\n")
            if event.get("event") in ("round", "stop"):
                print(event, flush=True)
        try:
            task = RedVineTask(target, log)
            with target.operation():
                result = task.resume_saved() if args.resume_saved else task.game.play()
                if args.return_to_activity:
                    menu, _ = task.finish(result[-1])
                    log(dict(event="activity", stamina=menu.stamina))
        except Exception as exc:
            log(dict(event="stop", reason=str(exc)))
            raise
        log(dict(event="stop", reason="last_score" if result[-1]["won"] else "lost"))


if __name__ == "__main__":
    main()
