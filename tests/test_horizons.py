"""--horizons, forecast reuse between blocks, and the daemon's block sequencing."""
import asyncio
import csv
import io
import json
import os
import tempfile
import unittest

from dtaostats import cli, metrics, model, output
from dtaostats import storage as st

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "snapshot_9630140.json.gz")


class HorizonsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        meta, raw = st.load_snapshot(FIXTURE)
        state = asyncio.run(st.fetch_state(st.SnapshotSource(raw), meta["block"], meta["hash"],
                                           meta["spec"]))
        cls.sn = model.build(state)

    def test_parse(self):
        hs = metrics.parse_horizons("28d, 1d,7d,12h,1w")
        self.assertEqual([h.blocks for h in hs], [3600, 7200, 50400, 201600])
        self.assertEqual([h.yield_name for h in hs], ["12h", "day", "week", "4week"])
        self.assertEqual(hs[-1].drop_name, "four_weeks")
        for bad in ("", "0d", "3x", "d", "400d"):
            with self.assertRaises(ValueError):
                metrics.parse_horizons(bad)

    def test_custom_horizons_name_their_columns(self):
        hs = metrics.parse_horizons("12h,3d")
        out, summary, info = metrics.compute(self.sn, step=360, horizons=hs)
        m = out[1]
        for key in ("yield_per_12h", "yield_per_3d", "price_drop_12h", "price_drop_3d",
                    "net_yield_per_3d", "est_yield_per_3d", "price_drop_3d_no_root_sell",
                    "net_yield_per_3d_no_root_sell"):
            self.assertIn(key, m)
        self.assertNotIn("yield_per_day", m)
        self.assertNotIn("yield_4wpct", m)       # only with a 28-day horizon
        self.assertEqual(info["horizons"], ["12h", "3d"])
        header = next(csv.reader(io.StringIO(output.render_csv(out))))
        self.assertIn("price_drop_3d%", header)
        self.assertNotIn("price_drop_one_day%", header)
        doc = json.loads(output.render_json(1, 0.0, out, summary, info))
        self.assertIn("est_yield_per_3d", doc["sn1"])

    def test_forecast_reused_for_a_later_block(self):
        hs = metrics.parse_horizons("1d")
        fc = metrics.forecast(self.sn, step=360, horizons=hs)
        out, _, info = metrics.compute(self.sn, step=360, horizons=hs, fc=fc)
        self.assertEqual(info["forecast_block"], fc.block)
        self.assertEqual(out[1]["price_drop_one_day"], fc.per_subnet[1]["price_drop_one_day"])
        # a forecast for another subnet set is not reused
        stale = metrics.Forecast(fc.block - 5, fc.netuids[:-1], {}, {}, hs)
        _, _, info = metrics.compute(self.sn, step=360, horizons=hs, fc=stale)
        self.assertEqual(info["forecast_block"], self.sn.block)


class DaemonTest(unittest.TestCase):
    def test_next_block(self):
        self.assertEqual(cli.next_block(None, 100, 1), 100)
        self.assertIsNone(cli.next_block(100, 100, 1))
        self.assertEqual(cli.next_block(100, 103, 1), 101)      # catch up in order
        self.assertIsNone(cli.next_block(100, 104, 5))
        with self.assertLogs("dtaostats", "WARNING"):
            self.assertEqual(cli.next_block(100, 200, 1), 200)  # too far behind: jump

    def test_effective_settings_in_meta_are_redacted(self):
        args = cli.parse_args(["--url", "wss://u:pw@node.example:9944/k/secret", "--every", "2",
                               "--horizons", "1d,3d"])
        s = cli.effective_settings(args)
        self.assertEqual(s["url"], "wss://node.example:9944")
        self.assertEqual((s["every"], s["horizons"]), (2, "1d,3d"))
        self.assertNotIn("secret", json.dumps(s))

    def test_per_block_retention(self):
        with tempfile.TemporaryDirectory() as d:
            for b in range(95, 105):
                output.write_atomic(os.path.join(d, f"{b}.json"), "{}")
            output.write_atomic(os.path.join(d, "notes.txt"), "")
            output.prune_per_block(d, 3)
            self.assertEqual(sorted(os.listdir(d)), ["102.json", "103.json", "104.json",
                                                     "notes.txt"])


if __name__ == "__main__":
    unittest.main()
