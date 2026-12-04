"""Network-wide light forecast. Each transition goes through sim.advance_block."""

from copy import deepcopy
from fractions import Fraction

from .amm import spot
from .capture import _archive_arrears, _quote_holdings, captured_inputs
from .emission import alpha_issuance, schedule
from .etao import canonical_weights
from .fixed import I64_MAX, Q32, U64_MAX, U128_MAX, udiv, umul, whole_rao
from .gamma import _fill, _flow, _transfer, _Refused
from .phases import END
from .sim import PENDINGS, _pool, _unpack, advance_block
from .step import advance_step


HORIZONS = (7200, 50400, 201600)
SCENARIOS = ("none", "root", "root_miner")
ASSUMPTIONS = (
    "Consistent Keys, Yuma when unread, fixed parameters and membership, full incentive assignment.",
    "Last MinerBurned fraction withheld. Unread RecycleOrBurn is modelled as Burn. No collateral, takes or leases.",
    "All local/root/owner budgets assignable, no flush recycle. Unread opening gamma arrears and deposits start empty.",
    "Gamma uses funded plain pots, one present author and associated source owner hotkeys. Oracle held at H feed, refreshed after each hook.",
    "Each root claim sells its gross epoch credit. Liquid miner sales follow root. No other discretionary trades.",
)
STEP_ASSUMPTIONS = (
    "k-block steps: per-block flows held at the step start; one epoch call per subnet per step at its last real "
    "epoch block, draining everything pending; EMAs advanced in closed form on the step-start spot.",
)


def _opening(parent, pot_free, gamma_arrears=None):
    """run_coinbase.rs:382-391,458-578, subnets/gamma.rs:280-314. Synthetic account identities stay local."""
    rows = {int(n): _unpack(r) for n, r in parent["subnets"].items()}
    if gamma_arrears is not None:
        for r in rows.values():
            r["UnconvertedGammaEmission"] = {}
        for (source, target), amount in gamma_arrears.items():
            if type(amount) is not int or not 0 <= amount <= U64_MAX:
                raise ValueError("gamma arrear outside u64")
            rows[source]["UnconvertedGammaEmission"][target] = amount
    if pot_free is not None:
        pot_free = {int(n): amount for n, amount in pot_free.items()}
    ctx = dict(author="author", pot_accounts={n: n for n in rows}, free_rao={"author": 500, "miners": 500},
               SubnetOwner={}, SubnetOwnerHotkey={}, Owner={}, GammaDeposits={}, ColdkeyGammaHotkeys={})
    for n, r in rows.items():
        ctx["free_rao"][n] = (pot_free or {}).get(n, max(500, r["SubnetTAO"]))
        r.setdefault("SubnetEpochConsensus", "Yuma")
        r.setdefault("PalSwapInitialized", True)
        r["UnconvertedGammaEmission"] = {int(t): value for t, value in r.get("UnconvertedGammaEmission", {}).items()}
        for target, _ in r["SubnetGammaEmission"]:
            cold, hot = f"cold-{n}", f"hot-{n}"
            ctx["SubnetOwner"][n], ctx["SubnetOwnerHotkey"][n], ctx["Owner"][hot] = cold, hot, cold
            ctx["GammaDeposits"].setdefault(target, {})[hot] = None
            ctx["ColdkeyGammaHotkeys"].setdefault(target, {})[cold] = []
    if parent.get("gamma_context"):
        ctx = deepcopy(parent["gamma_context"])
        ctx["free_rao"].setdefault("miners", 500)
        if pot_free is not None:
            ctx["free_rao"].update({ctx["pot_accounts"][n]: amount for n, amount in pot_free.items()})
    return dict(number=parent["number"], phase=END, globals=_unpack(parent["globals"]), subnets=rows, gamma_context=ctx)


def _checked_sell(block, row, gross, *, free):
    """stake_utils.rs:1052-1091. Check the two inventory writes against the independent AMM fill."""
    active, outstanding = row["SubnetAlphaIn"], row["SubnetAlphaOut"]
    fill = _fill(block, row, "sell", gross, 1000, free=free)
    moved = min(I64_MAX, fill[0])
    if (row["SubnetAlphaIn"], row["SubnetAlphaOut"]) != (min(U64_MAX, active + moved), max(0, outstanding - moved)):
        raise ArithmeticError("sale alpha differs from paid input")
    return fill


def _sale(block, state, n, amount, root, *, journal=None):
    """claim_root.rs:886-911,951-961,2179-2246,2361-2366; stake_utils.rs:1052-1091,1135-1160."""
    if not amount:
        return 0, 0
    rows, g = state["subnets"], state["globals"]
    row = rows[n].copy()
    ctx = state["gamma_context"]
    trial = ctx | {"free_rao": ctx["free_rao"].copy()}
    origin = ctx["pot_accounts"][n]
    remaining, proceeds, author_fee = amount, 0, 0
    try:
        while remaining:
            maximum = row["SubnetAlphaIn"] * 1000
            gross = min(remaining, maximum) if root and maximum and row["SubnetMechanism"] == 1 else remaining
            paid, received, fee, alpha_fee = _checked_sell(block, row, gross, free=root)
            if not paid + fee:
                raise _Refused("AmountTooLow")
            remaining = max(0, remaining - paid - fee)
            proceeds = min(U64_MAX, proceeds + received)
            if not root:
                if ctx["author"] is None:
                    row["AlphaBurned"] = min(U64_MAX, row["AlphaBurned"] + alpha_fee)
                else:
                    _, author_fee, _, _ = _checked_sell(block, row, alpha_fee, free=True)
                break
        if author_fee:
            _transfer(trial, origin, ctx["author"], author_fee)
        _transfer(trial, origin, ctx["pot_accounts"][0] if root else "miners", proceeds)
    except _Refused as e:
        if root and str(e) == "ReservesTooLow":
            rows[n]["AlphaBurned"] = min(U64_MAX, rows[n]["AlphaBurned"] + amount)
            if journal is not None:
                journal["burn"][n] = journal["burn"].get(n, 0) + amount
            return 0, 1
        return amount, 0
    rows[n] = row
    if journal is not None:
        if root:
            journal["proceeds"] += proceeds
        elif ctx["author"] is None:
            journal["burn"][n] = journal["burn"].get(n, 0) + alpha_fee
    state["gamma_context"] = trial
    dust = trial.get("dust_rao", 0) - ctx.get("dust_rao", 0)
    if dust:
        for ledger in ("TotalIssuance", "Balances.TotalIssuance"):
            g[ledger] = max(0, g[ledger] - dust)
    g["TotalStake"] = max(0, g["TotalStake"] - proceeds - author_fee)
    if root:
        row["SubnetRootSellTao"] = min(U64_MAX, row["SubnetRootSellTao"] + proceeds)
        if "SubnetProtocolFlow" in row:
            delta = ((proceeds + (1 << 63)) & U64_MAX) - (1 << 63)
            row["SubnetProtocolFlow"] = max(-(1 << 63), min((1 << 63) - 1, row["SubnetProtocolFlow"] - delta))
        for k in ("SubnetTAO", "SubnetAlphaOut"):
            rows[0][k] = min(U64_MAX, rows[0][k] + proceeds)
        g["TotalStake"] = min(U64_MAX, g["TotalStake"] + proceeds)
    else:
        _flow(row, proceeds + author_fee, -1)
    return remaining, 0


def _metrics(alpha, held, price, opening_price, fpy, scenario, horizon):
    """Convert rational percentages at the checkpoint: the yield and the price drop of the schema's sim cells."""
    ratio = Fraction(price, opening_price) if opening_price > 0 else None
    values = dict(alpha_yield_pct=100 * Fraction(alpha, held) if held > 0 else None,
                  price_drop_pct=100*(1 - ratio) if ratio is not None else None)
    if horizon == HORIZONS[-1] and scenario != "none":
        name = "net_yield_pct" if scenario == "root" else "est_yield_pct"
        values[name] = (100 + fpy) * ratio - 100 if fpy is not None and ratio is not None else None
    return {name: float(value) if value is not None else None for name, value in values.items()}


def _linear_rates(row, held):
    """run_coinbase.rs:344-375. Opening snapshot's local-validator rate per initial held alpha."""
    weights = row["SubnetEmissionWeights"]
    parts = canonical_weights()[3] if weights is None else (list(weights) + [0] * 5)[3]
    fraction = udiv(parts, U64_MAX, 32)
    root = min(fraction, umul(row["RootProp"], udiv(canonical_weights()[3], U64_MAX, 32), 32))
    local = row["SubnetAlphaOutEmission"] * (fraction - root) >> 32
    day = Fraction(100 * 7200 * local, held)
    return {k: day * scale for k, scale in (("yield_per_day", 1), ("yield_per_week", 7),
            ("yield_per_4week", 28), ("yield_per_year", Fraction(1461, 4)))}


def _yield_base(row, captured):
    """The staked alpha base. lock.rs:1115-1117, run_coinbase.rs:322-401, gamma.rs:242-262,311-313."""
    pending = sum(row[k] for k in (*PENDINGS, "PendingGammaEmission"))
    arrear = sum(row["UnconvertedGammaEmission"].values())
    base = row["SubnetAlphaOut"] - row["SubnetProtocolAlpha"] - row["AlphaBurned"] - pending - arrear
    return dict(s0_rao=str(base), gamma_arrear_rao=str(arrear),
                evidence="gamma arrear captured" if captured else "gamma arrear UNCAPTURED, 0 used")


def _inventory(row):
    """coinbase/alpha.rs:7-22,38-58. Active + warehoused + outstanding, less cumulative burned."""
    return row["SubnetAlphaIn"] + row["BalancerAlphaReservoir"] + row["SubnetAlphaOut"] - row["AlphaBurned"]


def _check_bounds(row, height, netuid):
    """ps/lib.rs:1829-1831,2661-2699,3052-3215; sw/mod.rs:89-115; alpha-assets/lib.rs:307-325."""
    for k in ("SubnetTaoInEmission", "SubnetExcessTao", "SubnetAlphaInEmission", "SubnetAlphaOutEmission",
              "SubnetRootSellTao", "SubnetTAO", "SubnetAlphaIn", "SubnetAlphaOut", "TotalAlphaIssuance",
              "AlphaRecycled", "AlphaBurned", "SubnetProtocolAlpha", "SubnetOwnerCutAccrued", "BalancerAlphaReservoir",
              "BalancerTaoReservoir", "BlocksSinceLastStep", "LastEpochBlock", "PendingEpochAt", "SubnetEpochIndex",
              "LastMechansimStepBlock", *PENDINGS, "PendingGammaEmission"):
        if not 0 <= row[k] <= U64_MAX:
            raise ArithmeticError(f"{height} SN{netuid} {k} outside u64")
    for k in ("RootProp", "MinerBurned", "SubnetGammaPrice", "SubnetFastMovingPrice"):
        value = row[k]
        if value is not None and not 0 <= value <= U128_MAX:
            raise ArithmeticError(f"{height} SN{netuid} {k} outside fixed-point range")
    if not (-(1 << 127) <= row["SubnetMovingPrice"] < (1 << 127) and 0 <= row["SwapBalancer"] <= 10**18):
        raise ArithmeticError(f"{height} SN{netuid} invalid price or Balancer weight")
    if any(not 0 <= value <= U64_MAX for value in row["UnconvertedGammaEmission"].values()):
        raise ArithmeticError(f"{height} SN{netuid} invalid gamma arrears")


def _audit_block(step, journal):
    """block_emission.rs:38-80, run_coinbase.rs:313-406,829-892; claim_root.rs:946-961. Inventory and leg checks."""
    state = step["next_state"]
    rows = state["subnets"]
    height = step["block"]
    if rows[0]["SubnetTAO"] != min(U64_MAX, journal["opening_root"] + journal["proceeds"]):
        raise ArithmeticError(f"root reserve credit differs from sale proceeds at {height}")
    other_burns = journal["burn"].copy()
    for lot in step["conversions"]:
        if lot["status"] == "minted":
            for n, field in ((lot["source"], "source_fee_burned_rao"), (lot["target"], "alpha_burned_rao")):
                other_burns[n] = other_burns.get(n, 0) + int(lot[field])
    residual_total = 0
    block_minted = block_credited = block_burned = block_recycled = 0
    for n, end in rows.items():
        _check_bounds(end, height, n)
        if not n:
            continue  # root's stake receipts are denominated in TAO (claim_root.rs:2361-2366)
        old, pre = step["opening"][n], step["pre"][n]
        term = step["emitted"].get(n)
        eligible = (old["NetworksAdded"] and old["FirstEmissionBlockNumber"] is not None
                    and old["SubtokenEnabled"] and old["NetworkRegistrationAllowed"])
        scheduled = schedule(alpha_issuance(old["SubnetAlphaIn"], old["SubnetAlphaOut"],
                                            old["BalancerAlphaReservoir"])) if eligible else 0
        if (term["alpha_out_q32"] if term else 0) != scheduled * Q32:
            raise ArithmeticError(f"participant mint differs from issuance schedule at {height} SN{n}")
        weights = old["SubnetEmissionWeights"]
        burn_parts = weights[0] if weights else 0  # canonical burn slot and zero-padded empty vector
        direct_burn = scheduled * ((burn_parts << 32) // U64_MAX) >> 32
        legs = step["payouts"].get(n, {})
        if legs:
            labels = step["leg_labels"][n]
            incentive = legs["total_incentive_rao"]
            withheld = (legs["withheld_miner_rao"] if labels["withheld_miner_rao"] == "EXPLICIT"
                        else min(incentive, incentive * pre["MinerBurned"] >> 32))
            recycle = pre.get("RecycleOrBurn") in (1, "Recycle")
            for k, expected in (("server_paid_rao", incentive - withheld), ("burned_rao", 0 if recycle else withheld),
                                ("recycled_rao", withheld if recycle else 0)):
                if labels[k] != "EXPLICIT" and legs[k] != expected:
                    raise ArithmeticError(f"miner withholding differs from {k} at {height} SN{n}")
        sinks = direct_burn + legs.get("burned_rao", 0) + other_burns.get(n, 0)
        if end["AlphaBurned"] != min(U64_MAX, old["AlphaBurned"] + sinks):
            raise ArithmeticError(f"burn counter differs from burn legs at {height} SN{n}")
        minted = whole_rao(term["alpha_in_q32"]) + whole_rao(term["alpha_out_q32"]) if term else 0
        rec = end["AlphaRecycled"] - old["AlphaRecycled"]
        burn = end["AlphaBurned"] - old["AlphaBurned"]
        credit = _inventory(end) - _inventory(old)
        if credit + rec + burn != minted or end["TotalAlphaIssuance"] - old["TotalAlphaIssuance"] != minted - rec:
            raise ArithmeticError(f"alpha conservation at {height} SN{n}")
        assigned = sum(pre[k] - old[k] for k in (*PENDINGS, "PendingGammaEmission", "AlphaRecycled", "AlphaBurned"))
        dust = (whole_rao(term["alpha_out_q32"]) if term else 0) - assigned
        if dust < 0:
            raise ArithmeticError(f"split exceeds minted alpha at {height} SN{n}")
        residual_total += dust
        block_minted += minted
        block_credited += credit
        block_burned += burn
        block_recycled += rec
    if block_minted != block_credited + block_burned + block_recycled:
        raise ArithmeticError(f"network alpha imbalance at {height}")
    ctx = state["gamma_context"]
    if (any(not 0 <= state["globals"][k] <= U64_MAX for k in ("TotalStake", "TotalIssuance", "Balances.TotalIssuance"))
            or not 0 <= state["globals"]["EmissionGateBar"] <= U128_MAX
            or any(v is not None and not 0 <= v <= U64_MAX for v in ctx["free_rao"].values())
            or any(d and not 0 <= d["balance"] <= U64_MAX for table in ctx["GammaDeposits"].values() for d in table.values())):
        raise ArithmeticError(f"network ledger outside type bounds at {height}")
    return dict(minted=block_minted, credited=block_credited, burned=block_burned, recycled=block_recycled,
                unassigned_split_rao=residual_total, subnet_blocks=len(rows) - 1)


def _audit_step(step):
    """_audit_block's inventory checks over one k-block step: alpha conservation per subnet and type bounds."""
    state = step["next_state"]
    rows = state["subnets"]
    height = step["block"]
    totals = dict(minted=0, credited=0, burned=0, recycled=0, unassigned_split_rao=step["unassigned_split_rao"],
                  subnet_blocks=(len(rows) - 1) * step["blocks"])
    for n, end in rows.items():
        _check_bounds(end, height, n)
        if not n:
            continue
        old = step["opening"][n]
        minted = step["minted"].get(n, 0)
        rec = end["AlphaRecycled"] - old["AlphaRecycled"]
        burn = end["AlphaBurned"] - old["AlphaBurned"]
        credit = _inventory(end) - _inventory(old)
        if credit + rec + burn != minted or end["TotalAlphaIssuance"] - old["TotalAlphaIssuance"] != minted - rec:
            raise ArithmeticError(f"alpha conservation in the step ending {height} SN{n}")
        for key, amount in (("minted", minted), ("credited", credit), ("burned", burn), ("recycled", rec)):
            totals[key] += amount
    ctx = state["gamma_context"]
    if (any(not 0 <= state["globals"][k] <= U64_MAX for k in ("TotalStake", "TotalIssuance", "Balances.TotalIssuance"))
            or not 0 <= state["globals"]["EmissionGateBar"] <= U128_MAX
            or any(v is not None and not 0 <= v <= U64_MAX for v in ctx["free_rao"].values())):
        raise ArithmeticError(f"network ledger outside type bounds at {height}")
    return totals


def _run_steps(state, scenario, horizons, step_k, listed, held, initial, rates, funding, checkpoint):
    """run_scenario's trajectory in k-block steps (step.advance_step). Horizons fall on step ends: the step
    before a horizon is shortened. Sales run at each subnet's one epoch call per step, on its real block."""
    earned = dict.fromkeys(listed, 0)
    root_unsold = dict.fromkeys(state["subnets"], 0)
    miner_unsold = dict.fromkeys(state["subnets"], 0)
    snapshots = {n: {} for n in listed}
    root_sales_rao = 0
    mean_sales = {}
    audit = dict(minted=0, credited=0, burned=0, recycled=0, unassigned_split_rao=0, subnet_blocks=0,
                 rejected_lots=0, unassigned_epoch_rao=0, blocks=max(horizons), step_k=step_k, steps=0,
                 epoch_calls=0, real_epochs=0, deferrals=0)
    unresolved = set()

    def sell(height, n, gross, legs, live):
        remainder = gross - sum(legs[k] for k in ("server_paid_rao", "validator_paid_rao", "root_paid_rao",
                                                  "owner_paid_rao", "recycled_rao", "burned_rao"))
        if remainder:
            raise ArithmeticError(f"epoch payout imbalance at {height} SN{n}")
        audit["epoch_calls"] += 1
        if n in earned:
            earned[n] += legs["validator_paid_rao"]
        if scenario != "none":
            root_unsold[n], count = _sale(height - 1, live, n, root_unsold[n] + legs["root_paid_rao"], True)
            audit["rejected_lots"] += count
        if scenario == "root_miner":
            miner_unsold[n], _ = _sale(height - 1, live, n, miner_unsold[n] + legs["server_paid_rao"], False)

    stops = sorted(set(horizons))
    offset = 0
    while offset < stops[-1]:
        blocks = min(step_k, next(h for h in stops if h > offset) - offset)
        step = advance_step(state, blocks, funding=funding, on_epoch=sell)
        state = step["next_state"]
        rows = state["subnets"]
        offset += blocks
        if sum(step["spent"].values()) + step["recycled"] != step["credit"]:
            raise ArithmeticError(f"TAO credit imbalance in the step ending {step['block']}")
        for key, amount in _audit_step(step).items():
            audit[key] += amount
        audit["steps"] += 1
        audit["real_epochs"] += sum(len(h) for h in step["epochs"].values())
        audit["deferrals"] += step["deferrals"]
        unresolved.update(step["unresolved"])
        if scenario == "root":
            root_sales_rao += sum(row["SubnetRootSellTao"] for row in rows.values())
        if offset in horizons:
            if scenario == "root":
                mean_sales[str(offset)] = float(Fraction(root_sales_rao, offset * 10**9))
            for n in listed:
                price = spot(rows[n]["SubnetMechanism"], _pool(rows[n]))
                cells = _metrics(earned[n], held[n], price, initial[n], rates[n].get("yield_per_4week"), scenario,
                                 offset)
                # epoch_schedule could not mirror this subnet's epoch slot: undefined, never a Yuma guess.
                snapshots[n][str(offset)] = dict.fromkeys(cells) if n in unresolved else cells
            if checkpoint is not None:
                checkpoint(offset, {n: dict(snapshots[n][str(offset)]) for n in listed},
                           mean_sales.get(str(offset)))
    audit["unresolved_epoch_slots"] = sorted(unresolved)
    return snapshots, audit, mean_sales


def run_scenario(parent, scenario, horizons, *, pot_free=None, epoch_outcomes=None, gamma_arrears=None,
                 label_undefined=False, opening_escrow=None, checkpoint=None, step_k=1):
    """coinbase/block_step.rs:13-38. Checkpoints share one trajectory, starting at H+1.

    checkpoint: called at each horizon as checkpoint(horizon, {netuid: that horizon's cells}, root's mean sale
    or None), as soon as the pass reaches it. It only reads: the result is the same with it or without it.
    step_k: 1 (default) is the exact per-block engine below. k > 1 advances in k-block steps (step.advance_step:
    in a step, each subnet's epoch runs once, at its last real epoch block in the step, on everything pending); it
    takes no explicit epoch outcomes or opening escrow."""
    if scenario not in SCENARIOS or not horizons or any(type(h) != int or h < 1 for h in horizons):
        raise ValueError("invalid scenario or block horizon")
    if type(step_k) is not int or step_k < 1 or step_k > 1 and (epoch_outcomes or opening_escrow):
        raise ValueError("step_k is a positive integer; k > 1 takes no epoch outcomes or opening escrow")
    state = _opening(parent, pot_free, gamma_arrears)
    rows = state["subnets"]
    listed = [n for n, r in rows.items() if n and r["NetworksAdded"]
              and (r["FirstEmissionBlockNumber"] is not None or r["SubtokenEnabled"])]
    captured = {int(n) for n, r in parent["subnets"].items() if "UnconvertedGammaEmission" in r
                or "SubtensorModule.UnconvertedGammaEmission" in r}
    bases = {n: _yield_base(rows[n], gamma_arrears is not None or n in captured) for n in listed}
    if gamma_arrears == {} or (gamma_arrears is None and captured == rows.keys()
                               and not any(r["UnconvertedGammaEmission"] for r in rows.values())):
        for base in bases.values():
            base["evidence"] = "captured: empty map"
    held = {n: int(base["s0_rao"]) for n, base in bases.items()}
    initial = {n: spot(rows[n]["SubnetMechanism"], _pool(rows[n])) for n in listed}
    for n in listed:
        if not label_undefined and (held[n] <= 0 or initial[n] <= 0):
            raise ValueError(f"undefined return for SN{n}: nonpositive opening held alpha or trading price")
        if label_undefined:
            bases[n]["undefined"] = [reason for invalid, reason in ((held[n] <= 0, "S0 <= 0"),
                                     (initial[n] <= 0, "opening spot <= 0")) if invalid]
    rates = {n: _linear_rates(rows[n], held[n]) if held[n] > 0 else {} for n in listed}
    funding = dict.fromkeys(rows, dict(buy_resolves=True, injection_resolves=True, refund_succeeds=True))
    earned = dict.fromkeys(listed, 0)
    root_unsold = dict.fromkeys(rows, 0)
    miner_unsold = dict.fromkeys(rows, 0)
    snapshots = {n: {} for n in listed}
    root_sales_rao = 0
    mean_sales = {}
    escrow_verified = False
    audit = dict(minted=0, credited=0, burned=0, recycled=0, unassigned_split_rao=0, subnet_blocks=0,
                 rejected_lots=0, unassigned_epoch_rao=0, blocks=max(horizons))
    if step_k != 1:
        snapshots, audit, mean_sales = _run_steps(state, scenario, horizons, step_k, listed, held, initial, rates,
                                                  funding, checkpoint)
        for n in audit["unresolved_epoch_slots"]:
            if n in bases:
                bases[n].setdefault("undefined", []).append(
                    "SubnetEpochConsensus other than Yuma or Null: epoch slot not mirrored in step mode")
        return dict(block=parent["number"], phase="SIMULATED", scenario=scenario, horizons=snapshots,
                    yield_base=bases, observed={n: {k: float(v) for k, v in values.items()} for n, values in rates.items()},
                    audit=audit, assumptions=ASSUMPTIONS + STEP_ASSUMPTIONS, mean_sales=mean_sales,
                    escrow_verified=False)
    for offset in range(1, max(horizons) + 1):
        b = state["number"]
        step = advance_block(state, funding=funding, refund_dust_rao=0, flush_recycled={}, no_late_writes=True,
                             epoch_outcomes=(epoch_outcomes or {}).get(b + 1), light=True, compact=True)
        state = step["next_state"]
        rows = state["subnets"]
        if offset == 1 and opening_escrow and all(s in ("not due", "outside schedule") for s in step["statuses"].values()):
            selected, escrow = opening_escrow
            escrow_verified = _quote_holdings(b, step["pre"], selected, escrow) is not None
        journal = dict(opening_root=rows[0]["SubnetTAO"], proceeds=0, burn={})
        if sum(step["spent"].values()) + step["recycled"] != step["credit"]:
            raise ArithmeticError(f"TAO credit imbalance at {b + 1}")
        for n, legs in step["payouts"].items():
            gross = sum(step["pre"][n][k] for k in PENDINGS)
            remainder = gross - sum(legs[k] for k in ("server_paid_rao", "validator_paid_rao", "root_paid_rao",
                                                        "owner_paid_rao", "recycled_rao", "burned_rao"))
            if remainder < 0 or remainder and "EXPLICIT" not in step["leg_labels"][n].values():
                raise ArithmeticError(f"epoch payout imbalance at {b + 1} SN{n}")
            audit["unassigned_epoch_rao"] += remainder
            if n in earned:
                earned[n] += legs["validator_paid_rao"]
            if scenario != "none":
                root_unsold[n], count = _sale(b, state, n, root_unsold[n] + legs["root_paid_rao"], True, journal=journal)
                audit["rejected_lots"] += count
            if scenario == "root_miner":
                miner_unsold[n], _ = _sale(b, state, n, miner_unsold[n] + legs["server_paid_rao"], False, journal=journal)
        for key, amount in _audit_block(step, journal).items():
            audit[key] += amount
        if scenario == "root":
            # run_coinbase.rs:41 clears all rows; claim_root.rs:909-911 writes the successful origin sale.
            root_sales_rao += sum(row["SubnetRootSellTao"] for row in rows.values())
        oracle = state["globals"]["TaoUsdPrice"]
        if oracle is not None:
            age = max(0, b + 1 - oracle["fed_at"])
            rate = (oracle["accepted"] * 66_000 + 10**9 - 1) // 10**9
            accepted = min(oracle["feed"], U64_MAX, oracle["accepted"] + age * rate)
            state["globals"]["TaoUsdPrice"] = oracle | dict(accepted=accepted, fed_at=b + 1)
        if offset in horizons:
            if scenario == "root":
                mean_sales[str(offset)] = float(Fraction(root_sales_rao, offset * 10**9))
            for n in listed:
                price = spot(rows[n]["SubnetMechanism"], _pool(rows[n]))
                snapshots[n][str(offset)] = _metrics(earned[n], held[n], price, initial[n],
                                                      rates[n].get("yield_per_4week"), scenario, offset)
            if checkpoint is not None:
                checkpoint(offset, {n: dict(snapshots[n][str(offset)]) for n in listed},
                           mean_sales.get(str(offset)))
    return dict(block=parent["number"], phase="SIMULATED", scenario=scenario, horizons=snapshots, yield_base=bases,
                observed={n: {k: float(v) for k, v in values.items()} for n, values in rates.items()},
                audit=audit, assumptions=ASSUMPTIONS, mean_sales=mean_sales, escrow_verified=escrow_verified)


def forecast(snapshot, scenario, horizons, checkpoint=None, step_k=1):
    """One trajectory from the decoded H header and storage. block_step.rs:13-38, claim_root.rs:909-911.

    checkpoint, step_k: run_scenario's, handed on; step_k only when it is not 1, so the exact engine's call is
    unchanged."""
    if scenario not in SCENARIOS:
        raise ValueError("scenario must be none, root or root_miner")
    if (not isinstance(horizons, tuple) or not horizons or any(type(h) is not int or h <= 0 for h in horizons)
            or any(a >= b for a,b in zip(horizons, horizons[1:]))):
        raise ValueError("horizons must be a nonempty tuple of strictly increasing positive integers")
    addon, escrow, uge = (snapshot.get(k) for k in ("addon", "escrow", "uge"))
    parent, free, opening_escrow = snapshot, None, None
    if addon is not None:
        seed = captured_inputs(snapshot, addon)
        parent, free = seed["parent"], addon["pot_free_rao"]
    if escrow is not None:
        if (addon is None or escrow["hash"] != snapshot["hash"] or escrow["block"] != snapshot["number"]
                or escrow["error"] or escrow["fake"]):
            raise ValueError("escrow requires a matching parent and add-on")
        supplied = seed["options"]["funding"].values()
        if ("missing" not in seed["on_shared_failure"]
                and all("initialized" in facts and facts.get("refund_succeeds") for facts in supplied)):
            opening_escrow = addon["flush_for_next_block"]["rows_by_netuid"], escrow
    lots = _archive_arrears(snapshot, uge) if uge is not None else None
    if lots is not None and addon is not None and "unconverted_gamma_emission" in addon:
        if lots != {(s,t):v for s,t,v in addon["unconverted_gamma_emission"]["entries"]}:
            raise ValueError("UGE archive and add-on disagree")
    path = run_scenario(parent, scenario, horizons, pot_free=free, gamma_arrears=lots,
                        label_undefined=True, opening_escrow=opening_escrow, checkpoint=checkpoint,
                        **({} if step_k == 1 else {"step_k": step_k}))
    rows = {n: {"sim": {scenario: cells}, "observed": path["observed"][n]} for n,cells in path["horizons"].items()}
    for n, label in path["yield_base"].items():
        row = _unpack(parent["subnets"][str(n)] if str(n) in parent["subnets"] else parent["subnets"][n])
        missing = [k for k in ("SubnetEpochConsensus", "RecycleOrBurn") if k not in row]
        if "PalSwapInitialized" not in row:
            missing.append("Swap.PalSwapInitialized")
        if (free is None and not parent.get("gamma_context")) or (free is not None and str(n) not in free):
            missing.append("pot System.Account")
        if "UNCAPTURED" in label["evidence"]:
            missing.append("SubtensorModule.UnconvertedGammaEmission")
        label["uncaptured"] = missing
    result = dict(meta=dict(sim_block=parent["number"], horizons=list(horizons)), phase="SIMULATED", scenario=scenario,
                  rows=rows, labels=path["yield_base"], assumptions=path["assumptions"],
                  first_flush="captured: no recycle" if path["escrow_verified"] else "model: no recycle")
    if scenario == "root":
        result["checkpoint_totals"] = {h: {"root_sell_tao_per_block": v} for h,v in path["mean_sales"].items()}
        result["totals"] = {"root_sell_tao_per_block": path["mean_sales"].get("7200")}
    return result
