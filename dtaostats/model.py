"""Turn a decoded ChainState into per-subnet numpy arrays in TAO / alpha units."""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from . import chain as C
from .storage import RAO, ChainState

U64MAX = float(2**64 - 1)


@dataclass
class Subnets:
    """Column-oriented view of every started (non-root) subnet at one block."""
    block: int
    netuid: np.ndarray
    registered_at: np.ndarray
    first_emission: np.ndarray
    emit: np.ndarray              # bool: in get_subnets_to_emit_to
    emission_enabled: np.ndarray  # bool: SubnetEmissionEnabled
    tempo: np.ndarray
    y: np.ndarray                 # SubnetTAO (TAO reserve)
    x: np.ndarray                 # SubnetAlphaIn (alpha reserve)
    w: np.ndarray                 # balancer quote (TAO) weight
    tao_reservoir: np.ndarray
    alpha_reservoir: np.ndarray
    alpha_out: np.ndarray
    protocol: np.ndarray
    staked: np.ndarray            # TotalAlphaStaked
    pending: np.ndarray           # pending epoch emissions + queued basket credits + unconverted gamma
    burned_counter: np.ndarray    # AlphaAssets::AlphaBurned
    dividend_stake: np.ndarray    # alpha stake of hotkeys that earned dividends last epoch
    validator_take: np.ndarray    # dividend-weighted validator take of those hotkeys
    moving_price: np.ndarray
    halving_blocks: np.ndarray
    miner_burned: np.ndarray
    root_prop: np.ndarray
    split: np.ndarray             # (n, 5) [burn, recycle, owner, validator, miner] fractions
    gamma: list                   # per subnet: [(target_netuid, fraction)]
    gamma_enabled: np.ndarray     # SubnetGammaEnabled (as a gamma *target*)
    fee: np.ndarray               # swap fee fraction
    tao_in_emission: np.ndarray   # SubnetTaoInEmission (last block, TAO)
    alpha_in_emission: np.ndarray
    excess_tao: np.ndarray        # SubnetExcessTao: chain buy of the last block
    root_sell_tao: np.ndarray     # SubnetRootSellTao: root claims sold in the last block
    locked: np.ndarray            # SubnetLocked (registration lock)
    immune: np.ndarray            # bool: inside NetworkImmunityPeriod, cannot be deregistered
    dereg_rank: np.ndarray        # position in the chain's dereg order (1 = next), 0 if immune
    last_epoch: np.ndarray        # LastEpochBlock (epochs run every `tempo` blocks after it)
    pending_root: np.ndarray      # PendingRootAlphaDivs: root dividends accrued since the last epoch
    root_take: np.ndarray         # validator take withheld from root dividends (staked, not queued)
    fast_price: np.ndarray        # SubnetFastMovingPrice: basket price anchor (spot if unset)
    no_incentive: np.ndarray      # bool: no miner has incentive, validators get the miner slot
    owner_earns: np.ndarray       # bool: the owner hotkey earned dividends at the last epoch
    miner_own: np.ndarray         # share of miner incentive staked on the miners' own hotkeys
    owner: list = field(default_factory=list)
    # beta baskets, one row per validator hotkey with a basket or queued credits
    basket_queue: np.ndarray = None    # (hotkeys, n) alpha queued in PendingBasketDeposits
    basket_alpha: np.ndarray = None    # (hotkeys, n) alpha the basket holds (escrow stake)
    basket_root: np.ndarray = None     # (hotkeys,) TAO in the basket's root slot
    basket_split: np.ndarray = None    # (hotkeys, n) share of a subnet's root credits per hotkey
    dereg_next: int | None = None  # netuid the chain would deregister next (may be unstarted)
    # globals
    root_tao: float = 0.0
    tao_weight: float = 0.0
    tao_issuance: float = 0.0
    moving_alpha: float = 0.0
    gate_bar: float = 0.0
    gate_exponent: float = 3.0
    bar_rank: int = 0
    basket_hotkeys: int = 0       # hotkeys in the basket queue (flush visits one per block)
    bar_quantile: float = 0.0
    immunity_period: int = 0
    tao_in_refund_block: int = 0
    registration_start_block: int = 0
    gamma_global: bool = False

    @property
    def n(self) -> int:
        return len(self.netuid)

    @property
    def issuance(self):
        """stake_utils.rs::get_alpha_issuance: alpha in + alpha out + alpha reservoir."""
        return self.x + self.alpha_out + self.alpha_reservoir

    def index(self, netuid: int) -> int:
        return int(np.nonzero(self.netuid == netuid)[0][0])


def dereg_order(st: ChainState) -> list[int]:
    """coinbase/root.rs::get_network_to_prune, extended to a full order.

    Candidates are all added non-root subnets (started or not) past their
    immunity at the next block; lowest moving price first (get_moving_alpha_price:
    1.0 for stable-mechanism subnets, U64F64 so negatives count as 0), ties go
    to the earliest registration.
    """
    period = st.globals["NetworkImmunityPeriod"]
    cands = []
    for n, s in st.subnets.items():
        if n == 0 or st.block + 1 < s["NetworkRegisteredAt"] + period:
            continue
        price = 1.0 if s["SubnetMechanism"] == 0 else max(s["SubnetMovingPrice"], 0.0)
        cands.append((price, s["NetworkRegisteredAt"], n))
    return [n for _, _, n in sorted(cands)]


def build(st: ChainState) -> Subnets:
    nets = sorted(n for n, s in st.subnets.items()
                  if n != 0 and s["FirstEmissionBlockNumber"] is not None)
    S = st.subnets
    g = st.globals

    def col(name, scale=1.0, dtype=float):
        return np.array([S[n][name] for n in nets], dtype=dtype) / scale if scale != 1.0 else \
            np.array([S[n][name] for n in nets], dtype=dtype)

    pending = np.array([
        S[n]["PendingServerEmission"] + S[n]["PendingValidatorEmission"] + S[n]["PendingRootAlphaDivs"]
        + S[n]["PendingOwnerCut"] + S[n]["PendingGammaEmission"]
        + st.pending_basket.get(n, 0) + st.unconverted_gamma.get(n, 0) for n in nets]) / RAO
    split = np.array([(list(S[n]["SubnetEmissionWeights"]) + [0] * 5)[:5] for n in nets]) / U64MAX
    staked = col("TotalAlphaStaked", RAO)
    div_stake = np.array([st.dividend_stake.get(n, 0) for n in nets]) / RAO
    gross = np.array([st.gross_divs.get(n, 0.0) for n in nets])
    nominator = np.array([st.nominator_divs.get(n, 0.0) for n in nets])
    take = np.where(gross > 0, 1.0 - nominator / np.where(gross > 0, gross, 1.0),
                    C.DEFAULT_DELEGATE_TAKE)
    # Root dividends lose the validator's take before they are queued for the basket
    # (run_coinbase.rs::distribute_dividends_and_incentives). Per subnet from the last
    # epoch's credits; subnets without any use the chain-wide average.
    r_net = np.array([st.root_divs.get(n, 0.0) for n in nets])
    r_gross = np.array([st.root_gross.get(n, 0.0) for n in nets])
    avg_take = 1.0 - r_net.sum() / r_gross.sum() if r_gross.sum() > 0 else C.DEFAULT_DELEGATE_TAKE
    root_take = np.where(r_gross > 0, 1.0 - r_net / np.where(r_gross > 0, r_gross, 1.0), avg_take)
    order = dereg_order(st)
    rank = {n: i + 1 for i, n in enumerate(order)}
    queue_m, alpha_m, root_v, split_m = _baskets(st, nets)
    return Subnets(
        block=st.block,
        netuid=np.array(nets),
        registered_at=col("NetworkRegisteredAt", dtype=np.int64),
        first_emission=col("FirstEmissionBlockNumber", dtype=np.int64),
        emit=np.array([S[n]["SubtokenEnabled"] and S[n]["NetworkRegistrationAllowed"] for n in nets]),
        emission_enabled=col("SubnetEmissionEnabled", dtype=bool),
        tempo=col("Tempo", dtype=np.int64),
        y=col("SubnetTAO", RAO), x=col("SubnetAlphaIn", RAO), w=col("SwapBalancer", 1e18),
        tao_reservoir=col("BalancerTaoReservoir", RAO), alpha_reservoir=col("BalancerAlphaReservoir", RAO),
        alpha_out=col("SubnetAlphaOut", RAO), protocol=col("SubnetProtocolAlpha", RAO),
        staked=staked, pending=pending, burned_counter=col("AlphaBurned", RAO),
        dividend_stake=np.where(div_stake > 0, div_stake, staked),
        validator_take=take,
        moving_price=col("SubnetMovingPrice"), halving_blocks=col("EMAPriceHalvingBlocks"),
        miner_burned=np.minimum(col("MinerBurned"), 1.0), root_prop=col("RootProp"),
        split=split,
        gamma=[[(t, v / U64MAX) for t, v in S[n]["SubnetGammaEmission"]] for n in nets],
        gamma_enabled=col("SubnetGammaEnabled", dtype=bool),
        fee=C.fee_fraction(col("FeeRate")),
        tao_in_emission=col("SubnetTaoInEmission", RAO), alpha_in_emission=col("SubnetAlphaInEmission", RAO),
        excess_tao=col("SubnetExcessTao", RAO), root_sell_tao=col("SubnetRootSellTao", RAO),
        locked=col("SubnetLocked", RAO),
        immune=np.array([n not in rank for n in nets]),
        dereg_rank=np.array([rank.get(n, 0) for n in nets]),
        last_epoch=col("LastEpochBlock", dtype=np.int64),
        pending_root=col("PendingRootAlphaDivs", RAO),
        root_take=root_take,
        no_incentive=np.array([not any(S[n]["Incentive"]) for n in nets]),
        miner_own=np.array([st.miner_own.get(n, 1.0) for n in nets]),
        owner_earns=np.array([S[n]["SubnetOwnerHotkey"] in st.earners.get(n, ()) for n in nets]),
        fast_price=np.array([S[n]["SubnetFastMovingPrice"] if S[n]["SubnetFastMovingPrice"]
                             else float(C.balancer_price(S[n]["SubnetAlphaIn"] / RAO, S[n]["SubnetTAO"] / RAO,
                                                         S[n]["SwapBalancer"] / 1e18)) for n in nets]),
        owner=[S[n]["SubnetOwner"] for n in nets],
        basket_queue=queue_m, basket_alpha=alpha_m, basket_root=root_v, basket_split=split_m,
        dereg_next=order[0] if order else None,
        root_tao=S[0]["SubnetTAO"] / RAO,
        tao_weight=g["TaoWeight"] / U64MAX,
        tao_issuance=g["TotalIssuance"] / RAO,
        moving_alpha=g["SubnetMovingAlpha"],
        gate_bar=g["EmissionGateBar"], gate_exponent=g["EmissionGateExponent"],
        bar_rank=g["EmissionBarRank"], bar_quantile=g["EmissionBarQuantile"],
        basket_hotkeys=st.basket_hotkeys,
        immunity_period=g["NetworkImmunityPeriod"],
        tao_in_refund_block=g["TaoInRefundDeploymentBlock"],
        registration_start_block=g["NetworkRegistrationStartBlock"],
        gamma_global=g["GammaEnabled"],
    )


def _baskets(st: ChainState, nets: list):
    """Per-hotkey basket matrices (see Subnets); rows: every hotkey with a basket,
    queued credits or root credits at the last epoch."""
    hks = sorted({h for h, _ in st.basket_queue} | {h for h, _ in st.root_credits}
                 | {h for h, _ in st.basket_holdings})
    hi, ni = {h: i for i, h in enumerate(hks)}, {n: j for j, n in enumerate(nets)}
    queue, alpha, credit = (np.zeros((len(hks), len(nets))) for _ in range(3))
    root = np.zeros(len(hks))
    for (h, n), v in st.basket_queue.items():
        if n in ni:
            queue[hi[h], ni[n]] = v / RAO
    for (h, n), v in st.basket_holdings.items():
        if n == 0:
            root[hi[h]] = v / RAO
        elif n in ni:
            alpha[hi[h], ni[n]] = v / RAO
    for (h, n), v in st.root_credits.items():
        if n in ni:
            credit[hi[h], ni[n]] = v
    # a subnet without credits at its last epoch: each hotkey's share of all credits
    overall = credit.sum(axis=1)
    overall = overall / overall.sum() if overall.sum() > 0 else np.full(len(hks), 1.0 / max(len(hks), 1))
    col = credit.sum(axis=0)
    split = np.where(col > 0, credit / np.where(col > 0, col, 1.0), overall[:, None])
    return queue, alpha, root, split
