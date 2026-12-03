"""Decode a raw snapshot (chain integers) into plain floats in τ and α units."""

from __future__ import annotations

from dataclasses import dataclass, field

RAO = 1e9                # rao per τ (and per α)
U32 = 2.0**32            # I96F32 / U96F32 fixed point
U64 = 2.0**64            # U64F64 fixed point, and TaoWeight (parts of 2^64)
PERQUINTILL = 1e18       # Balancer weights
WEIGHT_ONE = 2.0**64 - 1  # SubnetEmissionWeights parts (EMISSION_WEIGHT_ONE = u64::MAX)
FEE_ONE = 65_535.0       # Swap.FeeRate and Delegates take are parts of u16::MAX
DEFAULT_TAKE = 11_796    # DefaultDelegateTake, for a hotkey with no Delegates entry


@dataclass
class Subnet:
    netuid: int
    tao: float                # SubnetTAO, τ in the pool
    alpha_in: float           # SubnetAlphaIn, α in the pool
    alpha_out: float          # SubnetAlphaOut, α outside the pool
    protocol: float           # SubnetProtocolAlpha, α bought by chain buys
    staked: float             # TotalAlphaStaked
    root_prop: float          # RootProp (as stored at the end of the block's coinbase)
    miner_burned: float       # MinerBurned: share of miner emission withheld (burned or recycled)
    weights: list[float]      # SubnetEmissionWeights [burn, recycle, owner, validator, miner]
    gamma: list[tuple[int, float]]  # SubnetGammaEmission: (target netuid, share of α emission)
    moving_price: float       # SubnetMovingPrice (EMA), drives emission shares and dereg order
    registered_at: int        # NetworkRegisteredAt
    first_emission: int | None  # FirstEmissionBlockNumber (None until start_call)
    subtoken_enabled: bool
    registration_allowed: bool
    emission_enabled: bool
    mechanism: int            # 1 = dynamic (pool), 0 = stable
    alpha_out_emission: float  # last block's α emission (SubnetAlphaOutEmission)
    alpha_in_emission: float   # last block's price-active α injected
    tao_in_emission: float     # last block's price-active τ injected
    excess_tao: float          # last block's τ used for chain buys
    quote_weight: float        # Balancer TAO-side weight (SwapBalancer.quote)
    tao_reservoir: float       # τ held back by the Balancer reservoir
    alpha_reservoir: float     # α held back by the Balancer reservoir
    alpha_burned: float        # AlphaAssets.AlphaBurned, all α ever burned on this subnet
    # The epoch schedule and what the next epoch pays out (coinbase/run_coinbase.rs drain_pending).
    tempo: int = 0
    last_epoch: int = 0         # LastEpochBlock
    pending_epoch_at: int = 0   # PendingEpochAt (0: none)
    blocks_since_step: int = 0  # BlocksSinceLastStep
    null_consensus: bool = False  # SubnetEpochConsensus is Null
    pending_server: float = 0.0   # PendingServerEmission, α
    pending_root: float = 0.0     # PendingRootAlphaDivs, α
    pending_gamma: float = 0.0    # PendingGammaEmission, α
    recycles_withheld: bool = False  # RecycleOrBurn stored as Recycle
    # Moving prices (staking/stake_utils.rs) and gamma's inputs.
    ema_halving: int = 201_600    # EMAPriceHalvingBlocks
    fast_price: float | None = None  # SubnetFastMovingPrice
    gamma_price: float = 0.0      # SubnetGammaPrice
    gamma_enabled: bool = False   # SubnetGammaEnabled
    fee_rate: float = 0.0         # Swap.FeeRate as a fraction (parts of 65,535)

    @property
    def gamma_share(self) -> float:
        """Share of α emission sold each epoch to buy and burn other subnets' α (gamma)."""
        return sum(share for _, share in self.gamma)

    @property
    def held(self) -> float:
        """α held by stakers plus protocol α (everything outside the pool that still exists)."""
        return self.staked + self.protocol

    @property
    def spot_price(self) -> float:
        """Unweighted pool price τ/α, the `price` column."""
        return self.tao / self.alpha_in if self.alpha_in else 0.0

    @property
    def pool_price(self) -> float:
        """Balancer price the chain trades and injects at (`trading_price`)."""
        w = self.quote_weight
        return (1 - w) / w * self.spot_price if w else self.spot_price

    @property
    def alpha_issuance(self) -> float:
        return self.alpha_in + self.alpha_out + self.alpha_reservoir


@dataclass
class Snapshot:
    block: int
    time: float                 # chain timestamp of the block, seconds
    total_issuance: float       # τ
    tao_weight: float
    gate_bar: float             # EmissionGateBar (theta)
    gate_exponent: float        # EmissionGateExponent (h)
    bar_rank: int               # EmissionBarRank (N)
    bar_quantile: float         # EmissionBarQuantile (q), used when N == 0
    immunity_period: int        # NetworkImmunityPeriod, blocks
    refund_block: int           # TaoInRefundDeploymentBlock: newer subnets dissolve on worse terms
    root_tao: float             # SubnetTAO of root (netuid 0)
    subnets: dict[int, Subnet]  # every added netuid except root
    moving_alpha: float = 0.0   # SubnetMovingAlpha
    max_epochs: int = 0         # MaxEpochsPerBlock
    gamma_on: bool = False      # GammaEnabled
    tao_usd_fed_at: int | None = None  # TaoUsdPrice.fed_at (None: never fed)
    tao_usd_oracle: bool = False       # an oracle is set, so the feed can be held
    tao_usd_accepted: int = 0          # TaoUsdPrice.accepted, USD per τ times 1e9
    tao_usd_feed: int = 0              # TaoUsdPrice.feed, the same units
    roots: RootQueue = field(default_factory=lambda: RootQueue())


@dataclass
class RootQueue:
    """Root dividends between an epoch and a basket (staking/basket_flush.rs). Hotkeys are hex ids."""
    dividends: dict[int, list[tuple[str, float]]]  # netuid -> [(hotkey, α it queued at the last epoch)]
    queue: dict[str, dict[int, float]]             # PendingBasketDeposits: hotkey -> netuid -> α
    cursor: bytes | None                           # PendingBasketFlushCursor, the raw key suffix
    deferred: set[tuple[str, int]]                 # DeferredBasketRates keys: (hotkey, netuid)
    takes: dict[str, float]                        # hotkey -> take (Delegates / 65,535)
    on_root: set[str]                              # hotkeys with a root uid
    holdings: dict[str, dict[int, float]]          # hotkey -> netuid -> α in its basket (0: root cash)
    root_stake: dict[str, float]                   # TotalHotkeyAlpha on root, τ
    basket_shares: dict[str, int]                  # BasketShares
    unconverted_gamma: dict[tuple[int, int], float]  # (netuid, target) -> α waiting to convert
    claim_threshold: float                         # RootClaimableThreshold[root], τ (dust below it)

    def __init__(self, dividends=None, queue=None, cursor=None, deferred=None, takes=None, on_root=None,
                 holdings=None, unconverted_gamma=None, claim_threshold=0.0, root_stake=None, basket_shares=None):
        self.root_stake = root_stake or {}
        self.basket_shares = basket_shares or {}
        self.dividends = dividends or {}
        self.queue = queue or {}
        self.cursor = cursor
        self.deferred = deferred or set()
        self.takes = takes or {}
        self.on_root = on_root or set()
        self.holdings = holdings or {}
        self.unconverted_gamma = unconverted_gamma or {}
        self.claim_threshold = claim_threshold


def decode(raw: dict) -> Snapshot:
    g = raw["globals"]
    subnets = {}
    for key, s in raw["subnets"].items():
        netuid = int(key)
        if netuid == 0:
            continue
        subnets[netuid] = Subnet(
            netuid=netuid,
            tao=s["SubnetTAO"] / RAO,
            alpha_in=s["SubnetAlphaIn"] / RAO,
            alpha_out=s["SubnetAlphaOut"] / RAO,
            protocol=s["SubnetProtocolAlpha"] / RAO,
            staked=s["TotalAlphaStaked"] / RAO,
            root_prop=s["RootProp"] / U32,
            miner_burned=s["MinerBurned"] / U32,
            weights=[w / WEIGHT_ONE for w in s["SubnetEmissionWeights"]],
            gamma=[(int(target), share / WEIGHT_ONE) for target, share in s.get("SubnetGammaEmission") or []],
            moving_price=s["SubnetMovingPrice"] / U32,
            registered_at=s["NetworkRegisteredAt"],
            first_emission=s["FirstEmissionBlockNumber"],
            subtoken_enabled=bool(s["SubtokenEnabled"]),
            registration_allowed=bool(s["NetworkRegistrationAllowed"]),
            emission_enabled=bool(s["SubnetEmissionEnabled"]),
            mechanism=s["SubnetMechanism"],
            alpha_out_emission=s["SubnetAlphaOutEmission"] / RAO,
            alpha_in_emission=s["SubnetAlphaInEmission"] / RAO,
            tao_in_emission=s["SubnetTaoInEmission"] / RAO,
            excess_tao=s["SubnetExcessTao"] / RAO,
            quote_weight=s["SwapBalancer"] / PERQUINTILL,
            tao_reservoir=s["BalancerTaoReservoir"] / RAO,
            alpha_reservoir=s["BalancerAlphaReservoir"] / RAO,
            alpha_burned=s["AlphaBurned"] / RAO,
            tempo=s.get("Tempo", 0),
            last_epoch=s.get("LastEpochBlock", 0),
            pending_epoch_at=s.get("PendingEpochAt", 0),
            blocks_since_step=s.get("BlocksSinceLastStep", 0),
            null_consensus=s.get("SubnetEpochConsensus") == "Null",
            pending_server=s.get("PendingServerEmission", 0) / RAO,
            pending_root=s.get("PendingRootAlphaDivs", 0) / RAO,
            pending_gamma=s.get("PendingGammaEmission", 0) / RAO,
            recycles_withheld=s.get("RecycleOrBurn") == "Recycle",
            ema_halving=s.get("EMAPriceHalvingBlocks", 201_600),
            fast_price=None if s.get("SubnetFastMovingPrice") is None else s["SubnetFastMovingPrice"] / U64,
            gamma_price=s.get("SubnetGammaPrice", 0) / U64,
            gamma_enabled=bool(s.get("SubnetGammaEnabled")),
            fee_rate=s.get("FeeRate", 0) / FEE_ONE,
        )
    return Snapshot(
        block=raw["block"],
        time=g["Now"] / 1000,
        total_issuance=g["TotalIssuance"] / RAO,
        tao_weight=g["TaoWeight"] / U64,
        gate_bar=g["EmissionGateBar"] / U64,
        gate_exponent=g["EmissionGateExponent"] / U64,
        bar_rank=g["EmissionBarRank"],
        bar_quantile=g["EmissionBarQuantile"] / U64,
        immunity_period=g["NetworkImmunityPeriod"],
        refund_block=g["TaoInRefundDeploymentBlock"],
        root_tao=raw["subnets"]["0"]["SubnetTAO"] / RAO,
        subnets=subnets,
        moving_alpha=g.get("SubnetMovingAlpha", 0) / U32,
        max_epochs=g.get("MaxEpochsPerBlock", 0),
        gamma_on=bool(g.get("GammaEnabled")),
        tao_usd_fed_at=(g.get("TaoUsdPrice") or {}).get("fed_at"),
        tao_usd_oracle=g.get("TaoUsdPriceOracle") is not None,
        tao_usd_accepted=(g.get("TaoUsdPrice") or {}).get("accepted", 0),
        tao_usd_feed=(g.get("TaoUsdPrice") or {}).get("feed", 0),
        roots=_roots(raw.get("roots"), g.get("RootClaimableThreshold", 0)),
    )


def _cursor(raw: str | None) -> bytes | None:
    """PendingBasketFlushCursor is a SCALE Vec<u8> of a whole storage key: keep the part after the
    32-byte map prefix, which orders the same way."""
    if not raw:
        return None
    data = bytes.fromhex(raw[2:])
    skip = {0: 1, 1: 2, 2: 4}[data[0] & 3]
    return data[skip:][32:]


def _roots(r: dict | None, threshold_bits: int) -> RootQueue:
    if not r:
        return RootQueue(claim_threshold=threshold_bits / U32 / RAO)
    dividends: dict[int, list[tuple[str, float]]] = {}
    for netuid, hotkey, alpha in r["dividends"]:
        if alpha:
            dividends.setdefault(netuid, []).append((hotkey, alpha / RAO))
    queue: dict[str, dict[int, float]] = {}
    for hotkey, netuid, alpha in r["queue"]:
        queue.setdefault(hotkey, {})[netuid] = alpha / RAO
    return RootQueue(
        dividends=dividends,
        queue=queue,
        cursor=_cursor(r.get("cursor")),
        deferred={(h, n) for h, n in r["deferred"]},
        root_stake={h: a / RAO for h, a in r["root_stake"].items()},
        basket_shares=dict(r["basket_shares"]),
        takes={h: (t if t is not None else DEFAULT_TAKE) / FEE_ONE for h, t in r["takes"].items()},
        on_root=set(r["on_root"]),
        holdings={h: {n: a / RAO for n, a in rows} for h, rows in r["holdings"].items()},
        unconverted_gamma={(s, t): a / RAO for s, t, a in r["unconverted_gamma"] if a},
        claim_threshold=threshold_bits / U32 / RAO,
    )
