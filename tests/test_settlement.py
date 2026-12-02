import unittest

from dtaostats.chain.amm import PERQUINTILL, Pool, liquidity_trial, release_liquidity
from dtaostats.chain.buys import execute_chain_buy_and_inject
from dtaostats.chain.fixed import Q32, U64_MAX
from dtaostats.chain.phases import DRAIN, PRE
from dtaostats.chain.sim import PENDINGS, schedule_and_settle


def pool_row(tao, alpha, **changes):
    return dict(SubnetTAO=tao, SubnetAlphaIn=alpha, SubnetAlphaOut=9, TotalAlphaIssuance=20,
                SwapBalancer=PERQUINTILL // 2, BalancerTaoReservoir=0, BalancerAlphaReservoir=0,
                SubnetProtocolAlpha=8, SubnetTaoInEmission=6, SubnetAlphaInEmission=5, SubnetExcessTao=7,
                NetworksAdded=True, SubnetMechanism=1, FeeRate=900, SubnetVolume=0,
                SubnetProtocolFlow=0, PalSwapInitialized=True) | changes


def terms(tao, alpha, excess):
    return dict(tao_in_q32=tao * Q32, alpha_in_q32=alpha * Q32, excess_tao_q32=excess * Q32)


RESOLVE = dict(buy_resolves=True, injection_resolves=True, refund_succeeds=True)


def inject(row, terms_, credit, **overrides):
    return execute_chain_buy_and_inject(80, {1: row}, {1: terms_}, credit, funding={1: RESOLVE | overrides})


class InjectionTests(unittest.TestCase):
    def test_buy_before_reservoir_and_independent_truncation(self):
        """ps/tests/coinbase.rs:3854-3890. Pool at 1e15, buy 789100, then add 123/456."""
        pool = pool_row(10**15, 10**15)
        parts = {k: v + Q32 - 1 for k, v in terms(123, 456, 789100).items()}
        result = inject(pool, parts, 789224)
        row = result["subnets"][1]
        self.assertEqual((result["block"], result["phase"], result["recycled_credit_rao"]), (81, PRE, "1"))
        self.assertEqual((row["SubnetExcessTao"], row["SubnetTaoInEmission"], row["SubnetAlphaInEmission"]),
                         (789100, 123, 456))
        fill = result["fills"][1]
        # Floor the power to 1e18, then to Q64, before subtracting it from one.
        self.assertEqual((fill["fee_paid_rao"], fill["paid_out_rao"]), ("0", "789100"))
        self.assertEqual(row["SubnetProtocolAlpha"], 8 + 789100)
        self.assertEqual(row["SubnetAlphaOut"], 9 + 789100)
        self.assertEqual(row["SubnetAlphaIn"], 10**15 - 789100 + 456)
        self.assertEqual(row["SubnetTAO"], 10**15 + 789100 + 123)
        self.assertEqual((row["SubnetVolume"], row["SubnetProtocolFlow"], result["stake_delta"]), (789100, 789223, 789223))
        self.assertEqual(pool, pool_row(10**15, 10**15))

    def test_failed_swap_restores_credit_before_later_subnet(self):
        """ps/tests/coinbase.rs:3958-4004; ps/coinbase/run_coinbase.rs:143-166."""
        first = pool_row(10**12, 999_999)
        second = pool_row(10**6, 10**6)
        for refund in (True, False):
            output = execute_chain_buy_and_inject(
                80, {72: first, 3: second}, {72: terms(0, 0, 789100), 3: terms(123, 0, 0)}, 789100,
                funding={72: RESOLVE | {"refund_succeeds": refund}, 3: RESOLVE})
            r = output["subnets"][72]
            self.assertEqual(output["fills"][72]["error"], "ReservesTooLow")
            self.assertEqual((r["SubnetExcessTao"], r["SubnetTaoInEmission"], r["SubnetTAO"]), (0, 0, 10**12))
            self.assertEqual(output["subnets"][3]["SubnetTaoInEmission"], 123 if refund else 0)
            self.assertEqual(output["recycled_credit_rao"], str(789100 - 123 if refund else 0))

    def test_failed_materialization_releases_old_tao(self):
        """ps/tests/coinbase.rs:3894-3926. Old TAO=100, request=200 with zero credit."""
        result = inject(pool_row(10**6, 10**6, BalancerTaoReservoir=100), terms(200, 100, 0), 0)
        r = result["subnets"][1]
        self.assertEqual((r["SubnetTAO"], r["SubnetTaoInEmission"], r["SubnetProtocolFlow"],
                          r["BalancerTaoReservoir"], r["SubnetAlphaInEmission"]), (1_000_100, 100, 100, 0, 100))

    def test_park_and_release_older_reservoirs(self):
        """sw/tests.rs:171-265. Both single-asset alternatives and release on a later block."""
        r = pool_row(1000, 1000)
        after = inject(r, terms(200_000, 1000, 0), 200_000)["subnets"][1]
        self.assertEqual((after["SubnetTaoInEmission"], after["SubnetAlphaInEmission"],
                          after["BalancerTaoReservoir"]), (0, 1000, 200_000))
        later = execute_chain_buy_and_inject(81, {1: after}, {1: terms(1000, 200_000, 0)}, 1000,
                                             funding={1: RESOLVE})["subnets"][1]
        self.assertEqual((later["SubnetTaoInEmission"], later["SubnetAlphaInEmission"],
                          later["BalancerTaoReservoir"], later["BalancerAlphaReservoir"]), (201_000, 200_000, 0, 0))
        inverse = inject(r, terms(1000, 200_000, 0), 1000)["subnets"][1]
        self.assertEqual((inverse["SubnetTaoInEmission"], inverse["SubnetAlphaInEmission"],
                          inverse["BalancerAlphaReservoir"]), (1000, 0, 200_000))

    def test_retain_and_inclusive_weight_edges(self):
        """sw/balancer.rs:102-108,259-295 and sw/impls.rs:118-172. Bound is inclusive on each side."""
        p = Pool(100, 100)
        self.assertEqual(liquidity_trial(p, 9800, 0), PERQUINTILL * 99 // 100)
        self.assertEqual(liquidity_trial(p, 0, 9800), PERQUINTILL // 100)
        self.assertIsNone(liquidity_trial(p, 9801, 0))
        self.assertIsNone(liquidity_trial(p, 0, 9801))
        one_sided = Pool(0, 100)
        # A zero TAO delta gives the zero-sum half weight. Both out-of-bounds trial
        # directions can also occur with rounded products at one-raw-unit reserves.
        self.assertEqual(release_liquidity(one_sided, 1, 5), (0, 5, PERQUINTILL // 2))
        p = Pool(1, 1, PERQUINTILL // 100)
        self.assertEqual(release_liquidity(p, 1, 1), (0, 0, p.quote_parts))

    def test_finite_max_price_even_when_fees_dropped(self):
        """ps/coinbase/run_coinbase.rs:117-150; sw/impls.rs:326-340; sw/order.rs:48. Finney maximum 1e15."""
        r = inject(pool_row(10**12, 10**6), terms(0, 0, 10), 10)
        self.assertEqual(r["fills"][1]["error"], "PriceLimitExceeded")
        self.assertEqual(r["recycled_credit_rao"], "10")

    def test_partial_chain_buy_accounts_for_funded_and_paid_separately(self):
        """ps/coinbase/run_coinbase.rs:117-158; sw/balancer.rs:303-339. Buy hits 1e15 exactly."""
        tao = 250_000 * 10**6
        out = inject(pool_row(tao, 10**6), terms(0, 0, 4 * tao), 4 * tao)
        row = out["subnets"][1]
        self.assertEqual(row["SubnetExcessTao"], tao)
        self.assertEqual((row["SubnetTAO"], row["SubnetAlphaIn"], row["SubnetProtocolAlpha"]),
                         (2 * tao, 500_000, 8 + 500_000))
        self.assertEqual((row["SubnetVolume"], out["stake_delta"], out["recycled_credit_rao"]), (4 * tao, tao, "0"))


def epoch_row(**changes):
    return (dict(NetworksAdded=True, Tempo=100, PendingEpochAt=1, BlocksSinceLastStep=0,
                 LastEpochBlock=0, SubnetEpochIndex=0, LastMechansimStepBlock=0,
                 LastYumaStepBlock=0, SubnetEpochConsensus="Yuma", SubnetGammaEmission=[]) |
            dict(SubnetAlphaOut=0, TotalAlphaIssuance=0, AlphaBurned=0, AlphaRecycled=0, MinerBurned=0) |
            dict(zip(PENDINGS, (123_434_534, 111_111, 12_222_222, 12_345_678))) | changes)


class EpochTests(unittest.TestCase):
    def test_drain_and_explicit_outcome(self):
        """ps/tests/coinbase.rs:4111-4156; ps/coinbase/run_coinbase.rs:553-578."""
        row = epoch_row(PendingEpochAt=0, SubnetAlphaOut=16, TotalAlphaIssuance=20, AlphaRecycled=4)
        outcomes = dict(burned_rao=8, recycled_rao=6, withheld_miner_rao=14, total_incentive_rao=20)
        s = schedule_and_settle(101, {1: row}, 1, keys={1: {}}, epoch_outcomes={1: outcomes})
        self.assertEqual((s["block"], s["phase"], s["statuses"][1]), (102, DRAIN, "drained"))
        self.assertEqual(s["drained_rao"][1], {k: str(row[k]) for k in PENDINGS})
        for k in PENDINGS:
            self.assertEqual(s["subnets"][1][k], 0)
        for k, expected in dict(SubnetAlphaOut=10, TotalAlphaIssuance=14, AlphaBurned=8,
                                AlphaRecycled=10, MinerBurned=14 * Q32 // 20).items():
            self.assertEqual(s["subnets"][1][k], row[k])
            self.assertEqual(s["settled"][1][k], expected)
        self.assertEqual((s["subnets"][1]["LastMechansimStepBlock"], s["settled"][1]["LastYumaStepBlock"]), (0, 102))
        self.assertIn("missing", schedule_and_settle(101, {1: row}, 1, keys={1: {}})["settled"][1]["MinerBurned"])
        zero = schedule_and_settle(101, {1: row}, 1, keys={1: {}},
                                   epoch_outcomes={1: dict(withheld_miner_rao=0, total_incentive_rao=0)})
        self.assertEqual(zero["settled"][1]["MinerBurned"], 0)

    def test_first_due_null_defers_then_serves_yuma(self):
        """ps/tests/coinbase.rs:4687-4718. First due Null even when it follows a due Yuma."""
        rows = {8: epoch_row(), 4: epoch_row(SubnetEpochConsensus="Null"), 2: epoch_row(SubnetEpochConsensus="Null")}
        for cap in (1, 2):
            first = schedule_and_settle(0, rows, cap, keys=dict.fromkeys(rows, {}))
            self.assertEqual(first["statuses"], {8: "deferred", 4: "drained", 2: "deferred"})
            self.assertEqual(first["subnets"][8]["PendingEpochAt"], 2)
            self.assertEqual(first["subnets"][8]["PendingServerEmission"], rows[8]["PendingServerEmission"])
            second = schedule_and_settle(1, first["subnets"], cap, keys=dict.fromkeys(rows, {}))
            self.assertEqual(second["statuses"], {8: "deferred", 4: "not due", 2: "drained"})
            third = schedule_and_settle(2, second["subnets"], cap, keys=dict.fromkeys(rows, {}))
            self.assertEqual(third["statuses"][8], "drained")

    def test_inconsistent_keys_preserve_funds_but_advance_clocks(self):
        """ps/tests/coinbase.rs:4049-4071, epoch/run_epoch.rs:1884-1898. Skip leaves cap available."""
        rows = {1: epoch_row(Tempo=1, SubnetEpochIndex=U64_MAX), 2: epoch_row(Tempo=1)}
        for height in range(1, 11):
            s = schedule_and_settle(height - 1, rows, 1, keys={1: {0: 99, 1: 99}, 2: {0: 98, 1: 99}})
            self.assertEqual(s["statuses"], {1: "inconsistent Keys", 2: "drained"})
            rows = s["subnets"]
        r = rows[1]
        self.assertEqual((r["BlocksSinceLastStep"], r["LastEpochBlock"], r["PendingEpochAt"],
                          r["SubnetEpochIndex"], r["LastMechansimStepBlock"]), (2, 10, 0, U64_MAX, 0))
        self.assertEqual([r[k] for k in PENDINGS], [epoch_row()[k] for k in PENDINGS])

    def test_tempo_zero_cap_zero_and_before_increment_priority(self):
        """ps/tests/coinbase.rs:4028-4046,4074-4084; ps/coinbase/run_coinbase.rs:417-432,477-490,1290-1304."""
        rows = {1: epoch_row(Tempo=1), 2: epoch_row(Tempo=0), 0: epoch_row()}
        for height in range(1, 11):
            out = schedule_and_settle(height - 1, rows, 0)
            rows = out["subnets"]
        self.assertEqual(rows[1]["BlocksSinceLastStep"], 2)
        self.assertEqual(rows[1]["PendingEpochAt"], 11)
        self.assertEqual(rows[2]["BlocksSinceLastStep"], 1)
        self.assertEqual(out["statuses"], {0: "outside schedule", 1: "deferred", 2: "not due"})
        rows = {1: epoch_row(), 2: epoch_row(Tempo=1, BlocksSinceLastStep=1, LastEpochBlock=100,
                                              PendingEpochAt=0, SubnetEpochConsensus="Null")}
        self.assertEqual(schedule_and_settle(0, rows, 1, keys={1: {}, 2: {}})["statuses"],
                         {1: "drained", 2: "deferred"})

    def test_unknown_keys_or_mode_only_hide_affected_fields(self):
        """ps/coinbase/run_coinbase.rs:419-431,499-548. Complete empty prefix differs from unread prefix."""
        a = epoch_row()
        b = epoch_row()
        del b["SubnetEpochConsensus"]
        s = schedule_and_settle(0, {1: a, 2: b}, 1, keys={1: {}, 2: {}})
        self.assertIn("missing", s["statuses"][1])
        s = schedule_and_settle(0, {1: a}, 1)
        self.assertIn("missing", s["subnets"][1]["PendingOwnerCut"])
        self.assertEqual((s["subnets"][1]["LastEpochBlock"], s["subnets"][1]["SubnetEpochIndex"]), (1, 1))
