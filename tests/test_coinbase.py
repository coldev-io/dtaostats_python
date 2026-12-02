from bisect import bisect_right
import unittest

from dtaostats.chain.amm import Pool, prices_and_anchors
from dtaostats.chain.buys import injection_terms
from dtaostats.chain.emission import SUPPLY, Subnet, alpha_issuance, issuance_emission, root_proportion, schedule
from dtaostats.chain.etao import accrue_split, canonical_weights
from dtaostats.chain.fixed import Q32, Q64, U64_MAX
from dtaostats.chain.gate import gate_and_awards


class IssuanceTests(unittest.TestCase):
    def test_schedule_interior_against_integer_halving_table(self):
        """block_emission.rs:38-80, lib.rs:1001-1003,1049-1051. Independent plateau lookup, including review s02."""
        supply = 21_000_000 * 10**9
        edges = [supply - supply // 2**k for k in range(33)] + [supply]
        mints = [10**9 // 2**k for k in range(33)] + [0]
        samples = [lo + (hi-lo)*q//4 for lo,hi in zip(edges, edges[1:]) for q in (1,2,3)]
        lo,hi = 5_940_096_232_441_073, 5_940_233_732_441_073
        for issued in [*samples, lo, lo+1, (lo+hi)//2, hi-1, hi, supply, supply+1]:
            with self.subTest(issued=issued):
                self.assertEqual(schedule(issued), mints[bisect_right(edges,issued)-1])

    def test_tao_and_alpha_halving_boundaries(self):
        """block_emission.rs:38-80. Boundary rao uses ceiling, including late fractional thresholds."""
        for k in range(1, 33):
            divisor = 1 << k
            boundary = SUPPLY - SUPPLY // divisor
            for offset in (-1, 0, 1):
                with self.subTest(k=k, offset=offset):
                    issuance = boundary + offset
                    expected = str(10**9 // (divisor // 2 if offset < 0 else divisor))
                    result = issuance_emission(42, issuance, 0, issuance - 3, 2, 1)
                    self.assertEqual(result["observed"]["scheduled_tao_rao"], expected)
                    self.assertEqual(result["next"]["alpha_emission_rao"], expected)
                    self.assertEqual(result["next"]["block_credit_rao"], expected)

    def test_distinct_issuance_ledgers(self):
        """coinbase/tao.rs:246-259; tests/coinbase.rs:836-889,3930-3953."""
        self.assertEqual(alpha_issuance(10_000, 20_000, 30_000), 60_000)
        self.assertEqual(alpha_issuance(U64_MAX, 1, 1), U64_MAX)
        result = issuance_emission(98, SUPPLY // 2, SUPPLY - 7, SUPPLY - 5, 4, 1)
        self.assertEqual(result["observed"], dict(label="OBSERVED", block=98,
                         scheduled_tao_rao="500000000", alpha_issuance_rao=str(SUPPLY)))
        self.assertEqual(result["next"], dict(label="PROJECTED", block=99,
                         block_credit_rao="7", alpha_emission_rao="0"))
        self.assertEqual(issuance_emission(1, 0, SUPPLY + 1, 0, 0, 0)["next"]["block_credit_rao"], "0")
        self.assertEqual(issuance_emission(1, SUPPLY, 0, 0, 0, 0)["next"]["block_credit_rao"], "0")


class InjectionTests(unittest.TestCase):
    def terms(self, award, price=Q64, **overrides):
        # A = R and W = 1, so the injection cap is exactly half the alpha schedule.
        state = dict(alpha_emission_rao=10**9, root_tao=100, tao_weight_parts=U64_MAX,
                     alpha_in=75, alpha_out=20, alpha_reservoir=5)
        return injection_terms(200, tao_award_q32=award, spot_q64=price, **(state | overrides))

    def test_root_proportion(self):
        """tests/coinbase.rs:4615-4644, root_tao=10^12, alpha issuance=10^11."""
        self.assertEqual(root_proportion(10**12, 3_320_413_933_267_719_290, 10**11), 2_761_050_404)
        self.assertEqual(root_proportion(0, U64_MAX, 0), 0)
        self.assertEqual(root_proportion(1, U64_MAX, 0), Q32)

    def test_both_sides_of_cap(self):
        """tests/coinbase.rs:4648-4682. 100M uncapped, 10B capped, surplus goes to buy budget."""
        low = self.terms(100_000_000 * Q32)
        self.assertEqual((low["alpha_in_rao"], low["excess_tao_rao"]), ("100000000", "0"))
        high = self.terms(10_000_000_000 * Q32)
        self.assertEqual((high["label"], high["block"]), ("PROJECTED", 201))
        self.assertEqual((high["alpha_in_rao"], high["tao_in_rao"], high["excess_tao_rao"]),
                         ("500000000", "500000000", "9500000000"))
        equal = self.terms(500_000_000 * Q32)
        self.assertEqual(equal["tao_in_q32"], equal["cap_q32"])

    def test_rao_dust_and_zero_price(self):
        """run_coinbase.rs:105-110,256-278. Cast price first and floor budgets independently."""
        # 1.5 rao awarded; cap 0.5 alpha rao, TAO price = 1.5, resulting budgets 0.75 each.
        capped = self.terms(3 * Q32 // 2, 3 * Q64 // 2 + 1, alpha_emission_rao=1)
        self.assertEqual(capped["alpha_in_q32"], Q32 // 2)
        self.assertEqual((capped["tao_in_q32"], capped["excess_tao_q32"]), (3 * Q32 // 4,) * 2)
        self.assertEqual((capped["tao_in_rao"], capped["excess_tao_rao"]), ("0", "0"))
        zero = self.terms(10 * Q32, Q32 - 1)
        self.assertEqual((zero["alpha_in_rao"], zero["tao_in_rao"], zero["excess_tao_rao"]), ("0", "10", "0"))


STATE = dict.fromkeys(("SubnetAlphaOut", "TotalAlphaIssuance", "AlphaRecycled", "AlphaBurned",
                       "PendingServerEmission", "PendingValidatorEmission", "PendingRootAlphaDivs",
                       "PendingGammaEmission", "PendingOwnerCut", "SubnetOwnerCutAccrued"), 0)


def split(**overrides):
    args = dict(alpha_out_q32=10**9 * Q32, weights=None, gamma_targets=(), root_allowed=True,
                root_tao=10**9, tao_weight_parts=U64_MAX, alpha_in=0, alpha_reservoir=0, state=STATE)
    return accrue_split(9_631_835, **(args | overrides))


def pct(p):
    """subnets/emission_weights.rs: scaled u64 parts; tests/emission_weights.rs:160-162."""
    return U64_MAX * p // 100


class AccrualTests(unittest.TestCase):
    def test_sn72_chain_from_parent_through_accrual(self):
        """run_coinbase.rs:50-73,295-322,349-405; block_step.rs:21-31. Controlled quiet child."""
        block = 9_631_835
        pool = Pool(5_309_692_505_519, 3_387_502_764_433_722)
        old_out = 2_552_508_968_007_351
        # A positive peer receives the TAO. SN72 has no carried liquidity and no intervening trades.
        rows = {1: Subnet(True, 1, True, True, True, 0, 0, 0),
                72: Subnet(True, 1, True, True, True, 1, 6_673_744, Q32)}
        anchors = prices_and_anchors(block, 72, 1, pool, networks_added=True, first_emission=1,
                                     moving_alpha=12_885, halving_blocks=201_600,
                                     moving_price=rows[72].moving_price, fast_price=None, gamma_price=0,
                                     post_coinbase_pool=pool)
        budget = issuance_emission(block, SUPPLY // 2, SUPPLY // 2, pool.alpha, old_out, 0)["next"]
        awards = gate_and_awards(block, rows, credit_rao=int(budget["block_credit_rao"]), bar=Q64 // 100,
                                 rank=48, quantile=3 * Q64 // 4, exponent=3 * Q64)["next"]
        root = dict(root_tao=10**14, tao_weight_parts=pct(18))
        terms = injection_terms(block, tao_award_q32=awards["subnets"][72]["tao_award_q32"],
                                alpha_emission_rao=int(budget["alpha_emission_rao"]),
                                spot_q64=anchors["observed"]["trading_price"], alpha_in=pool.alpha,
                                alpha_out=old_out, alpha_reservoir=0, **root)
        self.assertEqual((terms["tao_in_rao"], terms["alpha_in_rao"], terms["excess_tao_rao"]), ("0",) * 3)
        weights = (0, 0, 3_689_348_814_741_910_323, 8_669_785_247_202_752_716, 6_087_610_011_764_888_576)
        funded = STATE | {"SubnetAlphaOut": old_out, "TotalAlphaIssuance": old_out + pool.alpha}
        result = accrue_split(block, alpha_out_q32=terms["alpha_out_q32"], weights=weights,
                              gamma_targets=(), root_allowed=awards["root_allowed"], alpha_in=pool.alpha,
                              alpha_reservoir=0, state=funded, **root)
        for stage in (budget, awards, terms, result, anchors["next"]):
            self.assertEqual((stage["label"], stage["block"]), ("PROJECTED", block + 1))
        balances = result["before_epoch_rao"]
        self.assertEqual(balances["SubnetAlphaOutEmission"], "1000000000")
        self.assertEqual(balances["PendingServerEmission"], "330009999")
        self.assertEqual(int(balances["PendingServerEmission"]) * 360, 118_803_599_640)
        self.assertGreater(int(balances["PendingRootAlphaDivs"]), 0)
        self.assertLess(result["root_prop_at_split"], terms["root_prop"])

    def test_absence_uses_canonical_vector_present_empty_stays_zero(self):
        """tests/emission_weights.rs:210-251; getter zero-pads at emission_weights.rs:284-290."""
        owner = 11_796 * U64_MAX // 65_535
        validator = (U64_MAX - owner) // 2
        expected = (0, 0, owner, validator, U64_MAX - owner - validator)
        self.assertEqual(canonical_weights(), expected)
        self.assertEqual(split()["etao_weight_parts"], tuple(map(str, expected)))
        self.assertEqual(split(weights=())["dust_rao"], "1000000000")
        self.assertEqual(split(weights=(0, 0, pct(10)))["split_alpha_rao"]["miner"], "0")

    def test_owner_set_slots_and_root(self):
        """tests/emission_weights.rs:1017-1040. Manager's rounded 20/47/33 case as second vector."""
        for owner, validator, expected in [(10, 40, 50), (20, 47, 33)]:
            parts = (0, 0, pct(owner), pct(validator), U64_MAX - pct(owner) - pct(validator))
            result = split(weights=parts)
            amounts = {k: int(v) for k, v in result["split_alpha_rao"].items()}
            self.assertLessEqual(abs(amounts["miner"] - expected * 10**7), 1)
            self.assertLessEqual(abs(amounts["owner"] - owner * 10**7), 1)
            self.assertLessEqual(abs(amounts["validator_local"] + amounts["root_pending"]
                                     - validator * 10**7), 2)
            self.assertEqual(result["root_prop_at_split"], Q32 // 2)
            self.assertEqual(result["before_epoch_rao"]["SubnetOwnerCutAccrued"], str(amounts["owner"]))
            self.assertGreater(amounts["root_pending"], 0)
            self.assertEqual(sum(amounts.values()) + int(result["dust_rao"]), 10**9)

    def test_burn_and_two_recycles(self):
        """tests/emission_weights.rs:1091-1172; run_coinbase.rs:335-342,398-406."""
        parts = (pct(10), pct(15), pct(10), pct(30))
        parts += (U64_MAX - sum(parts),)
        initial = STATE | {"SubnetAlphaOut": 50, "TotalAlphaIssuance": 80, "PendingServerEmission": 17}
        result = split(weights=parts, root_allowed=False, state=initial)
        balances = {k: int(v) for k, v in result["before_epoch_rao"].items()}
        amounts = {k: int(v) for k, v in result["split_alpha_rao"].items()}
        self.assertEqual(balances["AlphaBurned"], 99_999_999)
        self.assertEqual(amounts["recycle"], 149_999_999)
        self.assertEqual(balances["AlphaRecycled"], amounts["recycle"] + amounts["root_recycled"])
        self.assertGreater(amounts["root_recycled"], 0)
        self.assertEqual(balances["PendingRootAlphaDivs"], 0)
        self.assertEqual(balances["SubnetAlphaOut"], 50 + 10**9 - balances["AlphaRecycled"])
        self.assertEqual(balances["TotalAlphaIssuance"], 80 + 10**9 - balances["AlphaRecycled"])
        self.assertEqual(result["root_prop_at_split"], (10**9 << 32) // (2 * 10**9 + 50 - amounts["recycle"]))
        self.assertEqual(balances["PendingServerEmission"], 17 + amounts["miner"])
        self.assertEqual(initial["SubnetAlphaOut"], 50)

    def test_root_cap_and_subtract_before_floor(self):
        """tests/emission_weights.rs:720-757; run_coinbase.rs:369-380,393-402."""
        capped = split(weights=(0, 0, 0, pct(5), U64_MAX - pct(5)))
        self.assertEqual(capped["split_alpha_rao"]["validator_local"], "0")
        # 3 rao, root stake equal to the just-minted issuance. Validator total ~1.5,
        # root ~0.615, local ~0.885. floor(total) - floor(root) would give 1.
        parts = (0, 0, 0, pct(50), U64_MAX - pct(50))
        result = split(alpha_out_q32=3 * Q32, root_tao=3, weights=parts)
        self.assertEqual((result["split_alpha_rao"]["validator_local"],
                          result["split_alpha_rao"]["root_pending"]), ("0", "0"))

    def test_gamma_aggregates_before_conversion(self):
        """run_coinbase.rs:382-391. Two 1/16 shares, each payment would floor to zero."""
        p = (U64_MAX + 1) // 16
        result = split(alpha_out_q32=8 * Q32, weights=(0, 0, 0, 0, U64_MAX - 2 * p),
                       gamma_targets=((3, p), (9, p)))
        self.assertEqual(result["before_epoch_rao"]["PendingGammaEmission"], "1")
        self.assertEqual(result["etao_gamma_target_parts"], ((3, str(p)), (9, str(p))))

    def test_balance_saturation_in_hook_order(self):
        """alpha-assets/src/lib.rs:357-385; run_coinbase.rs:349-355,379-381."""
        full = dict.fromkeys(STATE, U64_MAX)
        result = split(weights=(0, U64_MAX, 0, 0, 0), state=full, alpha_out_q32=5 * Q32)
        end = result["before_epoch_rao"]
        self.assertEqual((end["TotalAlphaIssuance"], end["SubnetAlphaOut"]), (str(U64_MAX - 5),) * 2)
        self.assertEqual(end["AlphaRecycled"], str(U64_MAX))
        self.assertEqual(split(state=full)["before_epoch_rao"]["PendingServerEmission"], str(U64_MAX))
