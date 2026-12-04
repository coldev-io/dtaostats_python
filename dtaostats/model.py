"""Subtensor v497 economics in plain Python: the rules of the coinbase, pools and
dissolution, mirrored from the runtime (pallets/subtensor/src/coinbase, pallets/swap)."""

import math

TOTAL_SUPPLY = 21_000_000.0           # τ
HALF_SUPPLY = 10_500_000.0
MIN_WEIGHT, MAX_WEIGHT = 0.01, 0.99    # Balancer weight bounds
BAR_INTERVAL = 360                     # blocks between emission gate bar updates
U64_MAX = 2**64 - 1
OWNER_DEFAULT = (11_796 * U64_MAX // 65_535) / U64_MAX
VALIDATOR_DEFAULT = ((U64_MAX - 11_796 * U64_MAX // 65_535) // 2) / U64_MAX   # 0.41: root's baseline slot
SWAP_FEE = 33 / 65_535                 # default FeeRate


def block_emission(issuance: float, base: float = 1.0) -> float:
    """Per-block emission for an issuance: halves each time issuance crosses the next
    halving point (`get_block_emission_for_issuance`). Works for τ and for α."""
    if issuance >= TOTAL_SUPPLY:
        return 0.0
    residual = math.log2(1.0 / (1.0 - issuance / (2 * HALF_SUPPLY)))
    return base / 2 ** math.floor(residual)


def default_split():
    """[burn, recycle, owner, validator, miner] for subnets that never set one."""
    return [0.0, 0.0, OWNER_DEFAULT, VALIDATOR_DEFAULT, 1.0 - OWNER_DEFAULT - VALIDATOR_DEFAULT]


class Pool:
    """A subnet's Balancer pool: α reserve x, τ reserve y, τ-side weight w."""

    __slots__ = ("alpha", "tao", "w")

    def __init__(self, alpha: float, tao: float, w: float = 0.5):
        self.alpha, self.tao, self.w = alpha, tao, w

    @property
    def r(self) -> float:
        return (1.0 - self.w) / self.w

    def price(self) -> float:
        return self.r * self.tao / self.alpha if self.alpha > 0 else 0.0

    def tao_after_sell(self, alpha: float) -> float:
        return self.tao * (self.alpha / (self.alpha + alpha)) ** self.r

    def sell(self, alpha: float, fee: float = SWAP_FEE) -> float:
        """Sell α into the pool; returns τ paid out."""
        net = alpha * (1.0 - fee)
        tao_left = self.tao_after_sell(net)
        out = self.tao - tao_left
        self.alpha += net
        self.tao = tao_left
        return out

    def buy(self, tao: float, fee: float = 0.0) -> float:
        """Buy α with τ; returns α paid out (chain buys pay no fee)."""
        net = tao * (1.0 - fee)
        out = self.alpha * (1.0 - (self.tao / (self.tao + net)) ** (1.0 / self.r))
        self.alpha -= out
        self.tao += net
        return out

    def inject(self, tao: float, alpha: float) -> bool:
        """Add liquidity at the current price by moving the weights
        (`update_weights_for_added_liquidity`). False when the weights would leave
        their bounds (the runtime then parks it in a reservoir)."""
        x, y = self.alpha, self.tao
        q1 = (1.0 - self.w) * y * (x + alpha)
        q2 = self.w * x * (y + tao)
        w = q2 / (q1 + q2) if q1 + q2 > 0 else 0.5
        if not MIN_WEIGHT <= w <= MAX_WEIGHT:
            return False
        self.alpha, self.tao, self.w = x + alpha, y + tao, w
        return True


def root_proportion(root_tao: float, tao_weight: float, alpha_issuance: float) -> float:
    weighted = root_tao * tao_weight
    return weighted / (weighted + alpha_issuance) if weighted + alpha_issuance > 0 else 0.0


def gate_bar(shares, rank: int, quantile: float) -> float:
    """Emission gate bar θ (`maybe_update_emission_gate_bar`)."""
    positive = sorted((s for s in shares if s > 0), reverse=True)
    if not positive:
        return 0.0
    if rank > 0:
        return positive[min(rank, len(positive)) - 1]
    total = 0.0
    for s in positive:
        total += s
        if total >= quantile:
            return s
    return positive[-1]


def emission_shares(subnets, bar: float, exponent: float, recompute_bar: bool, rank: int, quantile: float):
    """Shares of block emission per netuid (`get_shares` + `get_subnet_block_emissions`):
    EMA prices, times (1 - miner burned), through the Hill gate, disabled subnets zeroed.
    Returns (shares, bar)."""
    eligible = [s for s in subnets if s["emits"]]
    total = sum(s["moving_price_used"] for s in eligible)
    shares = {s["netuid"]: (s["moving_price_used"] / total if total > 0 else 0.0) for s in eligible}
    weighted = {n: v * (1.0 - min(by["miner_burned"], 1.0)) for (n, v), by in zip(shares.items(), eligible)}
    wsum = sum(weighted.values())
    if wsum > 0:
        shares = {n: v / wsum for n, v in weighted.items()}
    if bar <= 0 or recompute_bar:
        bar = gate_bar(shares.values(), rank, quantile) or bar
    if bar > 0:
        gated = {n: (v / (1.0 + (bar / v) ** exponent) if v > 0 else 0.0) for n, v in shares.items()}
        gsum = sum(gated.values())
        if gsum > 0:
            shares = {n: v / gsum for n, v in gated.items()}
    enabled = {s["netuid"] for s in eligible if s["emission_enabled"]}
    if len(enabled) < len(eligible):
        esum = sum(v for n, v in shares.items() if n in enabled)
        shares = {n: (v / esum if n in enabled and esum > 0 else 0.0) for n, v in shares.items()}
    return shares, bar


def dereg_excess(pool: Pool, claims: float) -> float:
    """Best profit from buying α now and being paid at dissolution (older rule)."""
    def profit(spend):
        bought = pool.alpha * (1.0 - (pool.tao / (pool.tao + spend)) ** (1.0 / pool.r))
        return (pool.tao + spend) * bought / (claims + bought) - spend
    lo, hi = 0.0, 4.0 * max(pool.tao, 1e-9)
    for _ in range(200):
        a, b = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        if profit(a) < profit(b):
            lo = a
        else:
            hi = b
    return max(profit((lo + hi) / 2), 0.0)


def equilibrium(pool: Pool, claims: float, pool_alpha_claims: bool):
    """Trade after which spot price equals the dissolution payout per α:
    (α sold, τ received, price after); negative α means bought."""
    r = pool.r
    alpha = r * claims - pool.alpha if pool_alpha_claims else (r * claims - pool.alpha) / (1.0 + r)
    x = pool.alpha + alpha
    if x <= 0:
        return None
    y = pool.tao_after_sell(alpha)
    return alpha, pool.tao - y, r * y / x
