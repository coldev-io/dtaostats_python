"""The simulator on real chain state: bookkeeping that must hold whatever the numbers are."""

import copy
import dataclasses
import math
import unittest

import numpy as np

from dtaostats.simulate import (
    EXP_LIMIT,
    FAST_WEIGHT,
    I32F32_MAX,
    SCENARIOS,
    Scenario,
    Simulation,
    buy_alpha,
    emission_for_issuance,
    fixed_fraction,
    next_epoch_block,
    room_under,
    sell_alpha,
)
from dtaostats.storage import U64_MAX

from .helpers import snapshot

RAO = 1e9
BLOCKS = 800  # more than two epochs of every subnet, and two gate-bar updates


def emitting(snap):
    return {
        netuid
        for i, netuid in enumerate(snap.netuids)
        if snap.column("FirstEmissionBlockNumber")[i] is not None
        and snap.column("SubnetMechanism")[i] == 1
        and snap.column("SubtokenEnabled")[i]
        and snap.column("NetworkRegistrationAllowed")[i]
        and snap.column("SubnetAlphaIn")[i] > 0
        and snap.column("SubnetTAO")[i] > 0
    }


def unaccounted_alpha(snap, simulation, start, frame, s):
    """Per subnet, how far the alpha outstanding is from what the books say, and how far it may be.

    It grows by what was minted to it plus what the chain bought, less what
    was recycled or sold back into the pool.
    """
    minted = frame.blocks * RAO * np.array([netuid in emitting(snap) for netuid in simulation.netuids])
    bought = frame.protocol_alpha[s] - start.protocol_alpha[s]
    expected = (
        start.alpha_out[s] + minted + bought - frame.recycled[s] - frame.sold_alpha[s]
        - frame.gamma_sold[s] + frame.gamma_burned[s]
    )
    fee = 33 / 65535 * (frame.sold_alpha[s] + frame.gamma_sold[s])  # the fee part stays outstanding
    return np.abs(frame.alpha_out[s] - expected), fee + 4.0 * frame.blocks


class Helpers(unittest.TestCase):
    def test_emission_halves_at_each_midpoint_of_the_remaining_supply(self):
        self.assertEqual(emission_for_issuance(0), 1e9)
        self.assertEqual(emission_for_issuance(10.5e15 - 2), 1e9)
        self.assertEqual(emission_for_issuance(10.5e15), 5e8)
        self.assertEqual(emission_for_issuance(15.75e15), 2.5e8)
        self.assertEqual(emission_for_issuance(21e15), 0.0)

    def test_next_epoch_is_the_earliest_of_the_three_triggers(self):
        # Regular slot: last epoch plus tempo.
        self.assertEqual(next_epoch_block(block=1000, tempo=360, last=900, since=100, pending_at=0), 1260)
        # An owner-triggered slot comes first.
        self.assertEqual(next_epoch_block(block=1000, tempo=360, last=900, since=100, pending_at=1005), 1005)
        # A slot that is already overdue runs at the next block.
        self.assertEqual(next_epoch_block(block=1000, tempo=360, last=500, since=500, pending_at=0), 1001)
        # Tempo zero: no epochs.
        self.assertEqual(next_epoch_block(block=1000, tempo=0, last=0, since=0, pending_at=0), math.inf)

    def test_fixed_fraction_truncates_like_u96f32(self):
        self.assertEqual(fixed_fraction(U64_MAX), 1.0)
        self.assertEqual(fixed_fraction(0), 0.0)
        self.assertEqual(fixed_fraction(U64_MAX // 2), (2**31 - 1) / 2**32)


class Swaps(unittest.TestCase):
    """One pool of 1,000 TAO: with 100,000 alpha at equal weights, or 300,000 at a base weight of 0.75."""

    TAO, FEE = 1e12, 33 / 65535
    POOLS = ((1e14, 1.0), (3e14, 3.0))  # alpha, base weight over quote weight; both priced at 0.01

    def test_a_sale_pays_the_seller_and_sells_the_fee_for_the_block_author(self):
        alpha_in, _ = self.POOLS[0]
        sold, proceeds, to_author = sell_alpha(alpha_in, self.TAO, 1.0, self.FEE, 1e11)
        fee = math.floor(1e11 * self.FEE)
        self.assertEqual(sold, 1e11)
        # At equal weights the product of the reserves is kept by each of the two swaps.
        self.assertEqual(proceeds, math.floor(self.TAO * (1e11 - fee) / (alpha_in + 1e11 - fee)))
        self.assertEqual(to_author, math.floor((self.TAO - proceeds) * fee / (alpha_in + 1e11)))

    def test_a_sale_stops_at_the_price_floor(self):
        for alpha_in, ratio in self.POOLS:
            floor = 0.0099
            sold, proceeds, _ = sell_alpha(alpha_in, self.TAO, ratio, self.FEE, alpha_in / 10, floor)
            paid = math.floor(alpha_in * ((0.01 / floor) ** (1 / (1 + ratio)) - 1))
            self.assertEqual(sold, paid + math.floor(paid * self.FEE / (1 - self.FEE)))
            self.assertAlmostEqual(ratio * (self.TAO - proceeds) / (alpha_in + paid) / floor, 1.0, places=10)
            # Well above the floor the same sale goes through whole.
            self.assertEqual(sell_alpha(alpha_in, self.TAO, ratio, self.FEE, alpha_in / 10, 0.005)[0], alpha_in / 10)

    def test_the_chain_refuses_some_sales(self):
        alpha_in, ratio = self.POOLS[0]
        self.assertIsNone(sell_alpha(alpha_in, self.TAO, ratio, self.FEE, 1e11, floor=0.01))  # already at the floor
        self.assertIsNone(sell_alpha(alpha_in, self.TAO, ratio, self.FEE, 0.0))
        self.assertIsNone(sell_alpha(alpha_in, self.TAO, ratio, self.FEE, 2000 * alpha_in))  # over the input limit
        self.assertIsNone(sell_alpha(alpha_in, 1e5, ratio, self.FEE, 1e11))  # too little TAO in the pool
        self.assertIsNone(sell_alpha(alpha_in, self.TAO, ratio, self.FEE, 50.0))  # pays out less than one rao

    def test_a_purchase_pays_its_fee_in_tao(self):
        alpha_in, _ = self.POOLS[0]
        paid, bought = buy_alpha(alpha_in, self.TAO, 1.0, self.FEE, 1e9)
        self.assertEqual(paid, 1e9 - math.floor(1e9 * self.FEE))
        self.assertEqual(bought, math.floor(alpha_in * paid / (self.TAO + paid)))
        self.assertIsNone(buy_alpha(alpha_in, self.TAO, 1.0, self.FEE, 0.0))
        self.assertIsNone(buy_alpha(1e5, self.TAO, 1.0, self.FEE, 1e9))  # too little alpha in the pool

    def test_room_is_the_tao_that_lifts_the_price_to_the_ceiling(self):
        for alpha_in, ratio in self.POOLS:
            room = room_under(self.TAO, ratio, self.FEE, 0.01, 0.0102)
            paid, bought = buy_alpha(alpha_in, self.TAO, ratio, self.FEE, room)
            self.assertAlmostEqual(ratio * (self.TAO + paid) / (alpha_in - bought) / 0.0102, 1.0, places=10)


class Projection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.snap = snapshot()
        cls.simulation = Simulation(cls.snap)
        cls.start = cls.simulation.frame()
        cls.frame = cls.simulation.run([BLOCKS])[BLOCKS]
        cls.names = [scenario.name for scenario in cls.simulation.scenarios]

    def row(self, name):
        return self.names.index(name)

    def test_every_subnet_of_the_snapshot_is_reported(self):
        self.assertEqual(sorted(self.simulation.netuids), self.snap.netuids)
        self.assertEqual(self.frame.tao.shape, (3, len(self.snap.netuids)))
        self.assertEqual(self.frame.blocks, BLOCKS)

    def test_nothing_is_negative_or_undefined(self):
        for name in ("tao", "alpha_in", "alpha_out", "protocol_alpha", "staked", "spot", "moving", "stake_index"):
            values = getattr(self.frame, name)
            self.assertTrue(np.isfinite(values).all(), name)
            self.assertTrue((values >= 0).all(), name)

    def test_all_of_the_block_emission_reaches_the_pools(self):
        # Pools grow by what was emitted (injections plus chain buys), less what sellers took out
        # and the swap fees of gamma conversions.
        emitted = emission_for_issuance(self.snap.values["TotalIssuance"]) * BLOCKS
        for s, name in enumerate(self.names):
            grown = (self.frame.tao[s] - self.start.tao[s] + self.frame.sold_tao[s] - self.frame.gamma_tao[s]).sum()
            self.assertLessEqual(grown, emitted, name)
            # Two floors per subnet and block are all that may be lost.
            self.assertGreater(grown, emitted - 2 * len(self.snap.netuids) * BLOCKS, name)

    def test_last_block_shares_add_up_to_the_emission(self):
        self.assertTrue(np.allclose(self.frame.emission.sum(axis=1), 5e8, rtol=1e-9))

    def test_holding_sells_nothing(self):
        hold = self.row("hold")
        self.assertEqual(self.frame.sold_alpha[hold].sum(), 0.0)
        self.assertEqual(self.frame.sold_tao[hold].sum(), 0.0)

    def test_more_selling_leaves_less_tao_in_the_pools(self):
        # Not subnet by subnet: a subnet nobody sells on gains emission share from those that fall.
        hold, miners, everyone = self.row("hold"), self.row("miners_sell"), self.row("all_sell")
        total = self.frame.tao.sum(axis=1)
        self.assertLess(total[miners], total[hold])
        self.assertLess(total[everyone], total[miners])
        self.assertGreater(self.frame.sold_tao[everyone].sum(), self.frame.sold_tao[miners].sum())

    def test_sales_take_tao_out_of_the_pool_at_no_more_than_the_starting_price(self):
        everyone = self.row("all_sell")
        sold = self.frame.sold_alpha[everyone] > 0
        self.assertTrue(sold.any())
        price = self.frame.sold_tao[everyone][sold] / self.frame.sold_alpha[everyone][sold]
        # A seller cannot do better than the highest price the pool reached, which chain buys lift a little.
        ceiling = np.maximum(self.start.spot[everyone][sold], self.frame.spot[self.row("hold")][sold])
        self.assertTrue((price <= ceiling * (1 + 1e-9)).all())

    def test_what_is_paid_is_sold_after_the_blocks_own_work(self):
        # Up to the first epoch nothing is sold. In its block the price average is taken before
        # the sale, as on chain, where an unstake is a transaction and follows `block_step`.
        simulation = Simulation(self.snap, (SCENARIOS["hold"], SCENARIOS["all_sell"]))
        for _ in range(360):
            simulation.advance(1)
            frame = simulation.frame()
            if frame.sold_alpha[1].any():
                break
        sellers = frame.sold_alpha[1] > 0
        self.assertTrue((frame.spot[1][sellers] < frame.spot[0][sellers]).all())
        self.assertTrue(np.array_equal(frame.moving[1], frame.moving[0]))
        simulation.advance(1)
        frame = simulation.frame()
        self.assertTrue((frame.moving[1][sellers] < frame.moving[0][sellers]).all())

    def test_alpha_is_accounted_for(self):
        for s, name in enumerate(self.names):
            off, allowed = unaccounted_alpha(self.snap, self.simulation, self.start, self.frame, s)
            self.assertTrue(np.all(off <= allowed), name)

    def test_stakers_only_gain_alpha(self):
        self.assertTrue((self.frame.stake_index >= 1.0).all())
        self.assertTrue((self.frame.stake_index.max(axis=1) > 1.0).all())

    def test_moving_price_stays_between_its_start_and_the_price(self):
        hold = self.row("hold")
        low = np.minimum(self.start.moving[hold], np.minimum(self.start.spot[hold], 1.0))
        high = np.maximum(self.start.moving[hold], np.minimum(self.frame.spot[hold], 1.0))
        self.assertTrue((self.frame.moving[hold] >= low * (1 - 1e-9)).all())
        self.assertTrue((self.frame.moving[hold] <= high * (1 + 1e-9) + 2**-32).all())

    def test_frames_do_not_depend_on_how_the_run_is_cut(self):
        whole = Simulation(self.snap).run([BLOCKS])[BLOCKS]
        cut = Simulation(self.snap).run([1, 360, BLOCKS])[BLOCKS]
        for name in ("tao", "alpha_in", "alpha_out", "spot", "moving", "stake_index", "sold_tao"):
            self.assertTrue(np.array_equal(getattr(whole, name), getattr(cut, name)), name)

    def test_a_scenario_does_not_depend_on_its_neighbours(self):
        alone = Simulation(self.snap, (SCENARIOS["miners_sell"],)).run([BLOCKS])[BLOCKS]
        row = self.row("miners_sell")
        for name in ("tao", "alpha_in", "spot", "moving", "stake_index"):
            self.assertTrue(np.array_equal(getattr(alone, name)[0], getattr(self.frame, name)[row]), name)

    def test_partial_selling_lies_between_none_and_all(self):
        half = Simulation(self.snap, (Scenario("half", miners_sell=0.5),)).run([BLOCKS])[BLOCKS]
        total = self.frame.tao.sum(axis=1)
        self.assertLess(half.tao.sum(), total[self.row("hold")])
        self.assertGreater(half.tao.sum(), total[self.row("miners_sell")])


class Epochs(unittest.TestCase):
    """Which of the subnets that are due get the block's epoch slots: two a block on this chain."""

    FIRST, SECOND, THIRD = 5, 6, 7  # in the chain's order

    def due_next_block(self, netuids, null=(), slot_missed=()):
        """The recorded block with only `netuids` due in the next block; `null` have Null consensus.

        Those in `slot_missed` are due because their counter of blocks without an epoch is about to
        pass their tempo, the others because a tempo has passed since their last epoch.
        """
        snap = copy.deepcopy(snapshot())
        for i, (netuid, tempo) in enumerate(zip(snap.netuids, snap.column("Tempo"))):
            due, missed = netuid in netuids, netuid in slot_missed
            snap.subnets["LastEpochBlock"][i] = snap.block + 1 - tempo if due and not missed else snap.block
            snap.subnets["BlocksSinceLastStep"][i] = tempo if missed else tempo - 1 if due else 0
            snap.subnets["PendingEpochAt"][i] = 0
            snap.subnets["SubnetEpochConsensus"][i] = int(netuid in null)
        return snap

    def epochs(self, snap, blocks=4):
        """For each of the next blocks, the subnets whose epoch ran in it."""
        simulation = Simulation(snap, (SCENARIOS["hold"],))
        ran = []
        for _ in range(blocks):
            before = simulation.storage()["LastEpochBlock"][0]
            simulation.advance(1)
            after = simulation.storage()["LastEpochBlock"][0]
            ran.append([netuid for netuid, was, now in zip(simulation.netuids, before, after) if was != now])
        return ran

    def test_the_recorded_block_has_seven_subnets_with_null_consensus(self):
        snap = snapshot()
        null = [netuid for netuid, mode in zip(snap.netuids, snap.column("SubnetEpochConsensus")) if mode == 1]
        self.assertEqual(null, [24, 37, 42, 57, 58, 116, 120])
        self.assertEqual(snap.values["MaxEpochsPerBlock"], 2)

    def test_two_subnets_run_per_block_in_chain_order_and_the_rest_wait_a_block(self):
        everyone = (self.FIRST, self.SECOND, self.THIRD)
        self.assertEqual(self.epochs(self.due_next_block(everyone)), [[self.FIRST, self.SECOND], [self.THIRD], [], []])

    def test_a_subnet_with_null_consensus_has_its_block_to_itself(self):
        everyone = (self.FIRST, self.SECOND, self.THIRD)
        snap = self.due_next_block(everyone, null=(self.THIRD,))
        self.assertEqual(self.epochs(snap), [[self.THIRD], [self.FIRST, self.SECOND], [], []])
        # Alone, it changes nothing for anybody.
        snap = self.due_next_block((self.THIRD,), null=(self.THIRD,))
        self.assertEqual(self.epochs(snap), [[self.THIRD], [], [], []])

    def test_of_two_with_null_consensus_the_first_in_chain_order_goes_first(self):
        everyone = (self.FIRST, self.SECOND, self.THIRD)
        snap = self.due_next_block(everyone, null=(self.SECOND, self.THIRD))
        self.assertEqual(self.epochs(snap), [[self.SECOND], [self.THIRD], [self.FIRST], []])

    def test_a_missed_slot_gives_no_block_to_itself_until_the_block_after(self):
        # The chain picks the order before it counts the blocks without an epoch up for this block.
        pair = (self.FIRST, self.THIRD)
        snap = self.due_next_block(pair, null=(self.THIRD,), slot_missed=(self.THIRD,))
        self.assertEqual(self.epochs(snap), [[self.FIRST, self.THIRD], [], [], []])
        snap = self.due_next_block(pair, null=(self.THIRD,))
        self.assertEqual(self.epochs(snap), [[self.THIRD], [self.FIRST], [], []])


class RootSell(unittest.TestCase):
    """While the moving prices sum to one or less, the chain recycles the root dividends."""

    BLOCKS = 360  # the sum passes one again some 390 blocks on, in `hold` first

    @classmethod
    def setUpClass(cls):
        cls.low = copy.deepcopy(snapshot())  # the recorded block with moving prices that sum to 0.99
        cls.low.subnets["SubnetMovingPrice"] = [bits * 907 // 1000 for bits in cls.low.column("SubnetMovingPrice")]

    def hold(self, snap):
        simulation = Simulation(snap, (SCENARIOS["hold"],))
        start, pending = simulation.frame(), simulation.storage()["PendingRootAlphaDivs"][0]
        frame = simulation.run([self.BLOCKS])[self.BLOCKS]
        earned = frame.to_root[0] + simulation.storage()["PendingRootAlphaDivs"][0] - pending
        return simulation, start, frame, earned

    def test_root_stakers_are_paid_what_was_pending_and_earn_nothing_new(self):
        _, _, frame, earned = self.hold(self.low)
        self.assertGreater(frame.to_root.sum(), 1000 * RAO)
        self.assertEqual(np.abs(earned).max(), 0.0)

    def test_what_they_would_have_earned_is_recycled(self):
        _, _, paid, earned = self.hold(snapshot())
        _, _, recycling, _ = self.hold(self.low)
        self.assertGreater(earned.sum(), 5000 * RAO)
        self.assertAlmostEqual((recycling.recycled.sum() - paid.recycled.sum()) / earned.sum(), 1.0, places=3)
        self.assertAlmostEqual(recycling.to_stakers.sum() / paid.to_stakers.sum(), 1.0, places=3)

    def test_recycled_alpha_leaves_the_alpha_outstanding(self):
        simulation, start, frame, _ = self.hold(self.low)
        off, allowed = unaccounted_alpha(self.low, simulation, start, frame, 0)
        self.assertTrue(np.all(off <= allowed))

    def test_each_scenario_starts_paying_when_its_own_prices_pass_one(self):
        blocks = 400
        together = Simulation(self.low)
        flags = set()
        for _ in range(blocks):
            together.advance(1)
            flags.add(tuple(together._root_sell))
        # hold, miners_sell, all_sell: the more is sold, the later the sum passes one.
        self.assertEqual(flags, {(False, False, False), (True, False, False), (True, True, False), (True, True, True)})
        joint = together.frame()
        for s, scenario in enumerate(together.scenarios):
            alone = Simulation(self.low, (scenario,)).run([blocks])[blocks]
            for name in ("tao", "alpha_out", "recycled", "to_root", "stake_index"):
                self.assertTrue(np.array_equal(getattr(alone, name)[0], getattr(joint, name)[s]), (scenario.name, name))


class Gamma(unittest.TestCase):
    """Seven subnets of the recorded block give part of their alpha emission to gamma on 28, 51 or 53."""

    SOURCES, TARGETS = (3, 76, 81, 91, 93, 97, 120), (28, 51, 53)
    BLOCKS = 400  # one epoch of each of them

    @classmethod
    def setUpClass(cls):
        cls.usual = cls.run_with()

    @staticmethod
    def run_with(values=None, **flags):
        """Alpha sold and alpha burned by gamma conversions, by netuid, after changing the snapshot.

        `values` replaces plain values; a keyword replaces a subnet's flag, as in
        `SubnetGammaEnabled={53: False}`.
        """
        snap = snapshot()
        subnets = dict(snap.subnets)
        for name, changes in flags.items():
            subnets[name] = [changes.get(netuid, flag) for netuid, flag in zip(snap.netuids, subnets[name])]
        snap = dataclasses.replace(snap, values={**snap.values, **(values or {})}, subnets=subnets)
        simulation = Simulation(snap, (SCENARIOS["hold"],))
        frame = simulation.run([Gamma.BLOCKS])[Gamma.BLOCKS]
        sold = dict(zip(simulation.netuids, (frame.gamma_sold[0] / RAO).tolist()))
        burned = dict(zip(simulation.netuids, (frame.gamma_burned[0] / RAO).tolist()))
        return sold, burned

    def feed(self, age):
        accepted, latest, _ = snapshot().values["TaoUsdPrice"]
        return {"TaoUsdPrice": [accepted, latest, snapshot().block - age]}

    def test_a_share_is_sold_and_the_tao_buys_and_burns_the_targets_alpha(self):
        sold, burned = self.usual
        self.assertEqual({netuid for netuid, alpha in sold.items() if alpha > 0}, set(self.SOURCES))
        self.assertEqual({netuid for netuid, alpha in burned.items() if alpha > 0}, set(self.TARGETS))
        self.assertAlmostEqual(sold[3], 36.0, delta=0.001)  # a tenth of one alpha per block, for one epoch

    def test_alpha_left_unconverted_is_converted_with_the_next_epoch(self):
        left = snapshot().unconverted_gamma
        self.assertEqual((left[(93, 28)], left[(93, 53)]), (359999820, 359999820))
        # Two shares of a thousandth each: 0.36 alpha an epoch, and as much again from the epoch before.
        self.assertAlmostEqual(self.usual[0][93], 4 * 0.36, delta=0.001)

    def test_a_price_feed_that_is_too_old_stops_every_conversion(self):
        for values in (self.feed(age=301), {"TaoUsdPrice": None}):
            sold, burned = self.run_with(values)
            self.assertEqual((sum(sold.values()), sum(burned.values())), (0.0, 0.0), values)
        self.assertEqual(self.run_with(self.feed(age=300)), self.usual)  # the oldest feed still used

    def test_gamma_switched_off_stops_every_conversion(self):
        sold, burned = self.run_with({"GammaEnabled": False})
        self.assertEqual((sum(sold.values()), sum(burned.values())), (0.0, 0.0))

    def test_a_share_converts_only_while_its_target_mints_gamma(self):
        sold, burned = self.run_with(SubnetGammaEnabled={53: False})
        self.assertEqual(burned[53], 0.0)
        self.assertEqual(burned[28], self.usual[1][28])
        # Subnet 76 gives 3% to 28 and 5% to 53; the 5% stays allotted to its share.
        self.assertAlmostEqual(sold[76] / self.usual[0][76], 3 / 8, places=6)
        self.assertEqual(sold[93], self.usual[0][93] / 2)
        self.assertEqual(sold[3], self.usual[0][3])

    def price(self, netuid):
        return snapshot().column("SubnetFastMovingPrice")[snapshot().netuids.index(netuid)]

    def test_a_price_far_under_its_fast_moving_price_makes_the_share_wait(self):
        # Subnet 93 is 2.2% under at the recorded block and, with no trades, 1.8% under at its epoch.
        sold, _ = self.run_with(SubnetFastMovingPrice={93: self.price(93) * 101 // 100})
        self.assertEqual(sold[93], 0.0)
        self.assertEqual(sold[3], self.usual[0][3])

    def test_a_target_far_over_its_fast_moving_price_makes_the_shares_wait(self):
        sold, burned = self.run_with(SubnetFastMovingPrice={51: self.price(51) * 9 // 10})
        self.assertEqual(burned[51], 0.0)
        self.assertEqual([sold[netuid] for netuid in (3, 81, 91, 97, 120)], [0.0] * 5)
        self.assertEqual(sold[76], self.usual[0][76])

    def test_less_than_a_tenth_of_a_gamma_is_not_minted(self):
        # At five dollars a TAO only subnet 93's shares are worth less.
        sold, _ = self.run_with({"TaoUsdPrice": [5 * 10**9, 5 * 10**9, snapshot().block]})
        self.assertEqual(sold[93], 0.0)
        del sold[93]
        self.assertEqual(sold, {netuid: alpha for netuid, alpha in self.usual[0].items() if netuid != 93})

    def test_the_accepted_dollar_price_rises_to_the_feed_step_by_step(self):
        accepted, feed, fed_at = snapshot().values["TaoUsdPrice"]
        self.assertEqual((accepted, feed, snapshot().block - fed_at), (172498527208, 172800520788, 16))
        simulation = Simulation(snapshot(), (SCENARIOS["hold"],))
        simulation.advance(1)
        self.assertEqual(simulation._tao_usd_price(), accepted + 17 * 11384903)  # 0.0066% of itself a block
        simulation.advance(100)
        self.assertEqual(simulation._tao_usd_price(), feed)

    def test_slow_prices_are_where_stepping_them_every_block_would_put_them(self):
        # Subnet 3 sells and converts at its epoch; 51 is bought into by five subnets and sells at its own.
        self.step_slow_prices(snapshot())

    def test_a_gamma_price_under_half_the_pool_price_rises_by_its_own_weight_only(self):
        # A thousandth of the pool price stays far under it; a third gets to half of it on the way.
        low = copy.deepcopy(snapshot())
        for netuid, part in ((51, 1000), (3, 3)):
            i = low.netuids.index(netuid)
            low.subnets["SubnetGammaPrice"][i] = low.column("SubnetGammaPrice")[i] // part
        stepped = self.step_slow_prices(low)
        spot = Simulation(low).frame().spot[0]
        gamma = {netuid: stepped[netuid][1] / spot[low.netuids.index(netuid)] for netuid in (51, 3)}
        self.assertAlmostEqual(gamma[51] * 1000, (1 + FAST_WEIGHT) ** (self.BLOCKS - 1), places=2)
        self.assertGreater(gamma[3], 0.5)

    def step_slow_prices(self, snap):
        """Run a block short of `BLOCKS` with everybody selling, stepping the prices of three subnets like the chain."""
        simulation = Simulation(snap, (SCENARIOS["all_sell"],))
        slots = {netuid: simulation._slot[simulation.netuids.index(netuid)] for netuid in (3, 51, 93)}
        start = {name: snap.column(name) for name in ("SubnetFastMovingPrice", "SubnetGammaPrice")}
        stepped = {netuid: [start[name][snap.netuids.index(netuid)] / 2**64 for name in start] for netuid in slots}
        # The chain steps them at the price its own work leaves: the one before anything is sold in the block.
        noted = {}
        sell = simulation._sell_what_was_paid

        def sell_after_noting_the_prices():
            noted["spot"] = simulation.spot[0].copy()
            sell()

        simulation._sell_what_was_paid = sell_after_noting_the_prices
        for _ in range(self.BLOCKS - 1):
            simulation.advance(1)
            spot = noted.pop("spot", simulation.spot[0])
            for netuid, (fast, gamma) in stepped.items():
                price = float(spot[slots[netuid]])
                fast += (price - fast) * FAST_WEIGHT  # `update_fast_moving_price`
                gamma = min(gamma + min(price - gamma, gamma) * FAST_WEIGHT, price)  # `update_gamma_price`
                stepped[netuid] = [fast, gamma]
        simulation.advance(1)
        for netuid, (fast, gamma) in stepped.items():
            slow = simulation._slow_prices(0, slots[netuid])
            self.assertAlmostEqual(slow.fast / fast, 1.0, delta=1e-6, msg=f"sn{netuid}")
            self.assertAlmostEqual(slow.gamma / gamma, 1.0, delta=1e-6, msg=f"sn{netuid}")
        return stepped

    def test_both_subtokens_have_to_be_enabled(self):
        sold, burned = self.run_with(SubtokenEnabled={51: False})
        self.assertEqual([sold[netuid] for netuid in (3, 81, 91, 97, 120)], [0.0] * 5)
        self.assertEqual((sold[76], burned[51]), (self.usual[0][76], 0.0))
        sold, _ = self.run_with(SubtokenEnabled={3: False})
        self.assertEqual((sold[3], sold[97]), (0.0, self.usual[0][97]))


class Shares(unittest.TestCase):
    def gate(self, exponent, over_bar):
        """What the gate leaves of a share that is `over_bar` times the bar, as a part of the share."""
        snap = copy.deepcopy(snapshot())
        snap.values["EmissionGateExponent"] = int(exponent * 2**64)
        simulation = Simulation(snap, (SCENARIOS["hold"],))
        share = np.ones_like(simulation.spot)
        bar = share / over_bar
        column = int(np.flatnonzero(simulation._enabled[0])[0])
        with np.errstate(divide="ignore"):
            return float(simulation._gate(share, bar, simulation._ln_trim(share, bar))[0, column])

    def test_the_gate_halves_a_share_at_the_bar_and_spares_one_well_over_it(self):
        self.assertEqual(self.gate(3, 1.0), 0.5)
        self.assertAlmostEqual(self.gate(3, 10.0), 1 / 1.001, places=9)
        self.assertAlmostEqual(self.gate(3, 0.1), 1 / 1001, places=9)
        self.assertEqual(self.gate(3, 1e-4), 1 / (1 + I32F32_MAX))  # the power saturates

    def test_the_gates_power_is_taken_with_the_chains_logarithm(self):
        # What the runtime's fixed-point exp(3 ln(bar / share)) leaves of a share at a half, a third
        # and a tenth of the bar. Its logarithm is 1.3e-8 too large, so these are not 1/9, 1/28, 1/1001.
        for over_bar, chain in ((1 / 2, 0.1111111084407449), (1 / 3, 0.03571428422345691), (1 / 10, 0.0009990009074654273)):
            self.assertAlmostEqual(self.gate(3, over_bar) / chain, 1.0, delta=1e-9)
            self.assertGreater(abs(1 / (1 + over_bar**-3) / chain - 1.0), 2e-8)

    def test_a_share_far_over_the_bar_is_shut_out_where_the_chains_power_fails(self):
        # The chain takes the power as exp(h ln(bar / share)), which fails in I32F32 from e**20.9 on.
        limit = EXP_LIMIT ** (1 / 3)  # 1,057 times the bar at the exponent of 3
        self.assertAlmostEqual(self.gate(3, limit * 0.999), 1.0, places=8)
        self.assertEqual(self.gate(3, limit * 1.001), 1 / (1 + I32F32_MAX))
        self.assertEqual(self.gate(8, 14.0), 1 / (1 + I32F32_MAX))  # 13.6 times the bar at an exponent of 8
        self.assertAlmostEqual(self.gate(8, 13.0), 1.0, places=8)
        # Further over, the chain's logarithm fails first and the gate is open again.
        self.assertEqual(self.gate(3, 2**32 / 3 * 1.001), 1.0)
        self.assertEqual(self.gate(3, 2**32 / 3 * 0.999), 1 / (1 + I32F32_MAX))

    def test_an_exponent_of_eight_would_shut_out_the_largest_subnet(self):
        snap = copy.deepcopy(snapshot())
        snap.values["EmissionGateExponent"] = 8 * 2**64
        simulation = Simulation(snap, (SCENARIOS["hold"],))
        share, gated = simulation.shares()
        largest = int(share[0].argmax())
        self.assertEqual(simulation.netuids[largest], 51)
        self.assertGreater(share[0, largest] / simulation.gate_bar[0], 13.6)
        self.assertLess(gated[0, largest], 1e-9)
        self.assertAlmostEqual(gated[0].sum(), 1.0, places=12)

    def test_shares_before_and_after_the_gate(self):
        simulation = Simulation(snapshot())
        share, gated = simulation.shares()
        self.assertAlmostEqual(share[0].sum(), 1.0, places=12)
        self.assertAlmostEqual(gated[0].sum(), 1.0, places=12)
        # The gate moves emission from the small shares to the large ones.
        order = np.argsort(share[0])
        self.assertLess(gated[0][order[:60]].sum(), share[0][order[:60]].sum())
        self.assertGreater(gated[0][order[-10:]].sum(), share[0][order[-10:]].sum())


if __name__ == "__main__":
    unittest.main()
