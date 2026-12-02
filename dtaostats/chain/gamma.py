"""v497 epoch gamma. Allotment precedes the storage transaction for each target."""

from copy import deepcopy

from .amm import Pool, spot, swap_fill
from .fixed import I64_MAX, Q64, U64_MAX, U128_MAX, udiv, umul
from .phases import STEP, common, missing


class _Refused(Exception):
    """A dispatch error rolls back one pair (subnets/gamma.rs:269-271)."""


class _Unread(Exception):
    """An input needed inside the pair's storage layer was not captured."""


def _read(table, key):
    """Distinguish an observed OptionQuery None from unrecorded state (gamma.rs:62-77,181-214)."""
    if key not in table or isinstance(table[key], dict) and "missing" in table[key]:
        raise _Unread(str(key))
    return table[key]


def _pool(row):
    """sw/impls.rs:22-35, sw/balancer.rs:220-228."""
    return Pool(*(_read(row, k) for k in ("SubnetTAO", "SubnetAlphaIn", "SwapBalancer")))


def gamma_quote(block, target, alpha_rao, oracle, *, gamma_enabled):
    """subnets/gamma.rs:20-27,130-149, tao_usd_price.rs:9-26, staking/claim_root.rs:139-149.

    target is the PRE-TRADE row. Oracle None means captured absence. Evaluate at H+1.
    """
    height = block + 1
    result = dict(block=height, phase=STEP, error=None)
    if not target["NetworksAdded"]:
        return result | {"error": "SubnetNotExists"}
    if not target["SubtokenEnabled"]:
        return result | {"error": "SubtokenDisabled"}
    if not gamma_enabled or not target["SubnetGammaEnabled"]:
        return result | {"error": "GammaDisabled"}
    mark = min(_read(target, "SubnetGammaPrice"), spot(target["SubnetMechanism"], _pool(target)))
    value = umul(mark, alpha_rao * Q64, 64) >> 64
    result.update(mark_q64=mark, value_rao=str(value))
    if oracle is None or max(0, height - oracle["fed_at"]) > 300:
        return result | {"error": "TaoUsdPriceUnavailable"}
    age = max(0, height - oracle["fed_at"])
    step = (oracle["accepted"] * 66_000 + 10**9 - 1) // 10**9
    usd = min(oracle["feed"], U64_MAX, oracle["accepted"] + min(U64_MAX, step * age))
    gamma = min(U64_MAX, value * usd // 10**9)
    return result | dict(usd_units=usd, gamma_units=str(gamma), error="AmountTooLow" if gamma < 100_000_000 else None)


def _limits(row):
    """subnets/gamma.rs:220-237. Keep the saturation before dividing by 10,000."""
    fast = _read(row, "SubnetFastMovingPrice")
    if fast is None:
        raise _Refused("SlippageTooHigh")
    price = spot(row["SubnetMechanism"], _pool(row))
    def limit(p, bps):
        fraction = udiv(umul(p, bps * Q64, 64), 10_000 * Q64, 64)
        return umul(fraction, 10**9 * Q64, 64) >> 64
    return price, limit(max(fast, price), 9800), limit(min(fast, price), 10200)


def _fill(block, row, direction, gross, limit, *, free=False, probe=False):
    """staking/add_stake.rs:146-168, staking/stake_utils.rs:995-1036,1052-1091."""
    dynamic = row["SubnetMechanism"] == 1
    initialized = _read(row, "PalSwapInitialized") if dynamic else False
    if dynamic and initialized is None:
        raise _Unread("PalSwapInitialized")
    fill = swap_fill(block, _pool(row), direction, gross, limit, mechanism=row["SubnetMechanism"],
                     fee_rate=row["FeeRate"], initialized=initialized,
                     drop_fees=free, simulate=probe)
    if fill["error"]:
        raise _Refused(fill["error"])
    paid, out, fee, author_fee = (int(fill[k]) for k in
                                  ("paid_in_rao", "paid_out_rao", "fee_paid_rao", "fee_to_author_rao"))
    if not probe:
        if dynamic:
            row.update(PalSwapInitialized=fill["initialized"], SwapBalancer=fill["quote_parts"])
        up, down = min(I64_MAX, paid), min(1 << 63, out)
        if direction == "sell":
            row["SubnetAlphaIn"] = min(U64_MAX, row["SubnetAlphaIn"] + up)
            row["SubnetTAO"] = max(0, row["SubnetTAO"] - down)
            delta, volume = -up, out
        else:
            row["SubnetTAO"] = min(U64_MAX, row["SubnetTAO"] + up)
            row["SubnetAlphaIn"] = max(0, row["SubnetAlphaIn"] - down)
            delta, volume = out, gross
        if isinstance(row["SubnetAlphaOut"], int):
            row["SubnetAlphaOut"] = max(0, min(U64_MAX, row["SubnetAlphaOut"] + delta))
        if "SubnetVolume" in row and isinstance(row["SubnetVolume"], int):
            row["SubnetVolume"] = min(U128_MAX, row["SubnetVolume"] + volume)
    return paid, out, fee, author_fee


def _transfer(ctx, src, dest, amount, *, preserve=False):
    """cb/tao.rs:39-74,128-171, runtime/src/lib.rs:525-539. Plain unfrozen, single-provider accounts."""
    if not amount:
        return 0
    balances = _read(ctx, "free_rao")
    before = _read(balances, src) or 0
    if preserve:
        amount = min(amount, max(0, before - 500))
    if not amount or before < amount:
        raise _Refused("InsufficientTaoBalance")
    if src == dest:
        return amount
    other = _read(balances, dest)
    if other is None and amount < 500 or (other or 0) + amount > U64_MAX:
        raise _Refused("Currency transfer refused")
    remaining = before - amount
    dust = remaining if remaining < 500 else 0
    balances[src] = None if remaining < 500 else remaining
    balances[dest] = (other or 0) + amount
    ctx["dust_rao"] = ctx.get("dust_rao", 0) + dust
    return amount


def _deposit(ctx, source, target, gamma):
    """subnets/gamma.rs:62-77,181-214. Only opening checks staking Owner and index capacity."""
    cold = _read(_read(ctx, "SubnetOwner"), source)
    hot = _read(_read(ctx, "SubnetOwnerHotkey"), source)
    deposits = _read(_read(ctx, "GammaDeposits"), target)
    old = _read(deposits, hot)
    if old is not None:
        if old["coldkey"] != cold:
            raise _Refused("NonAssociatedColdKey")
        if old["balance"] + gamma > U64_MAX:
            raise _Refused("ArithmeticOverflow")
        deposits[hot] = old | {"balance": old["balance"] + gamma}
        return cold, hot
    owner = _read(_read(ctx, "Owner"), hot)
    if owner is not None and owner != cold:
        raise _Refused("NonAssociatedColdKey")
    index = _read(_read(_read(ctx, "ColdkeyGammaHotkeys"), target), cold)
    if len(index) >= 64:
        raise _Refused("TooManyGammaDeposits")
    index.append(hot)
    deposits[hot] = dict(coldkey=cold, balance=gamma, daily_spend_cap=None)
    return cold, hot


def _flow(row, amount, direction):
    """cb/subnet_emissions.rs:77-86. Signed u64-as-i64 cast before saturating addition/subtraction."""
    if isinstance(row.get("SubnetTaoFlow"), int):
        signed = ((amount + (1 << 63)) & U64_MAX) - (1 << 63)
        row["SubnetTaoFlow"] = max(-(1 << 63), min(I64_MAX, row["SubnetTaoFlow"] + direction * signed))


def _convert(block, source, target, s, t, lot, g, ctx):
    """subnets/gamma.rs:280-314,153-168; stake_utils.rs:1135-1175. Mutates only a private trial."""
    if not s["SubtokenEnabled"]:
        raise _Refused("SubtokenDisabled")
    if not t or not t["NetworksAdded"]:
        raise _Refused("SubnetNotExists")
    if not t["SubtokenEnabled"]:
        raise _Refused("SubtokenDisabled")
    if not g["GammaEnabled"] or not t["SubnetGammaEnabled"]:
        raise _Refused("GammaDisabled")
    price, floor, _ = _limits(s)
    _, _, ceiling = _limits(t)
    if target == 0 or t["SubnetMechanism"] == 0:
        room = U64_MAX if ceiling >= 10**9 else 0
    elif t["SubnetMechanism"] == 1:
        paid, _, fee, _ = _fill(block, t, "buy", min(U64_MAX, t["SubnetTAO"] * 1000), ceiling, probe=True)
        room = min(U64_MAX, paid + fee)
    else:
        raise _Unread("unsupported target mechanism for get_max_amount_add")
    amount = min(lot, udiv(room * Q64, price, 64) >> 64, s["SubnetAlphaIn"] * 1000)
    before = t.copy()
    paid, sale, fee, alpha_fee = _fill(block, s, "sell", amount, floor)
    sold = min(U64_MAX, paid + fee)
    author = _read(ctx, "author")
    pots = _read(ctx, "pot_accounts")
    a, b = _read(pots, source), _read(pots, target)
    author_tao = 0
    if author is None:
        if isinstance(s["AlphaBurned"], int):
            s["AlphaBurned"] = min(U64_MAX, s["AlphaBurned"] + alpha_fee)
    else:
        _, author_tao, _, _ = _fill(block, s, "sell", alpha_fee, 1000, free=True)
        _transfer(ctx, a, author, author_tao)
    _flow(s, min(U64_MAX, sale + author_tao), -1)
    transferred = _transfer(ctx, a, b, sale, preserve=True)
    paid, burned, fee, target_fee = _fill(block, t, "buy", transferred, 10**15)
    if author is None and target_fee:
        try:
            _transfer(ctx, b, _read(ctx, "burn_account"), target_fee)
        except _Refused:
            pass  # stake_utils.rs:1171-1173 explicitly ignores burn_tao failure
    elif author is not None:
        _transfer(ctx, b, author, target_fee)
    refund = max(0, transferred - min(U64_MAX, paid + fee))
    _transfer(ctx, b, a, refund)
    _flow(t, paid, 1)
    if isinstance(t["AlphaBurned"], int):
        t["AlphaBurned"] = min(U64_MAX, t["AlphaBurned"] + burned)
    if transferred - refund != sale:
        raise _Refused("SlippageTooHigh")
    quote = gamma_quote(block, before, burned, _read(g, "TaoUsdPrice"), gamma_enabled=g["GammaEnabled"])
    if quote["error"]:
        raise _Refused(quote["error"])
    cold, hot = _deposit(ctx, source, target, int(quote["gamma_units"]))
    if isinstance(g["TotalStake"], int):
        stake = max(0, g["TotalStake"] - sale)
        g["TotalStake"] = min(U64_MAX, max(0, stake - author_tao) + min(I64_MAX, paid))
    return quote | dict(status="minted", coldkey=cold, hotkey=hot,
                        alpha_sold_rao=str(sold), tao_rao=str(sale), alpha_burned_rao=str(burned),
                        sale_author_tao_rao=str(author_tao), buy_author_fee_rao=str(target_fee),
                        source_fee_burned_rao=str(alpha_fee if author is None else 0))


def convert_epoch_gamma(block, source, rows, globals_, context, *, certain_epoch=True):
    """subnets/gamma.rs:240-271,280-325. Allot once, then transact in stored target order."""
    result = rows.copy()
    s = result[source] = rows[source].copy()
    g = globals_.copy()
    ctx = context
    shares = s["SubnetGammaEmission"]
    total = min(U64_MAX, sum(weight for _, weight in shares))
    pending = s["PendingGammaEmission"]
    old = s.get("UnconvertedGammaEmission", missing("UnconvertedGammaEmission prefix"))
    arrears = old.copy()
    if total and pending != 0:
        allotted = 0
        for target, weight in shares:
            amount = pending * weight // total if isinstance(pending, int) else None
            previous = arrears.get(target, 0)
            if "missing" not in arrears and isinstance(previous, int):
                new = missing("gross gamma pending") if amount is None else min(U64_MAX, previous + amount)
                arrears[target] = new if certain_epoch else common([previous, new], "epoch execution")
            if amount is not None:
                allotted = min(U64_MAX, allotted + amount)
        if isinstance(pending, int):
            remainder = max(0, pending - allotted)
            s["PendingGammaEmission"] = remainder if certain_epoch else common([pending, remainder], "epoch execution")
    receipts, touched = [], set()
    for target, _ in shares:
        info = dict(block=block + 1, phase=STEP, source=source, target=target)
        lot = arrears.get(target, 0)
        try:
            if "missing" not in arrears and lot == 0:
                receipts.append(info | {"status": "empty"})
                continue
            if not certain_epoch or "missing" in arrears or not isinstance(lot, int):
                raise _Unread("epoch execution or UnconvertedGammaEmission")
            trial_s, trial_t = result[source].copy(), result.get(target, {}).copy()
            trial_g, trial_ctx = g.copy(), deepcopy(ctx)
            trade = _convert(block, source, target, trial_s, trial_t, lot, trial_g, trial_ctx)
        except _Refused as e:
            receipts.append(info | dict(status="retained", reason=str(e)))
            continue
        except _Unread as e:
            # A known veto guarantees rollback even if an earlier check needs an unread input.
            dest = result.get(target)
            oracle = g.get("TaoUsdPrice", missing("TaoUsdPrice"))
            stale = oracle is None or ("fed_at" in oracle and block + 1 - oracle["fed_at"] > 300)
            if (not g["GammaEnabled"] or not s["SubtokenEnabled"] or not dest or not dest["NetworksAdded"]
                    or not dest["SubtokenEnabled"] or not dest["SubnetGammaEnabled"] or stale):
                receipts.append(info | dict(status="no conversion", reason="disabled subnet/gamma or unavailable oracle",
                                            unresolved=str(e)))
                continue
            why = missing("gamma conversion requires " + str(e))
            receipts.append(info | {"status": "missing", **why})
            if "missing" not in arrears:
                arrears[target] = why
            for n in (source, target):
                if n in result:
                    touched.add(n)
                    result[n] = result[n] | dict.fromkeys(("SubnetAlphaIn", "SubnetAlphaOut", "SubnetTAO",
                                                           "SwapBalancer", "PalSwapInitialized", "AlphaBurned"), why)
                    for field in ("SubnetVolume", "SubnetTaoFlow"):
                        if field in result[n]:
                            result[n][field] = why
            g.update(dict.fromkeys(("TotalStake", "TotalIssuance", "Balances.TotalIssuance"), why))
            # Later attempts cannot reuse the pre-attempt pot/deposit balances as known.
            ctx = ctx | dict(free_rao=why, GammaDeposits=why)
            continue
        dust = trial_ctx.get("dust_rao", 0) - ctx.get("dust_rao", 0)
        for ledger in ("TotalIssuance", "Balances.TotalIssuance"):
            if isinstance(trial_g.get(ledger), int):
                trial_g[ledger] = max(0, trial_g[ledger] - dust)
        g, ctx = trial_g, trial_ctx
        result[source], result[target] = trial_s, trial_t
        touched.update((source, target))
        rest = max(0, lot - int(trade["alpha_sold_rao"]))
        if rest:
            arrears[target] = rest
        else:
            arrears.pop(target, None)
        receipts.append(info | trade)
    result[source]["UnconvertedGammaEmission"] = arrears
    return dict(block=block + 1, phase=STEP, subnets=result, globals=g, context=ctx,
                conversions=receipts, touched=sorted(touched))
