"""Continue one visible run, stop at the last score or a loss. No settlement input."""
from .campaign_data import ROOMS
from .live import Live, _error
from .live_market import LiveMarket


class LiveCampaign:
    def __init__(self, target, log=print):
        self.live = Live(target, log)
        self.market = LiveMarket(self.live)
        self.market.fast_animation = True

    def advance(self, result):
        live = self.live
        rid = result['round_id']
        gateway = ROOMS[rid // 100].hell_start == rid % 100 + 1
        stamp = live._wait({'gateway'} if gateway else {'victory'})
        _, _, next_id, total, _ = stamp.split('|')
        if int(total) != result['score'] or int(next_id) != (rid if gateway else rid + 1):
            raise _error("胜利页与本轮记录不符。")
        live._click(stamp, 'nightmare' if gateway else 'continue')
        shop = live._wait({'shop'})
        if int(shop.split('|')[2]) != rid + 1:
            raise _error("商店轮次不符。")
        live.log(dict(event="advanced", round_id=rid+1, money=int(shop.split('|')[4])))
        return shop

    def play(self, *, expected_level=None, continuing=False):
        live = self.live
        results = []
        with live.target.operation(), live.session():
            stamp = live._wait({'shop','opponent','run'})
            level, first = divmod(int(stamp.split('|')[2]),100)
            if expected_level is not None and (level != expected_level or (not continuing and first != 1)):
                raise _error("开局关卡或首轮编号不符。")
            room = ROOMS.get(level)
            if not room or first < 1 or first > len(room.targets):
                raise _error("无法识别关卡。")
            self.market.reset_run()
            for number in range(first, len(room.targets)+1):
                if int(stamp.split('|')[2]) != level*100+number:
                    raise _error("对局已改变。")
                result = live.play_round(self.market.decide, initial_stamp=stamp, before_shop=self.market.shop,
                                         before_hand=self.market.before_hand, return_on_win=True)
                results.append(result)
                live.log(dict(event="round", **result))
                if not result['won'] or number == len(room.targets):
                    break
                stamp = self.advance(result)
        return results
