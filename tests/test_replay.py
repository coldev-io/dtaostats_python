"""Exactness: from the chain state at block B, predict the coinbase the chain recorded at
block B+1, per subnet and in rao (archive-node fixtures in fixtures/replay/, written by
scripts/replay_check.py --save).

Covered: SubnetTaoInEmission (TAO injected), SubnetExcessTao (the chain buy) and
SubnetAlphaInEmission (alpha injected), on nine block pairs: four of spec 497 and five of
spec 498, starting with 9638796, the first block the 498 runtime executed. Three of them refresh the emission
gate bar (block % 360 == 0); there the recomputed EmissionGateBar must equal the stored
one. 9641879 and 9644321 had extrinsics that moved root stake or a subnet's alpha
issuance after RootProp was stored; 9645888 ran two epochs.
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
BLOCKS = (9633100, 9633357, 9633599, 9633711,               # spec 497; state at B, B+1 recorded
          9638795, 9641879, 9644039, 9644321, 9645887)      # spec 498 (code set in 9638795)
# Stored values are whole rao, so ~1 rao is the floor. Where alpha injection is not capped
# it is TAO emission / price: 1/price amplifies the ~3e-8 relative noise of the fixed-point
# emission shares, most on the cheapest subnets (sn49 at price 0.0022: 3.06-3.45 rao).
MAX_RAO = {"tao_in": 1.5, "excess": 1.5, "alpha_in": 3.5}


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
                self.assertLessEqual(err.max(), MAX_RAO[name], f"{name} at block {b + 1}")
                worst[name] = max(worst[name], float(err.max()))
            # the emission is not trivially zero: most subnets receive TAO, many buy back
            self.assertGreater((chain[:, 0] > 0).sum(), 90)
            self.assertGreater((chain[:, 1] > 0).sum(), 40)
        print(f"\nreplay max |error| (rao): {worst}")

    def test_root_proportion_is_recomputed(self):
        # In block 9641879 root stake moved after the coinbase had stored RootProp; the next
        # coinbase recomputes the proportion (get_subnet_terms). With the stored value every
        # capped subnet's alpha injection was off by ~3.5e-5 (up to 9,867 rao).
        b = 9641879
        sn = state(b)
        live = C.root_proportion(sn.root_tao, sn.tao_weight, sn.issuance)
        self.assertGreater(np.abs(live / sn.root_prop - 1).max(), 1e-5)
        rec = self.recorded[str(b + 1)]["subnets"]
        chain = np.array([rec[str(int(n))][2] for n in sn.netuid], dtype=float)
        _, alpha_in, _, _ = C.next_block_emission(sn, b + 1)
        self.assertLessEqual(np.abs(alpha_in * 1e9 - chain).max(), MAX_RAO["alpha_in"])

    def test_gate_bar_refresh_equals_stored(self):
        refreshes = [b for b in BLOCKS if (b + 1) % C.EMISSION_BAR_UPDATE_INTERVAL == 0]
        self.assertEqual(refreshes, [9633599, 9641879, 9644039])
        for b in refreshes:
            sn = state(b)
            stored = int(self.recorded[str(b + 1)]["EmissionGateBarBits"][2:], 16)
            stored = int.from_bytes(stored.to_bytes(16, "big"), "little") / 2.0**64  # U64F64 LE
            *_, bar = C.next_block_emission(sn, b + 1)
            self.assertNotAlmostEqual(sn.gate_bar, stored, places=8)    # it did change
            self.assertAlmostEqual(bar / stored, 1.0, places=13)
        # outside a refresh block the stored bar is used as is
        sn = state(9633100)
        *_, bar = C.next_block_emission(sn, 9633101)
        self.assertEqual(bar, sn.gate_bar)


if __name__ == "__main__":
    unittest.main()
