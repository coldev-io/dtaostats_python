"""Offline tests: recorded node answers (tests/fixtures/blocks.json.gz, three consecutive
mainnet blocks at spec 498) replayed through the reader, the model and the output.

    python -m unittest discover -s tests
"""

import json
import os
import random
import sys
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(__file__)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import pool_exact as X                                   # noqa: E402  integer port of the chain's pool
from fixture_node import ReplayNode                      # noqa: E402
from dtaostats import metrics, output                    # noqa: E402
from dtaostats.chain import pool                         # noqa: E402
from dtaostats.chain.state import State                  # noqa: E402
from dtaostats.chain.step import CHAIN_ONLY, block_step  # noqa: E402
from dtaostats.config import Config, parse_horizons      # noqa: E402
from dtaostats.forecast import forecast                  # noqa: E402
from dtaostats.hashing import twox                       # noqa: E402
from dtaostats.snapshot import Reader                    # noqa: E402
from dtaostats.verify import compare                     # noqa: E402

FIXTURE = os.path.join(HERE, "fixtures", "blocks.json.gz")


def _snapshots():
    node = ReplayNode(FIXTURE)
    numbers = sorted(int(json.loads(k)[1][0]) for k in node.log
                     if json.loads(k)[0] == "chain_getBlockHash")
    reader = Reader(node)
    return [reader.read(node.block_hash(b)) for b in numbers]


SNAPS = _snapshots()


class Hashing(unittest.TestCase):
    def test_twox128(self):
        self.assertEqual(twox(b"System", 128).hex(), "26aa394eea5630e07c48ae0c9558cef7")


class Pool(unittest.TestCase):
    """The float pool against the integer port of the chain's maths."""

    def test_swaps_within_one_rao(self):
        rnd = random.Random(1)
        for _ in range(300):
            q = rnd.choice([5 * 10**17, 499999993675247075, rnd.randint(3 * 10**17, 7 * 10**17)])
            tao, alpha = rnd.randint(10**12, 10**15), rnd.randint(10**13, 10**16)
            d_tao = rnd.randint(1, tao // 100)          # up to 1% of the pool
            d_alpha = rnd.randint(1, alpha // 100)
            qf = q / 1e18
            self.assertLessEqual(abs(X.buy_out(q, tao, alpha, d_tao)
                                     - pool.alpha_out_for_tao(qf, tao, alpha, d_tao)), 1)
            self.assertLessEqual(abs(X.sell_out(q, tao, alpha, d_alpha)
                                     - pool.tao_out_for_alpha(qf, tao, alpha, d_alpha)), 1)
            self.assertLessEqual(abs(X.buy_out(q, tao, alpha, d_tao)
                                     - pool.alpha_out_for_tao1(qf, tao, alpha, d_tao)), 1)

    def test_reservoirs(self):
        # pallets/swap tests.rs:228-266: (200000, 1000) into 1000/1000 parks the TAO
        q, t_join, a_join, t_res, a_res = pool.add_liquidity(
            np.array([0.5]), np.array([1000.0]), np.array([1000.0]), np.zeros(1), np.zeros(1),
            np.array([200000.0]), np.array([1000.0]))
        self.assertEqual((t_join[0], a_join[0], t_res[0], a_res[0]), (0.0, 1000.0, 200000.0, 0.0))

    def test_price_kept_by_injection(self):
        q, tao, alpha = np.array([0.4999]), np.array([2e13]), np.array([4e15])
        before = pool.spot(q, tao, alpha)
        q2, t_join, a_join, _, _ = pool.add_liquidity(q, tao, alpha, np.zeros(1), np.zeros(1),
                                                      np.array([1e7]), np.array([3e8]))
        after = pool.spot(q2, tao + t_join, alpha + a_join)
        self.assertAlmostEqual(after[0] / before[0], 1.0, places=14)


class OneBlock(unittest.TestCase):
    """The chain-only model of block N+1 against what the chain stored."""

    def test_next_block_matches_chain(self):
        for snap, nxt in zip(SNAPS, SNAPS[1:]):
            st = State(snap)
            rec = block_step(st, nxt.block, CHAIN_ONLY)
            for label, (n, ok, worst, where) in compare(st, rec, nxt).items():
                self.assertEqual(ok, n, f"{label}: {n - ok} of {n} off, worst {worst} on sn{where}")


class Output(unittest.TestCase):
    def test_forecast_and_files(self):
        cfg = Config()
        cfg.horizons = parse_horizons("1h,1d")
        snap = SNAPS[0]
        fc = forecast(snap, cfg.horizons, step=50)
        rows, meta = metrics.build(snap, fc, cfg)
        js = output.render_json(snap.timestamp, snap.block, rows, meta)
        cs = output.render_csv(rows)
        doc = json.loads(js)
        first = doc[f"sn{snap.netuids[0]}"]
        self.assertEqual(list(first)[:len(output.LEGACY_JSON)], output.LEGACY_JSON)
        header = cs.decode().splitlines()[0].split(",")
        self.assertEqual(header[:len(output.LEGACY_CSV)], output.LEGACY_CSV)
        self.assertEqual(len(cs.decode().splitlines()), len(snap.netuids) + 1)
        self.assertTrue(all(isinstance(doc[f"sn{n}"]["price_1d"], float) for n in snap.netuids
                            if doc[f"sn{n}"]["emitting"]))
        with tempfile.TemporaryDirectory() as d:
            output.write_pair(d, js, cs)
            self.assertEqual(sorted(os.listdir(d)), ["dtaostats.csv", "dtaostats.json"])


if __name__ == "__main__":
    unittest.main()
