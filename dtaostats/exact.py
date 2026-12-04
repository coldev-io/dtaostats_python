"""The block hook of subtensor spec 498, in the runtime's own integer arithmetic.

`block_step(snap, block)` takes the state at the end of block `block - 1` (a snapshot) and
applies what `on_initialize` of `block` does to the pools and the emission counters:

  coinbase/block_step.rs  block_step
  coinbase/block_emission.rs  get_block_emission_for_issuance
  coinbase/subnet_emissions.rs  get_subnets_to_emit_to, get_shares (EMA price shares,
      MinerBurned reweighting, emission gate bar and Hill gate), get_subnet_block_emissions
  coinbase/run_coinbase.rs  get_subnet_terms, inject_and_maybe_swap, emit_to_subnets,
      get_network_root_sell_flag, drain_pending (epoch schedule)
  swap/pallet/{impls,balancer,swap_step}.rs  current_price, adjust_protocol_liquidity,
      update_weights_for_added_liquidity, the buy swap (exp_quote_base)
  staking/stake_utils.rs  update_moving_price, update_fast_moving_price, update_gamma_price
  coinbase/block_step.rs  update_root_prop

What an epoch itself pays out (Yuma, dividends, the basket queue, gamma conversion) is not
modelled here: a subnet whose epoch runs in the block is reported in `epochs`, and its
pending counters are drained as the chain drains them. `verify.py` compares the result
with the chain's own state at `block`.
"""
from __future__ import annotations

import copy

from .fixed import (
    I32F32, I96F32, PERQ, U64F64, U96F32, perq_from_rational, pow_ratio_scaled, safe_pow,
)

U64_MAX = (1 << 64) - 1
TOTAL_SUPPLY = 21_000_000_000_000_000
DEFAULT_BLOCK_EMISSION = 1_000_000_000
EMISSION_BAR_UPDATE_INTERVAL = 360
FAST_EMA_HALF_LIFE = 600
MIN_WEIGHT = PERQ // 100
DEFAULT_OWNER = (11_796 * U64_MAX) // 65_535
DEFAULT_VALIDATOR = (U64_MAX - DEFAULT_OWNER) // 2
MAX_PRICE_LIMIT = U64F64.safe_div(U64F64.from_int(1_000_000_000_000_000_000),
                                  U64F64.from_int(1_000_000_000))

# ln 2 / 600 as U64F64 (fast_moving_price_weight)
FAST_WEIGHT = U64F64.safe_div(U64F64.from_float(0.6931471805599453), U64F64.from_int(FAST_EMA_HALF_LIFE))


# -- block emission ----------------------------------------------------------------------
def _log2_i96f32(x: int):
    from .fixed import log2
    return log2(x, I96F32)


def block_emission_for_issuance(issuance: int) -> int:
    t = I96F32
    total = t.from_int(issuance)
    if total >= t.from_int(TOTAL_SUPPLY):
        return 0
    denom = t.mul(t.from_int(2), t.from_int(10_500_000_000_000_000))
    ratio = t.checked_div(total, denom)
    if ratio is None:
        return 0
    one = t.from_int(1)
    diff = one - ratio
    if diff < t.min:
        return 0
    inv = t.checked_div(one, diff)
    if inv is None:
        return 0
    residual = _log2_i96f32(inv)
    if residual is None:
        return 0
    floored = residual >> t.frac  # floor, then to u64
    floored = max(0, floored)
    mult = one
    for _ in range(floored):
        mult = t.mul(mult, t.from_int(2))
    pct = t.safe_div(one, mult)
    return max(0, t.mul(pct, t.from_int(DEFAULT_BLOCK_EMISSION)) >> t.frac)


# -- pool helpers ------------------------------------------------------------------------
def current_price(s: dict) -> int:
    """Swap::current_price as U64F64 bits."""
    if s["mechanism"] != 1:
        return U64F64.one
    x = s["alpha_in"]
    if x == 0:
        return 0
    y = s["tao_in"]
    q = s["balancer_quote"]
    w2 = U64F64.from_int(q)
    w1 = U64F64.from_int(PERQ - q)
    return U64F64.mul(U64F64.safe_div(w1, w2), U64F64.safe_div(U64F64.from_int(y), U64F64.from_int(x)))


def alpha_issuance(s: dict) -> int:
    return s["alpha_in"] + s["alpha_out"] + s["alpha_reservoir"]


def moving_price_u64f64(s: dict) -> int:
    if s["mechanism"] == 0:
        return U64F64.one
    return U64F64.from_fixed(s["moving_price"], I96F32)


def _mul_perq_round(parts: int, value: int) -> int:
    return (value * parts + PERQ // 2) // PERQ


def update_weights_for_added_liquidity(q: int, tao_reserve: int, alpha_reserve: int,
                                       tao_delta: int, alpha_delta: int):
    """Balancer::update_weights_for_added_liquidity; None when the weight leaves range."""
    new_tao = tao_reserve + tao_delta
    new_alpha = alpha_reserve + alpha_delta
    q1 = _mul_perq_round(PERQ - q, tao_reserve * new_alpha)
    q2 = _mul_perq_round(q, alpha_reserve * new_tao)
    qs = q1 + q2
    new_q = perq_from_rational(q2, qs) if qs != 0 else perq_from_rational(1, 2)
    if (PERQ - new_q) >= MIN_WEIGHT and new_q >= MIN_WEIGHT:
        return new_q
    return None


def adjust_protocol_liquidity(s: dict, tao_delta: int, alpha_delta: int) -> tuple[int, int]:
    pend_tao = s["tao_reservoir"] + tao_delta
    pend_alpha = s["alpha_reservoir"] + alpha_delta
    for t_add, a_add, keep_t, keep_a in (
        (pend_tao, pend_alpha, 0, 0),
        (0, pend_alpha, pend_tao, 0),
        (pend_tao, 0, 0, pend_alpha),
    ):
        nq = update_weights_for_added_liquidity(s["balancer_quote"], s["tao_in"], s["alpha_in"], t_add, a_add)
        if nq is not None:
            s["tao_reservoir"] = keep_t
            s["alpha_reservoir"] = keep_a
            s["balancer_quote"] = nq
            return t_add, a_add
    s["tao_reservoir"] = pend_tao
    s["alpha_reservoir"] = pend_alpha
    return 0, 0


def _exp_scaled(q: int, x: int, dx: int, base_quote: bool) -> int:
    x_plus = x + dx if dx >= 0 else max(0, x + dx)
    if x_plus == 0:
        return 0
    w1 = PERQ - q
    w2 = q
    if base_quote:
        r = pow_ratio_scaled(x, x_plus, w1, w2, 256, PERQ)
    else:
        r = pow_ratio_scaled(x, x_plus, w2, w1, 256, PERQ)
    if r is None or r > U64_MAX:
        return 0
    res = U64F64.safe_div(U64F64.from_int(r), U64F64.from_int(PERQ))
    if dx >= 0:
        res = min(res, U64F64.one)
    return res


def buy_alpha(s: dict, tao: int, fee_rate: int | None = None) -> tuple[int, int, int]:
    """swap_tao_for_alpha with no price limit: returns (tao_in, alpha_out, fee)."""
    fee = 0 if fee_rate is None else U64F64.to_int(U64F64.mul(
        U64F64.from_int(tao), U64F64.safe_div(U64F64.from_int(fee_rate), U64F64.from_int(65_535))))
    dy = tao - fee
    e = _exp_scaled(s["balancer_quote"], s["tao_in"], dy, False)
    one = U64F64.one
    dx = U64F64.to_int(U64F64.mul(U64F64.from_int(s["alpha_in"]), U64F64.sub(one, e)))
    s["alpha_in"] -= dx
    s["alpha_out"] += dx
    s["tao_in"] += dy
    s["volume"] += tao
    return dy, dx, fee


def sell_alpha(s: dict, alpha: int, fee_rate: int | None = None) -> tuple[int, int, int]:
    """swap_alpha_for_tao with no price limit: returns (alpha_in, tao_out, fee in alpha)."""
    fee = 0 if fee_rate is None else U64F64.to_int(U64F64.mul(
        U64F64.from_int(alpha), U64F64.safe_div(U64F64.from_int(fee_rate), U64F64.from_int(65_535))))
    dx = alpha - fee
    e = _exp_scaled(s["balancer_quote"], s["alpha_in"], dx, True)
    dy = U64F64.to_int(U64F64.mul(U64F64.from_int(s["tao_in"]), U64F64.sub(U64F64.one, e)))
    s["alpha_in"] += dx
    s["alpha_out"] -= dx
    s["tao_in"] -= dy
    s["volume"] += dy
    return dx, dy, fee


# -- the swap engine with a price limit (swap/pallet/swap_step.rs) --------------------------
GAMMA_EMISSION_MAX_SLIPPAGE_BPS = 200
TAO_USD_PRICE_MAX_AGE = 300
TAO_USD_PRICE_MAX_STEP_PARTS = 66_000  # Perbill
MIN_GAMMA_AMOUNT = 100_000_000


def _price_after(q: int, alpha: int, tao: int) -> int:
    w2 = U64F64.from_int(q)
    w1 = U64F64.from_int(PERQ - q)
    return U64F64.mul(U64F64.safe_div(w1, w2), U64F64.safe_div(U64F64.from_int(tao), U64F64.from_int(alpha)))


def _fee(amount: int, fee_rate: int, drop: bool) -> int:
    if drop:
        return 0
    return U64F64.to_int(U64F64.mul(U64F64.from_int(amount),
                                    U64F64.safe_div(U64F64.from_int(fee_rate), U64F64.from_int(65_535))))


def _delta_in_to_limit(s: dict, buy: bool, current: int, limit: int) -> int:
    q = s["balancer_quote"]
    if buy:  # calculate_quote_delta_in: T * ((limit / current)^w1 - 1)
        num, den, w, reserve = limit, current, PERQ - q, s["tao_in"]
    else:  # calculate_base_delta_in: A * ((current / limit)^w2 - 1)
        num, den, w, reserve = current, limit, q, s["alpha_in"]
    r = pow_ratio_scaled(num, den, w, PERQ, 1024, PERQ)
    if r is None:
        return 0
    e = U64F64.from_int(min(r, U64_MAX))
    frac = U64F64.sub(U64F64.safe_div(e, U64F64.from_int(PERQ)), U64F64.one)
    return U64F64.to_int(U64F64.mul(U64F64.from_int(reserve), frac))


def swap_quote(s: dict, buy: bool, amount: int, limit_rao: int, drop_fees: bool):
    """(delta_in, delta_out, fee) of a swap of `amount` with a price limit in rao per alpha,
    or None where the runtime returns an error. Nothing is applied."""
    limit = U64F64.safe_div(U64F64.from_int(limit_rao), U64F64.from_int(1_000_000_000))
    current = current_price(s)
    if buy and not current < limit or (not buy) and not current > limit:
        return None  # PriceLimitExceeded
    fee = _fee(amount, s["fee_rate"], drop_fees)
    req = amount - fee
    q = s["balancer_quote"]
    if buy:
        e = _exp_scaled(q, s["tao_in"], req, False)
        out = U64F64.to_int(U64F64.mul(U64F64.from_int(s["alpha_in"]), U64F64.sub(U64F64.one, e)))
        target = _price_after(q, max(s["alpha_in"] - out, 0), s["tao_in"] + req)
        closer = target <= limit
    else:
        e = _exp_scaled(q, s["alpha_in"], req, True)
        out = U64F64.to_int(U64F64.mul(U64F64.from_int(s["tao_in"]), U64F64.sub(U64F64.one, e)))
        target = _price_after(q, s["alpha_in"] + req, max(s["tao_in"] - out, 0))
        closer = target >= limit
    if closer:
        delta_in = req
    else:
        delta_in = _delta_in_to_limit(s, buy, current, limit)
        fr = 0 if drop_fees else s["fee_rate"]
        fee = U64F64.to_int(U64F64.mul(U64F64.from_int(delta_in), U64F64.safe_div(
            U64F64.from_int(fr), U64F64.sub(U64F64.from_int(65_535), U64F64.from_int(fr)))))
        if buy:
            e = _exp_scaled(q, s["tao_in"], delta_in, False)
            out = U64F64.to_int(U64F64.mul(U64F64.from_int(s["alpha_in"]), U64F64.sub(U64F64.one, e)))
        else:
            e = _exp_scaled(q, s["alpha_in"], delta_in, True)
            out = U64F64.to_int(U64F64.mul(U64F64.from_int(s["tao_in"]), U64F64.sub(U64F64.one, e)))
    if delta_in and not out:
        return None  # ReservesTooLow
    return delta_in, out, fee


def _apply_buy(s: dict, delta_in: int, out: int, amount: int) -> None:
    s["alpha_in"] -= out
    s["alpha_out"] += out
    s["tao_in"] += delta_in
    s["volume"] += amount


def _apply_sell(s: dict, delta_in: int, out: int) -> None:
    s["alpha_in"] += delta_in
    s["alpha_out"] -= delta_in
    s["tao_in"] -= out
    s["volume"] += out


def tao_usd_price(state: dict | None, now: int):
    if state is None or now - state["fed_at"] > TAO_USD_PRICE_MAX_AGE:
        return None
    step = -((-TAO_USD_PRICE_MAX_STEP_PARTS * state["accepted"]) // 1_000_000_000)
    return min(state["accepted"] + step * max(0, now - state["fed_at"]), state["feed"])


def _limit(price: int, bps: int) -> int:
    v = U64F64.safe_div(U64F64.mul(price, U64F64.from_int(bps)), U64F64.from_int(10_000))
    return U64F64.to_int(U64F64.mul(v, U64F64.from_int(1_000_000_000)))


def mint_gamma_emission_share(subnets: dict, g: dict, netuid: int, target: int, block: int) -> dict | None:
    """subnets/gamma.rs mint_gamma_emission_share, all-or-nothing like its storage layer.
    Returns what it did, or None when it failed (state untouched)."""
    s = subnets[netuid]
    unconverted = s["unconverted"].get(str(target), 0)
    t = subnets.get(target)
    if not unconverted or t is None or not s["subtoken"] or not t["subtoken"]:
        return None
    if not (g.get("gamma_enabled") and t["gamma_enabled"]):
        return None
    if s["fast_price"] is None or t["fast_price"] is None:
        return None  # SlippageTooHigh
    bps = GAMMA_EMISSION_MAX_SLIPPAGE_BPS
    spot_s, spot_t = current_price(s), current_price(t)
    floor = _limit(max(s["fast_price"], spot_s), 10_000 - bps)
    ceiling = _limit(min(t["fast_price"], spot_t), 10_000 + bps)
    # get_max_amount_add(target, ceiling): a simulated buy of 1000 x SubnetTAO
    sim = swap_quote(t, True, min(t["tao_in"] * 1000, U64_MAX), ceiling, False)
    if sim is None:
        return None
    max_add = sim[0] + sim[2]
    room = U64F64.to_int(U64F64.safe_div(U64F64.from_int(max_add), spot_s))
    room = min(room, s["alpha_in"] * 1000)
    mark = min(t["gamma_price"], spot_t)
    usd = tao_usd_price(g.get("tao_usd"), block)
    work_s, work_t = dict(s), dict(t)
    amount = min(unconverted, room)
    sale = swap_quote(work_s, False, amount, floor, False)
    if sale is None:
        return None
    a_in, tao_out, fee = sale
    _apply_sell(work_s, a_in, tao_out)
    if fee:  # settle_alpha_fee_to_author: the fee alpha sold fee-free, its TAO to the author
        f = swap_quote(work_s, False, fee, 1000, True)
        if f is None:
            return None
        _apply_sell(work_s, f[0], f[1])
    buy = swap_quote(work_t, True, tao_out, 1_000_000_000_000_000_000, False)
    if buy is None:
        return None
    b_in, alpha, b_fee = buy
    if b_in + b_fee != tao_out:
        return None  # SlippageTooHigh (a refund)
    _apply_buy(work_t, b_in, alpha, tao_out)
    value = U64F64.to_int(U64F64.mul(mark, U64F64.from_int(alpha)))
    if usd is None:
        return None  # TaoUsdPriceUnavailable
    gamma = min(value * usd // 1_000_000_000, U64_MAX)
    if gamma < MIN_GAMMA_AMOUNT:
        return None  # AmountTooLow
    work_t["alpha_burned"] += alpha
    work_s["unconverted"] = dict(s["unconverted"])
    work_s["unconverted"][str(target)] = unconverted - (a_in + fee)
    subnets[netuid].update(work_s)
    subnets[target].update({k: v for k, v in work_t.items() if k != "unconverted"})
    return {"alpha_sold": a_in + fee, "tao": tao_out, "alpha_burned": alpha, "gamma": gamma}


# -- emission shares -----------------------------------------------------------------------
def subnets_to_emit_to(subnets: dict, order: list[int]) -> list[int]:
    return [n for n in order if n != 0 and subnets[n]["first_emission"] is not None
            and subnets[n]["subtoken"] and subnets[n]["reg_allowed"]]


def get_shares(subnets: dict, emit: list[int], g: dict, block: int) -> dict[int, int]:
    zero, one = 0, U64F64.one
    total = 0
    mp = {}
    for n in emit:
        mp[n] = moving_price_u64f64(subnets[n])
        total = U64F64.add(total, mp[n])
    price_shares = {n: (U64F64.checked_div(mp[n], total) or 0) for n in emit}
    weighted = {}
    for n in emit:
        burned = min(U64F64.from_fixed(subnets[n]["miner_burned"], U96F32), one)
        weighted[n] = U64F64.mul(price_shares[n], U64F64.sub(one, burned))
    tw = 0
    for v in weighted.values():
        tw = U64F64.add(tw, v)
    shares = {n: U64F64.safe_div(v, tw) for n, v in weighted.items()} if tw > zero else dict(price_shares)
    # maybe_update_emission_gate_bar
    bar = g["gate_bar"]
    if not (bar > zero and block % EMISSION_BAR_UPDATE_INTERVAL != 0):
        srt = sorted(shares.values(), reverse=True)
        rank = g["bar_rank"]
        pos = [v for v in srt if v > zero]
        if rank > 0:
            theta = pos[rank - 1] if len(pos) >= rank else (pos[-1] if pos else zero)
        else:
            cum = 0
            theta = 0
            for v in srt:
                cum = U64F64.add(cum, v)
                theta = v
                if cum >= g["bar_quantile"]:
                    break
        if theta > zero:
            g["gate_bar"] = theta
    # apply_emission_gate
    theta = g["gate_bar"]
    if theta > zero:
        h = g["gate_exponent"]
        ungated = dict(shares)
        for n, v in shares.items():
            if v <= zero:
                continue
            ratio = U64F64.safe_div(theta, v)
            gate = U64F64.safe_div(one, U64F64.add(one, safe_pow(ratio, h)))
            shares[n] = U64F64.mul(v, gate)
        t2 = 0
        for v in shares.values():
            t2 = U64F64.add(t2, v)
        if t2 > zero:
            shares = {n: U64F64.safe_div(v, t2) for n, v in shares.items()}
        else:
            shares = ungated
    return shares


def subnet_block_emissions(subnets: dict, emit: list[int], g: dict, block: int,
                           block_emission: int) -> tuple[dict[int, int], dict[int, int]]:
    shares = get_shares(subnets, emit, g, block)
    has_disabled = any(not subnets[n]["emission_enabled"] for n in emit)
    enabled_sum = 0
    for n in emit:
        if subnets[n]["emission_enabled"]:
            enabled_sum = U64F64.add(enabled_sum, shares[n])
    be = U64F64.from_int(block_emission)
    out = {}
    final_shares = {}
    for n in sorted(emit):
        sh = shares[n]
        if has_disabled:
            sh = U64F64.safe_div(sh, enabled_sum) if (subnets[n]["emission_enabled"] and enabled_sum > 0) else 0
        final_shares[n] = sh
        out[n] = U96F32.from_fixed(U64F64.mul(be, sh), U64F64)
    return out, final_shares


def tao_weight(g: dict) -> int:
    return U96F32.safe_div(U96F32.from_int(g["tao_weight"]), U96F32.from_int(U64_MAX))


def root_proportion(s: dict, root_tao: int, tw: int) -> int:
    weighted = U96F32.mul(U96F32.from_int(root_tao), tw)
    v = U96F32.checked_div(weighted, U96F32.add(weighted, U96F32.from_int(alpha_issuance(s))))
    return 0 if v is None else v


def weight_fixed(w: int) -> int:
    return U96F32.safe_div(U96F32.from_int(w), U96F32.from_int(U64_MAX))


V0_FIXED = weight_fixed(DEFAULT_VALIDATOR)


def root_emission_share(s: dict, root_tao: int, tw: int) -> int:
    weighted = U96F32.mul(U96F32.from_int(root_tao), tw)
    v = U96F32.checked_div(weighted, U96F32.add(weighted, U96F32.from_int(alpha_issuance(s))))
    baseline = U96F32.mul(0 if v is None else v, V0_FIXED)
    ew = s["emission_weights"]
    vslot = weight_fixed(ew[3] if len(ew) > 3 else 0)
    return min(baseline, vslot)


# -- epoch schedule ----------------------------------------------------------------------
def should_run_epoch(s: dict, block: int) -> bool:
    tempo = s["tempo"]
    if tempo == 0:
        return False
    pend = s["pending_epoch_at"]
    if pend > 0 and block >= pend:
        return True
    if s["blocks_since_step"] > tempo:
        return True
    return max(0, block - s["last_epoch"]) >= tempo


def drain_pending(subnets: dict, order: list[int], g: dict, block: int) -> list[int]:
    nonroot = [n for n in order if n != 0]
    cap = g["max_epochs_per_block"]
    due_null = next((n for n in nonroot if subnets[n]["consensus"] == 1 and should_run_epoch(subnets[n], block)), None)
    slot_order = nonroot
    if due_null is not None:
        slot_order = [due_null] + [n for n in nonroot if n != due_null]
        cap = min(cap, 1)
    ran = []
    run_count = 0
    for n in slot_order:
        s = subnets[n]
        tempo = s["tempo"]
        s["blocks_since_step"] = min(s["blocks_since_step"] + 1, tempo + 1)
        if not should_run_epoch(s, block):
            continue
        if run_count >= cap:
            s["pending_epoch_at"] = block + 1
            continue
        s["blocks_since_step"] = 0
        ran.append(n)
        run_count += 1
        s["last_epoch"] = block
        s["pending_epoch_at"] = 0
    return ran


def allot_gamma_emission(s: dict) -> None:
    """subnets/gamma.rs allot_gamma_emission: the epoch moves the pending gamma alpha to the
    shares' unconverted balances; the rounding remainder stays pending."""
    pending = s["pending_gamma"]
    total = min(sum(v for _, v in s["gamma_shares"]), U64_MAX)
    if pending == 0 or total == 0:
        return
    allotted = 0
    unconv = s.setdefault("unconverted", {})
    for target, share in s["gamma_shares"]:
        a = min(pending * share // total, U64_MAX)
        unconv[str(target)] = unconv.get(str(target), 0) + a
        allotted += a
    s["pending_gamma"] = pending - allotted


# -- moving prices --------------------------------------------------------------------------
def update_moving_price(s: dict, block: int, moving_alpha_i96: int) -> None:
    spot = current_price(s)
    fe = s["first_emission"]
    if fe is not None:
        start_call = max(0, fe - 1)
        b = U64F64.from_int(max(0, block - start_call))
        halving = s["ema_halving"]
        ma = U64F64.from_fixed(moving_alpha_i96, I96F32)
        alpha = U64F64.mul(ma, U64F64.safe_div(b, U64F64.add(b, U64F64.from_int(halving))))
        oma = U64F64.sub(U64F64.one, alpha)
        cur = U64F64.mul(alpha, min(spot, U64F64.one))
        mov = U64F64.mul(oma, moving_price_u64f64(s))
        s["moving_price"] = I96F32.from_fixed(U64F64.add(cur, mov), U64F64)
    fast = s["fast_price"]
    if fast is None:
        s["fast_price"] = spot
    elif spot >= fast:
        s["fast_price"] = U64F64.add(fast, U64F64.mul(U64F64.sub(spot, fast), FAST_WEIGHT))
    else:
        s["fast_price"] = U64F64.sub(fast, U64F64.mul(U64F64.sub(fast, spot), FAST_WEIGHT))


def update_gamma_price(s: dict) -> None:
    spot = current_price(s)
    p = s["gamma_price"]
    rise = min(U64F64.sub(spot, p), p)
    if p == 0:
        s["gamma_price"] = spot
    else:
        s["gamma_price"] = min(U64F64.add(p, U64F64.mul(rise, FAST_WEIGHT)), spot)


# -- the block hook -------------------------------------------------------------------------
def block_step(snap: dict, block: int | None = None, inplace: bool = False) -> dict:
    """Apply block `block`'s on_initialize to `snap` (state at block-1). Returns a report."""
    st = snap if inplace else copy.deepcopy(snap)
    g = st["globals"]
    subnets = st["subnets"]
    if block is None:
        block = st["block"] + 1
    from .chain import netuid_order
    order = netuid_order(subnets.keys())
    emission = block_emission_for_issuance(g["total_issuance"])
    g["total_issuance"] += emission
    nonroot = [n for n in order if n != 0]
    emit = subnets_to_emit_to(subnets, nonroot)
    emissions, shares = subnet_block_emissions(subnets, emit, g, block, emission)
    total_ema = 0
    for n in emit:
        total_ema = U64F64.add(total_ema, moving_price_u64f64(subnets[n]))
    root_sell = total_ema > U64F64.one
    root_tao = subnets[0]["tao_in"] if 0 in subnets else 0
    tw = tao_weight(g)
    # get_subnet_terms (all before any injection)
    terms = {}
    for n in sorted(emissions):
        s = subnets[n]
        tao_em = emissions[n]
        a_em = U96F32.from_int(block_emission_for_issuance(alpha_issuance(s)))
        price = U96F32.from_fixed(current_price(s), U64F64)
        tao_in_i = tao_em
        alpha_in_i = U96F32.checked_div(tao_em, price)
        alpha_in_i = 0 if alpha_in_i is None else alpha_in_i
        cap = U96F32.mul(root_proportion(s, root_tao, tw), a_em)
        if alpha_in_i > cap:
            alpha_in_i = cap
            tao_in_i = U96F32.mul(alpha_in_i, price)
        excess = U96F32.sub(tao_em, tao_in_i)
        terms[n] = (tao_in_i, alpha_in_i, a_em, excess)
    report = {"block": block, "emission": emission, "root_sell": root_sell, "subnets": {}}
    # inject_and_maybe_swap
    for n in emit:
        s = subnets[n]
        tao_in_i, alpha_in_i, a_em, excess = terms.get(n, (0, 0, 0, 0))
        t_in = U96F32.to_int(tao_in_i)
        a_in = U96F32.to_int(alpha_in_i)
        t_swap = U96F32.to_int(excess)
        s["excess_tao"] = 0
        s["tao_in_emission"] = 0
        bought = 0
        if t_swap > 0:
            paid_in, bought, _ = buy_alpha(s, t_swap)
            s["protocol_alpha"] += bought
            s["excess_tao"] = paid_in
        pat, paa = adjust_protocol_liquidity(s, t_in, a_in)
        s["alpha_in_emission"] = paa
        s["alpha_in"] += paa
        if pat:
            s["tao_in_emission"] = pat
            s["tao_in"] += pat
        report["subnets"][n] = {"share": shares.get(n, 0), "tao_emission": emissions.get(n, 0),
                                "tao_injected": pat, "alpha_injected": paa, "chain_buy_tao": t_swap,
                                "chain_buy_alpha": bought}
    # alpha out and its split
    for n in emit:
        s = subnets[n]
        a_out = terms.get(n, (0, 0, 0, 0))[2]
        created = U96F32.to_int(a_out)
        s["alpha_out_emission"] = created
        s["alpha_out"] += created
        ew = list(s["emission_weights"]) + [0] * 5

        def share(i, _a=a_out, _ew=ew):
            return U96F32.mul(_a, weight_fixed(_ew[i]))

        burn = share(0)
        if burn > 0:
            s["alpha_burned"] += U96F32.to_int(burn)
        rec = share(1)
        if rec > 0:
            r = U96F32.to_int(rec)
            s["alpha_out"] -= r
            s["alpha_recycled"] += r
        owner = share(2)
        if owner > 0:
            s["pending_owner"] += U96F32.to_int(owner)
            s["owner_cut_accrued"] += U96F32.to_int(owner)
        val = share(3)
        server = share(4)
        rshare = root_emission_share(s, root_tao, tw)
        root_alpha = min(U96F32.mul(a_out, rshare), val)
        pend_val = U96F32.sub(val, root_alpha)
        s["pending_server"] += U96F32.to_int(server)
        gsh = min(sum(v for _, v in s["gamma_shares"]), U64_MAX)
        if gsh > 0:
            s["pending_gamma"] += U96F32.to_int(U96F32.mul(a_out, weight_fixed(min(gsh, U64_MAX))))
        s["pending_validator"] += U96F32.to_int(pend_val)
        ra = U96F32.to_int(root_alpha)
        if root_sell:
            s["pending_root"] += ra
        elif ra:
            s["alpha_out"] -= ra
            s["alpha_recycled"] += ra
        report["subnets"][n].update({"alpha_emission": created, "root_alpha": ra,
                                     "validator_alpha": U96F32.to_int(pend_val),
                                     "miner_alpha": U96F32.to_int(server)})
    # drain_pending: epochs. Their payout is not modelled; the counters drain as on chain.
    ran = drain_pending(subnets, order, g, block)
    report["gamma"] = []
    for n in sorted(ran):  # distribute_emissions_to_subnets walks a BTreeMap
        s = subnets[n]
        for k in ("pending_server", "pending_validator", "pending_root", "pending_owner"):
            s[k] = 0
        allot_gamma_emission(s)
        for target, _ in s["gamma_shares"]:
            done = mint_gamma_emission_share(subnets, g, n, target, block)
            report["gamma"].append({"netuid": n, "target": target, "result": done})
    report["epochs"] = ran
    # moving prices, then root prop
    for n in nonroot:
        if subnets[n]["mechanism"] == 1:
            update_moving_price(subnets[n], block, g["moving_alpha"])
    for n in nonroot:
        update_gamma_price(subnets[n])
    for n in subnets_to_emit_to(subnets, nonroot):
        subnets[n]["root_prop"] = root_proportion(subnets[n], root_tao, tw)
    st["block"] = block
    g["block"] = block
    report["state"] = st
    return report
