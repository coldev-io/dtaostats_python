"""The model against a recorded block of the real chain (no network needed)."""

import unittest

from dtaostats import verify
from tests.helpers import FIXTURES, ReplayRpc

LIMITS = {               # chain integer units: rao for amounts, 2^-32 for the price
    "TAO injected": 2,
    "chain buy TAO": 2,
    "alpha emitted": 0,
    "alpha injected": 50,  # the runtime's gate uses 32-bit fixed-point ln/exp
    "moving price": 1,
}


class RecordedBlockTest(unittest.TestCase):
    def test_one_block_prediction_matches_the_chain(self):
        path = sorted(FIXTURES.glob("verify_*.json.gz"))[-1]
        block = int(path.name.split("_")[1].split(".")[0])
        checks = {c.name: c for c in verify.one_block(ReplayRpc(path), block)}
        for name, limit in LIMITS.items():
            self.assertGreater(checks[name].compared, 100, name)
            self.assertLessEqual(checks[name].max_abs, limit, checks[name].line())
        self.assertLess(checks["emission gate bar"].max_abs, 1e-12)


if __name__ == "__main__":
    unittest.main()
