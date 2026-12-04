"""Our figures against dtaostats.io's own files of the same block (9,651,270)."""
import csv
import io
import json
import unittest

from dtaostats import compare, metrics, output

from .helpers import site_files, snapshot


class Site(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap = snapshot(9651270)
        cls.site_csv, cls.site_json = site_files()
        cls.rep = compare.compare_rows(cls.snap, cls.site_csv, cls.site_json, "site")
        cls.rep_chain = compare.compare_rows(cls.snap, cls.site_csv, cls.site_json, "chain")

    def test_same_rows_same_order(self):
        self.assertTrue(self.rep["same_rows"])
        self.assertTrue(self.rep["same_order"])
        self.assertEqual(self.rep["rows_ours"], 132)

    def test_unchanged_definitions_match_to_float_rounding(self):
        for col in ("registered_at", "price", "low_price", "eq_price", "tao_in", "alpha_in", "alpha_held",
                    "alpha_protocol", "alpha_in/alpha_held", "tao_locked", "liq_price", "json:trading_price"):
            self.assertLess(self.rep_chain["columns"][col]["max_rel_err"], 1e-13, col)
        for col in ("low_price/price%", "liq_price/price%"):
            self.assertEqual(self.rep_chain["columns"][col]["max_rel_err"], 0, col)

    def test_alpha_out_columns_match_with_the_sites_constant(self):
        for col in ("alpha_out", "root_prop"):
            self.assertLess(self.rep["columns"][col]["max_rel_err"], 1e-13, col)
        self.assertLess(self.rep["columns"]["alpha_burned"]["max_rel_err"], 1e-11)
        self.assertEqual(self.rep["columns"]["alpha_burned%"]["max_rel_err"], 0)
        # and differ by exactly that constant with the chain's own SubnetAlphaOut
        ours = metrics.subnet_rows(self.snap, "chain")["rows"]
        site = {int(r["sn"]): r for r in csv.DictReader(io.StringIO(self.site_csv))}
        for n, r in site.items():
            self.assertAlmostEqual(float(r["alpha_out"]) - ours[n]["alpha_out"],
                                   metrics.SITE_ALPHA_OUT_PATCH.get(n, 0.0), places=6)

    def test_yields_differ_only_by_041_versus_the_chains_default_share(self):
        for col in ("yield_per_day%", "yield_per_week%", "yield_per_4week%", "yield_per_year%"):
            self.assertLess(self.rep["columns"][col]["max_rel_err"], 6e-6, col)
            self.assertEqual(self.rep["columns"][col]["skipped"], 38)

    def test_dereg_excess_close(self):
        self.assertLess(self.rep["columns"]["tao_dereg_excess"]["max_rel_err"], 1e-6)

    def test_miner_burn_differs_only_where_the_site_is_stale(self):
        self.assertEqual(sorted(self.rep["miner_burn_differs_on"]), [12, 43, 44, 57, 93, 120])

    def test_csv_header_starts_with_todays_columns(self):
        head = next(csv.reader(io.StringIO(self.site_csv)))
        self.assertEqual(len(head), 29)
        self.assertEqual(output.csv_header([1, 7, 28])[:29], head)

    def test_json_keys_start_with_todays_keys(self):
        site = json.loads(self.site_json)
        rows = metrics.subnet_rows(self.snap)["rows"]
        metrics.add_forecast(rows, None, [1, 7, 28])
        doc = json.loads(output.build_json(9651270, 0.0, rows, {}, {}))
        self.assertEqual(list(doc)[:2], ["time", "block"])
        self.assertEqual([k for k in doc if k.startswith("sn")], [k for k in site if k.startswith("sn")])
        self.assertEqual(list(doc["sn1"])[:15], list(site["sn1"]))


if __name__ == "__main__":
    unittest.main()
