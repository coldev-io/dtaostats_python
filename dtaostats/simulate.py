"""Forecast: the v497 coinbase stepped forward K blocks at a time, nobody trading
(`hold`), or with miners and root dividends sold at every epoch (`sell`)."""

from dataclasses import dataclass, field

from .model import (BAR_INTERVAL, VALIDATOR_DEFAULT, Pool, block_emission, default_split,
                    emission_shares, root_proportion)

BLOCKS_PER_DAY = 7_200


@dataclass
class Horizon:
    blocks: int
    price: dict = field(default_factory=dict)            # netuid -> τ/α
    validator_alpha: dict = field(default_factory=dict)  # netuid -> α paid to validators and nominators
    tao_locked: float = 0.0                              # network total
    sold_tao: float = 0.0                                # τ from the scenario's sales


class _Subnet:
    """Mutable simulation state of one subnet."""

    def __init__(self, s: dict):
        self.netuid = s["netuid"]
        self.pool = Pool(s["alpha_in"], s["tao_in"], s["w_quote"] or 0.5)
        self.alpha_out = s["alpha_out"]
        self.reservoir = s["alpha_reservoir"]
        self.held = s["alpha_staked"] + s["alpha_protocol"] + pending(s)
        self.moving = s["moving_price"]
        self.dynamic = s["mechanism"] == 1
        self.first_emission = s["first_emission_block"]
        self.halving = s["ema_halving_blocks"]
        self.emits = (s["first_emission_block"] is not None and s["subtoken_enabled"]
                      and s["registration_allowed"])
        self.emission_enabled = s["emission_enabled"]
        self.miner_burned = min(s["miner_burned"], 1.0)
        weights = s["emission_weights"]
        self.split = [w / (2**64 - 1) for w in weights] if weights else default_split()
        self.gamma = s["gamma_shares"]
        self.tempo = s["tempo"] or 360
        self.next_epoch = s["last_epoch_block"] + self.tempo
        self.epoch_miner = s["pending_server"]
        self.epoch_root = s["pending_root"]
        self.epoch_gamma = s["pending_gamma"]
        self.validator_alpha = 0.0

    def view(self):
        return {"netuid": self.netuid, "emits": self.emits, "emission_enabled": self.emission_enabled,
                "miner_burned": self.miner_burned,
                "moving_price_used": self.moving if self.dynamic else 1.0}


def pending(s: dict) -> float:
    """α emitted to a subnet that has not reached a stake yet."""
    return (s["pending_server"] + s["pending_validator"] + s["pending_root"] + s["pending_owner"]
            + s["pending_gamma"] + s.get("pending_extra", 0.0))


def run(snapshot, horizons, scenario: str = "hold", step: int = 20):
    """Simulate `max(horizons)` blocks from `snapshot`; one Horizon per horizon."""
    g = snapshot.globals
    subnets = {n: _Subnet(s) for n, s in snapshot.subnets.items()}
    issuance, root_tao = g["total_issuance"], g["root_tao"]
    bar = g["gate_bar"]
    block, end = snapshot.block, snapshot.block + max(horizons)
    done, results, sold = 0, [], 0.0
    targets = sorted(set(horizons))
    while block < end:
        k = min(step, end - block, targets[0] - done if targets else step)
        recompute = (block // BAR_INTERVAL) != ((block + k) // BAR_INTERVAL)
        shares, bar = emission_shares([s.view() for s in subnets.values()], bar,
                                      g["gate_exponent"], recompute, g["bar_rank"], g["bar_quantile"])
        per_block = block_emission(issuance)
        issuance += per_block * k
        root_sells = sum(s.moving for s in subnets.values() if s.emits and s.dynamic) > 1.0
        for netuid, share in shares.items():
            _emit(subnets[netuid], share * per_block * k, k, root_tao, g["tao_weight"], root_sells)
        block += k
        done += k
        for s in subnets.values():
            if s.dynamic:
                _update_moving(s, block, k, g["moving_alpha"])
            while block >= s.next_epoch:
                tao = _epoch(s, subnets, scenario)
                sold += tao
                root_tao += tao if scenario == "sell" else 0.0
                s.next_epoch += s.tempo
        if targets and done == targets[0]:
            targets.pop(0)
            results.append(Horizon(
                done,
                {n: s.pool.price() for n, s in subnets.items()},
                {n: s.validator_alpha for n, s in subnets.items()},
                sum(s.pool.tao_after_sell(s.held) for s in subnets.values()),
                sold,
            ))
    return results


def _emit(s: _Subnet, tao_emission: float, k: int, root_tao: float, tao_weight: float, root_sells: bool):
    """One step of `emit_to_subnets` for one subnet: pool injection, chain buy, alpha out."""
    issuance = s.pool.alpha + s.alpha_out + s.reservoir
    alpha_emission = block_emission(issuance) * k
    price = s.pool.price()
    prop = root_proportion(root_tao, tao_weight, issuance)
    alpha_in = tao_emission / price if price > 0 else 0.0
    tao_in = tao_emission
    if alpha_in > prop * alpha_emission:
        alpha_in = prop * alpha_emission
        tao_in = alpha_in * price
    excess = tao_emission - tao_in
    if excess > 0:
        bought = s.pool.buy(excess)
        s.held += bought  # protocol α
    if not s.pool.inject(tao_in, alpha_in):
        s.reservoir += alpha_in
    burn, recycle, owner, validator, miner = s.split
    s.alpha_out += alpha_emission * (1.0 - recycle)
    s.held += alpha_emission * (1.0 - burn - recycle)
    root_alpha = min(alpha_emission * VALIDATOR_DEFAULT * prop, alpha_emission * validator)
    s.validator_alpha += alpha_emission * validator - root_alpha
    if root_sells:
        s.epoch_root += root_alpha
    else:
        s.alpha_out -= root_alpha
        s.held -= root_alpha
    s.epoch_miner += alpha_emission * miner
    s.epoch_gamma += alpha_emission * sum(share for _, share in s.gamma)


def _update_moving(s: _Subnet, block: int, k: int, moving_alpha: float):
    """`update_moving_price` applied k times at this step's price."""
    if s.first_emission is None:
        return
    since = block - (s.first_emission - 1)
    a = moving_alpha * since / (since + s.halving)
    target = min(s.pool.price(), 1.0)
    s.moving = target - (target - s.moving) * (1.0 - a) ** k


def _epoch(s: _Subnet, subnets: dict, scenario: str) -> float:
    """What an epoch moves through the pools: gamma conversions, and in `sell` the
    miners' and root's payouts. Returns τ received from the scenario's sales."""
    total_share = sum(share for _, share in s.gamma)
    for target, share in s.gamma:
        other = subnets.get(target)
        if other is None or total_share <= 0:
            continue
        alpha = s.epoch_gamma * share / total_share
        tao = s.pool.sell(alpha)
        s.held -= alpha
        other.pool.buy(tao)  # bought α is burned
    s.epoch_gamma = 0.0
    received = 0.0
    if scenario == "sell":
        alpha = s.epoch_miner * (1.0 - s.miner_burned) + s.epoch_root
        if alpha > 0 and s.pool.alpha > 0:
            received = s.pool.sell(alpha)
            s.held -= alpha
    s.epoch_miner = s.epoch_root = 0.0
    return received
