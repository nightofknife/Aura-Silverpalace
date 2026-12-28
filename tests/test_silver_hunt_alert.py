from math import cos, dist, sin, radians
from unittest import TestCase
from unittest.mock import Mock, patch
from plans.silver_city.src.services import hunt_alert as alert, hunt_tracking as track, hunt_status as hs


class TestAlert(TestCase):
    def setUp(self):
        self.frame = hs.decode("P,199802.69,25779.17,32199.03|S,11410304,3,3"
                               "|A,78,31001,200342.24,30901.44,32218.12,-20.073,0"
                               "|A,79,31003,200758.39,30820.42,32218.12,176.302,0"
                               "|A,80,31002,200634.63,30657.07,32218.12,129.536,0",
                               hs.catalog())
        self.target = track.acquire(self.frame, 11410304)
        self.actor = alert.facing(self.frame, self.target)

    def test_patrol_mapping(self):
        atlas = hs.catalog()
        rows = [alert.profile(k, m) for k, v in atlas.items() if v["refresh"] == 3002
                and v["reward"] in range(34, 39) for m in v["roster"]]
        self.assertEqual(len(rows), 347)
        self.assertEqual(sum(p["AlertRange"] > 0 for p in rows), 327)
        self.assertEqual(alert.profile(11110348, 36008)["patrol_type"], 3600848)
        self.assertEqual(alert.profile(11110350, 36008)["patrol_type"], 3600890)
        self.assertEqual(alert.profile(11130306, 32001)["AlertRange"], 0)
        self.assertIsNone(alert.profile(11410304, 35007))

    def test_guard_angle_and_value(self):
        a = self.actor
        self.assertEqual(a["id"], 80)
        self.assertEqual(a["alert_value"], 0.)
        self.assertEqual(a["profile"]["AlertRange"], 600)
        self.assertEqual(a["profile"]["AlertAngle"], 150)
        self.assertTrue(a["profile"]["EnterBattleOnlyWithFullAlert"])
        self.assertEqual(a["profile"]["behavior"], "Chase")
        self.assertFalse(alert.geometry(a, self.frame["player_cm"])["in_sector"])

    def test_near_but_behind_does_not_stop(self):
        p = self.actor["xyz_cm"]
        for degrees, radius, z, status in [(0, 160, 0, "hold"), (65, 150, 0, "hold"),
                                           (80, 140, 0, "follow"), (180, 110, 0, "follow"),
                                           (0, 199, 190, "follow"), (0, 230, 0, "follow")]:
            theta = radians(self.actor["yaw_deg"] + degrees)
            self.frame["player_cm"] = [p[0]+radius*cos(theta), p[1]+radius*sin(theta), p[2]+z]
            self.assertEqual(track.decision(self.frame, self.target, p), status)

    def test_direction_and_turn(self):
        nav = Mock()
        nav.locate.side_effect = lambda xyz: dict(status="ok", feet_cm=xyz)
        nav.preview.return_value = dict(status="ok", estimated_seconds=9.3)
        pt = alert.plan(nav, (199802.69,25779.17,32103.03), self.actor, lambda: None, others=self.frame["actors"])
        self.assertAlmostEqual(pt[0], 200474.78, delta=.05)
        self.assertAlmostEqual(pt[1], 30663.95, delta=.05)
        self.assertTrue(alert.valid_goal(self.actor, pt))
        leg = track._Leg.__new__(track._Leg)
        leg.target_actor, leg.anchor, leg.facing_goal = self.target, self.actor["xyz_cm"], pt
        self.frame["player_cm"] = [200634, 30100, 32218]
        self.frame["actors"][-1]["yaw_deg"] = 20
        self.assertEqual(leg.observe_target(self.frame), "replan")
        self.frame["actors"][-1].pop("yaw_deg")
        self.assertEqual(leg.observe_target(self.frame), "lost")

    def test_prior_positions_using_spawn_facing(self):
        actor = dict(xyz_cm=[199170.24,26205.10,32218],yaw_deg=-43.578663,profile=alert.profile(11410305,31003))
        for pos, expected in [((199096.2,26286.77),False), ((199024.85,26059.52),False),
                              ((199236.25,26031.15),True)]:
            self.assertEqual(alert.ready(actor, (*pos,32218)), expected)
        actor.update(xyz_cm=[195560.51,29133.99,32218],yaw_deg=121.347901)
        self.assertFalse(alert.ready(actor, (195449.12,29059.11,32218)))

    def test_missing_value_is_not_zero(self):
        frame = hs.decode("P,0,0,0|A,78,31001,0,0,0,12,?|A,79,31003,0,0,0,?,12.25", hs.catalog())
        self.assertNotIn("alert_value", frame["actors"][0])
        self.assertNotIn("yaw_deg", frame["actors"][1])
        self.assertEqual(frame["actors"][1]["alert_value"], 12.25)
        with self.assertRaises(ValueError):
            hs.decode("P,0,0,0|A,79,31003,0,0,0,45,nan", hs.catalog())

    def test_alert_of_another_member_can_stop_approach(self):
        # Guard 79 reacted before the nearer guard 80, 2.135 s before transition.
        self.frame["player_cm"] = [200582.99, 30379.02, 32218.15]
        leg = track._Leg.__new__(track._Leg)
        leg.target_actor, leg.anchor = self.target, self.actor["xyz_cm"]
        events = []
        leg.trend = alert.AlertTrend(11410304, events.append)
        member = self.frame["actors"][1]
        self.assertEqual(leg.observe_target(self.frame), "follow")
        member["alert_value"] = .798169
        self.assertEqual(leg.observe_target(self.frame), "hold")
        member["alert_value"] = 101
        self.assertEqual(leg.observe_target(self.frame), "hold")
        member["alert_value"] = 97
        self.assertEqual(leg.observe_target(self.frame), "follow")
        self.assertEqual([(e["actor"], e["phase"]) for e in events],
                         [(79, "rising"), (79, "high"), (None, "resume")])
        self.assertEqual(leg.target_actor.actor, 80)

    def test_stalled_value_expires_and_missing_is_not_a_hold(self):
        trend = alert.AlertTrend(11410304)
        a = self.frame["actors"][1]
        self.frame["player_cm"] = [200582.99, 30379.02, 32218.15]
        for t, value, expected in [(0, 0, False), (.01, 3, True), (.2, 3, True),
                                   (.4, 3, False), (.5, 7, True), (.6, 101, True),
                                   (1.8, 101, True), (3, 101, True), (3.61, 101, False),
                                   (3.7, 100, False), (3.75, 100, False), (3.8, 101, True),
                                   (3.85, None, False)]:
            a["alert_value"] = value
            self.assertEqual(trend.update(self.frame, t), expected, t)

    def test_ignore_ambiguous_off_floor_distant_or_missing_actor(self):
        a = self.frame["actors"][1]
        a["alert_value"] = 101
        trend = alert.AlertTrend(11410304)
        self.assertFalse(trend.update(self.frame, 0))
        self.frame["player_cm"] = [200582.99, 30379.02, 32418.15]
        self.assertFalse(trend.update(self.frame, .05))
        self.frame["player_cm"][2] -= 200
        a["candidates"].append(11410305)
        self.assertFalse(trend.update(self.frame, .1))
        a["candidates"].pop()
        self.assertTrue(trend.update(self.frame, .15))
        group = next(g for g in self.frame["clusters"] if g["cluster"] == 11410304)
        group["matched"].remove(a["id"])
        self.assertFalse(trend.update(self.frame, .2))
        group["matched"].append(a["id"])
        group["state"] = "冷却中"
        self.assertFalse(trend.update(self.frame, .25))

    def test_reacting_group_waits_for_real_combat_signal(self):
        self.frame["player_cm"] = [200582.99, 30379.02, 32218.15]
        self.frame["actors"][1]["alert_value"] = 101
        owner = Mock()
        read = Mock(side_effect=[self.frame, self.frame, None])
        with patch.object(track, "sleep") as wait, patch.object(track, "_Leg") as leg:
            result = track._pursue(owner, Mock(), read, 11410304, None, track.monotonic()+10, None)
        self.assertEqual(result["reason"], "combat")
        self.assertEqual(read.call_count, 3)
        self.assertEqual(wait.call_count, 2)
        leg.assert_not_called()

    def test_fading_requires_continuous_evidence_and_no_other_response(self):
        self.frame["player_cm"] = [200582.99, 30379.02, 32218.15]
        a, b = self.frame["actors"][1:]
        trend = alert.AlertTrend(11410304)
        for t, va, vb, hold, fading in [
            (0, 25, 0, True, False), (.1, 22, 0, False, False),
            (.3, 15, 0, False, False), (.46, 9, 0, False, False),
            (.5, 0, 0, False, False), (.72, 0, 0, False, True),
            (.8, 0, 1, True, False), (.9, 0, 2, True, False),
            (1., 0, 0, False, False), (1.1, 0, None, False, False),
            (1.4, 0, 0, False, False),
        ]:
            a["alert_value"], b["alert_value"] = va, vb
            self.assertEqual(trend.update(self.frame, t), hold, t)
            self.assertEqual(trend.should_reposition(t), fading, t)

    def test_shorter_retry_avoids_second_youth(self):
        k = 11420316
        frame = hs.decode("P,162815.07,88568.46,34836.28|S,11420316,2,2"
                          "|A,82,32002,162968.63,88755.24,34835.5,-67.347,0"
                          "|A,83,32001,162750.62,88755.71,34835.5,-26.49,0", hs.catalog())
        actor = alert.facing(frame, track.acquire(frame, k))
        self.assertEqual(actor["id"], 83)
        nav = Mock()
        nav.locate.side_effect = lambda pt: dict(status="ok", feet_cm=pt)
        nav.preview.return_value = dict(status="ok", estimated_seconds=.31, links=[])
        origin = (162815.07, 88568.46, 34740.28)
        pt = alert.plan(nav, origin, actor, lambda: None, retry=1, others=frame["actors"])
        self.assertTrue(alert.valid_goal(actor, pt))
        self.assertAlmostEqual(dist(pt[:2], actor["xyz_cm"][:2]), 130)
        self.assertGreater(dist(pt[:2], frame["actors"][0]["xyz_cm"][:2]), 110)
        nav.preview.return_value = dict(status="ok", estimated_seconds=.31, links=[1])
        self.assertIsNone(alert.plan(nav, origin, actor, lambda: None, retry=1, others=frame["actors"]))

    def test_reposition_after_zero_uses_restored_heading(self):
        k = 11420316
        atlas = {k: hs.catalog()[k]}
        owner = Mock()
        owner.host.epoch = 1
        events = []
        clock = 0.
        readings = iter([(0., 12.34, -72.294), (.3, 6.34, -72.294), (.65, 0., -72.294),
                         (.73, 0., -26.49), (.87, 0., -26.49), (1.02, 0., -26.49)])

        def scan():
            nonlocal clock
            clock, value, yaw = next(readings)
            return hs.decode("P,162815.07,88568.46,34836.28|S,11420316,2,2"
                             "|A,82,32002,162968.63,88755.24,34835.5,-67.347,0"
                             f"|A,83,32001,162750.62,88755.71,34835.5,{yaw},{value}", atlas)

        with (patch.object(track, "sleep"), patch.object(track, "monotonic", lambda: clock),
              patch.object(track, "_Leg") as leg, patch.object(alert, "plan", return_value=None) as plan):
            leg.return_value.stand.return_value = dict(sample=dict(generation=1))
            result = track._pursue(owner, Mock(), scan, k, None, 20, events.append)
        self.assertEqual(clock, 1.02)
        self.assertEqual(result["reason"], "unreachable")
        self.assertEqual(plan.call_args.args[2]["yaw_deg"], -26.49)
        self.assertEqual(plan.call_args.kwargs["retry"], 1)
        self.assertEqual(events[-1]["reason"], "alert_declined")

    def test_youth_reposition_keeps_waiting_when_only_one_member_resets(self):
        # Selected samples from 11420316 on 2026-12-28, relative to world combat.
        k = 11420316
        atlas = {k: hs.catalog()[k]}
        trend = alert.AlertTrend(k)
        samples = [
            # seconds, player x/y, 154 alert/yaw, 155 alert/yaw
            (-7.862398, 162789.38, 88588.22, 7.302678, -79.461, 34.753902, -73.707),
            (-7.561898, 162798.9, 88580.72, 1.209869, -109.888, 28.661091, -74.61),
            (-6.124309, 162799.27, 88580.42, 0, -67.347, 0, -74.487),
            (-6.086580, 162799.27, 88580.42, 0, -67.347, 0, -26.49),
            (-5.936667, 162799.27, 88580.42, 0, -67.347, 0, -26.49),
            (-5.886544, 162799.27, 88580.42, 0, -67.347, 0, -26.49),
            (-2.965321, 162825.77, 88617.15, 3.33384, -67.347, 3.33384, -26.49),
            (-2.633754, 162841.52, 88648.3, 19.744013, -67.347, 19.744013, -26.49),
            (-1.655563, 162868.61, 88701.89, 0, -128.043, 69.179558, -26.49),
            (-.985498, 162868.67, 88702.02, 32.454109, -128.043, 101, -26.49),
            (-.038037, 162868.67, 88702.02, 79.954605, -128.043, 101, -26.49),
        ]
        retries = []
        for t, x, y, a, yaw_a, b, yaw_b in samples:
            frame = hs.decode(f"P,{x},{y},34836.17|S,11420316,2,2"
                              f"|A,154,32002,162968.63,88755.24,34835.5,{yaw_a},{a}"
                              f"|A,155,32001,162750.62,88755.71,34835.5,{yaw_b},{b}", atlas)
            hold = trend.update(frame, t)
            if trend.should_reposition(t):
                retries.append(t)
                trend.clear_decline()
            if t > -3:
                self.assertTrue(hold, t)
        self.assertEqual(retries, [-5.886544])
