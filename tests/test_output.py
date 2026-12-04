"""File formats, horizons as settings, atomic writes."""
import csv
import io
import json
import os
import tempfile
import unittest

from dtaostats import metrics, output

from .helpers import snapshot


def rows_with(drop):
    rows = metrics.subnet_rows(snapshot(9651270))["rows"]
    metrics.add_forecast(rows, drop, [1, 7, 28])
    return rows


class Output(unittest.TestCase):
    def test_formats_follow_the_site(self):
        fc = {"drop": {d: {n: 1.23456 for n in range(200)} for d in (1, 7, 28)},
              "est_drop": {d: {n: 2.5 for n in range(200)} for d in (1, 7, 28)}}
        text = output.build_csv(rows_with(fc), [1, 7, 28])
        rows = list(csv.reader(io.StringIO(text)))
        head = rows[0]
        r = dict(zip(head, rows[1]))
        self.assertEqual(r["price_drop_one_day%"], "1.2346")
        self.assertRegex(r["yield_per_day%"], r"^-?\d+\.\d{4}$")
        y28 = float(r["yield_per_4week%"])
        self.assertAlmostEqual(float(r["net_yield_per_4week%"]), ((1 + y28 / 100) * (1 - 0.0123456) - 1) * 100, 3)
        self.assertTrue(text.endswith("\n") and "\r" not in text)

    def test_empty_forecast_cells_before_the_first_run(self):
        text = output.build_csv(rows_with(None), [1, 7, 28])
        r = dict(zip(*list(csv.reader(io.StringIO(text)))[:2]))
        self.assertEqual(r["price_drop_four_weeks%"], "")
        self.assertEqual(r["est_yield_per_4week%"], "")
        doc = json.loads(output.build_json(1, 0.0, rows_with(None), {}, {}))
        self.assertIsNone(doc["sn86"]["yield_4wpct"])

    def test_other_horizons_get_their_own_columns(self):
        rows = metrics.subnet_rows(snapshot(9651270))["rows"]
        metrics.add_forecast(rows, None, [1, 14, 90])
        head = output.build_csv(rows, [1, 14, 90]).splitlines()[0].split(",")
        self.assertEqual(head[:29], output.LEGACY_CSV)
        self.assertIn("price_drop_14d%", head)
        self.assertIn("price_drop_90d%", head)
        self.assertIn("yield_per_90d%", head)
        self.assertNotIn("price_drop_7d%", head)

    def test_atomic_write_leaves_no_temp_files(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "x.json")
            output.atomic_write(p, "a")
            output.atomic_write(p, "b")
            self.assertEqual(open(p).read(), "b")
            self.assertEqual(os.listdir(d), ["x.json"])


if __name__ == "__main__":
    unittest.main()
