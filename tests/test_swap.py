import unittest

from dtaostats.chain.amm import PERQUINTILL, Pool, spot, swap_fill
from dtaostats.chain.bigmath import pow_ratio_scaled
from dtaostats.chain.fixed import Q64, U64_MAX
from dtaostats.chain.phases import PRE


def fill(pool, direction, gross, limit=None, **options):
    settings = dict(mechanism=1, fee_rate=33, initialized=True, drop_fees=False)
    if limit is None:
        limit = 10**15 if direction == "buy" else 0
    return swap_fill(90, pool, direction, gross, limit, **(settings | options))


class PowerTests(unittest.TestCase):
    def test_large_weight_denominators(self):
        """safe-bigmath src/integer.rs:1685-1709. Both integer-root and guarded-series paths."""
        num = 21_000_000_000_000_000
        for weight in (500_000_000_000_000_000, 499_999_999_999_500_000, 500_000_000_000_250_000):
            self.assertEqual(pow_ratio_scaled(num, num + 100, weight, PERQUINTILL - weight, 256, PERQUINTILL),
                             999_999_999_999_995_238)

    def test_exact_power_and_integer_root(self):
        """integer.rs:315-325,614-635,1734-1753. Check both sides of the root cutoff."""
        self.assertEqual(pow_ratio_scaled(999_999_999, 1_000_000_001, 1023, 1, 64, 10**6), 999_997)
        root = pow_ratio_scaled(53, 7, 17, 15, 32, 987)
        self.assertLessEqual(root**15 * 7**17, 53**17 * 987**15)
        self.assertGreater((root + 1)**15 * 7**17, 53**17 * 987**15)

    def test_small_base_and_invalid_operands(self):
        """integer.rs:274-295,1813-1829. Keep the integer regression tighter than the f64 test."""
        self.assertEqual(pow_ratio_scaled(1, 10, 500_000_000_001, 10**12, 128, PERQUINTILL),
                         316_227_766_016_109_791)
        for args in [(1, 0, 0, 1), (0, 7, 3, 0), (1, 2, -1, 2), (-1, 2, 1, 2)]:
            self.assertIsNone(pow_ratio_scaled(*args, 32, 1))
        self.assertEqual(pow_ratio_scaled(0, 2, 0, 1, 32, -1), 0)
        self.assertEqual(pow_ratio_scaled(3, 2, 0, 1, 32, 7), 7)


class SwapTests(unittest.TestCase):
    def test_both_directions_fee_and_price(self):
        """sw/tests.rs:677-809. Equal weights, independent rational constant-product check."""
        p = Pool(10**9, 4 * 10**9)
        for buy in (True, False):
            direction = "buy" if buy else "sell"
            reserve_in, reserve_out = (p.tao, p.alpha) if buy else (p.alpha, p.tao)
            for amount in (1000, 2000, 123_456, 10**9):
                for rate in (0, 33, 3100):
                    r = fill(p, direction, amount, 10**12 if buy else 100_000, fee_rate=rate)
                    fee = amount * rate // 65535
                    paid = amount - fee
                    self.assertIsNone(r["error"])
                    self.assertEqual((r["paid_in_rao"], r["fee_paid_rao"], r["fee_to_author_rao"]),
                                     tuple(map(str, (paid, fee, fee))))
                    out = int(r["paid_out_rao"])
                    self.assertLessEqual(abs(out - reserve_out * paid // (reserve_in + paid)), 1)
                    self.assertEqual((r["block"], r["phase"], r["fee_asset"]), (91, PRE, r["input_asset"]))
                    self.assertEqual((r["input_asset"], r["output_asset"]), ("TAO", "alpha") if buy else ("alpha", "TAO"))
                    after = Pool(p.tao + paid, p.alpha - out) if buy else Pool(p.tao - out, p.alpha + paid)
                    self.assertEqual(spot(1, after) > spot(1, p), buy)

    def test_limits_and_partial_refee(self):
        """sw/swap_step.rs:88-122,157-180,201-225. Exact limit after doubling either input reserve."""
        p = Pool(10**9, 10**9)
        for direction, limit in (("buy", 4 * 10**9), ("sell", 250_000_000)):
            self.assertEqual(fill(p, direction, 100, 10**9)["error"], "PriceLimitExceeded")
            for free in (False, True):
                r = fill(p, direction, 4 * 10**9, limit, fee_rate=21_845, drop_fees=free)
                self.assertIsNone(r["error"])
                self.assertEqual((r["paid_in_rao"], r["paid_out_rao"]), ("1000000000", "500000000"))
                self.assertEqual((r["fee_paid_rao"], r["fee_to_author_rao"]), ("0", "0") if free else ("500000000",)*2)

    def test_partial_fill_fractional_weights(self):
        """sw/balancer.rs:139-198,303-384. Large reduced exponents in both forward and inverse powers."""
        p = Pool(1_250_000_000, 3_000_000_000, 399_999_999_999_999_997)
        # Independent 100-decimal-digit powers, floored at 1e18, then Q64, then whole units.
        for direction, limit, expected in (
            ("buy", 10**9, (407_227_008, 514_159_486, 7_815_090)),
            ("sell", 200_000_000, (1_732_180_083, 619_042_655, 33_242_254)),
        ):
            r = fill(p, direction, 9_000_000_000, limit, fee_rate=1234)
            self.assertEqual(tuple(int(r[k]) for k in ("paid_in_rao", "paid_out_rao", "fee_to_author_rao")), expected)

    def test_init_commit_rollback_and_failure(self):
        """sw/tests.rs:615-643,956-978. Temporary half weights on first simulated swap."""
        p = Pool(10**9, 4 * 10**9, PERQUINTILL // 4)
        trade = fill(p, "buy", 10**6, initialized=False)
        sim = fill(p, "buy", 10**6, initialized=False, simulate=True)
        self.assertEqual((trade["initialized"], trade["quote_parts"]), (True, PERQUINTILL // 2))
        self.assertEqual((sim["initialized"], sim["quote_parts"]), (False, p.quote_parts))
        self.assertEqual(sim["paid_out_rao"], trade["paid_out_rao"])
        self.assertEqual(spot(1, Pool(p.tao, p.alpha, trade["quote_parts"])), Q64 // 4)
        failed = fill(p, "buy", 10**6, 250_000_000, initialized=False)
        self.assertEqual((failed["error"], failed["initialized"], failed["quote_parts"]),
                         ("PriceLimitExceeded", False, p.quote_parts))

    def test_ceiling_and_reserve_rejections(self):
        """sw/tests.rs:982-1064, sw/impls.rs:302-339, swap_step.rs:137-143. Finney minimum = 1e6."""
        for direction in ("buy", "sell"):
            self.assertEqual(fill(Pool(1000, 1000), direction, 1_000_001, drop_fees=True)["error"], "SwapInputTooLarge")
            self.assertEqual(fill(Pool(1000, 1000), direction, 1_000_000, drop_fees=True)["error"], "ReservesTooLow")
            self.assertEqual(fill(Pool(0, 0), direction, 1)["error"], "SwapInputTooLarge")
            r = fill(Pool(10**6, 10**6), direction, 1_000_000_001, fee_rate=33)
            self.assertIsNone(r["error"])  # fee is removed before the 1000x check
        self.assertEqual(fill(Pool(10**12, 10**6), "buy", 1, U64_MAX)["error"], "ReservesTooLow")
        self.assertEqual(fill(Pool(0, 10**6), "buy", 1)["error"], "SwapInputTooLarge")
        self.assertEqual(fill(Pool(0, 10**6), "sell", 1)["error"], "ReservesTooLow")

    def test_stable_and_zero_paid_in(self):
        """stake_utils.rs:996-1008, sw/impls.rs:496-523, sw/swap_step.rs:137-142."""
        for direction in ("buy", "sell"):
            r = fill(Pool(0, 0), direction, 123, mechanism=0, fee_rate=65535)
            self.assertEqual((r["paid_in_rao"], r["paid_out_rao"], r["fee_paid_rao"]), ("123", "123", "0"))
            self.assertEqual(fill(Pool(0, 0), direction, 123, mechanism=0, simulate=True, exists=False)["paid_out_rao"], "0")
            r = fill(Pool(10**6, 10**6), direction, 123, fee_rate=65535)
            self.assertEqual((r["paid_in_rao"], r["fee_paid_rao"], r["fee_to_author_rao"]), ("0", "123", "0"))
