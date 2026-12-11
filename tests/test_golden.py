"""Offline end-to-end tests on a storage snapshot of block 9630140 (no network).

* the state read reproduces what the chain itself computed in that block
  (emission shares through the gate, root proportion, injection terms);
* state-only metrics equal dtaostats.io's output for the same block;
* the full output (incl. the simulation) matches the stored golden file.

Regenerate the golden file after an intended change with
``python -m tests.test_golden --regenerate``.
"""
import asyncio
import csv
import gzip
import json
import math
import os
import sys
import unittest

import numpy as np

from dtaostats import chain as C
from dtaostats import metrics, model, output, simulate
from dtaostats.storage import SnapshotSource, fetch_state, load_snapshot

HERE = os.path.join(os.path.dirname(__file__), "fixtures")
SNAPSHOT = os.path.join(HERE, "snapshot_9630140.json.gz")
REFERENCE = os.path.join(HERE, "dtaostats_io_9630140.json")
REFERENCE_CSV = os.path.join(HERE, "dtaostats_io_9630140.csv")
GOLDEN = os.path.join(HERE, "golden_9630140.json.gz")


def load():
    meta, raw = load_snapshot(SNAPSHOT)
    st = asyncio.run(fetch_state(SnapshotSource(raw), meta["block"], meta["hash"], meta["spec"]))
    sn = model.build(st)
    return st, sn, metrics.compute(sn)


class GoldenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.st, cls.sn, (cls.out, cls.summary, _) = load()

    def test_emission_shares_match_chain(self):
        sn = self.sn
        shares, _ = C.subnet_emission_shares(
            np.where(sn.emit, sn.moving_price, 0.0), np.where(sn.emit, sn.miner_burned, 1.0),
            sn.emit & sn.emission_enabled, sn.gate_bar, sn.gate_exponent)
        ours = C.block_emission_for_issuance(sn.tao_issuance) * shares
        chain = sn.tao_in_emission + sn.excess_tao      # what run_coinbase stored this block
        np.testing.assert_allclose(ours, chain, atol=1e-6)

    def test_root_prop_and_terms_match_chain(self):
        sn = self.sn
        rp = C.root_proportion(sn.root_tao, sn.tao_weight, sn.issuance)
        np.testing.assert_allclose(rp, sn.root_prop, rtol=1e-7)
        _, alpha_in, excess = C.subnet_terms(
            sn.tao_in_emission + sn.excess_tao, C.balancer_price(sn.x, sn.y, sn.w),
            C.block_emission_for_issuance(sn.issuance), sn.root_prop)
        np.testing.assert_allclose(alpha_in, sn.alpha_in_emission, atol=1e-6)
        np.testing.assert_allclose(excess, sn.excess_tao, atol=1e-6)

    def test_state_metrics_equal_dtaostats_io(self):
        with open(REFERENCE) as f:
            ref = json.load(f)
        self.assertEqual(ref["block"], self.sn.block)
        self.assertEqual({f"sn{n}" for n in self.out}, {k for k in ref if k.startswith("sn")})
        for n, m in self.out.items():
            r = ref[f"sn{n}"]
            for key in ("price", "trading_price", "tao_in", "alpha_in", "liq_price"):
                self.assertAlmostEqual(m[key] / r[key], 1.0, places=12, msg=f"sn{n} {key}")
            if not m["dereg_unfavorable"]:
                self.assertAlmostEqual(m["tao_dereg_excess"], r["tao_dereg_excess"], delta=0.05,
                                       msg=f"sn{n}")

    def test_takeover_columns_equal_dtaostats_io(self):
        # on the original's own pool inputs the formulas reproduce its columns exactly
        with open(REFERENCE_CSV) as f:
            ref = list(csv.DictReader(f))
        col = lambda k: np.array([float(r[k]) for r in ref])
        got = metrics.takeover_columns(col("alpha_in"), col("tao_in"), col("w2"), 3000.0)
        for key in ("TH", "TH0f", "X1", "X2", "stakef", "phi", "adebt", "abought"):
            np.testing.assert_allclose(got[key], col(key), rtol=1e-8, atol=1e-12, err_msg=key)
        np.testing.assert_array_equal(got["underwater"], [r["underwater"] == "True" for r in ref])
        # and from our own state they agree where the pool state does (alpha_in exact)
        for r in ref:
            m = self.out[int(r["sn"])]
            self.assertAlmostEqual(m["X1"], float(r["X1"]), places=9)
            self.assertEqual(m["underwater"], r["underwater"] == "True")

    def test_choices(self):
        with self.assertRaises(ValueError):
            metrics.Choices(root_sell=1.5)
        with self.assertRaises(ValueError):
            metrics.Choices(alpha_held="bogus")
        with self.assertRaises(ValueError):
            metrics.Choices(miner_sell="some")
        with self.assertRaises(ValueError):
            metrics.Choices(basket_check="some")
        # by default miners sell everything an epoch pays them, wherever it is staked
        self.assertEqual(metrics.Choices().miner_sell, "all")
        own_only, _, _ = metrics.compute(self.sn, step=360, horizons=metrics.parse_horizons("1d,7d,28d"),
                                         choices=metrics.Choices(miner_sell="own-hotkey"))
        everything, _, _ = metrics.compute(self.sn, step=360, horizons=metrics.parse_horizons("1d,7d,28d"))
        for i, n in enumerate(int(n) for n in self.sn.netuid):
            if self.sn.miner_own[i] < 0.5 and not self.sn.no_incentive[i] and self.sn.miner_burned[i] < 0.5:
                # incentive autostaked elsewhere is still sold: the estimate can only fall
                self.assertLess(everything[n]["yield_4wpct"], own_only[n]["yield_4wpct"], f"sn{n}")
        # most incentive lands on the miners' own hotkeys; on some subnets none does
        own = self.sn.miner_own
        self.assertTrue(np.all((own >= 0) & (own <= 1)))
        self.assertGreater(np.median(own), 0.5)
        out, _, _ = metrics.compute(self.sn, step=360, choices=metrics.Choices(
            root_sell=0.0, alpha_held="staked-only", alpha_burned="counter"))
        with open(REFERENCE) as f:
            ref = json.load(f)
        for n, m in out.items():
            # strict staked + protocol is the original's alpha_held
            self.assertAlmostEqual(m["alpha_held"] / ref[f"sn{n}"]["alpha_held"], 1.0, places=12)
            self.assertEqual(m["alpha_burned"], self.out[n]["alpha_burned_counter"])
            # no root selling: headline drop equals the no-root-sell variant
            self.assertAlmostEqual(m["price_drop_four_weeks"],
                                   m["price_drop_four_weeks_no_root_sell"], places=9)

    def test_yield_bases(self):
        import csv
        import statistics
        with open(REFERENCE_CSV) as f:
            ref = {int(r["sn"]): float(r["yield_per_day%"]) for r in csv.DictReader(f)}
        st, sn = self.st, self.sn
        realised, original = [], []
        old, _, _ = metrics.compute(sn, step=360, horizons=metrics.parse_horizons("1d"),
                                    choices=metrics.Choices(yield_base="all-staked"))
        for i, n in enumerate(int(n) for n in sn.netuid):
            ours = self.out[n]["yield_per_day"]
            if not st.dividend_stake.get(n) or not ours or not ref.get(n):
                continue
            # what the chain paid nominators at the last epoch, per day, over the earners' stake
            chain = 100 * st.nominator_divs[n] / st.dividend_stake[n] * 7200 / (sn.tempo[i] + 1)
            realised.append(ours / chain)
            original.append(old[n]["yield_per_day"] / ref[n])
        # the default follows the chain (compounding over the day adds ~0.1-0.3 %) ...
        self.assertAlmostEqual(statistics.median(realised), 1.0, delta=0.005)
        # ... and --yield-base all-staked reproduces dtaostats.io's definition
        self.assertAlmostEqual(statistics.median(original), 1.0, delta=0.002)

    def test_root_take_from_recorded_dividends(self):
        # root dividends are recorded after take; the take is the delegates' take
        self.assertTrue(np.all((self.sn.root_take > 0.0) & (self.sn.root_take < 0.2)))
        n = int(np.argmax(self.sn.netuid == 1))
        st = self.st
        self.assertAlmostEqual(self.sn.root_take[n], 1.0 - st.root_divs[1] / st.root_gross[1])

    def test_root_pipeline(self):
        import dataclasses
        sn = self.sn
        hold, sell, all_take = simulate.run(
            sn, (simulate.Scenario(), simulate.Scenario(root_sell=1.0)), step=20) + \
            simulate.run(dataclasses.replace(sn, root_take=np.ones(sn.n),
                                             basket_queue=np.zeros_like(sn.basket_queue)),
                         (simulate.Scenario(root_sell=1.0),), step=20)
        day = 7200
        # selling lowers prices; a dividend fully taken by the validator is never sold
        self.assertTrue(np.all(sell.price[day] <= hold.price[day] * (1 + 1e-12)))
        np.testing.assert_allclose(all_take.price[day], hold.price[day], rtol=1e-12)
        # every subnet's root credits are split completely over the validators
        np.testing.assert_allclose(sn.basket_split.sum(axis=0), 1.0)
        # the baskets read from escrow stake hold alpha on most subnets and a root slot
        self.assertGreater((sn.basket_alpha > 0).any(axis=0).mean(), 0.9)
        self.assertGreater(sn.basket_root.sum(), 0.0)

    def test_output_matches_golden(self):
        with gzip.open(GOLDEN, "rt") as f:
            golden = json.load(f)
        self.assertEqual(golden["block"], self.sn.block)
        for n, m in self.out.items():
            for key, want in golden[f"sn{n}"].items():
                got = m[key]
                if isinstance(want, float) and isinstance(got, float):
                    self.assertTrue(math.isclose(got, want, rel_tol=1e-6, abs_tol=1e-9),
                                    f"sn{n} {key}: {got} != {want}")
                else:
                    self.assertEqual(got, want, f"sn{n} {key}")
        for key, want in golden["summary"].items():
            self.assertTrue(math.isclose(self.summary[key], want, rel_tol=1e-6, abs_tol=1e-12), key)

    def test_renders(self):
        doc = json.loads(output.render_json(self.sn.block, self.st.timestamp, self.out,
                                            self.summary, {}))
        self.assertEqual(doc["block"], 9630140)
        self.assertEqual(doc["dereg_next"], 40)
        self.assertEqual([n for n, m in self.out.items() if m["dereg_rank"] == 1], [40])
        self.assertAlmostEqual(doc["time"], self.st.timestamp)
        rows = output.render_csv(self.out).splitlines()
        self.assertEqual(len(rows), 1 + len(self.out))
        self.assertTrue(rows[0].startswith("sn,registered_at,price,low_price,"))
        # the CSV carries every key; the default JSON the core set, --json-extras all
        csv_keys = {k for _, k, _ in output.CSV_COLUMNS if isinstance(k, str)}
        self.assertEqual(set(self.out[1]) - csv_keys, set())
        self.assertEqual(set(doc["sn1"]), set(output.JSON_CORE))
        full = json.loads(output.render_json(self.sn.block, 0.0, self.out, self.summary, {}, True))
        self.assertEqual(set(full["sn1"]), set(self.out[1]))
        self.assertEqual(full["sn1"]["tao_locked"], self.out[1]["tao_locked"])
        self.assertAlmostEqual(full["sn1"]["yield_per_day"], self.out[1]["yield_per_day"], places=6)


class SchemaTest(unittest.TestCase):
    """SCHEMA.md lists every key, and its C/X flag matches the JSON core set."""

    def test_schema_lists_every_key(self):
        import re
        with open(os.path.join(os.path.dirname(HERE), "..", "SCHEMA.md")) as f:
            text = f.read()
        flags, top = {}, set()
        section = None
        for line in text.splitlines():
            if line.startswith("## "):
                section = line
            if not line.startswith("| `"):
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            keys = re.findall(r"`([^`]+)`", cells[0])
            if section == "## Top level":
                top.update(keys)
                continue
            flag = next(c for c in cells[1:3] if c in ("C", "X", "–"))
            for k in keys:
                flags[k] = flag
        _, sn, (out, summary, _) = load()
        self.assertEqual(set(out[1]), set(flags))
        self.assertEqual({k for k, f in flags.items() if f == "C"}, set(output.JSON_CORE))
        self.assertTrue(set(summary) | {"time", "block", "meta"} <= top)


def regenerate():
    st, sn, (out, summary, _) = load()
    doc = {"block": sn.block, "summary": summary}
    doc.update({f"sn{n}": m for n, m in out.items()})
    with gzip.open(GOLDEN, "wt") as f:
        json.dump(doc, f, sort_keys=True, separators=(",", ":"))
    print(f"wrote {GOLDEN}")


if __name__ == "__main__":
    if "--regenerate" in sys.argv:
        regenerate()
    else:
        unittest.main()
