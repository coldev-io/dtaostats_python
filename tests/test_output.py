import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from dtaostats import metrics, output
from dtaostats.simulate import HORIZONS, SCENARIOS, Simulator
from tests.helpers import snapshot, subnet


def _results():
    snap = snapshot(subnet(1, moving_price=0.02), subnet(2, moving_price=0.01, alpha_protocol=5.0))
    sim = Simulator(snap)
    traces, first = {}, None
    for sc in SCENARIOS:
        traces[sc], f = sim.run(28 * 7200, 200, (0, *HORIZONS.values()), sc)
        first = first or f
    return snap, metrics.compute(snap, sim, traces, first)


class OutputTest(unittest.TestCase):
    def test_writes_schema2_and_legacy_files(self):
        snap, res = _results()
        with tempfile.TemporaryDirectory() as tmp:
            paths = output.write_all(Path(tmp), snap, res, {"step_blocks": 200}, True, {1: 0.41, 2: 0.41})
            self.assertEqual([p.name for p in paths], ["dtaostats.json", "dtaostats.json", "dtaostats.csv"])
            doc = json.loads(paths[0].read_text())
            self.assertEqual(doc["schema_version"], 2)
            self.assertEqual(doc["block"], snap.block)
            self.assertTrue(doc["generated_at"].endswith("Z"))
            self.assertEqual({s["netuid"] for s in doc["subnets"]}, {1, 2})
            for key in ("price", "moving_price", "dereg", "yield", "price_drop", "est_yield_4w"):
                self.assertIn(key, doc["subnets"][0])
            legacy = json.loads(paths[1].read_text())
            self.assertEqual(set(legacy), {"time", "block", "sn1", "sn2"})
            self.assertEqual(len(legacy["sn1"]), 15)
            rows = list(csv.DictReader(io.StringIO(paths[2].read_text())))
            self.assertEqual(list(rows[0]), output.LEGACY_CSV_COLUMNS)
            self.assertEqual(len(rows), 2)
            self.assertFalse(list(Path(tmp).glob("**/.*.tmp")))

    def test_json_never_contains_nan(self):
        self.assertIsNone(output._clean(float("nan")))
        self.assertEqual(output._clean({"a": [1.0000000000001234, float("inf")]}), {"a": [1.0, None]})


if __name__ == "__main__":
    unittest.main()
