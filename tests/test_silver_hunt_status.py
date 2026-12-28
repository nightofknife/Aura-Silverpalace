import unittest
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
from tools import silver_hunt_status as hunt


class HuntStatusTest(unittest.TestCase):
    def setUp(self):
        self.data = hunt.catalog()
        self.prefix = "P,56668,97125,33131"
        self.actor = "|A,1,35001,56412,93488,33089"

    def state(self, suffix, key=11240402):
        result = hunt.decode(self.prefix + suffix, self.data)
        return next(r for r in result["clusters"] if r["cluster"] == key)["state"]

    def test_atlas(self):
        self.assertEqual(len(self.data), 256)
        normal = [v for v in self.data.values() if v["refresh"] == 3002]
        self.assertEqual(Counter(x["reward"] for x in normal),
                         {34: 29, 35: 26, 36: 26, 37: 42, 38: 22, 3: 1})
        self.assertEqual(self.data[11410306]["material"], "锁链")
        self.assertEqual(self.data[11260309]["material"], "接信器")
        self.assertEqual(len([v for v in self.data.values() if v["group"]]), 145)

    def test_unknown_without_actor(self):
        self.assertEqual(self.state(""), "未加载")
        self.assertEqual(self.state(self.actor), "未加载")
        self.assertEqual(self.state("|S,11240402,0,2"), "已加载未确认")
        self.assertEqual(self.state("|S,11240402,2,2"), "已加载未确认")
        self.assertEqual(self.state("", 61260301), "其他场景")

    def test_presence(self):
        stream = "|S,11240402,2,2"
        self.assertEqual(self.state(stream + self.actor), "现场有怪")
        self.assertEqual(self.state(stream + self.actor.replace("33089", "35089")), "已加载未确认")
        self.assertEqual(self.state(stream + self.actor.replace("35001", "31001")), "已加载未确认")
        self.data[11240301] = self.data[11240402]
        self.assertEqual(self.state(stream + "|S,11240301,2,2" + self.actor), "已加载未确认")

    def test_facing_is_optional_and_does_not_prove_aggro(self):
        raw = self.prefix + self.actor
        self.assertNotIn("yaw_deg", hunt.decode(raw, self.data)["actors"][0])
        self.assertEqual(hunt.decode(raw + ",-20.073", self.data)["actors"][0]["yaw_deg"], -20.073)
        self.assertEqual(self.state(self.actor + ",45"), "未加载")
        with self.assertRaises(ValueError):
            hunt.decode(raw + ",nan", self.data)

    def test_cooldown(self):
        self.assertEqual(self.state("|D,11240402"), "冷却中")
        self.assertEqual(self.state("|D,11240402|S,11240402,2,2" + self.actor), "信号冲突")
        self.assertEqual(self.state("|S,11240402,0,2" + self.actor), "信号冲突")

    def test_partial_group_does_not_confirm_missing_type(self):
        raw = self.prefix + "|S,11240301,1,2|A,3,35001,50178,99137,33140"
        response = {"ok": True, "result": raw}
        with patch("plans.silver_city.src.services.bridge_io.exchange", return_value=response) as io:
            result = hunt.snapshot(123, self.data)
        io.assert_called_once()
        self.assertIs(io.call_args.kwargs["mutating"], False)
        for monster, message in [(35001, "现场有怪"), (35002, "指定类型未确认")]:
            with redirect_stdout(StringIO()) as output:
                hunt.display(result, self.data, [11240301], monster)
            self.assertIn(message, output.getvalue().splitlines()[-1])

    def test_reject_bad_input(self):
        for bad in ["combat", "X/player", "P,1,2,nan", self.prefix + "|S,11240402,3,2",
                    self.prefix + "|D,0", self.prefix + self.actor * 2]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                hunt.decode(bad, self.data)

    def test_payload(self):
        data = hunt.query(self.data)
        self.assertLessEqual(len(data), 32768)
        self.assertEqual(data.count(b"\n"), 1)
        for word in (b"USPBattleMonsterSystem", b"Req_", b"GetBattleMonsterArcheTypeID", b"ROWS"):
            self.assertNotIn(word, data)
