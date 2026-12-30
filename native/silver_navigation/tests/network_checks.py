"""Static regression checks for the joint C++ network. Requires a baked bundle."""

from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from bindings import NativePlanner  # noqa: E402
from network_audit import NetworkData, cached, check_network, sha  # noqa: E402
from routing import resolve  # noqa: E402


class Joined(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = args.bundle / "map"
        cls.dll = args.bundle / "silver_navigation.dll"
        cls.requests = json.loads(args.requests.read_bytes())
        cls.g = NetworkData(cls.folder)
        cls.nav = NativePlanner(cls.dll, cls.folder)
        cls.cache = {}

    @classmethod
    def tearDownClass(cls):
        cls.nav.close()

    def sample(self, suite="dev", group=None):
        for r in self.requests["cases"]:
            if r["suite"] != suite or group and r["group"] != group:
                continue
            if r["id"] not in self.cache:
                self.cache[r["id"]] = resolve(self.nav, r["args"])
            yield r, self.cache[r["id"]]

    def test_header_and_landmark_lower_bounds(self):
        g = self.g
        self.assertEqual(g.layer, self.requests["layer_sha"])
        self.assertEqual(sha(self.folder / "streets.bin"), self.requests["street_sha"])
        self.assertTrue(self.nav.street_info["network"]["loaded"])
        self.assertEqual(self.nav.street_info["edges"], len(g.edges))
        summary = check_network(g)
        self.assertGreater(summary["links"], 0)
        self.assertTrue(all(summary["directed_access"]))
        self.assertLessEqual(summary["max_seam_deg"], 12.0001)
        self.assertGreater(np.count_nonzero(g.edges["kind"] == 4), 0)
        self.assertGreater(np.count_nonzero(g.edges["kind"] == 5), 0)
        manifest = args.bundle / "bundle.json"
        if manifest.exists():
            m = json.loads(manifest.read_text(encoding="utf-8-sig"))
            self.assertEqual(g.layer, m["secondary_sha256"])
            for k, v in m["files"].items():
                self.assertEqual(sha(args.bundle / k), v["sha256"], k)

    def test_access_chains_and_direction(self):
        g = self.g
        for tail in (False, True):
            n = g.faces_count
            counts = np.diff(g.lookup)[int(tail) * n : (int(tail) + 1) * n]
            self.assertGreater(np.count_nonzero(counts), 0)
            self.assertTrue(np.all((counts == 0) | ((counts >= 3) & (counts <= 5))))
            for face in np.flatnonzero(counts)[::419]:
                labels = g.labels(face, tail)
                self.assertEqual(len(np.unique(labels["node"])), len(labels))
                for label in labels:
                    node = label["node"]
                    seen = set()
                    while label["next"] != 0xFFFFFFFF:
                        j = label["next"]
                        self.assertNotIn(int(j), seen)
                        seen.add(int(j))
                        after = g.access[j]
                        self.assertEqual(node, after["node"])
                        self.assertLess(after["cost"], label["cost"])
                        label = after
                    self.assertEqual(label["gate"], 0xFFFFFFFF)
                    self.assertEqual(label["cost"], 0)

    def test_direct_short_and_shared_access(self):
        modes = set()
        for request, r in self.sample():
            if not request["group"].startswith("short"):
                continue
            self.assertEqual(r["status"], "ok")
            n = r["street"]["network"]
            modes.add(n["mode"])
            if n["mode"] == 1:
                self.assertEqual(n["searches"], 0)
                self.assertEqual(n["cached_cm"], 0)
                self.assertEqual(r["selected"]["metrics"]["vertices"], 2)
        self.assertTrue({1, 3}.issubset(modes))

    def test_unserved_regions_in_both_directions(self):
        seen = {}
        for request, r in self.sample("gaps"):
            self.assertEqual(r["status"], "ok", request["group"])
            seen.setdefault(request["group"], []).append(request["args"])
        self.assertTrue(seen)
        for a, b in seen.values():
            self.assertEqual(a["feet_cm"], b["goal_cm"])
            self.assertEqual(a["goal_cm"], b["feet_cm"])

    def test_chain_and_provenance(self):
        examples = []
        for request, r in self.sample():
            if r["status"] != "ok":
                continue
            n = r["street"]["network"]
            self.assertLessEqual(n["searches"], 1)
            if n["mode"] != 2:
                continue
            selected = r["selected"]
            points = selected["walk"]["points"]
            info = cached(self.g, dict(street=r["street"], metrics=selected["metrics"], line=points))
            self.assertGreater(info["cached_points"], 1)
            self.assertEqual(len(points) - 1, len(selected["walk"]["heights"]))
            self.assertEqual(n["searches"], 1)
            self.assertTrue(
                all(
                    self.nav.portal(i, j)["status"] == "ok"
                    for i, j in zip(selected["corridor"], selected["corridor"][1:])
                )
            )
            if n["secondary_cm"] and n["primary_cm"]:
                examples.append((request, r))
        self.assertTrue(any(r["street"]["network"]["intervals"] for _, r in examples))
        self.assertTrue(any(r["street"]["network"]["link_edges"] for _, r in examples))
        self.assertTrue(any(r["street"]["network"]["labels_used"] for _, r in examples))
        request, r = examples[0]
        again = self.nav.plan(**request["args"], workers=1, limit=5)
        self.assertEqual(r["selected"]["walk"], again["candidates"][0]["walk"])
        self.assertEqual(r["street"]["edge_ids"], again["street"]["edge_ids"])
        for child in again["candidates"]:
            proof = self.nav._street_report(child["index"])
            self.assertTrue(proof["edge_ids"])
            self.assertGreater(proof["retained_cm"], 0)

    def test_no_cached_edges_after_plain_or_failed_request(self):
        r = next(row for row in self.requests["cases"] if row["suite"] == "field")
        with self.nav.plain_search():
            a = self.nav.plan(**r["args"], limit=1)
            self.assertFalse(a["street"]["hit"])
            self.assertEqual(a["street"]["network"]["mode"], 0)
        b = self.nav.plan((900000, 900000, 0), r["args"]["goal_cm"])
        self.assertNotEqual(b["status"], "ok")
        self.assertEqual(b["street"]["edge_ids"], [])
        self.assertEqual(b["street"]["network"]["cached_cm"], 0)

    def test_reject_truncated_or_mismatched_layer(self):
        # Only immutable inputs are linked. network.bin is always a new file.
        with tempfile.TemporaryDirectory() as scratch:
            target = Path(scratch)
            for name in ["graph.bin", "world.bin", "inputs.json", "streets.bin"]:
                try:
                    os.link(self.folder / name, target / name)
                except OSError:
                    shutil.copyfile(self.folder / name, target / name)
            dest = target / "network.bin"
            with (self.folder / "network.bin").open("rb") as f:
                dest.write_bytes(f.read(80))
            with self.assertRaisesRegex(RuntimeError, "truncated"):
                NativePlanner(self.dll, target)
            shutil.copyfile(self.folder / "network.bin", dest)
            with dest.open("r+b") as f:
                f.seek(40)
                v = f.read(1)
                f.seek(40)
                f.write(bytes([v[0] ^ 128]))
            with self.assertRaisesRegex(RuntimeError, "checksum|mismatch"):
                NativePlanner(self.dll, target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("requests", type=Path)
    args = parser.parse_args()
    unittest.main(argv=sys.argv[:1], verbosity=2)
