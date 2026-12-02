"""Decode a raw snapshot (chain integers) into plain floats in τ and α units."""

from __future__ import annotations

from dataclasses import dataclass

RAO = 1e9                # rao per τ (and per α)
U32 = 2.0**32            # I96F32 / U96F32 fixed point
U64 = 2.0**64            # U64F64 fixed point, and TaoWeight (parts of 2^64)
PERQUINTILL = 1e18       # Balancer weights
WEIGHT_ONE = 2.0**64 - 1  # SubnetEmissionWeights parts (EMISSION_WEIGHT_ONE = u64::MAX)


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
    )
