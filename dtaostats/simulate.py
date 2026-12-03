"""Block-by-block projection of the chain's emission logic, with no trading.

This mirrors `block_step` of pallet-subtensor (runtime spec 498) at the
subnet-aggregate level: emission shares, the emission gate, liquidity
injection, chain buys, the alpha split, epoch drains and the moving price.
Each method names the runtime function it follows, so a runtime upgrade can
be checked against it function by function.

State is held in float64 arrays of shape (scenarios, subnets), in rao. The
chain works in fixed point; where its truncation is large enough to matter
(prices, root proportion and moving prices keep 32 fractional bits) the
truncation is reproduced. `python -m dtaostats verify` measures the result
against the chain itself.

A four-week projection is 201,600 blocks, so the block loop is written for
speed. Its cost is the number of array operations, not their size, hence:
only subnets that have started and have a pool are simulated (the others
cannot change, and leaving them out keeps every division safe); arrays are
updated in place; and amounts that grow by a constant each block share one
array. Epochs touch one subnet at a time, so what only they change is kept
as plain numbers (`Account`).

What is deliberately not simulated is listed in docs/model.md.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass

import numpy as np

from .snapshot import Snapshot
from .storage import DEFAULT_VALIDATOR_WEIGHT, PERQUINTILL, U64_MAX

TWO32 = float(2**32)
TWO64 = float(2**64)
I32F32_MAX = float(2**31)  # the gate is computed in I32F32 and saturates here
EXP_LIMIT = math.exp(20.8885)  # the chain's `exp` fails in I32F32 for a result beyond this or under its inverse
LN_LIMIT = 3.0 / TWO32  # and its `ln` for a number under this
# That `ln` is log2 divided by log2(e) kept to 23 bits, which makes every logarithm larger by 1.3e-8 of itself.
LN_EXCESS = (1.0 / math.log(2.0)) / (math.floor(2.0**23 / math.log(2.0)) / 2.0**23) - 1.0
TAO_SUPPLY = 21e15  # rao; alpha has the same cap per subnet
BASE_EMISSION = 1e9  # rao per block before any halving
GATE_BAR_INTERVAL = 360  # Pallet::EMISSION_BAR_UPDATE_INTERVAL
MIN_RESERVE = 1e6  # SwapMinimumReserve
MAX_SWAP_INPUT_MULTIPLE = 1000.0  # MAX_SWAP_INPUT_RESERVE_MULTIPLIER
MIN_WEIGHT, MAX_WEIGHT = 0.01, 0.99  # balancer weight bounds
DEEP_POOL = 1e9  # reserves above this cannot hit a swap limit within one gate interval
WEIGHT_CHUNK = 360  # blocks of moving-price weights prepared at a time
FAST_WEIGHT = math.log(2.0) / 600.0  # per block: BASKET_FAST_EMA_HALF_LIFE_BLOCKS
GAMMA_SLIPPAGE = 0.02  # GAMMA_EMISSION_MAX_SLIPPAGE_BPS: how far a gamma conversion may move a price
MIN_GAMMA = 1e8  # MIN_GAMMA_AMOUNT: a conversion that would mint less is not made
PRICE_UNIT = 1e9  # price limits are whole rao per alpha, and gamma has nine decimals
TAO_USD_PRICE_MAX_AGE = 300  # blocks a TAO/USD feed stays usable for minting gamma
TAO_USD_PRICE_MAX_STEP = 66e-6  # the accepted TAO/USD price rises to the feed by this part of itself per block

# Rows of `Simulation._book`. The first six grow by a constant every block.
ALPHA_OUT, BURNED, RECYCLED, GAMMA, OWNER, SERVER, VALIDATOR, ROOT = range(8)


@dataclass(frozen=True)
class Scenario:
    """What recipients do with the alpha they are paid at each epoch.

    Each value is the fraction sold into the pool on receipt. The chain
    itself never sells for them, so `hold` is the pure chain projection and
    the others are what-if overlays.
    """

    name: str
    miners_sell: float = 0.0
    owner_sell: float = 0.0
    root_sell: float = 0.0


SCENARIOS = {
    "hold": Scenario("hold"),
    "miners_sell": Scenario("miners_sell", miners_sell=1.0),
    "all_sell": Scenario("all_sell", miners_sell=1.0, owner_sell=1.0, root_sell=1.0),
}


def emission_for_issuance(issuance: float) -> float:
    """`get_block_emission_for_issuance`: halves at each midpoint of the remaining supply."""
    if issuance >= TAO_SUPPLY:
        return 0.0
    halvings = math.floor(math.log2(1.0 / (1.0 - issuance / TAO_SUPPLY)))
    return math.floor(BASE_EMISSION / 2.0**halvings)


def next_epoch_block(block: int, tempo: int, last: int, since: int, pending_at: int) -> float:
    """`should_run_epoch`: the first block after `block` at which a subnet's epoch is due.

    That is the earliest of the regular slot, an owner-triggered slot and
    the safety net for a missed slot.
    """
    if tempo <= 0:
        return math.inf
    due = min(last + tempo, block + tempo + 1 - since)
    if pending_at > 0:
        due = min(due, pending_at)
    return float(max(due, block + 1))


def fixed_fraction(parts: int) -> float:
    """A u64 share of u64::MAX as the chain's U96F32 value (32 fractional bits)."""
    return ((parts << 32) // U64_MAX) / TWO32


def gamma_minting(snap: Snapshot) -> bool:
    """Whether gamma can be minted at all: it is enabled and the TAO/USD feed is fresh.

    `ensure_gamma_mintable` and `mint_tao_usd_price`. The feed comes from an
    oracle, which a projection cannot foresee: it is taken to go on as found.
    """
    feed = snap.values["TaoUsdPrice"]  # accepted price, latest feed, block of that feed
    return bool(snap.values["GammaEnabled"]) and feed is not None and snap.block - feed[2] <= TAO_USD_PRICE_MAX_AGE


def tao_for_alpha(alpha_in: float, tao: float, ratio: float, alpha: float) -> float:
    """TAO a pool pays for `alpha`: `tao * (1 - (alpha_in / (alpha_in + alpha)) ** (w_base / w_quote))`."""
    return math.floor(tao * -math.expm1(-ratio * math.log1p(alpha / alpha_in)))


def alpha_for_tao(alpha_in: float, tao: float, ratio: float, paid: float) -> float:
    """Alpha a pool pays for `paid` TAO: `alpha_in * (1 - (tao / (tao + paid)) ** (w_quote / w_base))`."""
    return math.floor(alpha_in * -math.expm1(-math.log1p(paid / tao) / ratio))


def sell_alpha(
    alpha_in: float, tao: float, ratio: float, fee_rate: float, alpha: float, floor: float = 0.0
) -> tuple[float, float, float] | None:
    """`swap_alpha_for_tao`, then `settle_alpha_fee_to_author`, on one pool.

    The fee is taken in alpha and sold too, free of fee, for the block
    author. With a `floor`, no more is sold than leaves the price at it.
    Returns the alpha taken, the TAO for the seller and the TAO for the
    author, or None where the chain refuses.
    """
    fee = math.floor(alpha * fee_rate)
    paid = alpha - fee
    price = ratio * tao / alpha_in
    if tao < MIN_RESERVE or paid <= 0 or paid > alpha_in * MAX_SWAP_INPUT_MULTIPLE or price <= floor:
        return None
    out = tao_for_alpha(alpha_in, tao, ratio, paid)
    if ratio * (tao - out) / (alpha_in + paid) < floor:
        # `calculate_base_delta_in`: alpha_in * ((price / floor) ** w_quote - 1), and the fee on top.
        paid = math.floor(alpha_in * ((price / floor) ** (1.0 / (1.0 + ratio)) - 1.0))
        fee = math.floor(paid * fee_rate / (1.0 - fee_rate))
        out = tao_for_alpha(alpha_in, tao, ratio, paid)
    if out <= 0:
        return None
    to_author = tao_for_alpha(alpha_in + paid, tao - out, ratio, fee) if fee else 0.0
    if fee and to_author <= 0:
        return None  # a swap that pays nothing is refused, and the sale with it
    return paid + fee, out, to_author


def buy_alpha(alpha_in: float, tao: float, ratio: float, fee_rate: float, tao_in: float) -> tuple[float, float] | None:
    """`swap_tao_for_alpha` with its fee, which goes to the block author in TAO.

    Returns the TAO that enters the pool and the alpha it pays, or None where the chain refuses.
    """
    paid = tao_in - math.floor(tao_in * fee_rate)
    if alpha_in < MIN_RESERVE or paid <= 0 or paid > tao * MAX_SWAP_INPUT_MULTIPLE:
        return None
    out = alpha_for_tao(alpha_in, tao, ratio, paid)
    return (paid, out) if out > 0 else None


def room_under(tao: float, ratio: float, fee_rate: float, price: float, ceiling: float) -> float:
    """`get_max_amount_add`: the TAO, fee included, that lifts a pool's price to `ceiling`."""
    # `calculate_quote_delta_in`: tao * ((ceiling / price) ** w_base - 1)
    paid = math.floor(tao * ((ceiling / price) ** (ratio / (1.0 + ratio)) - 1.0))
    return paid + math.floor(paid * fee_rate / (1.0 - fee_rate))


@dataclass(slots=True)
class Account:
    """What one subnet's participants hold and were paid in one scenario, in rao."""

    staked: float
    index: float = 1.0  # growth of one staked alpha from validator dividends
    to_owner: float = 0.0
    to_miners: float = 0.0
    to_stakers: float = 0.0
    to_root: float = 0.0
    burned: float = 0.0  # withheld miner emission and gamma buy-backs
    recycled: float = 0.0  # withheld miner emission, where the subnet recycles
    sold_alpha: float = 0.0
    sold_tao: float = 0.0  # TAO sales took out of the pool, the block author's part included
    gamma_sold: float = 0.0
    gamma_burned: float = 0.0
    gamma_tao: float = 0.0  # net TAO gamma conversions moved into this pool
    traded: float = 0.0  # what sales and gamma conversions add to the chain's `SubnetVolume`


@dataclass(slots=True)
class GammaShare:
    """A part of a subnet's alpha emission that is converted into gamma on another subnet."""

    netuid: int  # the other subnet
    weight: int  # in parts of u64::MAX
    target: int | None  # the other subnet's column; None while the chain would not convert
    unconverted: list[float]  # alpha allotted and not yet converted, per scenario


@dataclass(slots=True)
class SlowPrices:
    """A subnet's fast moving price and gamma price in one scenario.

    The chain moves both a little towards the pool price in every block
    (`update_fast_moving_price`, `update_gamma_price`). Only gamma
    conversions read them, so the model brings them up to date when one is
    due, taking the pool price to have moved evenly since the last time.
    """

    fast: float
    gamma: float  # the most a subnet's alpha is valued at when it mints gamma
    spot: float  # the pool price they have followed so far
    block: int  # the block they are the chain's stored values of


def _averaged(average: float, price: float, move: float, blocks: int) -> float:
    """An average of weight `FAST_WEIGHT` per block, after `blocks` blocks of a price that rises by `move` in each.

    Such an average keeps (1 - weight) of its distance to the price each
    block, and each block's move adds to that distance.
    """
    keep = (1.0 - FAST_WEIGHT) ** blocks
    lag = move * (1.0 - FAST_WEIGHT) * (1.0 - keep) / FAST_WEIGHT
    return price + move * blocks + keep * (average - price) - lag


@dataclass
class Frame:
    """The simulated state after `blocks` blocks.

    Arrays are (scenario, subnet) in the order of `Simulation.netuids`, in
    rao; the amounts from `chain_buy_tao` on are cumulative since the snapshot.
    """

    blocks: int
    tao: np.ndarray
    alpha_in: np.ndarray
    alpha_out: np.ndarray
    protocol_alpha: np.ndarray
    staked: np.ndarray
    spot: np.ndarray
    moving: np.ndarray
    quote_weight: np.ndarray
    stake_index: np.ndarray  # growth of one staked alpha from validator dividends
    emission: np.ndarray  # TAO emitted to each subnet in the last block
    gate_bar: np.ndarray  # per scenario
    chain_buy_tao: np.ndarray  # TAO spent by the chain buying alpha
    to_stakers: np.ndarray  # alpha dividends to alpha stakers
    to_root: np.ndarray  # alpha dividends to root stakers
    to_miners: np.ndarray
    to_owner: np.ndarray
    burned: np.ndarray  # alpha burned (stays in alpha_out)
    recycled: np.ndarray  # alpha recycled (leaves alpha_out)
    sold_alpha: np.ndarray  # alpha sold by scenario recipients
    sold_tao: np.ndarray  # TAO those sales took out of the pool
    gamma_sold: np.ndarray  # alpha sold by gamma conversions
    gamma_burned: np.ndarray  # alpha bought and burned as a gamma target
    gamma_tao: np.ndarray  # net TAO gamma conversions moved into the pool
    volume: np.ndarray  # what all these swaps add to the chain's `SubnetVolume`


class Simulation:
    """The chain's per-block emission logic applied to a snapshot."""

    def __init__(self, snap: Snapshot, scenarios: tuple[Scenario, ...] = tuple(SCENARIOS.values())):
        self.scenarios = tuple(scenarios)
        # Subnets in the order the chain iterates them (Identity-hashed u16 keys).
        order = sorted(range(len(snap.netuids)), key=lambda i: snap.netuids[i].to_bytes(2, "little"))
        self.netuids = [snap.netuids[i] for i in order]
        self.start_block = self.block = snap.block
        rows = len(self.scenarios)

        def everywhere(name, default=0.0):
            values = snap.column(name)
            return np.array([default if values[i] is None else values[i] for i in order], dtype=float)

        self._read = everywhere

        # Only subnets that have started and have a pool can change; the rest stay as read.
        started = np.array([snap.column("FirstEmissionBlockNumber")[i] is not None for i in order], dtype=bool)
        pooled = (
            (everywhere("SubnetMechanism") == 1) & (everywhere("SubnetAlphaIn") > 0) & (everywhere("SubnetTAO") > 0)
        )
        self._simulated = np.flatnonzero(started & pooled)
        self._slot = {int(i): k for k, i in enumerate(self._simulated)}
        shape = (rows, len(self._simulated))
        quote_weight = everywhere("SwapBalancer") / PERQUINTILL
        self._unchanged = {
            "tao": everywhere("SubnetTAO"),
            "alpha_in": everywhere("SubnetAlphaIn"),
            "alpha_out": everywhere("SubnetAlphaOut"),
            "protocol_alpha": everywhere("SubnetProtocolAlpha"),
            "staked": everywhere("TotalAlphaStaked"),
            "moving": everywhere("SubnetMovingPrice") / TWO32,
            "quote_weight": quote_weight,
            "stake_index": np.ones(len(order)),
        }
        with np.errstate(divide="ignore", invalid="ignore"):
            price = (1.0 - quote_weight) / quote_weight * self._unchanged["tao"] / self._unchanged["alpha_in"]
        self._unchanged["spot"] = np.where(pooled, price, 0.0)

        def column(name, default=0.0):
            return everywhere(name, default)[self._simulated]

        def state(name):
            return np.tile(column(name), (rows, 1))

        # Pools and supply.
        self.tao = state("SubnetTAO")
        self.alpha_in = state("SubnetAlphaIn")
        self.protocol_alpha = state("SubnetProtocolAlpha")
        self._accounts = [[Account(staked) for staked in column("TotalAlphaStaked").tolist()] for _ in range(rows)]
        self.tao_reservoir = state("BalancerTaoReservoir")
        self.alpha_reservoir = state("BalancerAlphaReservoir")
        weight = state("SwapBalancer") / PERQUINTILL
        self.ratio = (1.0 - weight) / weight  # base weight over quote weight
        self.spot = self.ratio * self.tao / self.alpha_in
        self.moving_bits = state("SubnetMovingPrice")  # I96F32 bit pattern
        self.emission = np.zeros(shape)
        self.chain_buy_tao = np.zeros(shape)
        # What the last coinbase put into each pool: TAO, alpha, and TAO spent buying alpha.
        self._inflow = (state("SubnetTaoInEmission"), state("SubnetAlphaInEmission"), state("SubnetExcessTao"))

        # Alpha supply, its destroyed part and the pending emissions share one
        # array, so a single addition per block advances all the constant ones.
        self._book = np.zeros((8, *shape))
        self._advancing = self._book[: SERVER + 1]
        self._rate = np.zeros((SERVER + 1, *shape))
        self.alpha_out, self.burned, self.recycled = self._book[: RECYCLED + 1]
        self.pending_gamma, self.pending_owner, self.pending_server = self._book[GAMMA : SERVER + 1]
        self.pending_validator, self.pending_root = self._book[VALIDATOR:]
        self.alpha_out[:] = column("SubnetAlphaOut")
        self.pending_gamma[:] = column("PendingGammaEmission")
        self.pending_owner[:] = column("PendingOwnerCut")
        self.pending_server[:] = column("PendingServerEmission")
        self.pending_validator[:] = column("PendingValidatorEmission")
        self.pending_root[:] = column("PendingRootAlphaDivs")

        # `get_subnets_to_emit_to`, then the emission-enabled subset of it.
        emit = ((column("SubtokenEnabled") > 0) & (column("NetworkRegistrationAllowed") > 0)).astype(float)
        self._emit = emit
        self._ones = np.ones(shape[1])
        self._enabled = np.tile(emit * (column("SubnetEmissionEnabled") > 0), (rows, 1))
        self._first_emission = column("FirstEmissionBlockNumber")
        self._halving_blocks = column("EMAPriceHalvingBlocks")
        self._fee_rate = (column("FeeRate") / 65535.0).tolist()

        # Emission split.
        self._miner_burned = np.minimum(column("MinerBurned") / TWO32, 1.0).tolist()
        keep = emit * (1.0 - np.array(self._miner_burned))
        # `get_shares` falls back to the plain price shares if every miner emission is withheld.
        self._emit_keep = np.tile(keep if (keep * self.moving_bits[0]).any() else emit, (rows, 1))
        self._recycle_withheld = (column("RecycleOrBurn") == 1).tolist()
        weights = [snap.column("SubnetEmissionWeights")[order[i]] for i in self._simulated]
        self._weights = [np.array([fixed_fraction(w[k]) for w in weights]) for k in range(5)]
        gamma = [snap.column("SubnetGammaEmission")[order[i]] for i in self._simulated]
        self._gamma_weight = np.array([fixed_fraction(sum(share for _, share in g)) for g in gamma])
        simulated_netuids = [self.netuids[i] for i in self._simulated]
        slot_of = {netuid: k for k, netuid in enumerate(simulated_netuids)}
        # `mint_gamma_emission_share` converts while gamma is enabled, the TAO/USD feed is fresh,
        # both subtokens are enabled and gamma can be minted on the target. All as found now.
        subtoken = column("SubtokenEnabled") > 0
        mintable = subtoken & (column("SubnetGammaEnabled") > 0) & gamma_minting(snap)
        self._gamma_shares = {
            k: [
                GammaShare(
                    netuid=target,
                    weight=weight,
                    target=slot_of[target] if subtoken[k] and target in slot_of and mintable[slot_of[target]] else None,
                    unconverted=[float(snap.unconverted_gamma.get((netuid, target), 0))] * rows,
                )
                for target, weight in g
            ]
            for (k, g), netuid in zip(enumerate(gamma), simulated_netuids)
            if g
        }
        self._usd_feed = snap.values["TaoUsdPrice"]
        fast, gamma_price = column("SubnetFastMovingPrice") / TWO64, column("SubnetGammaPrice") / TWO64
        converting = {
            subnet
            for k, shares in self._gamma_shares.items()
            for share in shares
            if share.target is not None
            for subnet in (k, share.target)
        }
        # Either price starts at the pool price where the chain has not stored one yet.
        self._slow = {
            k: [
                SlowPrices(float(fast[k] or spot), float(gamma_price[k] or spot), spot, snap.block)
                for spot in self.spot[:, k].tolist()
            ]
            for k in converting
        }

        # Global parameters.
        values = snap.values
        self._weighted_root = float(snap.root_tao) * fixed_fraction(values["TaoWeight"])
        self._weighted_root_bits = self._weighted_root * TWO32
        self._default_validator = fixed_fraction(DEFAULT_VALIDATOR_WEIGHT)
        self._moving_alpha = values["SubnetMovingAlpha"] / TWO32
        self.gate_exponent = values["EmissionGateExponent"] / TWO64
        self._gate_fails_under = EXP_LIMIT ** (-1.0 / self.gate_exponent) if self.gate_exponent else 0.0
        self._trim = None  # the gate's `_ln_trim` for the block loop, renewed with the bar
        self.gate_rank = values["EmissionBarRank"]
        self.gate_quantile = values["EmissionBarQuantile"] / TWO64
        self.gate_bar = np.full(rows, values["EmissionGateBar"] / TWO64)
        self._bar_unset = values["EmissionGateBar"] <= 0
        self.max_epochs = max(int(values["MaxEpochsPerBlock"]), 1)
        self.issuance = float(values["TotalIssuance"])

        # Every subnet's epoch takes one of the block's slots, simulated or not.
        self._tempo = everywhere("Tempo").tolist()
        self._last_epoch = everywhere("LastEpochBlock").tolist()
        timing = [
            tuple(int(value) for value in row)
            for row in zip(
                self._tempo, self._last_epoch, everywhere("BlocksSinceLastStep"), everywhere("PendingEpochAt")
            )
        ]
        self._schedule = [
            (next_epoch_block(self.block, tempo, last, since, pending_at), i)
            for i, (tempo, last, since, pending_at) in enumerate(timing)
            if tempo > 0
        ]
        heapq.heapify(self._schedule)
        self._next_epoch = self._schedule[0][0] if self._schedule else math.inf
        # A due subnet with Null consensus has its block to itself. The chain decides that before the
        # block counts `BlocksSinceLastStep` up, so there a slot missed long ago is seen a block later.
        null = everywhere("SubnetEpochConsensus") == 1
        self._alone_from = {
            i: next_epoch_block(self.block, tempo, last, since - 1, pending_at)
            for i, (tempo, last, since, pending_at) in enumerate(timing)
            if tempo > 0 and null[i]
        }

        # Derived state, kept current by the block loop.
        self._root_bits = np.floor(  # root proportion as U96F32 bits
            self._weighted_root_bits / (self._weighted_root + self.alpha_in + self.alpha_out + self.alpha_reservoir)
        )
        self._root_sell = [True] * rows
        self._sales: list[tuple[int, int, float]] = []  # (scenario, subnet, alpha) to sell in this block
        self._refresh_tao_emission()
        self._refresh_alpha_emission()
        self._prepare_weights()
        self._check_state()

    # ------------------------------------------------------------------ running

    def run(self, horizons: list[int]) -> dict[int, Frame]:
        """Advance to the largest horizon, capturing a frame at each one."""
        frames = {}
        for horizon in sorted(set(horizons)):
            self.advance(horizon - (self.block - self.start_block))
            frames[horizon] = self.frame()
        return frames

    def advance(self, blocks: int) -> None:
        """Simulate `blocks` more blocks."""
        # A subnet outside the emission set has a zero share, and dividing by it is intended.
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            for _ in range(blocks):
                self._step()

    def frame(self) -> Frame:
        """The current state, for every subnet of the snapshot."""
        rows, simulated = len(self.scenarios), self._simulated

        def full(values, unchanged=0.0):
            out = np.empty((rows, len(self.netuids)))
            out[:] = unchanged
            out[:, simulated] = values
            return out

        def account(name):
            return full([[getattr(account, name) for account in row] for row in self._accounts])

        return Frame(
            blocks=self.block - self.start_block,
            tao=full(self.tao, self._unchanged["tao"]),
            alpha_in=full(self.alpha_in, self._unchanged["alpha_in"]),
            alpha_out=full(self.alpha_out, self._unchanged["alpha_out"]),
            protocol_alpha=full(self.protocol_alpha, self._unchanged["protocol_alpha"]),
            staked=full(account("staked")[:, simulated], self._unchanged["staked"]),
            spot=full(self.spot, self._unchanged["spot"]),
            moving=full(self.moving_bits / TWO32, self._unchanged["moving"]),
            quote_weight=full(1.0 / (1.0 + self.ratio), self._unchanged["quote_weight"]),
            stake_index=full(account("index")[:, simulated], 1.0),
            emission=full(self.emission),
            gate_bar=self.gate_bar.copy(),
            chain_buy_tao=full(self.chain_buy_tao),
            to_stakers=account("to_stakers"),
            to_root=account("to_root"),
            to_miners=account("to_miners"),
            to_owner=account("to_owner"),
            burned=full(self.burned) + account("burned"),
            recycled=full(self.recycled) + account("recycled"),
            sold_alpha=account("sold_alpha"),
            sold_tao=account("sold_tao"),
            gamma_sold=account("gamma_sold"),
            gamma_burned=account("gamma_burned"),
            gamma_tao=account("gamma_tao"),
            volume=full(self.chain_buy_tao) + account("traded"),
        )

    def storage(self) -> dict[str, np.ndarray]:
        """The model's value of the storage items it tracks, by storage name and in chain units.

        Arrays are (scenario, subnet) like a frame, so a later snapshot can
        be compared with them item by item (`verify` does). Subnets that
        are not simulated keep the values they were read with.
        """
        rows = len(self.scenarios)
        tao_in, alpha_in, excess = self._inflow
        simulated = {
            "SubnetTAO": self.tao,
            "SubnetAlphaIn": self.alpha_in,
            "SubnetAlphaOut": self.alpha_out,
            "SubnetProtocolAlpha": self.protocol_alpha,
            "TotalAlphaStaked": [[account.staked for account in row] for row in self._accounts],
            "SwapBalancer": PERQUINTILL / (1.0 + self.ratio),
            "SubnetMovingPrice": self.moving_bits,
            "PendingOwnerCut": self.pending_owner,
            "PendingServerEmission": self.pending_server,
            "PendingValidatorEmission": self.pending_validator,
            "PendingRootAlphaDivs": self.pending_root,
            "PendingGammaEmission": self.pending_gamma,
            "SubnetTaoInEmission": tao_in,
            "SubnetAlphaInEmission": alpha_in,
            "SubnetAlphaOutEmission": self._alpha_emission_32 * TWO32,
            "SubnetExcessTao": excess,
        }
        out = {"LastEpochBlock": np.tile(np.array(self._last_epoch), (rows, 1))}
        for name, values in simulated.items():
            out[name] = np.tile(self._read(name), (rows, 1))
            out[name][:, self._simulated] = values
        return out

    def unconverted_gamma(self) -> dict[tuple[int, int], list[float]]:
        """`UnconvertedGammaEmission` by (subnet, target): alpha allotted to a gamma share, per scenario."""
        return {
            (self.netuids[self._simulated[k]], share.netuid): list(share.unconverted)
            for k, shares in self._gamma_shares.items()
            for share in shares
        }

    def shares(self) -> tuple[np.ndarray, np.ndarray]:
        """Each subnet's share of the next block's TAO emission, before and after the gate."""
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            weighted = self.moving_bits * self._emit_keep
            total = weighted.dot(self._ones)[:, None]
            share = np.divide(weighted, total, out=np.zeros_like(weighted), where=total > 0)
            periodic = (self.block + 1) % GATE_BAR_INTERVAL == 0
            bar = self._gate_bar(share, periodic) if periodic or self._bar_unset else self.gate_bar
            gated = np.nan_to_num(self._gate(share, bar[:, None], self._ln_trim(share, bar[:, None])))
            total = gated.dot(self._ones)[:, None]
            gated = np.divide(gated, total, out=np.zeros_like(gated), where=total > 0)
        everywhere = np.zeros((2, len(self.scenarios), len(self.netuids)))
        everywhere[0][:, self._simulated] = share
        everywhere[1][:, self._simulated] = gated
        return everywhere[0], everywhere[1]

    def _step(self) -> None:
        """One block of `block_step`: coinbase, due epochs, then the price average.

        What a scenario's recipients sell follows, as their transactions would.
        """
        self.block = block = self.block + 1
        if block % GATE_BAR_INTERVAL == 0:
            self._check_state()
        if block >= self._alpha_check_block:
            self._refresh_alpha_emission()
        if self.issuance >= self._next_tao_halving:
            self._refresh_tao_emission()
        self.issuance += self._tao_emission
        if self._emitting:
            self._pool_inflow(self._subnet_emissions(block))
            self._alpha_outflow()
        if block >= self._next_epoch:
            self._run_epochs()
        self._average_prices(block)
        if self._sales:
            self._sell_what_was_paid()

    # ----------------------------------------------------------------- emission

    def _subnet_emissions(self, block: int) -> np.ndarray:
        """`get_subnet_block_emissions`: price shares, the gate, then only enabled subnets.

        Also sets the root sell flag (`get_network_root_sell_flag`), which
        reads the same moving prices.
        """
        # get_shares: moving price times the fraction of miner emission the subnet pays out.
        weighted = self.moving_bits * self._emit_keep
        total = weighted.dot(self._ones)
        periodic = block % GATE_BAR_INTERVAL == 0
        if periodic or self._bar_unset:
            self.gate_bar = self._gate_bar(weighted / total[:, None], periodic)
            self._bar_unset = bool((self.gate_bar <= 0).any())
            self._trim = None
        # The shares are left unnormalised, so the bar is scaled to them instead.
        bar = (self.gate_bar * total)[:, None]
        if self._trim is None:
            self._trim = self._ln_trim(weighted, bar)
        gated = self._gate(weighted, bar, self._trim)
        gated *= (self._tao_emission / gated.dot(self._ones))[:, None]
        self._root_sell = (self.moving_bits.dot(self._emit) > TWO32).tolist()
        self.emission = gated
        return gated

    def _gate(self, share: np.ndarray, bar: np.ndarray, trim: np.ndarray) -> np.ndarray:
        """Hill gate `share / (1 + (bar / share) ** h)`, zero for emission-disabled subnets.

        `safe_pow` takes the power in I32F32 as exp(h ln(bar / share)) and
        answers the largest I32F32 where `exp` fails. That happens for a
        share far under the bar, which gets next to nothing either way, and
        also for one far over it, which the chain therefore shuts out. Only
        further over, where `ln` fails as well, is the power taken as zero.
        `trim` is what the chain's logarithm adds to the power (`_ln_trim`).
        """
        hill = bar / share
        if self.gate_exponent == 3.0:
            cube = hill * hill
            cube *= hill
        else:
            cube = hill**self.gate_exponent
        cube *= trim
        np.minimum(cube, I32F32_MAX, out=cube)
        if not hill.min() > self._gate_fails_under:  # a share that far over the bar, or an undefined one
            cube[(hill <= self._gate_fails_under) & (hill >= LN_LIMIT)] = I32F32_MAX
        cube += 1.0
        np.divide(share, cube, out=cube)
        cube *= self._enabled
        return cube

    def _ln_trim(self, share: np.ndarray, bar: np.ndarray) -> np.ndarray:
        """The factor by which the chain's logarithm, a little too large, raises the gate's power.

        It is `(bar / share) ** (h * LN_EXCESS)`, within 1e-6 of one, and moves
        as slowly as the shares do. The block loop renews it with the bar.
        """
        return (bar / share) ** (self.gate_exponent * LN_EXCESS)

    def _gate_bar(self, share: np.ndarray, periodic: bool) -> np.ndarray:
        """`maybe_update_emission_gate_bar`: the bar is the share at a rank or at a quantile.

        It is recomputed every 360 blocks, and whenever it is still unset.
        """
        bar = self.gate_bar.copy()
        for s in range(len(bar)):
            if not periodic and bar[s] > 0:
                continue
            ranked = np.sort(share[s][share[s] > 0])[::-1]
            if not len(ranked):
                continue
            if self.gate_rank > 0:
                theta = ranked[min(self.gate_rank, len(ranked)) - 1]
            else:
                crossing = np.searchsorted(np.cumsum(ranked), self.gate_quantile)
                theta = ranked[min(crossing, len(ranked) - 1)]
            if theta > 0:
                bar[s] = theta
        return bar

    def _refresh_tao_emission(self) -> None:
        self._tao_emission = emission_for_issuance(self.issuance)
        if not self._tao_emission:
            self._next_tao_halving = math.inf
            return
        halvings = round(math.log2(BASE_EMISSION / self._tao_emission))
        self._next_tao_halving = TAO_SUPPLY * (1.0 - 0.5 ** (halvings + 1))

    def _refresh_alpha_emission(self) -> None:
        """Alpha emission per block and the per-block amounts that follow from it."""
        issuance = self.alpha_in + self.alpha_out + self.alpha_reservoir
        halvings = np.floor(-np.log2(np.maximum(1.0 - issuance / TAO_SUPPLY, 2.0**-64)))
        emission = np.floor(BASE_EMISSION / 2.0**halvings) * (issuance < TAO_SUPPLY) * self._emit
        burn, recycle, owner, validator, miner = self._weights
        rate = self._rate
        rate[RECYCLED] = np.floor(emission * recycle)
        rate[ALPHA_OUT] = emission - rate[RECYCLED]
        rate[BURNED] = np.floor(emission * burn)
        rate[GAMMA] = np.floor(emission * self._gamma_weight)
        rate[OWNER] = np.floor(emission * owner)
        rate[SERVER] = np.floor(emission * miner)
        self._validator_per_block = emission * validator
        self._alpha_emission_32 = emission / TWO32
        # Issuance grows by at most twice the emission per block, so no subnet
        # can reach its next halving before this block.
        emitting = emission > 0
        room = (TAO_SUPPLY * (1.0 - 0.5 ** (halvings + 1.0)) - issuance)[emitting] / (2.0 * emission[emitting])
        self._alpha_check_block = self.block + (max(1, int(room.min())) if room.size else math.inf)

    # -------------------------------------------------------------------- pools

    def _pool_inflow(self, emission: np.ndarray) -> None:
        """`get_subnet_terms` and `inject_and_maybe_swap`.

        TAO is injected with as much alpha as the root proportion allows at
        the current price; TAO beyond that buys alpha from the pool instead.
        """
        price_bits = self.spot * TWO32
        np.floor(price_bits, out=price_bits)  # the price as U96F32
        cap = self._root_bits * self._alpha_emission_32  # root proportion x alpha emission
        alpha_inject = emission * TWO32
        alpha_inject /= price_bits
        np.fmin(alpha_inject, cap, out=alpha_inject)
        cap *= price_bits
        cap *= 1.0 / TWO32  # the TAO that pairs with the capped alpha
        tao_inject = np.minimum(emission, cap, out=cap)
        excess = emission - tao_inject
        np.floor(excess, out=excess)
        np.floor(tao_inject, out=tao_inject)
        np.floor(alpha_inject, out=alpha_inject)
        self._inflow = (tao_inject, alpha_inject, excess)
        self._chain_buy(excess)
        if self._plain_pools:
            # adjust_protocol_liquidity: both sides go in and the weights shift so the price holds.
            self.tao += tao_inject
            self.alpha_in += alpha_inject
            np.divide(self.alpha_in, self.tao, out=self.ratio)
            self.ratio *= self.spot
        else:
            self._inject_with_reservoirs(tao_inject, alpha_inject)

    def _chain_buy(self, excess: np.ndarray) -> None:
        """`swap_tao_for_alpha` with the excess TAO, fees dropped; the alpha becomes protocol-owned."""
        tao, alpha_in = self.tao, self.alpha_in
        # alpha_in * (1 - (tao / (tao + excess)) ** (w_quote / w_base)), kept negative
        taken = excess / tao
        np.log1p(taken, out=taken)
        np.negative(taken, out=taken)
        taken /= self.ratio
        np.expm1(taken, out=taken)
        taken *= alpha_in
        np.ceil(taken, out=taken)
        if self._deep_pools:
            spent = excess
        else:
            # A buy that yields nothing, or that a swap limit rejects, is refunded.
            allowed = (taken != 0.0) & (alpha_in >= MIN_RESERVE) & (excess <= tao * MAX_SWAP_INPUT_MULTIPLE)
            taken *= allowed
            spent = excess * allowed
        alpha_in += taken
        self.alpha_out -= taken
        self.protocol_alpha -= taken
        tao += spent
        self.chain_buy_tao += spent
        np.divide(tao, alpha_in, out=self.spot)
        self.spot *= self.ratio

    def _inject_with_reservoirs(self, tao_delta: np.ndarray, alpha_delta: np.ndarray) -> None:
        """`adjust_protocol_liquidity` in full, for pools near a weight bound.

        Liquidity that would push a weight outside [0.01, 0.99] waits in the
        reservoirs; alpha-only and TAO-only additions are tried in turn.
        """
        weight = 1.0 / (1.0 + self.ratio)
        pending_tao = self.tao_reservoir + tao_delta
        pending_alpha = self.alpha_reservoir + alpha_delta

        def after(tao_added, alpha_added):  # Balancer::update_weights_for_added_liquidity
            base = (1.0 - weight) * self.tao * (self.alpha_in + alpha_added)
            quote = weight * self.alpha_in * (self.tao + tao_added)
            new = quote / (base + quote)
            return new, (new >= MIN_WEIGHT) & (new <= MAX_WEIGHT)

        both, both_fit = after(pending_tao, pending_alpha)
        alpha_only, alpha_fits = after(0.0, pending_alpha)
        tao_only, tao_fits = after(pending_tao, 0.0)
        alpha_fits &= ~both_fit
        tao_fits &= ~both_fit & ~alpha_fits
        add_tao = np.where(both_fit | tao_fits, pending_tao, 0.0)
        add_alpha = np.where(both_fit | alpha_fits, pending_alpha, 0.0)
        weight = np.select([both_fit, alpha_fits, tao_fits], [both, alpha_only, tao_only], weight)
        self.tao_reservoir = pending_tao - add_tao
        self.alpha_reservoir = pending_alpha - add_alpha
        self.tao += add_tao
        self.alpha_in += add_alpha
        self.ratio = (1.0 - weight) / weight

    def _check_state(self) -> None:
        """Decide, once per gate interval, which short paths of the block loop are safe."""
        reservoirs = bool(self.tao_reservoir.any() or self.alpha_reservoir.any())
        self._plain_pools = not reservoirs and bool(((self.ratio > 0.02) & (self.ratio < 50.0)).all())
        # Deep pools priced below one TAO always return alpha for a buy and are far from the swap limits.
        self._deep_pools = bool(
            ((self.alpha_in >= DEEP_POOL) & (self.tao >= DEEP_POOL) & (self.spot < 0.5)).all()
        )
        # With no gated share anywhere there is nothing to emit, and nothing to divide by.
        self._emitting = bool(self._tao_emission and (self.shares()[1].sum(axis=1) > 0).all())

    def _resync(self, s: int, k: int, stored: int | None = None) -> None:
        """Recompute what the block loop carries forward, after a pool was changed.

        `stored` is the last block whose slow prices the chain stored before
        the change: the block before, unless the change follows `block_step`.
        """
        slow = self._slow_prices(s, k, stored) if k in self._slow else None
        alpha_in = self.alpha_in[s, k]
        self.spot[s, k] = self.ratio[s, k] * self.tao[s, k] / alpha_in
        if slow:
            slow.spot = float(self.spot[s, k])
        issuance = alpha_in + self.alpha_out[s, k] + self.alpha_reservoir[s, k]
        self._root_bits[s, k] = math.floor(self._weighted_root_bits / (self._weighted_root + issuance))

    # -------------------------------------------------------------------- alpha

    def _alpha_outflow(self) -> None:
        """Step 3 of `emit_to_subnets`: mint alpha_out and split it by the emission weights."""
        # alpha_out, burn, recycle, gamma, owner cut and miner emission, at their per-block amounts.
        np.add(self._advancing, self._rate, out=self._advancing)
        root_bits = self._root_proportion()
        # Root is paid off the top of the validator slot: default validator share x root proportion.
        root_alpha = root_bits * self._default_validator
        np.floor(root_alpha, out=root_alpha)
        root_alpha *= self._alpha_emission_32
        np.minimum(root_alpha, self._validator_per_block, out=root_alpha)
        validator = self._validator_per_block - root_alpha
        np.floor(validator, out=validator)
        self.pending_validator += validator
        np.floor(root_alpha, out=root_alpha)
        if all(self._root_sell):
            self.pending_root += root_alpha
            return
        # Root dividends are recycled while the moving prices sum to one or less.
        paid = root_alpha * np.array(self._root_sell)[:, None]
        self.pending_root += paid
        root_alpha -= paid
        self.alpha_out -= root_alpha
        self.recycled += root_alpha
        self._root_proportion()  # the next block's injection goes by the alpha that is left

    def _root_proportion(self) -> np.ndarray:
        """`root_proportion` as U96F32: weighted root TAO over that plus the subnet's alpha issuance."""
        bits = self._root_bits
        np.add(self.alpha_in, self.alpha_out, out=bits)
        if not self._plain_pools:
            bits += self.alpha_reservoir
        bits += self._weighted_root
        np.divide(self._weighted_root_bits, bits, out=bits)
        np.floor(bits, out=bits)
        return bits

    def _average_prices(self, block: int) -> None:
        """`update_moving_price`: an average of min(price, 1) whose weight grows with the subnet's age."""
        row = block - self._weights_from
        if row >= WEIGHT_CHUNK:
            self._prepare_weights()
            row = 0
        blend = np.minimum(self.spot, 1.0)
        blend *= self._price_weight[row]
        moving = self.moving_bits
        moving *= self._moving_weight[row]
        moving += blend
        np.floor(moving, out=moving)  # stored as I96F32

    def _prepare_weights(self) -> None:
        """Moving-price weights for the coming blocks: alpha * age / (age + halving time)."""
        blocks = self.block + np.arange(WEIGHT_CHUNK, dtype=float)[:, None]
        age = np.maximum(blocks - (self._first_emission - 1.0), 0.0)
        weight = self._moving_alpha * age / (age + self._halving_blocks)
        weight = np.repeat(weight[:, None, :], len(self.scenarios), axis=1)
        self._price_weight = weight * TWO32
        self._moving_weight = 1.0 - weight
        self._weights_from = self.block

    # ------------------------------------------------------------------- epochs

    def _run_epochs(self) -> None:
        """`drain_pending`: due subnets take the block's epoch slots in chain order, the rest wait a block.

        `epoch_schedule_for_block`: if a subnet with Null consensus is among
        them, the block has one slot and the first such subnet takes it.
        """
        block, schedule = self.block, self._schedule
        due = []
        while schedule and schedule[0][0] <= block:
            due.append(heapq.heappop(schedule)[1])
        due.sort()
        slots = self.max_epochs
        alone = next((i for i in due if self._alone_from.get(i, math.inf) <= block), None)
        if alone is not None:
            due.remove(alone)
            due.insert(0, alone)
            slots = 1
        for place, i in enumerate(due):
            if place >= slots:
                heapq.heappush(schedule, (block + 1, i))
                continue
            if i in self._slot:
                self._distribute(self._slot[i])
            self._last_epoch[i] = block
            heapq.heappush(schedule, (block + self._tempo[i], i))
        self._next_epoch = schedule[0][0]

    def _distribute(self, k: int) -> None:
        """The aggregate effect of `distribute_emission` for the simulated subnet `k`.

        The Yuma epoch decides which hotkey gets what; the totals per class
        do not depend on it. The withheld share of miner emission is taken
        from `MinerBurned`, the proportion the chain measured at the last
        epoch, and is burned or recycled as the subnet has configured.
        """
        pending = self._book[OWNER:, :, k]
        owners, servers, validators, roots = pending.tolist()
        pending[...] = 0.0
        burned_share = self._miner_burned[k]
        recycle = self._recycle_withheld[k]
        for s, scenario in enumerate(self.scenarios):
            account = self._accounts[s][k]
            owner, validator, root = owners[s], validators[s], roots[s]
            withheld = math.floor(servers[s] * burned_share)
            miners = servers[s] - withheld
            if account.staked > 0:
                account.index *= 1.0 + validator / account.staked
            account.staked += miners + validator + root + owner
            account.to_owner += owner
            account.to_miners += miners
            account.to_stakers += validator
            account.to_root += root
            if recycle:
                account.recycled += withheld
                self.alpha_out[s, k] -= withheld
            else:
                account.burned += withheld
            sold = miners * scenario.miners_sell + owner * scenario.owner_sell + root * scenario.root_sell
            if sold >= 1.0:
                self._sales.append((s, k, sold))
            if withheld and recycle:
                self._resync(s, k)
        if k in self._gamma_shares:
            self._convert_gamma(k)

    def _sell_what_was_paid(self) -> None:
        """Recipients unstake what this block's epochs paid them and sell it (`unstake_from_subnet`).

        An unstake is a transaction, so the pool it meets is the one
        `block_step` left: after the gamma conversions and after the block's
        prices went into the averages.
        """
        for s, k, alpha in self._sales:
            sale = sell_alpha(
                float(self.alpha_in[s, k]), float(self.tao[s, k]), float(self.ratio[s, k]), self._fee_rate[k], alpha
            )
            if sale is None:
                continue
            sold, proceeds, to_author = sale
            self.alpha_in[s, k] += sold
            self.alpha_out[s, k] -= sold
            self.tao[s, k] -= proceeds + to_author
            account = self._accounts[s][k]
            account.staked -= sold
            account.sold_alpha += sold
            account.sold_tao += proceeds + to_author
            account.traded += proceeds + to_author
            self._resync(s, k, stored=self.block)
        self._sales.clear()

    def _convert_gamma(self, k: int) -> None:
        """`mint_gamma_emission`: allot the pending alpha to the gamma shares, then convert each share."""
        shares = self._gamma_shares[k]
        total = sum(share.weight for share in shares)
        for s in range(len(self.scenarios)):
            pending = int(self.pending_gamma[s, k])
            for share in shares:  # `allot_gamma_emission`; what rounding leaves stays pending
                allotted = float(pending * share.weight // total)
                share.unconverted[s] += allotted
                self.pending_gamma[s, k] -= allotted
            for share in shares:
                if share.target is not None and share.unconverted[s] >= 1.0:
                    self._convert_share(s, k, share)

    def _convert_share(self, s: int, k: int, share: GammaShare) -> None:
        """`mint_gamma_emission_share`: sell the share's alpha, buy the target's alpha with the TAO and burn it.

        The sale may not take the subnet's price more than 2% under the higher
        of its pool price and fast moving price, nor the purchase the
        target's more than 2% over the lower of its own, and the gamma minted
        has to reach the minimum. What cannot convert waits for the next
        epoch. This alpha was never staked, so nothing leaves `staked`.
        """
        t = share.target
        alpha_in, tao, ratio = float(self.alpha_in[s, k]), float(self.tao[s, k]), float(self.ratio[s, k])
        their_alpha, their_tao, their_ratio = float(self.alpha_in[s, t]), float(self.tao[s, t]), float(self.ratio[s, t])
        price, their_price = ratio * tao / alpha_in, their_ratio * their_tao / their_alpha
        ours, theirs = self._slow_prices(s, k), self._slow_prices(s, t)
        # `gamma_emission_price_limits`, in whole rao per alpha.
        floor = math.floor((1.0 - GAMMA_SLIPPAGE) * max(ours.fast, price) * PRICE_UNIT) / PRICE_UNIT
        ceiling = math.floor((1.0 + GAMMA_SLIPPAGE) * min(theirs.fast, their_price) * PRICE_UNIT) / PRICE_UNIT
        if their_price >= ceiling or their_alpha < MIN_RESERVE:
            return
        room = math.floor(room_under(their_tao, their_ratio, self._fee_rate[t], their_price, ceiling) / price)
        amount = min(share.unconverted[s], room, alpha_in * MAX_SWAP_INPUT_MULTIPLE)
        sale = sell_alpha(alpha_in, tao, ratio, self._fee_rate[k], amount, floor)
        if sale is None:
            return
        sold, proceeds, to_author = sale
        purchase = buy_alpha(their_alpha, their_tao, their_ratio, self._fee_rate[t], proceeds)
        if purchase is None:
            return
        paid, bought = purchase
        # `gamma_for_alpha`: the burned alpha at the lower of the target's gamma and pool price, in dollars.
        value = math.floor(min(theirs.gamma, their_price) * bought)
        if math.floor(value * self._tao_usd_price() / PRICE_UNIT) < MIN_GAMMA:
            return
        self.alpha_in[s, k] = alpha_in + sold
        self.alpha_out[s, k] -= sold
        self.tao[s, k] = tao - proceeds - to_author
        self.alpha_in[s, t] = their_alpha - bought
        self.alpha_out[s, t] += bought  # burned alpha stays in SubnetAlphaOut
        self.tao[s, t] = their_tao + paid
        share.unconverted[s] -= sold
        source, target = self._accounts[s][k], self._accounts[s][t]
        source.gamma_sold += sold
        source.gamma_tao -= proceeds + to_author
        source.traded += proceeds + to_author
        target.burned += bought
        target.gamma_burned += bought
        target.gamma_tao += paid
        target.traded += proceeds
        self._resync(s, k)
        self._resync(s, t)

    def _slow_prices(self, s: int, k: int, stored: int | None = None) -> SlowPrices:
        """The fast moving price and the gamma price of `k` as the chain stored them a block ago.

        Or in block `stored`, where that is given.
        """
        slow = self._slow[k][s]
        stored = self.block - 1 if stored is None else stored
        blocks = stored - slow.block
        if blocks > 0:
            spot = float(self.spot[s, k])
            # The first of these blocks ended with the pool at `slow.spot`: one step as the chain makes it.
            # The gamma price rises like the fast moving price, but by no more than its weight of
            # itself, and falls with the pool price at once.
            slow.fast += (slow.spot - slow.fast) * FAST_WEIGHT
            slow.gamma = min(slow.gamma + min(slow.spot - slow.gamma, slow.gamma) * FAST_WEIGHT, slow.spot)
            left = blocks - 1
            if left:
                # Over the others the price moved evenly to `spot`.
                move = (spot - slow.spot) / left
                slow.fast = _averaged(slow.fast, slow.spot, move, left)
                price = slow.spot
                while left and slow.gamma < 0.5 * (price + move):  # under half the price: block by block
                    slow.gamma += slow.gamma * FAST_WEIGHT
                    price += move
                    left -= 1
                if left:
                    slow.gamma = min(spot, _averaged(slow.gamma, price, move, left))
            slow.spot, slow.block = spot, stored
        return slow

    def _tao_usd_price(self) -> float:
        """`tao_usd_price_at`: the accepted TAO/USD price, which rises to the oracle's feed step by step."""
        accepted, feed, fed_at = self._usd_feed
        return min(accepted + math.ceil(accepted * TAO_USD_PRICE_MAX_STEP) * (self.block - fed_at), feed)
