import unittest
from dataclasses import replace

from dtaostats.chain.buys import injection_terms
from dtaostats.chain.emission import Subnet
from dtaostats.chain.fixed import I64_MAX, I128_MAX, Q32, Q64, U128_MAX, exp, ln, log2, pow_fixed, udiv
from dtaostats.chain.gate import apply_gate, gate_and_awards, refresh_bar, safe_pow


LIVE = Subnet(True, 1, True, True, True, 1, Q32, 0)


def allocate(rows, block=358, **overrides):
    settings = dict(credit_rao=3_333_333, bar=0, rank=32, quantile=61 * Q64 // 100,
                    exponent=3 * Q64)
    return gate_and_awards(block, rows, **(settings | overrides))


class FixedPointTests(unittest.TestCase):
    def test_log2_and_ln(self):
        """substrate-fixed transcendental.rs:517-551,120-129 (rounded shift)."""
        self.assertIsNone(log2(0))
        self.assertIsNone(ln(-1))
        self.assertIsNone(log2(1))
        self.assertEqual(log2(1, I128_MAX), -32 * Q32)
        self.assertEqual(log2(4 * Q32), 2 * Q32)
        self.assertEqual(log2(4 * Q32 - 1), 2 * Q32)
        self.assertEqual(ln(2 * Q32), 2_977_044_511)
        self.assertEqual(ln(Q32 // 2), -2_977_044_511)

    def test_exp_and_pow(self):
        """substrate-fixed transcendental.rs:553-599. Includes signed checked failures."""
        self.assertEqual(exp(0), Q32)
        self.assertEqual(exp(Q32), 11_674_931_200)
        self.assertEqual(exp(5 * Q32), 637_429_664_624)
        self.assertEqual(exp(-5 * Q32), Q32**2 // 637_429_664_624)
        self.assertIsNone(exp(-23 * Q32))
        self.assertIsNone(exp(-I64_MAX - 1))
        self.assertEqual(pow_fixed(0, 0), 0)
        self.assertEqual(pow_fixed(-Q32, 0), Q32)
        self.assertEqual(pow_fixed(-Q32, Q32), -Q32)
        self.assertIsNone(pow_fixed(-Q32, 2 * Q32))
        self.assertIsNone(pow_fixed(16 * Q32, I64_MAX))
        self.assertEqual(pow_fixed(2 * Q32, 3 * Q32), 34_359_739_297)

    def test_gate_ratios_around_the_bar(self):
        """The gate factor for bars below, at and above the share; subnet_emissions.rs:181-194,486-491, exact U64F64."""
        share = Q64 >> 20
        for bar, factor in [(share >> 33, Q64), (share, Q64 // 2),
                            (2 * share, 2_049_638_181_152_610_400),
                            (1056 * share, 15_890_161_123), (1057 * share, 1 << 33),
                            (1291 * share, 1 << 33), (10**6 * share, 1 << 33)]:
            with self.subTest(bar=bar):
                factors, _, _ = apply_gate({1: share}, bar, 3 * Q64)
                self.assertEqual(factors[1], factor)
        self.assertEqual(safe_pow(Q64 >> 30, 3 * Q64), ((1 << 31) - 1) * Q64)
        self.assertEqual(udiv(U128_MAX, 1, 64), 0)
        self.assertEqual(apply_gate({1: 1}, Q64, 3 * Q64)[0][1], Q64)


class GateTests(unittest.TestCase):
    def test_post_burn_shares(self):
        """tests/subnet_emissions.rs:199-222. Equal prices, burns 1/4 and 3/4."""
        rows = {1: replace(LIVE, miner_burned=Q32 // 4), 2: replace(LIVE, miner_burned=3 * Q32 // 4)}
        result = allocate(rows)["next"]
        self.assertEqual(result["emission_gate_bar"], Q64 // 4)
        self.assertLess(abs(result["subnets"][1]["emission_share"] - 81 * Q64 // 95), Q64 // 10**6)
        self.assertLess(abs(result["subnets"][2]["emission_share"] - 14 * Q64 // 95), Q64 // 10**6)

    def test_sn72_zero_tao_positive_alpha(self):
        """Manager SN72 at B=9631835; tests/subnet_emissions.rs:227-242, coinbase.rs:214-259."""
        rows = {72: replace(LIVE, miner_burned=Q32), 1: LIVE}
        result = allocate(rows, 9_631_835)
        self.assertEqual((result["observed"]["label"], result["observed"]["block"]), ("OBSERVED", 9_631_835))
        child = result["next"]
        self.assertEqual((child["label"], child["block"]), ("PROJECTED", 9_631_836))
        self.assertEqual(child["subnets"][1]["emission_share"], Q64)
        sn72 = child["subnets"][72]
        self.assertEqual((sn72["gate"], sn72["emission_share"], sn72["tao_award_q32"]), (None, 0, 0))
        terms = injection_terms(9_631_835, tao_award_q32=sn72["tao_award_q32"],
                                alpha_emission_rao=10**9, spot_q64=Q64 // 638, root_tao=1,
                                tao_weight_parts=1, alpha_in=1, alpha_out=1, alpha_reservoir=0)
        # With empty reservoirs, both zero deltas give SubnetTaoInEmission = 0.
        self.assertEqual((terms["tao_in_rao"], terms["alpha_in_rao"], terms["excess_tao_rao"],
                          terms["alpha_out_rao"]), ("0", "0", "0", "1000000000"))

    def test_all_burned_restores_prices(self):
        """tests/subnet_emissions.rs:246-261. Also exercise the above-one clamp."""
        rows = {1: replace(LIVE, miner_burned=Q32), 2: replace(LIVE, miner_burned=2 * Q32)}
        shares = allocate(rows)["next"]["subnets"]
        self.assertEqual([r["demand_share"] for r in shares.values()], [Q64 // 2] * 2)
        self.assertEqual([r["emission_share"] for r in shares.values()], [Q64 // 2] * 2)
        rows[1] = replace(rows[1], moving_price=3 * Q32)
        shares = allocate(rows)["next"]["subnets"]
        self.assertEqual([r["demand_share"] for r in shares.values()], [3 * Q64 // 4, Q64 // 4])

    def test_q_mass_and_gate_exponent(self):
        """tests/subnet_emissions.rs:309-338. h=0 overrides cubic, every nonzero g=1/2."""
        rows = {1: LIVE, 2: replace(LIVE, moving_price=2 * Q32)}
        next_block = allocate(rows, rank=0)["next"]
        self.assertLessEqual(abs(next_block["emission_gate_bar"] - 2 * Q64 // 3), 2)
        self.assertLess(abs(next_block["subnets"][1]["emission_share"] - Q64 // 10), Q64 // 10**6)
        overridden = allocate(rows, rank=0, exponent=0)["next"]["subnets"]
        self.assertEqual([r["gate"] for r in overridden.values()], [Q64 // 2] * 2)
        self.assertLessEqual(abs(overridden[1]["emission_share"] - Q64 // 3), 2)

    def test_cadence_uses_child_height(self):
        """tests/subnet_emissions.rs:374-416; refresh at B+1=360 uses post-burn demand."""
        rows = {1: LIVE, 2: LIVE, 3: LIVE}
        old = 7 * Q64 // 10
        self.assertEqual(allocate(rows, 358, bar=old, rank=0)["next"]["emission_gate_bar"], old)
        child = allocate(rows, 359, bar=old, rank=0)
        self.assertEqual(child["observed"]["emission_gate_bar"], old)
        self.assertEqual(child["next"]["emission_gate_bar"], Q64 // 3)

    def test_bar_selection_and_zero_bypass(self):
        """tests/subnet_emissions.rs:423-509; subnet_emissions.rs:427-455,474-477."""
        shares = {1: 3, 2: 2, 3: 0, 4: 1}
        self.assertEqual(refresh_bar(5, shares, 0, 9, 0), 1)
        self.assertEqual(refresh_bar(360, shares, 4, 2, 0), 2)
        self.assertEqual(refresh_bar(360, shares, 4, 0, 5), 2)
        self.assertEqual(refresh_bar(360, shares, 4, 0, 7), 4)
        self.assertEqual(apply_gate(shares, 0, 3 * Q64), (dict.fromkeys(shares, Q64), shares, False))
        self.assertEqual(allocate({})["next"]["subnets"], {})

    def test_underflow_and_restore(self):
        """tests/subnet_emissions.rs:345-368 plus raw-LSB inputs that actually hit :502-506."""
        equal = dict.fromkeys(range(1, 257), Q64 // 256)
        _, normalized, restored = apply_gate(equal, Q64, 8 * Q64)
        self.assertEqual(normalized, equal)
        self.assertFalse(restored)
        tiny = {1: 2, 2: 3}
        factors, normalized, restored = apply_gate(tiny, Q64 // 2, 8 * Q64)
        self.assertEqual(factors, {1: 1 << 33, 2: 1 << 33})
        self.assertTrue(restored)
        self.assertEqual(normalized, tiny)

    def test_enable_and_all_disabled(self):
        """tests/coinbase.rs:214-259. Redistribution preserves the disabled alpha-side row."""
        off = replace(LIVE, emission_enabled=False)
        shares = allocate({1: LIVE, 2: off, 3: LIVE})["next"]["subnets"]
        self.assertEqual([r["tao_award_q32"] for r in shares.values()],
                         [3_333_333 * Q32 // 2, 0, 3_333_333 * Q32 // 2])
        disabled = allocate({1: off, 2: off})["next"]["subnets"]
        self.assertEqual([r["emission_share"] for r in disabled.values()], [0, 0])

    def test_eligibility_and_strict_root_flag(self):
        """subnet_emissions.rs:21-32; run_coinbase.rs:581-590. Some(future) qualifies."""
        stable = replace(LIVE, mechanism=0, moving_price=-1, first_emission=999)
        rows = {0: LIVE, 1: stable, 2: replace(LIVE, registration_allowed=False),
                3: replace(LIVE, networks_added=False), 4: replace(LIVE, subtoken_enabled=False),
                5: replace(LIVE, first_emission=None), 6: replace(LIVE, moving_price=-1)}
        child = allocate(rows)["next"]
        self.assertEqual(set(child["subnets"]), {1, 6})
        self.assertFalse(child["root_allowed"])
        rows[6] = replace(LIVE, moving_price=1, emission_enabled=False)
        self.assertTrue(allocate(rows)["next"]["root_allowed"])
