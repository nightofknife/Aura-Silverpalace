"""Audit visible Red Vine receipts without connecting to the game."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plans.silver_city.src.services.red_vine.campaign_data import ROOMS, Offer
from plans.silver_city.src.services.red_vine.campaign import Campaign
from plans.silver_city.src.services.red_vine.score import Card, Joker, score


def _replay(state, selection, upgrade, previous, marked):
    levels = {int(k): v for k, v in state["levels"].items()}
    # An observed upgrade is only for retrospective verification. It is
    # deliberately absent from the prediction made before the click.
    if upgrade:
        levels[selection["kind"]] += 1
    result = score(
        tuple(Card(**c) for c in state["hand"]),
        tuple(selection["slots"]),
        levels,
        tuple(Joker(**j) for j in state["jokers"]),
        hands_left=state["hands"],
        discards_left=state["discards"],
        money=state["money"],
        deck_left=state["deck_count"],
        deck_counts=dict(state["deck_counts"]),
        played=dict(state.get("played", ())),
        previous_kind=previous,
        marked_played=marked,
    )
    return result


def audit(events):
    """Summarize a chronological recording. Disjoint fragments may omit a header."""
    counts = Counter()
    types = [Counter() for _ in range(4)]
    levels, deals = set(), set()
    samples, problems, procs, seals = [], [], [], []
    predicted = state = seal = visible = None
    replay_errors = []
    drinks = previous = marked = 0
    shop = income = last = None
    full_recording = False
    played = set()
    run = 0
    for e in events:
        kind = e.get("event")
        if kind == "navigation" and e.get("action") == "start":
            run += 1
            played.clear()
            full_recording = False
            visible = predicted = seal = income = last = None
        if kind == "seal_used" and e["sku"] == 4:
            before, after = e["money_before"], e["money_after"]
            seals.append([e["round_id"], before, after])
            if after != before + min(20, before):
                problems.append(["cash_seal", e["round_id"], before, after])
            seal = None
        if kind == "hand":
            visible = e.get("obs")
        if kind == "shop":
            shop = e
            items = e["items"]
            if len(items) != 4 or not all(items):
                continue
            key = (run, e["rid"], e["cost"], tuple(tuple(x) for x in items))
            if key in deals:
                continue
            deals.add(key)
            if (items[2][0], items[3][0]) != (2, 3):
                problems.append(["slots", e["rid"], items])
            own = set(e["jokers"])
            for i, (t, k, edition, price) in enumerate(items):
                types[i][t] += 1
                if Offer(t, k, edition).price != price:
                    problems.append(["price", e["rid"], i, t, k, edition, price])
                if t == 1:
                    if k in own:
                        problems.append(["duplicate", e["rid"], i, k])
                    own.add(k)
        if e.get("phase") == 0 and e.get("op") == "buy" and shop:
            item = shop["items"][e["slot"]]
            if item and item[0] == 2:
                drinks += 1
        if kind in ("inventory", "hand") and seal is not None:
            rid, before = seal
            if e["rid"] == rid:
                after = e["view"][7] if kind == "inventory" else e["obs"]["money"]
                seals.append([rid, int(before), int(after)])
                if after != before + min(20, before):
                    problems.append(["cash_seal", rid, before, after])
            seal = None
        if kind == "inventory" and e["phase"] == 2:
            v = e["view"]
            op, slot, _, _ = e["rank"][0][0]
            if op == 7 and v[47 + slot * 4] == 4:
                seal = (e["rid"], v[7])
        if kind == "prediction":
            predicted = e
        if kind == "decision":
            state = e["state"]
            if predicted and "deck_counts" in predicted:
                visible = dict(
                    state, deck_counts=predicted["deck_counts"], played=predicted.get("played", ())
                )
            rid = state["round_id"]
            level, n = divmod(rid, 100)
            role = level // 100
            levels.add(level)
            if rid not in played:
                previous = marked = 0
                if n == 1:
                    full_recording = True
                    drinks = 0
            if state["target"] != ROOMS[level].targets[n - 1]:
                problems.append(["target", rid, state["target"]])
            if rid not in played and not state["score"]:
                ids = Counter(j["id"] for j in state["jokers"])
                hands = 4 - (role == 2) - ids[70]
                drops = 4 - ROOMS[level].discard_penalty + 3 * ids[21] + ids[49]
                limit = 8 + 2 * (role == 5) + 2 * ids[70] + ids[48] - ids[21]
                values = [state["hands"], state["discards"], len(state["hand"])]
                if values != [hands, drops, limit]:
                    problems.append(["opening", rid, values, [hands, drops, limit]])
                if n == 1 and state["money"] != (15 if role == 1 else 5):
                    problems.append(["initial_money", rid, state["money"]])
                counts["openings"] += 1
            played.add(rid)
        if kind == "score" and predicted and predicted.get("op") == "play":
            counts["scores"] += 1
            upgrade = any("JokerGrowUP" in x or "太空小丑升级" in x for x in e.get("steps", ()))
            if visible and "hand" in visible and "slots" in predicted:
                result = _replay(visible, predicted, upgrade, previous, marked)
                reproduced = result.points if not result.unsupported else None
                last = (visible, predicted["slots"], result)
                previous = result.kind
                marked += sum(visible["hand"][i].get("buff", 0) != 0 for i in predicted["slots"])
                counts["replayed"] += 1
                if reproduced != e["delta"]:
                    replay_errors.append([visible["round_id"], reproduced, e["delta"]])
            if e["delta"] == predicted["points"]:
                counts["exact"] += 1
            else:
                rid = state["round_id"] if state else None
                detail = [rid, predicted["points"], e["delta"]]
                if upgrade:
                    procs.append(detail)
                else:
                    problems.append(["score", *detail])
            predicted = visible = None
        if kind == "drag":
            counts["moves"] += 1
        if kind == "round":
            samples.append([e[k] for k in ("round_id", "target", "score", "plays", "discards")])
            counts["cleared"] += int(e["won"])
            if e["won"] and last and full_recording:
                obs, slots, result = last
                level, index = divmod(e["round_id"], 100)
                if obs["round_id"] == e["round_id"] and index < len(ROOMS[level].targets):
                    c = Campaign(
                        level,
                        round_index=index,
                        money=obs["money"] + result.money_delta,
                        jokers=result.jokers,
                        drinks_used=drinks,
                    )
                    held = tuple(Card(**card) for i, card in enumerate(obs["hand"]) if i not in slots)
                    c.finish_round(
                        e["score"],
                        obs["hands"] - 1,
                        discards_left=obs["discards"] + result.extra_discards,
                        held=held,
                    )
                    income = (e["round_id"] + 1, c.money)
            last = None
        if kind == "advanced" and income is not None:
            if income[0] == e["round_id"]:
                counts["settlements"] += 1
                if income[1] != e["money"]:
                    problems.append(["income", e["round_id"], income[1], e["money"]])
            income = None
        if kind == "stop":
            for key in ("claims", "stamina_spent"):
                counts[key] += e.get(key, 0)
    return dict(
        levels=sorted(levels),
        counts=dict(counts),
        replay_errors=replay_errors,
        fresh_shops=len(deals),
        slot_types=[dict(c) for c in types],
        cash_seals=seals,
        early_upgrades=procs,
        total_score=sum(x[2] for x in samples),
        rounds=samples,
        discrepancies=problems,
    )


def audit_policy(events, model):
    """Re-evaluate the diagnostic snapshots without fabricating subsequent draws.

    History follows the recorded action even when a new policy prefers a
    different move. Missing information is never read from the live client.
    """
    from types import SimpleNamespace
    import numpy as np
    from tools.red_vine_native import arena
    from plans.silver_city.src.services.red_vine.env import Observation, legal_actions

    decisions = Counter()
    changed = Counter()
    played = Counter()
    inventory = {}
    observations = None
    previous = marked = 0
    last_rid = None
    missing = []
    extra = 0
    for event in events:
        kind = event.get("event")
        if kind == "navigation" and event.get("action") in {"start", "resume"}:
            inventory.clear()
            played.clear()
            observations = last_rid = None
        if kind == "shop":
            inventory[event["rid"]] = (
                dict(zip(event["jokers"], event["eternal"], strict=True)),
                list(event["seals"]),
                event["joker_limit"],
            )
        if kind == "inventory":
            phase = event["phase"]
            label = ("shop", "order", "seal")[phase]
            view = np.array(event["view"], np.float64)
            rows = arena.decide(model.packed, view, phase, gain=model.gain, search=model.search)
            old = [tuple(a) for a, _ in event["rank"]]
            moves = [tuple(map(int, row[:4])) for row in rows]
            decisions[label] += 1
            changed[label] += int(moves[rows[:, 4].argmax()] != old[0])
            if set(old) - set(moves):
                missing.append([event["rid"], label])
            extra += len(set(moves) - set(old))
            if phase == 2 and event["rid"] in inventory:
                seals = inventory[event["rid"]][1]
                seals[:] = [int(view[47 + 4 * i]) for i in range(int(view[45]))]
                if old[0][0] == 7:
                    seals.pop(old[0][1])
        if kind == "hand":
            rid = event["rid"]
            if rid != last_rid:
                previous = marked = 0
                if last_rid != rid - 1:
                    played.clear()
                last_rid = rid
            data = dict(event["obs"])
            for key, cls in (("hand", Card), ("exposed", Card), ("jokers", Joker)):
                data[key] = tuple(cls(**card) for card in data.get(key, ()))
            data["levels"] = {int(k): v for k, v in data["levels"].items()}
            data.update(played=tuple(played.items()), marked_played=marked, previous_kind=previous)
            obs = Observation(**data)
            level, index = divmod(rid, 100)
            role = level // 100
            bonus = min(5, sum(j.edition == 5 for j in obs.jokers))
            flags, seals, limit = inventory.get(rid, ({}, [], 5 + (role == 2) - (role == 5) + bonus))
            c = SimpleNamespace(
                level_id=level,
                round_index=index,
                room=ROOMS[level],
                max_jokers=limit,
                offers=(),
                refresh_cost=4,
                consumables=tuple(Offer(3, k) for k in seals),
                eternal=tuple(flags.get(j.id, False) for j in obs.jokers),
            )
            ranked = model.hands(obs, c)
            if {m.action for m, _ in ranked} != set(legal_actions(obs)):
                missing.append([rid, "cards"])
            observations = (obs, ranked[0][0].action)
        if kind == "prediction" and observations is not None:
            obs, pick = observations
            slots = tuple(event["slots"])
            decisions["cards"] += 1
            changed["cards"] += int(pick != (event["op"], slots))
            if event["op"] == "play":
                previous = event["kind"]
                played[previous] += 1
                marked += sum(bool(obs.hand[i].buff) for i in slots)
            observations = None
    return dict(
        decisions=dict(decisions), changed=dict(changed), missing=missing, additional_options=extra
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("logs", type=Path, nargs="+")
    p.add_argument("--out", type=Path)
    p.add_argument(
        "--model", type=Path, help="Also rank available diagnostic hand and inventory snapshots"
    )
    args = p.parse_args()
    if args.model:
        from plans.silver_city.src.services.red_vine.joint import JointPolicy

        model = JointPolicy(args.model)
    reports = []
    for path in args.logs:
        with path.open(encoding="utf8") as stream:
            report = audit(json.loads(line) for line in stream if line.strip())
        if args.model:
            with path.open(encoding="utf8") as stream:
                report["policy"] = audit_policy(
                    (json.loads(line) for line in stream if line.strip()), model
                )
        reports.append(report)
        print(
            path.name,
            report["levels"],
            report["counts"],
            report["fresh_shops"],
            "discrepancies",
            len(report["discrepancies"]),
        )
    if args.out:
        args.out.parent.mkdir(exist_ok=True, parents=True)
        args.out.write_text(json.dumps(reports, ensure_ascii=False, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
