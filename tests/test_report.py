import json
import tempfile
import unittest

from dtaostats import report, simulate
from dtaostats.chain import SUBNET_ITEMS, Snapshot


def subnet(netuid, **values):
    s = {name: default for name, _p, _i, _d, default, *_ in SUBNET_ITEMS}
    s.update(netuid=netuid, mechanism=1, subtoken_enabled=True, first_emission_block=1, tempo=360,
             alpha_in=1_000_000.0, tao_in=10_000.0, alpha_out=2_000_000.0, alpha_staked=1_500_000.0,
             moving_price=0.01, w_quote=0.5, registered_at=1, name=f"sn{netuid}")
    s.update(values)
    return s


GLOBALS = {"tao_weight": 0.18, "total_issuance": 10_700_000.0, "moving_alpha": 0.000003, "gate_bar": 0.0,
           "gate_exponent": 3.0, "bar_rank": 32, "bar_quantile": 0.61, "immunity_period": 432_000,
           "refund_block": 8_334_450, "timestamp_ms": 0, "root_tao": 4_000_000.0}


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.snapshot = Snapshot(9_000_000, "0x00", 497, dict(GLOBALS), {1: subnet(1), 2: subnet(2, moving_price=0.02, tao_in=20_000.0)})
        days = [d * simulate.BLOCKS_PER_DAY for d in (1, 7, 28)]
        self.doc = report.build(self.snapshot, simulate.run(self.snapshot, days, "hold"),
                                simulate.run(self.snapshot, days, "sell"), 1.0)

    def test_keeps_the_original_keys_and_adds_forecasts(self):
        row = self.doc["sn1"]
        for key in ("price", "trading_price", "low_price", "tao_in", "alpha_in", "alpha_out", "alpha_held", "alpha_burned",
                    "alpha_ratio", "tao_locked", "tao_dereg_excess", "liq_price", "root_prop", "yield_4wpct", "burnpct"):
            self.assertIn(key, row)
        self.assertIsNotNone(row["drop_4w"])
        self.assertGreater(row["yield_4w"], row["yield_day"] > 0)
        self.assertEqual(row["dereg_rank"], 1)

    def test_selling_lowers_the_price_path(self):
        self.assertGreater(self.doc["sn1"]["drop_4w_sell"], self.doc["sn1"]["drop_4w"])

    def test_files_round_trip(self):
        with tempfile.TemporaryDirectory() as out:
            report.write(self.doc, out)
            with open(f"{out}/dtaostats.json") as f:
                self.assertEqual(json.load(f)["block"], 9_000_000)
            with open(f"{out}/dtaostats.csv") as f:
                header = f.readline().strip().split(",")
            self.assertEqual(header[:3], ["sn", "registered_at", "price"])
            self.assertEqual(header[28], "est_yield_per_4week%")


if __name__ == "__main__":
    unittest.main()
