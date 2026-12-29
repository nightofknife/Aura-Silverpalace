"""One durable journal per account. No local date is used to refill a quota."""
from copy import deepcopy
from dataclasses import asdict
import json
import os
from pathlib import Path
from time import time
from uuid import uuid4

from ..growth.reader import check
from ..material_collection import FIELDS
from ..runtime_paths import cache_dir
from .options import Options


def empty_totals():
    return dict(energy_spent=0, stamina_spent=0, coffee_claims=0, vine_claims=0, vine_copies=0,
                **{f"collected_{field}": 0 for field in FIELDS},
                purchases=0, coins_spent=0, securities_spent=0, upgrades=0, rewards=0, stock_xp=0, stock_money=0)


def evidence(status):
    points = status.get("daily_points")
    if type(points) is not int or points < 0:
        return None
    return dict(points=points, claimed=sorted(status["daily_claimed"]), tiers=sorted(status["daily_tiers"]))


def reset_seen(old, new):
    # A stable reset of game-owned, monotone daily counters is stronger evidence
    # than midnight on the PC. Missing/unloaded data must never reset them.
    return bool(old and new and old["points"] > new["points"] and
                (set(old["claimed"]) - set(new["claimed"]) or set(old["tiers"]) - set(new["tiers"])))


def delta(receipt):
    action = receipt["action"]
    if action == "buy_property":
        check(receipt["currency"] in (6, 17) and receipt["price"] > 0, "地产收支无效。")
        key = "coins_spent" if receipt["currency"] == 17 else "securities_spent"
        return {key: receipt["price"], "purchases": 1}
    if action in ("coffee", "red_vine"):
        result = dict(stamina_spent=receipt["stamina_spent"])
        if action == "red_vine":
            result.update(vine_claims=1, vine_copies=receipt["copies"])
        else:
            result["coffee_claims"] = 1
        return result
    if action == "rewards":
        return {"rewards": receipt["count"]}
    if action == "stock":
        return dict(stock_xp=receipt["xp"], stock_money=receipt["money"])
    if action == "supply" and receipt.get("source") == "collect_materials":
        gained = receipt["gained"]
        return {f"collected_{field}": gained.get(k, gained.get(str(k), 0)) for field, k in FIELDS.items()}
    if action == "training":
        check(receipt["energy_spent"] in (30, 60), "单场历练扣费异常。")
    return dict(energy_spent=receipt["energy_spent"], upgrades=int(action in ("upgrade", "breakthrough")))


class Journal:
    def __init__(self, account, directory=None):
        self.path = Path(directory or cache_dir("auto_play")) / f"{account}.json"
        self.data = dict(version=1, account=account, revision=0, options=asdict(Options()),
                         totals=empty_totals(), epoch=1, history=[], previous=[], evidence=None, pending=None)
        if self.path.exists():
            obj = json.loads(self.path.read_text(encoding="utf8"))
            # The previous schema did not record pickup goals. Keep all prior spending.
            pickups = {f"collected_{field}": 0 for field in FIELDS}
            if isinstance(obj, dict) and isinstance(obj.get("totals"), dict) and (
                    obj["totals"].keys() == empty_totals().keys() - pickups.keys()):
                obj["totals"].update(pickups)
            check(isinstance(obj, dict) and self.data.keys() <= obj.keys() and obj["account"] == account
                  and obj["version"] == 1 and obj["totals"].keys() == empty_totals().keys()
                  and all(type(n) is int and n >= 0 for n in obj["totals"].values())
                  and (obj["pending"] is None or isinstance(obj["pending"], dict) and obj["pending"].get("id")),
                  "自动玩游戏记录损坏或账号不匹配，已停止。")
            Options.read(obj["options"])
            self.data = obj

    @property
    def pending(self):
        return self.data["pending"]

    @property
    def totals(self):
        return self.data["totals"]

    def _write(self, **changes):
        data = dict(self.data, **changes, revision=self.data["revision"] + 1)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix("." + uuid4().hex + ".tmp")
        with tmp.open("x", encoding="utf8") as f:
            json.dump(data, f, ensure_ascii=False, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(self.path)
        self.data = data

    def save(self, options):
        check(not self.pending, "请先核对上一笔操作。")
        self._write(options=asdict(options))

    def project_day(self, status):
        return reset_seen(self.data["evidence"], evidence(status))

    def observe(self, status, *, verified_reset=False):
        """Only a repeated read can advance a day. Receipts in flight follow settlement."""
        new = evidence(status)
        old = self.data["evidence"]
        if not new or old == new:
            return
        if self.project_day(status):
            if not verified_reset:
                return
            totals = self.totals.copy()
            current = empty_totals()
            if self.pending:
                for row in self.pending["receipts"]:
                    for key, count in delta(row).items():
                        totals[key] -= count
                        current[key] += count
            previous = self.data["previous"][-29:] + [dict(epoch=self.data["epoch"], totals=totals)]
            self._write(evidence=new, totals=current, epoch=self.data["epoch"]+1, previous=previous)
        elif not old or new["points"] >= old["points"]:
            self._write(evidence=new)

    def begin(self, step, reason, before):
        check(self.pending is None, "上一笔自动托管操作待核对。")
        self._write(pending=dict(id=uuid4().hex, step=step, reason=reason, before=before,
                                 started=int(time()), receipts=[], intent=None))

    def intent(self, record):
        check(self.pending and self.pending["intent"] is None, "上一处地产尚未核对。")
        self._write(pending=dict(self.pending, intent=record))

    def confirm(self, record):
        pending = self.pending
        check(pending is not None, "回执没有对应的操作。")
        if record in pending["receipts"]:
            return
        intent = pending["intent"]
        if record["action"] == "buy_property":
            check(intent and all(record[k] == intent[k] for k in ("id", "price", "currency")),
                  "地产回执与报价不一致。")
        else:
            action = record["action"]
            prior = [r for r in pending["receipts"] if r["action"] == action]
            index = record.get("round", 1)
            check(not intent and type(index) is int and index == len(prior)+1 and
                  (not prior or action in ("training", "supply", "stock") and "round" in record),
                  "同一场收到不同的结算结果或场次不连续。")
        totals = self.totals.copy()
        for key, value in delta(record).items():
            check(type(value) is int and value >= 0, "消费回执无效。")
            totals[key] += value
        self._write(totals=totals, pending=dict(pending, intent=None, receipts=pending["receipts"]+[record]))

    def finish(self, message, *, manual=False):
        check(self.pending and (manual or self.pending["intent"] is None), "地产付款结果未确认。")
        entry = dict(self.pending, message=message, manual=manual, epoch=self.data["epoch"], ended=int(time()))
        self._write(pending=None, history=self.data["history"][-199:] + [entry])

    def token(self):
        return self.data["revision"], deepcopy(self.pending)
