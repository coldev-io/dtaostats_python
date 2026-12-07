import copy
import json
from pathlib import Path
import unittest

from dtaostats.model import buy, emission, inject, metrics, price, report, root_proportion, sell, shares, simulate
from dtaostats.snapshot import validate
from dtaostats.storage import compact, decode, prefix, schema, storage_key, xxh64

FIXTURE = Path(__file__).parent.parent / "examples" / "snapshot-9631241.json"


class ModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snapshot = json.loads(FIXTURE.read_text())

    def subnet(self, uid=72):
        return copy.deepcopy(next(s for s in self.snapshot["subnets"] if s["netuid"] == uid))

    def test_substrate_hash_vectors(self):
        self.assertEqual(xxh64(b"").hex(), "99e9d85137db46ef")
        self.assertEqual(prefix("System", "Account").hex(), "26aa394eea5630e07c48ae0c9558cef7b99d880ec681799c0cf30e8886371da9")
        field = schema()["subnets"]["tao"]
        key = storage_key(field, 72)
        self.assertEqual(key, "0x658faa385070e074c85bf6b568cf05557a57dce016211512d1700561066b85a34800")

    def test_scale_rejects_truncation_and_invalid_bool(self):
        for data in (b"", b"\x01", b"\x03"):
            with self.assertRaises(ValueError):
                compact(data)
        with self.assertRaises(ValueError):
            decode("0x02", {"codec": "bool", "storage": "test"})
        with self.assertRaises(ValueError):
            decode(None, {"codec": "u64", "storage": "required"})

    def test_runtime_dispatch_rejects_unknown_versions(self):
        self.assertEqual(schema(497)["spec_version"], 497)
        self.assertEqual(schema(498)["spec_version"], 498)
        for version in (496, 499, "498"):
            with self.assertRaises(ValueError):
                schema(version)
        bad = copy.deepcopy(self.snapshot)
        bad["source"]["spec_version"] = 499
        with self.assertRaises(ValueError):
            validate(bad)

    def test_runtime_498_fixture_decodes_every_aggregate_field(self):
        snapshot = json.loads((FIXTURE.parent / "snapshot-9671240.json").read_text())
        validate(snapshot)
        self.assertEqual(len(snapshot["subnets"]), 134)
        spec = schema(snapshot["source"]["spec_version"])
        for target, uid, fields in [(snapshot["globals"], None, spec["globals"])] + [
                (s, s["netuid"], spec["subnets"]) for s in snapshot["subnets"]]:
            for name, field in fields.items():
                actual = field["default"] if field.get("constant") else decode(
                    snapshot["raw_storage"][storage_key(field, uid)], field)
                expected = snapshot["source"]["timestamp"] * 1000 if name == "timestamp" else target[name]
                self.assertEqual(actual, expected, (uid, name))

    def test_snapshot_matches_live_research_and_issuance_definition(self):
        validate(self.snapshot)
        s = self.subnet()
        self.assertEqual(self.snapshot["source"]["block"], 9631241)
        self.assertAlmostEqual(price(s), .0015674302749642912, places=14)
        self.assertAlmostEqual(s["issuance"], s["alpha_in"] + s["alpha_out"] + s["alpha_reservoir"])
        self.assertAlmostEqual(root_proportion(s, self.snapshot["globals"]), .1450736651503544, places=5)
        # AlphaAssets tracked issuance has a different baseline and must never
        # replace the runtime's reserve + outstanding definition.
        self.assertNotEqual(s["issuance"], s["tracked_issuance"])

    def test_weighted_pool_round_trip_and_injection_preserve_price(self):
        s = self.subnet()
        s["quote_weight"] = .3
        initial = copy.deepcopy(s)
        received = buy(s, 100)
        returned = sell(s, received)
        self.assertAlmostEqual(returned, 100, places=9)
        self.assertAlmostEqual(s["tao"], initial["tao"], places=9)
        initial_price = price(s)
        inject(s, 12, 3)
        self.assertAlmostEqual(price(s), initial_price, places=13)

    def test_reservoirs_conserve_deposits_at_weight_bound(self):
        s = self.subnet()
        initial_tao, initial_alpha = s["tao"], s["alpha_in"]
        inject(s, 1e15, 5)
        self.assertAlmostEqual(s["tao"] + s["tao_reservoir"], initial_tao + 1e15)
        self.assertAlmostEqual(s["alpha_in"] + s["alpha_reservoir"], initial_alpha + 5)
        self.assertLessEqual(s["quote_weight"], .99)

    def test_halving_uses_issuance_thresholds(self):
        self.assertEqual(emission(0), 1)
        self.assertEqual(emission(10_499_999), 1)
        self.assertEqual(emission(10_500_000), .5)
        self.assertEqual(emission(15_750_000), .25)
        self.assertEqual(emission(21_000_000), 0)

    def test_gate_burn_scaling_disabled_and_all_burn_fallback(self):
        ss = [self.subnet(72), self.subnet(1)]
        for s in ss:
            s["moving_price"] = .1
            s["miner_burned"] = 0
        g = copy.deepcopy(self.snapshot["globals"])
        allocation = shares(ss, g, 9631242)
        self.assertAlmostEqual(sum(allocation.values()), 1)
        ss[0]["emission_enabled"] = False
        allocation = shares(ss, g, 9631242)
        self.assertEqual(allocation[72], 0)
        self.assertEqual(allocation[1], 1)
        for s in ss:
            s["emission_enabled"] = True
            s["miner_burned"] = 1
        allocation = shares(ss, g, 9631242)
        self.assertAlmostEqual(allocation[72], .5)

    def test_gate_bar_is_stable_between_update_blocks(self):
        g = copy.deepcopy(self.snapshot["globals"])
        old = g["gate_bar"]
        shares(self.snapshot["subnets"], g, 9631242)
        self.assertEqual(g["gate_bar"], old)
        shares(self.snapshot["subnets"], g, 9631440)
        self.assertGreater(g["gate_bar"], 0)

    def test_forecast_does_not_mutate_snapshot_and_step_converges(self):
        before = copy.deepcopy(self.snapshot)
        fine, _ = simulate(self.snapshot, 360, 1)
        coarse, _ = simulate(self.snapshot, 360, 20)
        self.assertEqual(self.snapshot, before)
        for a, b in zip(fine["subnets"], coarse["subnets"]):
            if price(a) > 0:
                self.assertLess(abs(price(a) - price(b)) / price(a), .005)

    def test_zero_horizon_never_fabricates_returns(self):
        result = report(self.snapshot, 0)
        self.assertIsNone(result["sn72"]["yield_4wpct"])
        self.assertIsNone(result["sn72"]["forecast"]["total_return_pct"])
        self.assertIsNone(metrics(self.subnet(), self.snapshot["globals"])["tao_dereg_excess"])
        json.dumps(result, allow_nan=False)

    def test_snapshot_validation_rejects_missing_weights_and_nonfinite_data(self):
        bad = copy.deepcopy(self.snapshot)
        bad["subnets"][0]["weights"] = [0, 0, .5, .5, .5]
        with self.assertRaises(ValueError):
            validate(bad)
        bad = copy.deepcopy(self.snapshot)
        bad["subnets"][0]["tao"] = float("nan")
        with self.assertRaises(ValueError):
            validate(bad)


if __name__ == "__main__":
    unittest.main()
