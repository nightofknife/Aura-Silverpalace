"""One uncut window capture and a full, no-claim playthrough in level order."""
import importlib
import json
import sys
import time
import traceback
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.aura_base.src.platform.runtime_config import resolve_runtime_config
from plans.silver_city.src.services.background_window import SilverCityWindow
from plans.silver_city.src.services.red_vine import modes, live_campaign, live_market, live_market_query, live, live_query, navigation_query, record_query
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS
from tools import red_vine_overlay
from tools.red_vine_capture import Video


class Tour:
    def __init__(self, target, directory):
        self.directory=directory
        self.target=target
        self.start=time.monotonic()
        self.completed=[]
        self.last=None
        self.overlay=red_vine_overlay.Overlay(modes.RedVineTask(target,self.log),directory)
        self.bind()

    def log(self, event):
        row=dict(seconds=round(time.monotonic()-self.start,3),**event)
        if event.get('event')=='round':
            self.last=event
        if event.get('event') not in ('decision','shop','score','prediction','overlay') and 'phase' not in event:
            print(row,flush=True)
        with (self.directory/'trace.jsonl').open('a',encoding='utf8') as out:
            print(json.dumps(row,ensure_ascii=False),file=out)

    def bind(self):
        class NoRewards(modes.RedVineTask):
            def _send(driver,raw,action,arg=0):
                if action not in ('open','right','tab','start','continue','skip','exit','back'):
                    raise ValueError('Recording cannot claim rewards')
                return super()._send(raw,action,arg)
        self.task=NoRewards(self.target,self.log)
        self.overlay.live=self.task.live
        self.task.game.market.observer=self.overlay
        check=self.task.live._check
        def check_video():
            self.overlay.video.check()
            if (self.directory/'STOP').exists():
                raise KeyboardInterrupt
            check()
        self.task.live._check=check_video

    def attempt(self, level, step):
        task=self.task
        with self.target.operation():
            self.overlay.level=level
            if step=='new':
                self.last=None
                self.overlay.rid=0
                menu=modes.Menu.read(task._wait({'main'},timeout=12))
                if menu.unfinished:
                    raise ValueError('Unexpected save')
                if level not in menu.unlocked:
                    self.log(dict(event='locked',level=level,roles=sorted(menu.unlocked)))
                    return 'locked'
                page=task._select(menu,level)
                self.log(dict(event='start',level=level,stamina=menu.stamina))
                task._send(page,'start',level)
                self.last=task.game.play(expected_level=level)[-1]
            elif step in ('round','advance'):
                if step=='advance':
                    if not self.last or not self.last['won'] or self.last['round_id']//100!=level:
                        raise ValueError('Unknown victory')
                    task.game.advance(self.last)
                stamp=task.live._wait({'run','shop','opponent'})
                if int(stamp.split('|')[2])//100!=level:
                    raise ValueError('Level changed')
                self.last=task.game.play()[-1]
            elif step not in ('result','returned'):
                raise ValueError('Unknown recovery')
            if not self.last or self.last['round_id']//100!=level:
                raise ValueError('Missing level result')
            if self.last['won'] and self.last['round_id']%100!=len(ROOMS[level].targets):
                raise ValueError('Not at final round')
            if step=='returned':
                menu=modes.Menu.read(task._wait({'main'},timeout=8))
            else:
                menu,spent=task.finish(self.last,0)
                assert not spent
            if menu.unfinished:
                raise ValueError('Still in progress')
            self.log(dict(event='returned',level=level,won=self.last['won'],stamina=menu.stamina))
            return 'won' if self.last['won'] else 'retry'

    def play(self):
        for level in sorted(ROOMS):
            step='new'
            while True:
                try:
                    result=self.attempt(level,step)
                except Exception:
                    traceback.print_exc()
                    self.log(dict(event='paused',level=level,step=step))
                    if not self.watch:
                        raise
                    f=self.directory/'resume.txt'
                    while not f.exists():
                        self.overlay.video.check()
                        if (self.directory/'STOP').exists():
                            return
                        time.sleep(.3)
                    step=f.read_text(encoding='utf-8-sig').strip()
                    f.unlink()
                    if step not in ('new','round','advance','result','returned'):
                        raise ValueError('Invalid recovery stage')
                    for module in (live_query,live_market_query,live,live_market,live_campaign,
                                   navigation_query,modes,record_query,red_vine_overlay):
                        importlib.reload(module)
                    self.overlay.__class__=red_vine_overlay.Overlay
                    self.bind()
                    continue
                if result=='locked':
                    return
                if result=='won':
                    self.completed.append(level)
                    break
                step='new'
        self.log(dict(event='all_clear',levels=self.completed))

    def record(self,watch=False):
        self.watch=watch
        self.directory.mkdir(parents=True,exist_ok=False)
        with Video(self.target,self.directory/'red-vine.mp4',self.overlay) as video:
            self.overlay.video=video
            self.log(dict(event='recording',encoder=video.encoder))
            self.play()
        self.log(dict(event='closed',levels=self.completed,frames=video.frames))


if __name__=='__main__':
    cfg=resolve_runtime_config(yaml.safe_load((ROOT/'plans/silver_city/config.yaml').read_text(encoding='utf8')))
    if cfg.provider!='bridge':
        raise ValueError('Bridge required')
    target=SilverCityWindow.create(cfg.target)
    Tour(target,ROOT/'logs/redvine'/time.strftime('tour-%Y%m%d-%H%M%S')).record()
