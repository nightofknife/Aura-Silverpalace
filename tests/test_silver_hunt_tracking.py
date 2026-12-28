"""Regression data from 11110353 on 2026-12-28. No live client required."""
from concurrent.futures import Future
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from contextlib import nullcontext
from math import dist

from plans.silver_city.src.services import hunt_tracking as h

K = 11110353
BEFORE = [(121375.89, 7127.45, 31897.78), (121326.51, 7324.13, 31879.61)]
AFTER = [(120906.77, 7792.20, 31901.11), (121058.61, 7830., 31901.11)]
START = (126525.85, 12984.70, 31506.65)
END = (121460.88, 7238.43, 31901.26)


def snapshot(player=START, positions=BEFORE):
    records = ["P," + ",".join(map(str, player)), f"S,{K},2,2"]
    for i, p in enumerate(positions):
        records.append(f"A,{15+i},{36007+i}," + ",".join(map(str, p)))
    return h.hunt_status.decode("|".join(records), {K: h.hunt_status.catalog()[K]})


class TrackingTest(TestCase):
    def setUp(self):
        self.before = snapshot()
        self.after = snapshot(END, AFTER)
        self.target = h.acquire(self.before, K)
        self.owner = SimpleNamespace(host=SimpleNamespace(epoch=1, read=Mock()), guard=Mock())

    def test_recorded_drift(self):
        self.assertEqual(self.target, h.Target(K, 16, 36008))
        for i, gap in enumerate((783.39, 715.39)):
            t = h.acquire(self.before, K, 36007+i)
            self.assertAlmostEqual(dist(END[:2], AFTER[i][:2]), gap, delta=.02)
            self.assertEqual(h.decision(self.after, t, BEFORE[i]), "replan")
            self.assertEqual(h.decision(snapshot(START, AFTER), t, BEFORE[i]), "follow")

    def test_do_not_retarget_another_actor(self):
        self.after["actors"].reverse()
        self.assertEqual(h.locate(self.after, self.target)[1], AFTER[1])
        a = self.after["actors"][0]
        for changes in (dict(monster=36007), dict(id=77), dict(candidates=[K, 11110347])):
            old = a.copy()
            a.update(changes)
            self.assertEqual(h.decision(self.after, self.target, BEFORE[1]), "lost")
            a.update(old)
        self.after["clusters"][0]["state"] = "冷却中"
        self.assertEqual(h.decision(self.after, self.target, BEFORE[1]), "cooldown")

    def test_nearby_hold_checks_height(self):
        self.assertEqual(h.decision(snapshot(AFTER[1], AFTER), self.target, BEFORE[1]), "hold")
        other_floor = (*AFTER[1][:2], AFTER[1][2]+250)
        self.assertFalse(h.close(other_floor, AFTER[1]))
        self.assertIsNone(h.acquire(self.before, K, 36006))

    def test_mobile_maid_does_not_cancel_useful_first_stride(self):
        # 11130316 moved 1.69 m as the walker was starting a 5.24 m approach.
        key = 11130316
        atlas = h.neighborhood(h.hunt_status.catalog(), key)
        frame = h.hunt_status.decode(
            "P,100611.10,33002.10,33558.25|S,11130316,3,3|A,55,35007,100299,33430,33552", atlas)
        target = h.acquire(frame, key)
        anchor = (100184, 33306, 33552)
        self.assertEqual(h.decision(frame, target, anchor), "follow")
        frame["player_cm"] = [100184, 33150, 33552]
        self.assertEqual(h.decision(frame, target, anchor), "replan")
        frame["player_cm"] = [100299, 33400, 33552]
        self.assertEqual(h.decision(frame, target, anchor), "hold")

    def test_project_and_reject_wrong_floor(self):
        nav = Mock()
        nav.locate.side_effect = lambda pos: dict(status="ok", feet_cm=pos)
        nav.preview.return_value = dict(status="ok", links=[])
        goal = h.approach(nav, END, AFTER[1], lambda: None)
        self.assertAlmostEqual(dist(goal[:2], AFTER[1][:2]), 140)
        nav.locate.side_effect = lambda p: dict(status="ok", feet_cm=(*p[:2], p[2]+300))
        self.assertIsNone(h.approach(nav, END, AFTER[1], lambda: None))
        nav.preview.assert_called_once()

    def test_stationary_guard_can_be_approached_from_the_side(self):
        key = 11410309
        frame = h.hunt_status.decode(
            "P,195449.12,29059.11,32215.67|S,11410309,2,2|A,75,31001,195560.51,29133.99,32218.12",
            h.neighborhood(h.hunt_status.catalog(), key))
        leg = h._Leg.__new__(h._Leg)
        leg.target_actor = h.acquire(frame, key)
        leg.anchor = h.locate(frame, leg.target_actor)[1]
        self.assertEqual(leg.observe_target(frame), "hold")
        leg.flank = True
        self.assertEqual(leg.observe_target(frame), "follow")
        nav = Mock()
        nav.locate.side_effect = lambda pos: dict(status="ok", feet_cm=pos)
        nav.preview.return_value = dict(status="ok", links=[], estimated_seconds=2)
        origin = (195449.12, 29059.11, 32119.67)
        goal = h.approach(nav, origin, leg.anchor, lambda: None, flank=True)
        self.assertGreater(dist(goal, origin), 200)
        nav.preview.return_value["estimated_seconds"] = 15
        self.assertIsNone(h.approach(nav, origin, leg.anchor, lambda: None, flank=True))
        frame["actors"][0]["id"] = 76
        self.assertEqual(leg.observe_target(frame), "lost")

    def pursue(self, frames):
        return h._pursue(self.owner, Mock(), Mock(side_effect=frames), K, None, h.monotonic()+20, None)

    @patch.object(h, "sleep")
    def test_delayed_combat_after_arrival(self, sleep):
        near = snapshot(AFTER[1], AFTER)
        result = self.pursue([near, near, near, None])
        self.assertEqual(result["reason"], "combat")
        self.assertEqual(result["legs"], 0)
        self.assertEqual(sleep.call_count, 3)

    def test_before_walk_recheck(self):
        with patch.object(h, "_Leg") as leg, patch.object(h, "approach", return_value=END):
            leg.return_value.stand.return_value = {"sample": {"generation": 1}}
            gone = snapshot()
            gone["clusters"][0].update(cd=True, state="冷却中")
            self.assertEqual(self.pursue([self.before, gone])["reason"], "cooldown")
            leg.return_value.run.assert_not_called()

    def test_replan_then_handoff(self):
        with patch.object(h, "_Leg") as leg, patch.object(h, "approach", return_value=END) as project:
            leg.return_value.stand.return_value = {"sample": {"generation": 1}}
            leg.return_value.run.side_effect = [h._Stopped("replan"), None]
            result = self.pursue([self.before, self.before, self.after, self.after, None])
            self.assertEqual((result["reason"], result["legs"]), ("combat", 2))
            self.assertEqual([c.args[2] for c in project.call_args_list], [BEFORE[1], AFTER[1]])

    def test_last_walk_delayed_encounter_11110347(self):
        key = 11110347
        atlas = h.neighborhood(h.hunt_status.catalog(), key)
        raw = "|S,11110347,2,2|A,17,36007,118216.21,6627.13,31901.11|A,18,36007,117912.08,6608.23,31901.11"
        far = h.hunt_status.decode("P,121072.05,6707.42,31901.26" + raw, atlas)
        end = h.hunt_status.decode("P,118292.55,6412.88,31901.26" + raw, atlas)
        self.assertFalse(h.close(end["player_cm"], end["actors"][0]["xyz_cm"]))
        host = self.owner.host
        scene = dict(map="SP_OW_Main", paused=False, in_combat=False)
        host.read.side_effect = [(None, (scene,))] * 23 + [(None, (dict(scene, in_combat=True),))]
        with (patch.object(h, "_Leg") as leg, patch.object(h, "approach", return_value=END),
              patch.object(h, "sleep") as wait):
            leg.return_value.stand.return_value = {"sample": {"generation": 1}}
            leg.return_value.run.side_effect = [h._Stopped("replan") for _ in range(5)] + [None]
            report = h._pursue(self.owner, Mock(), Mock(side_effect=[far]*12 + [end]), key,
                                None, h.monotonic()+90, None)
            self.assertEqual((report["reason"], report["legs"], report["actor"]), ("combat", 6, 17))
            self.assertEqual(wait.call_count, 23)

    def test_final_watch_is_bounded_and_cancelable(self):
        host = self.owner.host
        host.read.return_value = (None, (dict(map="SP_OW_Main", paused=False, in_combat=False),))
        with patch.object(h, "monotonic", side_effect=[0, 0, .05, .11]), patch.object(h, "sleep"):
            self.assertFalse(h._watch_encounter(host, Mock(), .1))
        with self.assertRaises(h.TargetRuntimeError):
            h._watch_encounter(host, Mock(side_effect=h.TargetRuntimeError("cancel", "stop")), h.monotonic()+10)
        host.read.assert_called_once()

    def test_replan_limit_after_braking_still_checks_for_encounter(self):
        key = 11130316
        atlas = h.neighborhood(h.hunt_status.catalog(), key)
        end = h.hunt_status.decode(
            "P,100561.04,33101.31,33558.25|S,11130316,3,3|A,55,35007,100161.6,33985.77,33552.28", atlas)
        with (patch.object(h, "_Leg") as leg, patch.object(h, "approach", return_value=END),
              patch.object(h, "_watch_encounter", return_value=True) as watch):
            leg.return_value.stand.return_value = {"sample": {"generation": 1}}
            leg.return_value.run.side_effect = h._Stopped("replan")
            report = h._pursue(self.owner, Mock(), Mock(return_value=end), key, None, h.monotonic()+90, None)
            self.assertEqual(report["reason"], "combat")
            self.assertEqual(report["legs"], 6)
            watch.assert_called_once()

    def test_only_replan_after_confirmed_stop(self):
        leg = h._Leg.__new__(h._Leg)
        leg.check = Mock()
        leg.target_actor, leg.anchor, leg.scan = self.target, BEFORE[1], Mock()
        response = Future()
        response.set_result(self.after)
        def drive(policy, **opts):
            self.assertEqual(policy({}, 0), "walk")
            self.assertIsNone(policy({}, 50))
            if not released:
                raise h.TargetRuntimeError("navigation_unsettled", "stop not confirmed")
        with patch.object(h, "ThreadPoolExecutor") as pool, patch.object(h.DeviceTravel, "drive", side_effect=drive):
            pool.return_value.__enter__.return_value.submit.return_value = response
            for released in (True, False):
                with self.assertRaises(h._Stopped if released else h.TargetRuntimeError):
                    leg.drive(lambda *_: "walk")

    def test_alert_reading_continues_until_braking_releases_input(self):
        leg = h._Leg.__new__(h._Leg)
        leg.check = Mock()
        leg.target_actor, leg.anchor = self.target, BEFORE[1]
        leg.facing_goal = END
        leg.scan = Mock(side_effect=[None])
        first = Future()
        first.set_result(snapshot(BEFORE[1]))
        def submit(callback):
            if callback is leg.scan:
                return first
            result = Future()
            result.set_result(callback())
            return result
        def drive(policy, **opts):
            self.assertEqual(policy({}, 0), "walk")
            self.assertIsNone(policy({}, 50))
            return {"released": True, "stationary": True}
        with (patch.object(h, "ThreadPoolExecutor") as pool,
              patch.object(h.DeviceTravel, "drive", side_effect=drive),
              patch.object(leg, "observe_target", return_value="hold")):
            pool.return_value.__enter__.return_value.submit.side_effect = submit
            with self.assertRaisesRegex(h._Stopped, "combat_signal"):
                leg.drive(lambda *_: "walk")
        leg.scan.assert_called_once()

    def test_reject_changed_session(self):
        read = h._reader(9, h.hunt_status.catalog(), 10)
        with patch.object(h.bridge_io, "exchange", return_value=dict(ok=True, generation=11, result="combat")):
            with self.assertRaises(h.TargetRuntimeError):
                read()

    def test_neighborhood_preserves_competing_groups(self):
        atlas = h.hunt_status.catalog()
        local = h.neighborhood(atlas, K)
        self.assertIn(11110347, local)
        self.assertLess(len(h.hunt_status.query(local)), len(h.hunt_status.query(atlas)))
        # An actor halfway between two same-type clusters must stay ambiguous.
        pos = [(a+b)/2 for a, b in zip(atlas[K]["xyz_cm"], atlas[11110347]["xyz_cm"])]
        raw = f"P,0,0,0|S,{K},1,2|S,11110347,1,2|A,15,36007," + ",".join(map(str, pos))
        for scope in (local, atlas):
            self.assertIsNone(h.acquire(h.hunt_status.decode(raw, scope), K))

    def test_outer_handoff_requires_neutral_input(self):
        scene = dict(map="SP_OW_Main", in_combat=False, paused=False)
        for held in ([], ["attack"]):
            session, guard = Mock(), Mock()
            session.target.operation.return_value = nullcontext()
            host = guard.host
            host.game_pid, host.pid, host.epoch = 123, 456, 1
            control = dict(active=False, held_actions=held, owned=False)
            host.read.side_effect = [(None, (scene,)), (None, (dict(scene, in_combat=True), {"control": control}))]
            with (patch.object(h.background_movement, "stop_channel", return_value=nullcontext()),
                  patch.object(h, "public_drive", return_value=nullcontext(guard)),
                  patch.object(h, "_reader", return_value=Mock(side_effect=[snapshot(BEFORE[1]), None])),
                  patch("plans.silver_city.src.services.combat.run_combat", return_value={"released": True}) as fight,
                  patch.object(h, "sleep")):
                if held:
                    with self.assertRaises(h.TargetRuntimeError):
                        h.track_cluster(session, Mock(), K, host_pid=456, fight=True)
                    fight.assert_not_called()
                else:
                    reply = h.track_cluster(session, Mock(), K, host_pid=456, fight=True)
                    self.assertEqual(reply["actor"], 16)
                    fight.assert_called_once()

    def test_early_world_signal_11140305(self):
        # The first host read 16 ms after the Lua signal still said normal.
        # The next two timestamps are synthetic: no live samples in that gap.
        host = self.owner.host
        control = dict(active=False, held_actions=[], owned=False)
        host.read.side_effect = [
            (None, (dict(map="SP_OW_Main", paused=False, in_combat=active), {"control": control}))
            for active in (False, False, True)]
        check, event = Mock(), Mock()
        with patch.object(h, "monotonic", side_effect=[0, .016, .072, .128]), patch.object(h, "sleep") as wait:
            h._confirm_combat(host, check, event)
        self.assertEqual(check.call_count, 3)
        self.assertEqual(wait.call_count, 2)
        event.assert_called_once_with(dict(stage="hunt_combat_confirmed", wait_ms=128.0))

    def test_transition_fails_closed(self):
        for changes, elapsed in [({}, 4.01), ({"paused": True}, .01), ({"map": "other"}, .01),
                                 ({"in_combat": None}, .01)]:
            host = self.owner.host
            scene = dict(map="SP_OW_Main", paused=False, in_combat=False)
            scene.update(changes)
            host.read.return_value = (None, (scene, {"control": dict(active=False, held_actions=[], owned=False)}))
            with patch.object(h, "monotonic", side_effect=[0, elapsed]), self.assertRaises(h.TargetRuntimeError):
                h._confirm_combat(host, Mock())

    def test_recorded_host_confirmation_sequence_11140320(self):
        # First ten replies were still outside combat. The game clock did
        # not advance between the final negative and first positive sample.
        host = self.owner.host
        replies_ms = [11.525, 61.712, 120.656, 181.997, 234.975, 289.732,
                      341.872, 399.633, 460.141, 513.244, 563.704]
        control = dict(active=False, held_actions=[], owned=False)
        host.read.side_effect = [
            (None, (dict(map="SP_OW_Main", paused=False, in_combat=(i == 10)), {"control": control}))
            for i in range(len(replies_ms))]
        events = []
        with (patch.object(h, "monotonic", side_effect=[0] + [t / 1000 for t in replies_ms]),
              patch.object(h, "sleep") as wait):
            h._confirm_combat(host, Mock(), events.append)
        self.assertEqual(host.read.call_count, 11)
        self.assertEqual(wait.call_count, 10)
        self.assertEqual(events, [dict(stage="hunt_combat_confirmed", wait_ms=563.7)])
