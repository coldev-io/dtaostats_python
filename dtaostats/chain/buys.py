from itertools import product

from .amm import Pool, release_liquidity, swap_fill
from .emission import alpha_issuance, root_proportion
from .fixed import I64_MAX, Q32, U64_MAX, U128_MAX, udiv, umul, whole_rao
from .phases import PRE, common


def injection_terms(block: int, *, tao_award_q32: int, alpha_emission_rao: int, spot_q64: int,
                    root_tao: int, tao_weight_parts: int, alpha_in: int, alpha_out: int,
                    alpha_reservoir: int) -> dict:
    """run_coinbase.rs:105-110,248-286,295-311. Pre-buy budgets for one eligible subnet."""
    issuance = alpha_issuance(alpha_in, alpha_out, alpha_reservoir)
    proportion = root_proportion(root_tao, tao_weight_parts, issuance)
    out = alpha_emission_rao * Q32
    cap = umul(proportion, out, 32)
    price = spot_q64 >> 32
    alpha = udiv(tao_award_q32, price, 32)
    tao = tao_award_q32
    if alpha > cap:
        alpha = cap
        tao = umul(alpha, price, 32)
    excess = max(0, tao_award_q32 - tao)
    return dict(label="PROJECTED", block=block + 1, root_prop=proportion, cap_q32=cap,
                tao_in_q32=tao, alpha_in_q32=alpha, excess_tao_q32=excess, alpha_out_q32=out,
                tao_in_rao=str(whole_rao(tao)), alpha_in_rao=str(whole_rao(alpha)),
                excess_tao_rao=str(whole_rao(excess)), alpha_out_rao=str(alpha_emission_rao))


def _pool_branch(block, original, amounts, balance, *, account, buy_resolves, injection_resolves,
                 refund_succeeds, initialized):
    """run_coinbase.rs:101-222; coinbase/tao.rs:265-299; stake_utils.rs:1011-1036."""
    row = original.copy()
    if initialized is not None:
        row["PalSwapInitialized"] = initialized
    tao, alpha, excess = amounts
    stake = 0
    fill = None
    if not account:
        return row, balance, stake, fill
    pool = Pool(row["SubnetTAO"], row["SubnetAlphaIn"], row["SwapBalancer"])
    row["SubnetExcessTao"] = row["SubnetTaoInEmission"] = 0
    if excess and buy_resolves and balance >= excess:
        balance -= excess
        fill = swap_fill(block, pool, "buy", excess, 10**15, mechanism=row["SubnetMechanism"],
                         fee_rate=row["FeeRate"], initialized=initialized, drop_fees=True)
        if fill["error"] is None:
            paid, bought = int(fill["paid_in_rao"]), int(fill["paid_out_rao"])
            stake = min(I64_MAX, paid)
            pool = Pool(min(U64_MAX, pool.tao + stake), max(0, pool.alpha - min(1 << 63, bought)),
                        fill["quote_parts"])
            row["SubnetProtocolAlpha"] = min(U64_MAX, row["SubnetProtocolAlpha"] + bought)
            row["SubnetAlphaOut"] = min(U64_MAX, row["SubnetAlphaOut"] + bought)
            row["SubnetExcessTao"] = paid
            if "SubnetVolume" in row:
                row["SubnetVolume"] = min(U128_MAX, row["SubnetVolume"] + excess)
        elif refund_succeeds:
            balance += excess
        row["PalSwapInitialized"] = fill["initialized"]
    materialized = tao if injection_resolves and balance >= tao else 0
    balance -= materialized
    pending_tao = min(U64_MAX, row["BalancerTaoReservoir"] + materialized)
    pending_alpha = min(U64_MAX, row["BalancerAlphaReservoir"] + alpha)
    dt, da, weight = release_liquidity(pool, pending_tao, pending_alpha)
    row.update(SubnetTAO=min(U64_MAX, pool.tao + dt), SubnetAlphaIn=min(U64_MAX, pool.alpha + da),
               SwapBalancer=weight, SubnetTaoInEmission=dt, SubnetAlphaInEmission=da,
               BalancerTaoReservoir=pending_tao - dt, BalancerAlphaReservoir=pending_alpha - da,
               TotalAlphaIssuance=min(U64_MAX, row["TotalAlphaIssuance"] + alpha))
    if "SubnetProtocolFlow" in row:
        for value in (row["SubnetExcessTao"], dt):
            signed = ((value + (1 << 63)) & U64_MAX) - (1 << 63)
            row["SubnetProtocolFlow"] = max(-1 << 63, min(I64_MAX, row["SubnetProtocolFlow"] + signed))
    return row, balance, stake + dt, fill


def execute_chain_buy_and_inject(block, rows, terms, credit_rao, *, funding=None):
    """run_coinbase.rs:94-230. Iterate in supplied operating order, then recycle unused credit.

    funding[n] may provide buy_resolves, injection_resolves and refund_succeeds (Currency
    outcomes), account (otherwise NetworksAdded), initialized (otherwise PalSwapInitialized).
    Undetermined inputs branch only where read. Bounds include any unresolved spend outcomes.
    """
    funding = funding or {}
    low = high = credit_rao
    stakes = [0, 0]
    refund_possible = False
    states, alternatives, reasons, fills, pot_spend = {}, {}, {}, {}, {}
    for n, original in rows.items():
        if n not in terms:
            states[n], alternatives[n] = original.copy(), [original.copy()]
            continue
        term = terms[n]
        amounts = tuple(whole_rao(term[key]) for key in ("tao_in_q32", "alpha_in_q32", "excess_tao_q32"))
        tao, _, excess = amounts
        facts = funding.get(n, {})
        options = dict(account=facts.get("account", original["NetworksAdded"]),
                       initialized=facts.get("initialized", original.get("PalSwapInitialized")),
                       buy_resolves=facts.get("buy_resolves"), refund_succeeds=facts.get("refund_succeeds"),
                       injection_resolves=facts.get("injection_resolves"))
        uncertainty = []
        choices = []
        for key, value in options.items():
            used = (key == "account" or (key == "injection_resolves" and tao > 0)
                    or (key in ("buy_resolves", "refund_succeeds", "initialized") and excess > 0))
            if value is None and used:
                uncertainty.append(key)
                choices.append((False, True))
            else:
                choices.append((value,))
        if low == high and not uncertainty:
            row, rest, stake, fill = _pool_branch(block, original, amounts, low, **options)
            refund_possible |= bool(fill and fill["error"] and options["refund_succeeds"])
            states[n], alternatives[n], fills[n] = row, [row], fill
            pot_spend[n] = low - rest
            stakes[0] += stake
            stakes[1] += stake
            low = high = rest
            continue
        # Spending behavior can change only at one of these thresholds (tao.rs:270-279).
        budgets = {low, high}
        for threshold in (excess, tao, excess + tao):
            budgets.update(x for x in (threshold - 1, threshold) if low <= x <= high)
        variants, remaining, stake_deltas, receipts, spent = [], [], [], [], []
        for values in product(*choices):
            flags = dict(zip(options, values))
            for balance in budgets:
                row, rest, stake, fill = _pool_branch(block, original, amounts, balance, **flags)
                if fill and fill["error"] and flags["refund_succeeds"]:
                    refund_possible = True
                if row not in variants:
                    variants.append(row)
                remaining.append(rest)
                spent.append(balance - rest)
                stake_deltas.append(stake)
                receipts.append(fill)
        reason = "unrecorded " + ", ".join(uncertainty or ["available credit"])
        low, high = min(remaining), max(remaining)
        stakes[0] += min(stake_deltas)
        stakes[1] += max(stake_deltas)
        keys = set().union(*(row.keys() for row in variants))
        states[n] = {k: common([row.get(k) for row in variants], reason) for k in keys}
        alternatives[n], reasons[n], fills[n] = variants, reason, common(receipts, reason)
        pot_spend[n] = common(spent, reason)
    return dict(block=block + 1, phase=PRE, subnets=states, alternatives=alternatives,
                branch_reasons=reasons, fills=fills, refund_possible=refund_possible, pot_spend=pot_spend,
                stake_delta=common(stakes, "unrecorded funding"),
                recycled_credit_rao=common([str(low), str(high)], "unrecorded credit resolution/refund"))
