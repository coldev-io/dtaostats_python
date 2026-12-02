import copy
import unittest
from unittest.mock import patch

from dtaostats.chain.amm import PERQUINTILL, Pool, spot
from dtaostats.chain.fixed import Q64, U64_MAX
from dtaostats.chain.gamma import convert_epoch_gamma, gamma_quote
from dtaostats.chain.gamma import _fill, _limits
from dtaostats.chain.phases import DRAIN, PRE, STEP
from dtaostats.chain.sim import advance_block
from tests.test_closure import PALLET, load_pair
from dtaostats.chain.capture import captured_inputs


TAO = 10**9
PRICE = 400 * TAO
ORACLE = dict(accepted=PRICE, feed=PRICE, fed_at=100)


def setup(lot=TAO):
    """ps/tests/gamma.rs:16-53,2024-2036. Each pool opens at 1000 TAO and 1000 alpha."""
    row = dict(NetworksAdded=True, SubtokenEnabled=True, SubnetGammaEnabled=True, SubnetMechanism=1,
               SubnetTAO=1000 * TAO, SubnetAlphaIn=1000 * TAO, SubnetAlphaOut=5000 * TAO,
               AlphaBurned=0, SubnetVolume=0, SubnetTaoFlow=0, SubnetFastMovingPrice=Q64,
               SubnetGammaPrice=Q64, SwapBalancer=PERQUINTILL // 2, PalSwapInitialized=True, FeeRate=33)
    rows = {1: row | dict(PendingGammaEmission=lot, UnconvertedGammaEmission={}, SubnetGammaEmission=[(2, 1)]),
            2: row.copy(), 3: row.copy()}
    g = dict(GammaEnabled=True, TaoUsdPrice=ORACLE.copy(), TotalStake=3000 * TAO,
             TotalIssuance=10**16, **{"Balances.TotalIssuance": 10**16})
    ctx = dict(author=90, burn_account=99, pot_accounts={1: 11, 2: 12, 3: 13},
               free_rao={11: 1000 * TAO, 12: 1000 * TAO, 13: 1000 * TAO, 90: TAO, 99: TAO},
               SubnetOwner={1: 42}, SubnetOwnerHotkey={1: 43}, Owner={43: 42},
               GammaDeposits={2: {43: None}, 3: {43: None}}, ColdkeyGammaHotkeys={2: {42: []}, 3: {42: []}})
    return rows, g, ctx


def convert(rows, g, ctx):
    return convert_epoch_gamma(99, 1, rows, g, ctx)


class GammaVectors(unittest.TestCase):
    def test_exact_sale_room_fee_cap_and_fast_floor(self):
        """ps/subnets/gamma.rs:220-237,290-305, ps/staking/add_stake.rs:150-168, sw/impls.rs:589-594."""
        for source, target, lot, multiple, mech, sold, returned in (
                (1000, 1000, 500, 1, 1, 9_955_506_413, 9_852_456_537),
                (1, 10**6, 2000, 1, 1, 10_157_659, 10_050_506),
                (10000, 100, 500, 2, 1, 497_775_320, 994_999_830),
                (1000, 10**6, 500, 2, 1, 10_157_659_675, 20_101_013_180),
                (1, 10**6, 2000, 1, 0, 1000*TAO, 1000*TAO)):
            rows, g, ctx = setup(lot*TAO)
            rows[1].update(SubnetMechanism=mech, SubnetAlphaIn=source*TAO, SubnetTAO=source*multiple*TAO)
            rows[2].update(SubnetAlphaIn=target*TAO, SubnetTAO=target*TAO)
            ctx["free_rao"][11] = 10**16
            with self.subTest(source=source,target=target,mechanism=mech), patch("dtaostats.chain.gamma._fill",wraps=_fill) as spy:
                trade, = convert(rows,g,ctx)["conversions"]
                probe, = [c for c in spy.call_args_list if c.kwargs.get("probe")]
                self.assertEqual(probe.args[3], 1000*target*TAO)
                self.assertEqual((int(trade["alpha_sold_rao"]),int(trade["tao_rao"])),(sold,returned))
        rows,g,ctx = setup()
        rows[2].update(SubnetMechanism=0, SubnetFastMovingPrice=(100*Q64+101)//102+1)
        self.assertEqual(_limits(rows[2])[2], TAO)
        self.assertEqual(convert(rows,g,ctx)["conversions"][0]["status"],"minted")

    def test_quote_oracle_ramp_drop_stale_and_threshold(self):
        """ps/tests/gamma.rs:174-219,506-555,958-1001. Quote at H+1 using pre-trade mark."""
        target = setup()[0][2]
        for accepted, feed, height, expected in ((PRICE, 500*TAO, 100, PRICE),
                (PRICE, 500*TAO, 101, PRICE + 26_400_000), (PRICE, 500*TAO, 200, PRICE + 2_640_000_000),
                (500*TAO, PRICE, 100, PRICE), (1, PRICE, 101, 2), (PRICE, PRICE, 400, PRICE)):
            q = gamma_quote(height - 1, target, TAO, dict(accepted=accepted, feed=feed, fed_at=100), gamma_enabled=True)
            self.assertEqual((q["block"], q["usd_units"]), (height, expected))
        for oracle in (None, ORACLE):
            self.assertEqual(gamma_quote(400, target, 1, oracle, gamma_enabled=True)["error"], "TaoUsdPriceUnavailable")
        for mark in (Q64//2, 2*Q64):
            q = gamma_quote(99, target | {"SubnetGammaPrice": mark}, TAO, ORACLE, gamma_enabled=True)
            self.assertEqual(int(q["gamma_units"]), PRICE * min(mark, Q64) // Q64)
        for alpha, error in ((249_999, "AmountTooLow"), (250_000, None)):
            self.assertEqual(gamma_quote(99, target, alpha, ORACLE, gamma_enabled=True)["error"], error)
        large = target | dict(SubnetTAO=U64_MAX, SubnetAlphaIn=1, SubnetGammaPrice=U64_MAX * Q64)
        self.assertEqual(gamma_quote(99, large, U64_MAX, ORACLE, gamma_enabled=True)["gamma_units"], str(U64_MAX))

    def test_allot_before_individual_failures(self):
        """ps/tests/gamma.rs:2414-2433. Ten apportioned 1:2 leaves one pending, with 3 and 6 in arrears."""
        rows, g, ctx = setup(10)
        rows[1]["SubnetGammaEmission"] = [(2, 1), (3, 2)]
        g["GammaEnabled"] = False
        out = convert(rows, g, ctx)
        self.assertEqual((out["subnets"][1]["PendingGammaEmission"], out["subnets"][1]["UnconvertedGammaEmission"]),
                         (1, {2: 3, 3: 6}))
        rows[1]["UnconvertedGammaEmission"] = {2: U64_MAX}
        self.assertEqual(convert(rows, g, ctx)["subnets"][1]["UnconvertedGammaEmission"][2], U64_MAX)
        rows[1]["SubnetGammaEmission"] = [(2, 0)]
        out = convert(rows, g, ctx)
        self.assertEqual(out["subnets"][1], rows[1])
        self.assertEqual(out["conversions"][0]["status"], "retained")

    def test_success_exact_balances_deposit_fee_and_retry(self):
        """ps/tests/gamma.rs:2171-2208,2260-2295,2793-2824. Mint once and conserve cash."""
        rows, g, ctx = setup()
        original = copy.deepcopy((rows, g, ctx))
        out = convert(rows, g, ctx)
        trade, = out["conversions"]
        self.assertEqual(trade["status"], "minted")
        self.assertEqual((trade["source"], trade["target"], trade["coldkey"], trade["hotkey"]), (1, 2, 42, 43))
        a = out["subnets"]
        c = out["context"]
        sale, burned = int(trade["tao_rao"]), int(trade["alpha_burned_rao"])
        extra, fee = int(trade["sale_author_tao_rao"]), int(trade["buy_author_fee_rao"])
        # Independent equal-weight integer quotients, flooring first at 1e18, then Q64, then rao.
        self.assertEqual((sale, extra, burned, fee), (998_498_457, 502_541, 997_000_663, 502_791))
        self.assertEqual((a[1]["PendingGammaEmission"], a[1]["UnconvertedGammaEmission"]), (0, {}))
        self.assertEqual((a[1]["SubnetAlphaIn"], a[1]["SubnetAlphaOut"]), (1001*TAO, 4999*TAO))
        self.assertEqual((a[1]["SubnetTAO"], a[2]["SubnetTAO"]), (1000*TAO-sale-extra, 1000*TAO+sale-fee))
        self.assertEqual((a[2]["SubnetAlphaIn"], a[2]["SubnetAlphaOut"], a[2]["AlphaBurned"]),
                         (1000*TAO-burned, 5000*TAO+burned, burned))
        self.assertEqual((a[1]["SubnetTaoFlow"], a[2]["SubnetTaoFlow"]), (-sale-extra, sale-fee))
        self.assertEqual(out["globals"]["TotalStake"], g["TotalStake"]-extra-fee)
        self.assertEqual(sum(c["free_rao"].values()), sum(ctx["free_rao"].values()))
        self.assertEqual(c["free_rao"][90], TAO+extra+fee)
        self.assertEqual(c["GammaDeposits"][2][43], {"coldkey": 42, "balance": burned * 400, "daily_spend_cap": None})
        self.assertEqual(c["ColdkeyGammaHotkeys"][2][42], [43])
        self.assertEqual(convert(a, out["globals"], c)["conversions"][0]["status"], "empty")
        self.assertEqual((rows, g, ctx), original)

    def test_disabled_stale_or_price_outside_fast_band(self):
        """ps/tests/gamma.rs:2436-2482. Every failure preserves reserves, account balances and arrears."""
        for case, reason in (("fast_low", "PriceLimitExceeded"), ("fast_high", "PriceLimitExceeded"),
                             ("unmarked", "SlippageTooHigh"), ("owner", "NonAssociatedColdKey"),
                             ("disabled", "GammaDisabled"), ("stale", "TaoUsdPriceUnavailable")):
            rows, g, ctx = setup()
            if case == "fast_low": rows[2]["SubnetFastMovingPrice"] = Q64*97//100
            if case == "fast_high": rows[1]["SubnetFastMovingPrice"] = Q64*103//100
            if case == "unmarked": rows[1]["SubnetFastMovingPrice"] = None
            if case == "owner": ctx["Owner"][43] = 999
            if case == "disabled": rows[2]["SubnetGammaEnabled"] = False
            if case == "stale": g["TaoUsdPrice"] = None
            with self.subTest(case=case):
                out = convert(rows, g, ctx)
                self.assertEqual(out["conversions"][0]["reason"], reason)
                self.assertEqual(out["subnets"][1], rows[1] | dict(PendingGammaEmission=0, UnconvertedGammaEmission={2: TAO}))
                self.assertEqual((out["subnets"][2], out["context"], out["globals"]), (rows[2], ctx, g))

    def test_preserve_ed_partial_payment_and_later_retry(self):
        """ps/tests/gamma.rs:2754-2824. Fund only ED+fee or ED+fee+half of the sale."""
        rows, g, ctx = setup()
        trade, = convert(rows, g, ctx)["conversions"]
        fee, sale = int(trade["sale_author_tao_rao"]), int(trade["tao_rao"])
        for usable, reason in ((0, "InsufficientTaoBalance"), (sale//2, "SlippageTooHigh")):
            ctx["free_rao"][11] = 500 + fee + usable
            out = convert(rows, g, ctx)
            self.assertEqual(out["conversions"][0]["reason"], reason)
            self.assertEqual(out["subnets"][1]["UnconvertedGammaEmission"], {2: TAO})
            self.assertEqual(out["context"], ctx)
            ctx["free_rao"][11] = 1000*TAO
            self.assertEqual(convert(out["subnets"], g, ctx)["conversions"][0], trade)

    def test_target_ceiling_and_source_input_limit(self):
        """ps/tests/gamma.rs:2485-2506,2674-2717,2722-2750. Finite room plus an input capped at 1000x."""
        for offset, result in ((-1, "PriceLimitExceeded"), (0, "PriceLimitExceeded"), (1, "AmountTooLow"),
                               (1000, None), (1_000_000, None)):
            rows, g, ctx = setup()
            limit = TAO + offset
            rows[2]["SubnetFastMovingPrice"] = (limit*Q64 + 1_020_000_000-1)//1_020_000_000 + 2
            trade = convert(rows, g, ctx)["conversions"][0]
            self.assertEqual(trade.get("reason"), result, (offset, trade))
        for source, target, lot in ((1000, 1000, 500), (1, 1_000_000, 2000)):
            rows, g, ctx = setup(0)
            rows[1]["UnconvertedGammaEmission"] = {2: lot * TAO}
            for n, size in ((1, source), (2, target)):
                rows[n].update(SubnetAlphaIn=size*TAO, SubnetTAO=size*TAO)
            out = convert(rows, g, ctx)
            sold = int(out["conversions"][0]["alpha_sold_rao"])
            self.assertTrue(0 < sold < lot*TAO)
            self.assertEqual(out["subnets"][1]["UnconvertedGammaEmission"], {2: lot*TAO-sold})
            # The source floor in :2746-2749 is asserted on the 1000/1000 vector.
            # The thin-pool test :2485-2506 allows the subsequent fee sale to move spot again.
            for n in ((1, 2) if source == 1000 else (2,)):
                r = out["subnets"][n]
                price = spot(1, Pool(r["SubnetTAO"], r["SubnetAlphaIn"], r["SwapBalancer"])) * TAO >> 64
                self.assertTrue(980_000_000 <= price <= 1_020_000_000)
        # Stable get_max_amount_add has a one-TAO boundary (staking/add_stake.rs:150-160).
        rows, g, ctx = setup()
        rows[2].update(SubnetMechanism=0, SubnetFastMovingPrice=Q64*97//100)
        self.assertEqual(convert(rows, g, ctx)["conversions"][0]["reason"], "AmountTooLow")
        rows[2]["SubnetFastMovingPrice"] = Q64
        trade, = convert(rows, g, ctx)["conversions"]
        self.assertEqual((trade["alpha_burned_rao"], trade["buy_author_fee_rao"]), (trade["tao_rao"], "0"))

    def test_atomic_per_target_existing_cap_and_overflow(self):
        """ps/tests/gamma.rs:859-883,2297-2348; ps/subnets/gamma.rs:181-212,267-271."""
        for reason in ("ArithmeticOverflow", "TooManyGammaDeposits", "NonAssociatedColdKey"):
            rows, g, ctx = setup(2*TAO)
            rows[1]["SubnetGammaEmission"] = [(2, 1), (3, 1)]
            cap = {"cap": 0, "bucket": [0, 1]}
            ctx["GammaDeposits"][2][43] = dict(coldkey=42, balance=7, daily_spend_cap=cap)
            if reason == "TooManyGammaDeposits":
                ctx["ColdkeyGammaHotkeys"][3][42] = list(range(64))
            else:
                ctx["GammaDeposits"][3][43] = dict(coldkey=999 if reason == "NonAssociatedColdKey" else 42,
                                                    balance=U64_MAX, daily_spend_cap=None)
            out = convert(rows, g, ctx)
            first, second = out["conversions"]
            self.assertEqual((first["target"], first["status"], second["target"], second["reason"]), (2, "minted", 3, reason))
            self.assertEqual(out["subnets"][1]["UnconvertedGammaEmission"], {3: TAO})
            self.assertEqual(out["context"]["GammaDeposits"][2][43],
                             dict(coldkey=42, balance=7+int(first["gamma_units"]), daily_spend_cap=cap))
            self.assertEqual(out["subnets"][3], rows[3])

    def test_no_author_fee_burn_and_missing_author(self):
        """ps/staking/stake_utils.rs:1135-1175, cb/tao.rs:174-180. The TAO burn address is a transfer."""
        rows, g, ctx = setup()
        ctx["author"] = None
        out = convert(rows, g, ctx)
        trade = out["conversions"][0]
        self.assertEqual(trade["status"], "minted")
        self.assertGreater(out["subnets"][1]["AlphaBurned"], 0)
        self.assertEqual(out["globals"]["TotalIssuance"], g["TotalIssuance"])
        self.assertEqual(out["context"]["free_rao"][99]-TAO, int(trade["buy_author_fee_rao"]))
        del ctx["author"]
        out = convert(rows, g, ctx)
        self.assertEqual(out["conversions"][0]["status"], "missing")
        self.assertEqual(out["subnets"][1]["PendingGammaEmission"], 0)
        self.assertIn("missing", out["subnets"][1]["UnconvertedGammaEmission"][2])

    def test_advance_uses_committed_post_gamma_pools_for_anchors(self):
        """cb/run_coinbase.rs:553-577, cb/block_step.rs:21-32, ps/tests/gamma.rs:2171-2208."""
        parent, _, addon, _ = load_pair("golden2")
        seed = captured_inputs(parent, addon)
        p, opts = seed["parent"], seed["options"]
        rows, _, ctx = setup()
        for n in (1, 2):
            row = p["subnets"][str(n)]
            for k in ("SubnetTAO", "SubnetAlphaIn", "SubnetFastMovingPrice", "SubnetGammaPrice", "SubnetGammaEnabled"):
                row[PALLET+k] = rows[n][k]
            row["Swap.SwapBalancer"] = {"quote": PERQUINTILL//2}
        source = p["subnets"]["1"]
        source.update({PALLET+"SubnetEpochConsensus": "Yuma", PALLET+"PendingEpochAt": p["number"]+1,
                       PALLET+"PendingGammaEmission": TAO, PALLET+"UnconvertedGammaEmission": {},
                       PALLET+"SubnetGammaEmission": [[2, U64_MAX//10]]})
        source[PALLET+"SubnetEmissionWeights"] = list(source[PALLET+"SubnetEmissionWeights"])
        source[PALLET+"SubnetEmissionWeights"][4] -= U64_MAX//10
        opts = opts | dict(keys={1: {}}, flush_recycled={}, epoch_outcomes={1: dict(burned_rao=0, recycled_rao=0,
                           withheld_miner_rao=0, total_incentive_rao=0)}, gamma_context=ctx, no_late_writes=True)
        out = advance_block(p, **opts)
        self.assertGreater(int(out[PRE]["subnets"][1]["PendingGammaEmission"]), TAO)
        self.assertEqual(out[DRAIN]["subnets"][1]["PendingGammaEmission"], out[PRE]["subnets"][1]["PendingGammaEmission"])
        trade, = out["epoch_gamma"]["conversions"]
        self.assertEqual(trade["status"], "minted")
        self.assertEqual(out[STEP]["subnets"][1]["PendingGammaEmission"], "0")
        after = out[STEP]["subnets"][2]
        self.assertEqual(int(after["AlphaBurned"])-int(out[DRAIN]["subnets"][2]["AlphaBurned"]), int(trade["alpha_burned_rao"]))
        self.assertGreater(int(after["SubnetTAO"]), int(out[PRE]["subnets"][2]["SubnetTAO"]))
        self.assertGreater(after["SubnetFastMovingPrice"], Q64)
        # The second subnet pays after the first one's target buy. Force a saturating recycle
        # to distinguish the two possible operand orders (cb/run_coinbase.rs:559-574).
        p["subnets"]["2"].update({PALLET+"PendingEpochAt": p["number"]+1, PALLET+"SubnetEpochConsensus": "Yuma"})
        opts["keys"][2] = {}
        opts["epoch_outcomes"][2] = opts["epoch_outcomes"][1] | dict(recycled_rao=U64_MAX)
        two = advance_block(p, **opts)
        self.assertEqual(two["epoch"]["statuses"][2], "drained")
        self.assertEqual(two["epoch_gamma"]["conversions"][0]["alpha_burned_rao"], trade["alpha_burned_rao"])
        self.assertEqual(two[STEP]["subnets"][2]["SubnetAlphaOut"], "0")

    def test_unknown_slot_and_known_rollback(self):
        """ps/subnets/gamma.rs:242-271,282-286,305-308. An empty lot or stale oracle cannot move a pool."""
        rows, g, ctx = setup(0)
        out = convert_epoch_gamma(99, 1, rows, g, {}, certain_epoch=False)
        self.assertEqual(out["conversions"][0]["status"], "empty")
        self.assertEqual(out["subnets"][1]["PendingGammaEmission"], 0)
        rows[1].update(PendingGammaEmission=TAO, UnconvertedGammaEmission={2: 3})
        g["TaoUsdPrice"] = None
        out = convert_epoch_gamma(99, 1, rows, g, {}, certain_epoch=False)
        self.assertEqual(out["conversions"][0]["status"], "no conversion")
        self.assertIn("missing", out["subnets"][1]["UnconvertedGammaEmission"][2])
        self.assertEqual(out["touched"], [])
        out = convert(rows, g, {})
        self.assertEqual(out["subnets"][1]["UnconvertedGammaEmission"], {2: TAO + 3})
        self.assertEqual((out["globals"], out["subnets"][2]), (g, rows[2]))
