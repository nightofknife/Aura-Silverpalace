from unittest import TestCase
from unittest.mock import Mock

from plans.silver_city.src.services.hunt_series import run_series
from plans.silver_city.src.services.hunt_status import catalog


class SeriesTest(TestCase):
    def setUp(self):
        self.keys = [11110348, 11110350, 11110351]
        self.atlas = catalog()
        self.done = set()
        self.report = dict(reason="combat", combat=dict(seen=True, released=True, reason="outside_fight"))

    def scan(self):
        rows = []
        for i, k in enumerate(self.keys):
            cd = k in self.done
            rows.append(dict(cluster=k, state="冷却中" if cd else "现场有怪",
                             cd=cd, distance_m=i+1, counts=[0 if cd else 2, 2]))
        return dict(clusters=rows, bag=[len(self.done), 5, 1, 0])

    def test_credit_actual_and_keep_planned(self):
        def fight(key):
            actual = self.keys[-1] if not self.done else key
            self.done.add(actual)
            return self.report, self.atlas[actual]["roster"]
        result = run_series(self.atlas, self.keys, 3, scan=self.scan, engage=fight)
        self.assertEqual(result["reason"], "complete")
        self.assertEqual([r["actual"] for r in result["receipts"]], [11110351, 11110348, 11110350])
        self.assertTrue(all(r["gain"] == [1, 0, 0, 0] for r in result["receipts"]))

    def test_ambiguous_or_wrong_enemy_stops(self):
        for cleared, reason in [([], "ambiguous_encounter"), (self.keys, "ambiguous_encounter"),
                                (self.keys[:1], "unconfirmed_group")]:
            self.done.clear()
            def fight(key):
                self.done.update(cleared)
                return self.report, [31001]
            hook = Mock(side_effect=fight)
            self.assertEqual(run_series(self.atlas, self.keys, 3, scan=self.scan, engage=hook),
                             dict(reason=reason, receipts=[]))
            hook.assert_called_once()

    def test_unreachable_does_not_loop(self):
        hook = Mock(return_value=(dict(reason="unreachable"), []))
        self.assertEqual(run_series(self.atlas, self.keys, 3, scan=self.scan, engage=hook)["reason"],
                         "no_visible_target")
        self.assertEqual(hook.call_count, 3)

    def test_no_encounter_tries_next_visible_group_without_credit(self):
        def fight(key):
            if key == self.keys[0]:
                return dict(reason="no_encounter"), []
            self.done.add(key)
            return self.report, self.atlas[key]["roster"]
        result = run_series(self.atlas, self.keys, 2, scan=self.scan, engage=fight)
        self.assertEqual(result["reason"], "complete")
        self.assertEqual([r["actual"] for r in result["receipts"]], self.keys[1:])
