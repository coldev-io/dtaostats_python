"""Exactness: from the chain state at block B, predict the coinbase the chain recorded at
block B+1, per subnet and in rao (archive-node fixtures in fixtures/replay/).

Covered: SubnetTaoInEmission (TAO injected), SubnetExcessTao (the chain buy) and
SubnetAlphaInEmission (alpha injected), on four block pairs. One of them (9633599 ->
9633600) refreshes the emission gate bar (block % 360 == 0); there the recomputed
EmissionGateBar must equal the stored one.
"""
import asyncio
import json
import os
import unittest

import numpy as np

from dtaostats import chain as C
from dtaostats import model
from dtaostats.storage import SnapshotSource, fetch_state, load_snapshot

HERE = os.path.join(os.path.dirname(__file__), "fixtures", "replay")
BLOCKS = (9633100, 9633357, 9633599, 9633711)   # state at B; B+1 recorded
MAX_RAO = 3.0          # measured worst case 2.8 rao (alpha_in), 1.02 (tao_in), 0.99 (excess)


def state(block):
    meta, raw = load_snapshot(os.path.join(HERE, f"state_{block}.json.gz"))
    return model.build(asyncio.run(fetch_state(SnapshotSource(raw), meta["block"], meta["hash"],
                                               meta["spec"])))


class ReplayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(HERE, "recorded_next_block.json")) as f:
            cls.recorded = json.load(f)
        cls.errors = {}

    def test_next_block_coinbase_to_a_few_rao(self):
        worst = {"tao_in": 0.0, "excess": 0.0, "alpha_in": 0.0}
        for b in BLOCKS:
            sn = state(b)
            rec = self.recorded[str(b + 1)]["subnets"]
            chain = np.array([rec[str(int(n))] for n in sn.netuid], dtype=float)
            tao_in, alpha_in, excess, _ = C.next_block_emission(sn, b + 1)
            for i, (name, ours) in enumerate((("tao_in", tao_in), ("excess", excess),
                                              ("alpha_in", alpha_in))):
                err = np.abs(ours * 1e9 - chain[:, i])
                self.assertLessEqual(err.max(), MAX_RAO, f"{name} at block {b + 1}")
                worst[name] = max(worst[name], float(err.max()))
            # the emission is not trivially zero: most subnets receive TAO, many buy back
            self.assertGreater((chain[:, 0] > 0).sum(), 90)
            self.assertGreater((chain[:, 1] > 0).sum(), 40)
        print(f"\nreplay max |error| (rao): {worst}")

    def test_gate_bar_refresh_equals_stored(self):
        b = 9633599
        self.assertEqual((b + 1) % C.EMISSION_BAR_UPDATE_INTERVAL, 0)
        sn = state(b)
        stored = int(self.recorded[str(b + 1)]["EmissionGateBarBits"][2:], 16)
        stored = int.from_bytes(stored.to_bytes(16, "big"), "little") / 2.0**64   # U64F64 LE
        *_, bar = C.next_block_emission(sn, b + 1)
        self.assertNotAlmostEqual(sn.gate_bar, stored, places=8)    # it did change
        self.assertAlmostEqual(bar / stored, 1.0, places=13)
        # outside a refresh block the stored bar is used as is
        sn = state(9633100)
        *_, bar = C.next_block_emission(sn, 9633101)
        self.assertEqual(bar, sn.gate_bar)


if __name__ == "__main__":
    unittest.main()
