"""Per-subnet metrics from the state at a block plus the no-trading simulation.

Formulas and the subtensor code paths they mirror are documented in DESIGN.md
(section "Metrics"); comments here only point at the non-obvious bits.
"""
from __future__ import annotations

import dataclasses
import logging
import math

import numpy as np

from . import chain as C
from . import simulate
from .model import Subnets
from .scale import ss58
from .util import Timer

log = logging.getLogger(__name__)
DAYS_PER_YEAR = 365.25

# Forecast horizons. The three of the original page keep their key names; any other
# horizon is named by its label (yield_per_3d, price_drop_12h, ...).
_UNIT_BLOCKS = {"b": 1, "m": 5, "h": 300, "d": C.BLOCKS_PER_DAY, "w": 7 * C.BLOCKS_PER_DAY}
_LEGACY_NAMES = {C.BLOCKS_PER_DAY: ("day", "one_day"),
                 7 * C.BLOCKS_PER_DAY: ("week", "one_week"),
                 28 * C.BLOCKS_PER_DAY: ("4week", "four_weeks")}
DEFAULT_HORIZONS = "1d,7d,28d"


@dataclasses.dataclass(frozen=True)
class Horizon:
    label: str        # as given, e.g. "7d"
    blocks: int

    @property
    def yield_name(self) -> str:    # yield_per_<name>, net_yield_per_<name>
        return _LEGACY_NAMES.get(self.blocks, (self.label,))[0]

    @property
    def drop_name(self) -> str:     # price_drop_<name>
        return _LEGACY_NAMES.get(self.blocks, (None, self.label))[1]


def parse_horizons(text: str) -> tuple[Horizon, ...]:
    """'1d,7d,28d' -> horizons sorted by length; units b(locks) m h d w."""
    out = {}
    for part in (p.strip().lower() for p in text.split(",") if p.strip()):
        num, unit = part[:-1], part[-1]
        if unit not in _UNIT_BLOCKS or not num.isdigit() or int(num) == 0:
            raise ValueError(f"bad horizon {part!r}: use a positive number and one of "
                             f"b, m, h, d, w (e.g. 1d,7d,28d)")
        blocks = int(num) * _UNIT_BLOCKS[unit]
        out.setdefault(blocks, Horizon(part, blocks))
    if not out:
        raise ValueError("no horizons given")
    if max(out) > 365 * C.BLOCKS_PER_DAY:
        raise ValueError("horizons longer than a year are not supported")
    return tuple(out[b] for b in sorted(out))


def is_forecast_key(key: str) -> bool:
    """Per-subnet keys that come from the simulation (any horizon)."""
    return key == "yield_4wpct" or (key != "yield_per_year" and key.startswith(
        ("yield_per_", "price_drop_", "net_yield_per_", "est_yield_per_")))


def forecast_keys(horizons) -> list:
    """Every per-subnet forecast key that forecast() produces for ``horizons``."""
    longest = horizons[-1]
    keys = [f"yield_per_{h.yield_name}" for h in horizons]
    keys += [f"price_drop_{h.drop_name}" for h in horizons]
    keys += [f"net_yield_per_{longest.yield_name}", f"est_yield_per_{longest.yield_name}",
             f"price_drop_{longest.drop_name}_no_root_sell",
             f"net_yield_per_{longest.yield_name}_no_root_sell"]
    if any(h.blocks == 28 * C.BLOCKS_PER_DAY for h in horizons):
        keys.append("yield_4wpct")
    return keys


@dataclasses.dataclass(frozen=True)
class Choices:
    """Modelling choices where the chain does not decide the answer (README "Choices")."""
    root_sell: float = 1.0               # fraction of root dividends claimed and sold
    alpha_held: str = "with-pending"     # or "staked-only": TotalAlphaStaked + protocol
    alpha_burned: str = "conservation"   # or "counter": AlphaAssets.AlphaBurned
    yield_base: str = "dividend-stake"   # or "all-staked": the original's base (all stake, no take)
    takeover_tao: float = 3000.0         # TH of the takeover columns
    miner_sell: str = "all"              # or "own-hotkey": only incentive staked on the miners' hotkeys
    basket_check: str = "chain"          # or "off": every queue flushed, no basket_flush.rs price checks

    def __post_init__(self):
        if not 0.0 <= self.root_sell <= 1.0:
            raise ValueError("root_sell must be within [0, 1]")
        for name, allowed in (("alpha_held", ("with-pending", "staked-only")),
                              ("alpha_burned", ("conservation", "counter")),
                              ("yield_base", ("dividend-stake", "all-staked")),
                              ("miner_sell", ("all", "own-hotkey")),
                              ("basket_check", ("chain", "off"))):
            if getattr(self, name) not in allowed:
                raise ValueError(f"{name} must be one of {allowed}")


def _apply_choices(sn: Subnets, choices: Choices) -> Subnets:
    if choices.alpha_held == "staked-only":
        z = np.zeros(sn.n)       # pending alpha, root dividends in the pipeline included, ignored
        sn = dataclasses.replace(sn, pending=z, pending_root=z,
                                 basket_queue=np.zeros_like(sn.basket_queue))
    if choices.miner_sell == "all":
        sn = dataclasses.replace(sn, miner_own=np.ones(sn.n))
    if choices.yield_base == "all-staked":
        # dtaostats.io: the validator slot net of root over all staked alpha, no take
        # (matches its yield_per_day to 1e-4 on the median subnet at block 9630140)
        sn = dataclasses.replace(sn, dividend_stake=sn.staked, validator_take=np.zeros(sn.n))
    return sn


@dataclasses.dataclass
class Forecast:
    """The simulated keys of one block, reusable for later blocks (meta.forecast_block)."""
    block: int
    netuids: tuple
    per_subnet: dict       # netuid -> {forecast key: value}
    summary: dict          # forecast scalars of the top level
    horizons: tuple


def forecast(sn: Subnets, step: int = simulate.DEFAULT_STEP, choices: Choices = Choices(),
             horizons: tuple = parse_horizons(DEFAULT_HORIZONS),
             max_step: int | None = simulate.DEFAULT_MAX_STEP) -> Forecast:
    """Run the no-trading simulation and derive every forecast key."""
    sn = _apply_choices(sn, choices)
    x, y, w = sn.x, sn.y, sn.w
    spot = C.balancer_price(x, y, w)
    sellable = sn.staked + sn.pending                 # held minus protocol alpha
    marks = tuple(h.blocks for h in horizons)
    with Timer("simulation (3 scenarios)", log):
        # Column semantics of the original: price drop "due to root selling", est. yield
        # "including miner sell pressure". Root dividends now sit in beta baskets and are
        # only sold when claimed: the headline scenarios assume the fraction
        # choices.root_sell of every epoch's root dividend is claimed and sold (default:
        # all, as on the original page); the "no_root_sell" variant keeps it all.
        base, miners, hold = simulate.run(sn, (
            simulate.Scenario(root_sell=choices.root_sell),
            simulate.Scenario(root_sell=choices.root_sell, miner_sell=True),
            simulate.Scenario(root_sell=0.0)), horizons=marks, step=step, max_step=max_step,
            basket_check=choices.basket_check == "chain")

    def drop(res, b):
        # a pool without a price (no alpha in it) has nothing to drop: 0, never null
        d = np.where(spot > 0, 1.0 - res.price[b] / np.where(spot > 0, spot, 1.0), 0.0)
        return np.where(np.abs(d) < 1e-9, 0.0, d)   # drop float noise of unchanged pools

    longest = horizons[-1]
    lb = longest.blocks
    cols = {}
    for h in horizons:
        cols[f"yield_per_{h.yield_name}"] = base.yield_factor[h.blocks] - 1.0
    for h in horizons:
        cols[f"price_drop_{h.drop_name}"] = drop(base, h.blocks)
    cols[f"net_yield_per_{longest.yield_name}"] = base.yield_factor[lb] * (1 - drop(base, lb)) - 1
    cols[f"est_yield_per_{longest.yield_name}"] = miners.yield_factor[lb] * (1 - drop(miners, lb)) - 1
    cols[f"price_drop_{longest.drop_name}_no_root_sell"] = drop(hold, lb)
    cols[f"net_yield_per_{longest.yield_name}_no_root_sell"] = \
        hold.yield_factor[lb] * (1 - drop(hold, lb)) - 1
    four_weeks = 28 * C.BLOCKS_PER_DAY
    if four_weeks in marks:     # the original JSON's key: estimated 4-week yield
        cols["yield_4wpct"] = miners.yield_factor[four_weeks] * (1 - drop(miners, four_weeks)) - 1
    per_subnet = {int(n): {k: _num(100.0 * v[i]) for k, v in cols.items()}
                  for i, n in enumerate(sn.netuid)}
    first = horizons[0].blocks
    locked_now = C.tao_left_after_selling(x, y, w, sellable).sum()
    summary = {"locked_increase_per_block": _num((base.tao_locked[first].sum() - locked_now) / first)}
    return Forecast(int(sn.block), tuple(int(n) for n in sn.netuid), per_subnet, summary, horizons)


def compute(sn: Subnets, step: int = simulate.DEFAULT_STEP, choices: Choices = Choices(),
            horizons: tuple = parse_horizons(DEFAULT_HORIZONS),
            fc: Forecast | None = None,
            max_step: int | None = simulate.DEFAULT_MAX_STEP) -> tuple[dict, dict, dict]:
    """Returns ({netuid: metrics}, summary scalars, chain parameters for "meta").
    ``fc``: a forecast to reuse (from an earlier block); simulated afresh if None or if
    the subnets have changed since."""
    if fc is None or fc.netuids != tuple(int(n) for n in sn.netuid) or fc.horizons != horizons:
        fc = forecast(sn, step, choices, horizons, max_step)
    sn = _apply_choices(sn, choices)
    x, y, w = sn.x, sn.y, sn.w
    price = np.where(x > 0, y / np.where(x > 0, x, 1), 0.0)       # legacy "price": TAO_in / alpha_in
    spot = C.balancer_price(x, y, w)                               # what swaps actually start at
    held = sn.staked + sn.protocol + sn.pending
    burned = sn.burned_counter if choices.alpha_burned == "counter" \
        else np.maximum(sn.alpha_out - held, 0.0)
    sellable = held - sn.protocol            # protocol-owned (chain-bought) alpha is never sold
    tao_locked = C.tao_left_after_selling(x, y, w, sellable)
    low_price = C.balancer_price(x + sellable, tao_locked, w)
    _, _, eq_price = C.equilibrium(x, y, w, held)

    # Dissolution (staking/remove_stake.rs::destroy_alpha_in_out_stakes*): the pool's TAO
    # is paid pro rata over staked alpha + protocol alpha, and - for subnets registered
    # after TaoInRefundDeploymentBlock - also over the pool's own alpha_in.
    unfavorable = sn.registered_at > sn.tao_in_refund_block
    dereg_base = sn.staked + sn.protocol + np.where(unfavorable, x, 0.0)
    liq_price = np.where(dereg_base > 0, y / np.maximum(dereg_base, 1e-12), 0.0)
    dereg_excess = _dereg_excess(x, y, w, sn.staked + sn.protocol, unfavorable)

    # Emission at this block (run_coinbase.rs::emit_to_subnets)
    issuance = sn.issuance
    alpha_emission = np.where(sn.emit, C.block_emission_for_issuance(issuance), 0.0)
    root_prop = np.where(sn.root_prop > 0, sn.root_prop,
                         C.root_proportion(sn.root_tao, sn.tao_weight, issuance))
    burn, recycle, owner, validator, miner = sn.split.T
    validator = np.where(sn.no_incentive, validator + miner, validator)   # see simulate.run
    miner = np.where(sn.no_incentive, 0.0, miner)
    root_share = C.root_emission_share(validator, root_prop)
    val_alpha = alpha_emission * (validator - root_share)
    tao_emission = sn.tao_in_emission + sn.excess_tao
    burn_frac = burn + recycle + miner * sn.miner_burned

    block = sn.block
    immune_left = (sn.registered_at + sn.immunity_period - block) / C.BLOCKS_PER_DAY
    age_days = (block - sn.registered_at) / C.BLOCKS_PER_DAY
    eligible = np.maximum(sn.alpha_out - sn.protocol - sn.burned_counter, 0.0)
    takeover_alpha = C.OWNER_TAKEOVER_SHARE * eligible
    takeover_tao = _tao_to_buy(x, y, w, takeover_alpha)
    th = takeover_columns(x, y, w, choices.takeover_tao)

    out = {}
    for i, netuid in enumerate(sn.netuid):
        pct = lambda v: _num(100.0 * v[i])
        f = fc.per_subnet[int(netuid)]
        out[int(netuid)] = {
            # --- keys of the original dtaostats.json (same names and units) ---
            "price": _num(price[i]),
            "trading_price": _num(spot[i]),
            "low_price": _num(low_price[i]),
            "tao_in": _num(y[i]),
            "alpha_in": _num(x[i]),
            "alpha_out": _num(sn.alpha_out[i]),
            "alpha_held": _num(held[i]),
            "alpha_burned": _num(burned[i]),
            "alpha_ratio": _num(x[i] / held[i]) if held[i] > 0 else None,
            "tao_locked": _num(tao_locked[i]),
            "tao_dereg_excess": _num(dereg_excess[i]),
            "liq_price": _num(liq_price[i]),
            "root_prop": _num(root_prop[i]),
            **({"yield_4wpct": f["yield_4wpct"]} if "yield_4wpct" in f else {}),
            "burnpct": _num(burn_frac[i]),
            # --- additions ---
            "registered_at": int(sn.registered_at[i]),
            "moving_price": _num(sn.moving_price[i]),
            "eq_price": _num(eq_price[i]),
            "balancer_weight_tao": _num(w[i]),
            "alpha_protocol": _num(sn.protocol[i]),
            "alpha_staked": _num(sn.staked[i]),
            "alpha_pending": _num(sn.pending[i]),
            "alpha_burned_counter": _num(sn.burned_counter[i]),
            "tao_emission": _num(tao_emission[i]),
            "tao_in_emission": _num(sn.tao_in_emission[i]),
            "alpha_in_emission": _num(sn.alpha_in_emission[i]),
            "chain_buy_tao": _num(sn.excess_tao[i]),
            "alpha_emission": _num(alpha_emission[i]),
            **{f"{k}_share": _num(v) for k, v in zip(
                ("burn", "recycle", "owner", "validator", "miner"), sn.split[i])},
            "gamma_share": _num(sum(f for _, f in sn.gamma[i])),
            "gamma_targets": " ".join(f"{t}:{f:.4f}" for t, f in sn.gamma[i]),
            "root_share": _num(root_share[i]),
            "miner_burn": pct(sn.miner_burned),
            "dividend_stake": _num(sn.dividend_stake[i]),
            "validator_take": _num(sn.validator_take[i]),
            **{k: v for k, v in f.items() if k != "yield_4wpct"},
            "yield_per_year": _num(100.0 * val_alpha[i] * (1.0 - sn.validator_take[i])
                                   * C.BLOCKS_PER_DAY * DAYS_PER_YEAR / sn.dividend_stake[i])
            if sn.dividend_stake[i] > 0 else None,
            "emitting": bool(sn.emit[i]),
            "immune": bool(sn.immune[i]),
            "immune_days_left": _num(max(immune_left[i], 0.0)),
            "dereg_rank": int(sn.dereg_rank[i]) or None,
            "dereg_unfavorable": bool(unfavorable[i]),
            "owner_lock_refund": bool(sn.registered_at[i] < sn.registration_start_block),
            "age_days": _num(age_days[i]),
            "takeover_possible": bool(block - sn.registered_at[i] >= C.ONE_YEAR_BLOCKS),
            "takeover_alpha": _num(takeover_alpha[i]),
            "takeover_tao": _num(takeover_tao[i]),
            "owner": ss58(sn.owner[i]),
            # --- takeover-simulation columns of the original CSV (see takeover_columns) ---
            **{k: (bool(v[i]) if v.dtype == bool else _num(v[i])) for k, v in th.items()},
        }

    alpha_value = lambda a: float((a * spot).sum())
    emission = C.block_emission_for_issuance(sn.tao_issuance)
    # Top-level scalars (the numbers of the original page's summary line)
    # (TAO in pools / locked are left out: they are sums of per-subnet fields.)
    summary = {
        "emission_per_block": _num(emission),
        "emission_per_day": _num(emission * C.BLOCKS_PER_DAY),
        "tao_injected_per_block": _num(sn.tao_in_emission.sum()),
        "chain_buy_per_block": _num(sn.excess_tao.sum()),
        "root_selling_per_block": _num(alpha_value(alpha_emission * root_share)),
        "root_claims_sold_last_block": _num(sn.root_sell_tao.sum()),
        "burned_per_block": _num(alpha_value(alpha_emission * burn_frac)),
        "alpha_burned_total": _num(burned.sum()),
        **fc.summary,
        "dereg_next": sn.dereg_next,
    }
    chain_info = {
        "subnets": int(sn.n),
        "emission_gate_bar": _num(sn.gate_bar),
        "root_tao": _num(sn.root_tao),
        "tao_weight": _num(sn.tao_weight),
        "tao_issuance": _num(sn.tao_issuance),
        "horizons": [h.label for h in horizons],
        "forecast_block": fc.block,
    }
    return out, summary, chain_info


def _num(v):
    """JSON-safe float (None for NaN/inf)."""
    if v is None:
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def takeover_columns(x, y, w, th: float) -> dict:
    """The TH ... underwater columns of the original dtaostats.csv for a budget of `th` TAO.

    Reverse-engineered from the original's output (docs/takeover-columns.md):
    t = TH/tao_in is split into phi = min(5 %, t) and stakef = t - phi; with
    a = (1 - phi)^(1/w), the inverse price factor of buying phi of the pool's alpha:
    X1 = a/(a + stakef), X2 = (1 + stakef)/(a + stakef), adebt = phi * alpha_in and
    abought = alpha_in * (1 - (1 - phi)^(1/(1-w))) * (X1/(1 + stakef))^(1/(2(1-w)))
    (at w = 0.5: alpha_in * (1 - a) * X1/(1 + stakef)); underwater = abought < adebt.
    These match the original's 128 rows to 1e-9. Its F and gain columns are not
    reproduced (see DESIGN.md).
    """
    t = th / np.where(y > 0, y, np.nan)
    phi = np.minimum(0.05, t)
    stakef = t - phi
    a = (1.0 - phi) ** (1.0 / w)
    x1 = a / (a + stakef)
    abought = x * (1.0 - (1.0 - phi) ** (1.0 / (1.0 - w))) \
        * (x1 / (1.0 + stakef)) ** (1.0 / (2.0 * (1.0 - w)))
    adebt = phi * x
    return {"TH": np.full(len(x), float(th)), "TH0f": t, "X1": x1, "X2": (1.0 + stakef) / (a + stakef),
            "stakef": stakef, "phi": phi, "adebt": adebt, "abought": abought,
            "underwater": abought < adebt}


def _dereg_excess(x, y, w, dereg_held, unfavorable):
    """Profit of buying alpha until spot = liquidation price, then having the subnet dissolved.

    Buying dx = x - x_eq costs y_eq - y and is worth dx * y_eq / held_eq at dissolution
    (held_eq = held + dx). That nets y - eq_price*held for a balancer pool with the
    equilibrium of chain.equilibrium. Zero when the pool already trades above the
    liquidation price, and always zero for subnets whose dissolution also counts
    alpha_in (buying then only dilutes the TAO per alpha).
    """
    x_eq, y_eq, p_eq = C.equilibrium(x, y, w, dereg_held)
    dx = x - x_eq
    gain = dx * y_eq / np.maximum(dereg_held + dx, 1e-12) - (y_eq - y)
    return np.where((dx > 0) & ~unfavorable, np.maximum(gain, 0.0), 0.0)


def _tao_to_buy(x, y, w, dx):
    """TAO needed to buy `dx` alpha out of the pool (inverse of alpha_out_for_tao), inf if dx >= x."""
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(dx < x, x / np.maximum(x - dx, 1e-12), np.inf)
        return y * (ratio ** ((1.0 - w) / w) - 1.0)
