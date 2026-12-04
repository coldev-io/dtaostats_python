"""Run with: python -m unittest (standard library only, no node needed)."""
import csv
import io
import json
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np

from dtaostats import output
from dtaostats.chain import snapshot_from_dict
from dtaostats.metrics import DEFAULT_SCHEDULE, compute
from dtaostats.model import RAO, Sim, block_emission
from dtaostats.scale import Reader, storage_key, twox, xxh64
from dtaostats.verify import verify

FIXTURES = Path(__file__).parent / 'fixtures'
BEFORE, AFTER = 9645816, 9645817


def load(block):
    return snapshot_from_dict(json.loads((FIXTURES / f'snapshot_{block}.json').read_text()))


class TestScale(unittest.TestCase):
    def test_xxh64_vectors(self):
        self.assertEqual(xxh64(b''), 0xef46db3751d8e999)
        self.assertEqual(xxh64(b'abc'), 0x44bc2cf5ad770999)

    def test_storage_prefixes(self):
        self.assertEqual(twox(b'System', 128).hex(), '26aa394eea5630e07c48ae0c9558cef7')
        self.assertEqual(storage_key('System', 'Account')[:66],
                         '0x26aa394eea5630e07c48ae0c9558cef7b99d880ec681799c0cf30e8886371da9')
        # Identity-hashed u16 key: the raw little-endian netuid follows the prefix.
        self.assertTrue(storage_key('SubtensorModule', 'SubnetTAO', ('Identity', (72).to_bytes(2, 'little'))).endswith('4800'))

    def test_compact(self):
        for value, data in ((1, '04'), (69, '1501'), (16384, '02000100'), (2 ** 32, '0700000000' + '01')):
            self.assertEqual(Reader(bytes.fromhex(data)).compact(), value)


class TestModel(unittest.TestCase):
    def setUp(self):
        self.snap = load(BEFORE)

    def test_block_emission_halvings(self):
        np.testing.assert_allclose(block_emission([0, 10.5e6 - 1, 10.5e6, 15.75e6, 21e6]), [1, 1, 0.5, 0.25, 0])

    def test_tao_is_conserved(self):
        sim = Sim(self.snap)
        with np.errstate(all='ignore'):
            sim.step(1)
        t = sim.last_terms
        injected = (t['tao_in'] + t['excess']).sum() + (sim.res_tao.sum())
        self.assertAlmostEqual(injected, float(block_emission(self.snap.globals['total_issuance'] / RAO)), places=6)

    def test_liquidity_injection_keeps_price(self):
        sim = Sim(self.snap)
        before = sim.price().copy()
        with np.errstate(all='ignore'):
            sim._add_liquidity(np.full(len(before), 0.3), np.full(len(before), 50.0), sim.eligible)
        np.testing.assert_allclose(sim.price(), before, rtol=1e-12)

    def test_buy_then_sell_round_trip(self):
        sim = Sim(self.snap)
        i = sim.index[64]
        alpha = sim.buy(np.array([i]), np.array([100.0]))
        tao = sim.sell(np.array([i]), alpha)
        self.assertAlmostEqual(float(tao[0]), 100.0, places=6)   # no fees on protocol swaps

    def test_large_step_close_to_single_steps(self):
        a, b = Sim(self.snap), Sim(self.snap)
        with np.errstate(all='ignore'):
            for _ in range(20):
                a.step(1)
            b.step(20)
        np.testing.assert_allclose(b.price(), a.price(), rtol=1e-5)
        np.testing.assert_allclose(b.moving_price, a.moving_price, rtol=1e-6)


class TestEpoch(unittest.TestCase):
    def run_to_epoch(self, netuid, edit):
        snap = load(BEFORE)
        edit(snap.subnets[netuid])
        sim = Sim(snap)
        i = sim.index[netuid]
        with np.errstate(all='ignore'):
            while sim.last_epoch[i] == snap.subnets[netuid]['last_epoch']:
                sim.step(1)
        return sim, i

    def test_withheld_incentive_is_recycled_or_burned(self):
        netuid = 72   # burns 100% of its miner incentive
        burned, i = self.run_to_epoch(netuid, lambda s: s.update(recycle_withheld=False))
        recycled, _ = self.run_to_epoch(netuid, lambda s: s.update(recycle_withheld=True))
        self.assertGreater(burned.burned[i], recycled.burned[i])          # burn counts in AlphaBurned
        self.assertLess(recycled.alpha_out[i], burned.alpha_out[i])       # recycle leaves issuance

    def test_no_incentive_gives_miner_share_to_validators(self):
        netuid = 64
        normal, i = self.run_to_epoch(netuid, lambda s: None)
        idle, _ = self.run_to_epoch(netuid, lambda s: s.update(has_incentive=False))
        self.assertGreater(idle.stake_growth[i], normal.stake_growth[i])

    def test_unconverted_gamma_is_retried(self):
        netuid = 3    # has a gamma share for sn51
        sim, i = self.run_to_epoch(netuid, lambda s: s.update(unconverted_gamma={'51': 10 * RAO}))
        self.assertLess(sim.unconverted_gamma[(i, 51)], 1e-9)


class TestVerify(unittest.TestCase):
    def test_simulated_block_matches_chain(self):
        ok, lines = verify(load(BEFORE), load(AFTER))
        self.assertTrue(ok, '\n'.join(lines))


class TestOutput(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = compute(load(AFTER), schedule=DEFAULT_SCHEDULE)

    def test_every_subnet_and_no_nan(self):
        self.assertEqual(len(self.result['subnets']), 132)
        text = output.to_json(self.result)          # allow_nan=False raises on NaN
        doc = json.loads(text)
        self.assertEqual(doc['block'], AFTER)
        self.assertIn('sn64', doc)

    def test_json_keeps_todays_keys(self):
        doc = json.loads(output.to_json(self.result))
        today = {'price', 'low_price', 'tao_in', 'alpha_in', 'alpha_out', 'alpha_held', 'alpha_burned',
                 'alpha_ratio', 'tao_locked', 'tao_dereg_excess', 'liq_price', 'root_prop', 'yield_4wpct', 'burnpct'}
        self.assertLessEqual(today, set(doc['sn64']))
        self.assertIn('time', doc)

    def test_csv_keeps_todays_columns_first(self):
        rows = list(csv.reader(io.StringIO(output.to_csv(self.result))))
        header = rows[0]
        self.assertEqual(header[:6], ['sn', 'registered_at', 'price', 'low_price', 'low_price/price%', 'eq_price'])
        self.assertIn('est_yield_per_4week%', header)
        self.assertEqual(len(rows), 133)

    def test_figures_follow_their_definitions(self):
        r = self.result['subnets'][64]
        self.assertAlmostEqual(r['liq_price'], r['tao_in'] / r['alpha_held'])
        self.assertAlmostEqual(r['alpha_burned'], r['alpha_out'] - r['alpha_held'])
        # Net 4-week yield combines stake growth and price change.
        expected = (1 + r['yield_per_4week%'] / 100) * (1 - r['price_drop_four_weeks%'] / 100) - 1
        self.assertAlmostEqual(r['net_yield_per_4week%'] / 100, expected, places=5)

    def test_write_is_atomic_and_keeps_history(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            for block in range(5):
                output.write({**self.result, 'block': block}, out, history=3)
            self.assertEqual(sorted(p.name for p in (out / 'blocks').iterdir()), ['2.json', '3.json', '4.json'])
            self.assertTrue((out / 'dtaostats.csv').exists())
            self.assertEqual([p for p in out.iterdir() if p.name.startswith('.')], [])


@unittest.skipUnless(os.environ.get('DTAOSTATS_SLOW'), 'set DTAOSTATS_SLOW=1 (takes a few minutes)')
class TestScheduleAccuracy(unittest.TestCase):
    def test_schedule_matches_block_by_block(self):
        snap = load(AFTER)
        exact = compute(snap, schedule=((None, 1),))
        fast = compute(snap)
        for n, e in exact['subnets'].items():
            for k, v in e.items():
                if k.endswith('%') and v is not None:
                    self.assertAlmostEqual(fast['subnets'][n][k], v, delta=max(0.05, 1e-3 * abs(v)), msg=f'sn{n} {k}')


if __name__ == '__main__':
    unittest.main()
