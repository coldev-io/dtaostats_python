"""k-block steps of the closed light forecast: in a step, each subnet's epoch runs once, at its last real epoch block.

k = 1 is not here: run_scenario keeps sim.advance_block for it. Within a step every per-block flow is computed
once from the step-start state and applied for the number of blocks in closed form. A subnet's accrual splits at
its LAST real epoch block in the step, where its one epoch of the step runs on everything pending (one drain,
payout and sale), then the rest of the step accrues. Epoch heights, deferrals and the bookkeeping fields follow
sim._due and schedule_and_settle exactly, as if every real epoch in the step had run.
"""

from heapq import heappop, heappush
from math import ceil, log, log1p

from .amm import FAST_WEIGHT, effective_moving, spot
from .buys import _pool_branch, injection_terms
from .emission import Subnet, alpha_issuance, issuance_emission, root_proportion, schedule as issuance_schedule
from .fixed import Q64, U64_MAX, U128_MAX, q64_from_f32, udiv, umul, whole_rao
from .gamma import convert_epoch_gamma
from .gate import gate_and_awards
from .phases import END, STEP
from .sim import PENDINGS, _accrue, _light_payout, _payout, _pool

BAR_PERIOD = 360  # gate.refresh_bar refreshes when height % 360 == 0
FUNDING_KEYS = ("account", "initialized", "buy_resolves", "refund_succeeds", "injection_resolves")


def operating_order(rows):
    """NetworksAdded iteration order: the encoded little-endian u16 (sim.advance_block)."""
    return sorted(rows, key=lambda n: int(n).to_bytes(2, "little"))


def epoch_schedule(rows, number, blocks, max_epochs):
    """sim._due and schedule_and_settle (light, consistent Keys) over heights number+1 .. number+blocks, stepped
    from one due height to the next. MaxEpochsPerBlock admits due subnets in NetworksAdded order and defers the
    rest to the next block, as the per-block engine does.

    SubnetEpochConsensus (unread = Yuma in light mode), sim.py schedule_and_settle:78-92: walking the live subnets
    in NetworksAdded order, each one due by its stored BlocksSinceLastStep (sim._due before the increment) whose
    mode is not Yuma becomes a priority, and the walk stops at the first Null; with no Null, a no-priority path is
    added. A priority runs first and caps that height at min(MaxEpochsPerBlock, 1). With Yuma and Null only, that
    is one path: the first such Null subnet, mirrored here exactly. A Null epoch keeps LastYumaStepBlock
    (sim.py:149-153). Any other value gives the per-block engine several paths at a height where it is due that
    way; this schedule then takes the first priority, and every subnet due at that height is returned as
    unresolved, for the caller to label undefined.

    Returns ({netuid: [epoch heights]}, {netuid: end-of-window bookkeeping patch}, deferral count,
    {unresolved netuids})."""
    live = [n for n in operating_order(rows) if n and rows[n]["NetworksAdded"]]
    rank = {n: i for i, n in enumerate(live)}
    end = number + blocks
    track, heap, null, other, unresolved = {}, [], set(), set(), set()
    for n in live:
        r = rows[n]
        mode = r.get("SubnetEpochConsensus", "Yuma")
        if mode == "Null":
            null.add(n)
        elif mode != "Yuma":
            other.add(n)
            unresolved.add(n)
        tempo, since = r["Tempo"], r["BlocksSinceLastStep"]
        last, pending = r["LastEpochBlock"], r["PendingEpochAt"]
        # [BlocksSinceLastStep, at the end of this height, LastEpochBlock, PendingEpochAt, epoch heights]
        track[n] = [since, number, last, pending, []]
        if tempo:
            # At height number+j: age = min(tempo+1, since+j) > tempo, or height - last >= tempo, or pending reached.
            j = min(tempo + 1 - since, last + tempo - number)
            if pending > 0:
                j = min(j, pending - number)
            due = number + max(1, j)
            if due <= end:
                heappush(heap, (due, rank[n], n))
    def due_before_increment(n, height):
        """sim._due(row, height, row["BlocksSinceLastStep"]): the stored count, at the end of height - 1."""
        since, at, last, pending, _ = track[n]
        tempo = rows[n]["Tempo"]
        stored = since if at == height - 1 else min(tempo + 1, since + height - 1 - at)
        return tempo != 0 and (0 < pending <= height or stored > tempo or max(0, height - last) >= tempo)

    deferrals = 0
    while heap:
        height, used, due = heap[0][0], 0, []
        while heap and heap[0][0] == height:
            due.append(heappop(heap)[2])
        cap = max_epochs
        # Due by the stored count implies due after the increment, so the priorities are among this height's due.
        priorities = []
        for n in due:
            if (n in null or n in other) and due_before_increment(n, height):
                priorities.append(n)
                if n in null:
                    break
        if priorities:
            if priorities[-1] not in null or len(priorities) > 1:
                unresolved.update(due)  # several paths in the per-block engine
            cap = min(max_epochs, 1)
            due = [priorities[0]] + [n for n in due if n != priorities[0]]
        for n in due:
            tempo, rec = rows[n]["Tempo"], track[n]
            if used < cap:
                used += 1
                rec[:4] = [0, height, height, 0]
                rec[4].append(height)
                nxt = height + tempo
            else:
                deferrals += 1
                rec[:4] = [min(tempo + 1, rec[0] + height - rec[1]), height, rec[2], height + 1]
                nxt = height + 1
            if nxt <= end:
                heappush(heap, (nxt, rank[n], n))
    patches = {}
    for n in live:
        since, at, last, pending, heights = track[n]
        r = rows[n]
        patch = dict(BlocksSinceLastStep=min(r["Tempo"] + 1, since + end - at), LastEpochBlock=last,
                     PendingEpochAt=pending)
        if heights:
            patch.update(SubnetEpochIndex=min(U64_MAX, r["SubnetEpochIndex"] + len(heights)),
                         LastMechansimStepBlock=heights[-1])
            if n not in null and n not in other:
                patch["LastYumaStepBlock"] = heights[-1]
        patches[n] = patch
    return {n: track[n][4] for n in live}, patches, deferrals, unresolved


def _qpow(base, n):
    """U64F64 base**n by squaring, each product floored like umul."""
    result = Q64
    while n:
        if n & 1:
            result = result * base >> 64
        n >>= 1
        if n:
            base = base * base >> 64
    return result


def _toward(value, target, keep, n):
    """n blocks of value += (target - value) * (1 - keep) for a constant target: target + (value - target) keep**n."""
    return target + ((value - target) * _qpow(keep, n) >> 64)


def _gamma_price(gamma, price, n):
    """amm.prices_and_anchors' gamma price for n blocks of one spot: follows a fall at once, rises by
    min(spot - gamma, gamma) * FAST_WEIGHT per block."""
    if gamma == 0 or price <= gamma:
        return price
    if 2 * gamma < price:
        j = min(n, max(1, ceil(log(price / (2 * gamma)) / log1p(FAST_WEIGHT / Q64))))
        gamma = min(price, gamma * _qpow(Q64 + FAST_WEIGHT, j) >> 64)
        n -= j
    if n and gamma < price:
        gamma = _toward(gamma, price, Q64 - FAST_WEIGHT, n)
    return min(price, gamma)


def step_anchors(block, blocks, netuid, row, price, moving_alpha):
    """amm.prices_and_anchors advanced `blocks` blocks in closed form for one constant spot `price` (the step-start
    spot). The moving price's ramp is read at the step's middle input block."""
    moving, fast, gamma = row["SubnetMovingPrice"], row["SubnetFastMovingPrice"], row["SubnetGammaPrice"]
    if not row["NetworksAdded"] or netuid == 0:
        return moving, fast, gamma
    if row["SubnetMechanism"] == 1:
        first = row["FirstEmissionBlockNumber"]
        if first is not None:
            middle = block + (blocks - 1) // 2
            age = max(0, middle + 1 - max(0, first - 1)) * Q64
            ramp = udiv(age, min(U128_MAX, age + row["EMAPriceHalvingBlocks"] * Q64), 64)
            alpha = umul(q64_from_f32(moving_alpha), ramp, 64)
            old = effective_moving(netuid, 1, moving)
            moving = min(U128_MAX, max(0, _toward(old, min(Q64, price), max(0, Q64 - alpha), blocks))) >> 32
        fast = price if fast is None else _toward(fast, price, Q64 - FAST_WEIGHT, blocks)
    return moving, fast, _gamma_price(gamma, price, blocks)


def advance_step(state, blocks, *, funding, on_epoch=None):
    """Advance a closed light-forecast state (sim.advance_block's compact next_state) by `blocks` blocks.

    Flows from the step-start state: block credit, gate and awards (the bar refreshes if a refresh height falls in
    the step), injection terms per block. Each subnet accrues those per-block amounts times the blocks it covers:
    buy, injection and the pending split in one _pool_branch and one _accrue per segment. Segments end at the
    subnet's last real epoch block in the step (where its one epoch of the step runs) and where a gamma source's
    epoch needs the target pool. on_epoch(height, netuid, gross, legs, state) runs right after each drain (and
    gamma conversion), on the live state, for the scenario's sales. EMAs advance in closed form at the step end;
    the oracle drift loops per block.
    """
    t = state["number"]
    if state.get("phase") != END or type(blocks) is not int or blocks < 1:
        raise ValueError("a step starts from a closed state and covers at least one block")
    end = t + blocks
    ctx0 = state["gamma_context"]
    opening = state["subnets"]
    st = dict(number=t, phase=END, globals=dict(state["globals"]),
              subnets={n: r | {"SubnetRootSellTao": 0} for n, r in opening.items()},
              gamma_context=ctx0 | {"free_rao": ctx0["free_rao"].copy()})
    rows, g = st["subnets"], st["globals"]
    root = rows[0]
    root_tao, weight = root["SubnetTAO"], g["TaoWeight"]
    credit = int(issuance_emission(t, g["TotalIssuance"], g["Balances.TotalIssuance"], root["SubnetAlphaIn"],
                                   root["SubnetAlphaOut"], root["BalancerAlphaReservoir"])["next"]["block_credit_rao"])
    demand = {n: Subnet(r["NetworksAdded"], r["FirstEmissionBlockNumber"], r["SubtokenEnabled"],
                        r["NetworkRegistrationAllowed"], r["SubnetEmissionEnabled"], r["SubnetMechanism"],
                        r["SubnetMovingPrice"], r["MinerBurned"]) for n, r in rows.items()}
    refresh = (t // BAR_PERIOD + 1) * BAR_PERIOD
    gate_block = refresh - 1 if refresh <= end else t
    awards = gate_and_awards(gate_block, demand, credit_rao=credit, bar=g["EmissionGateBar"],
                             rank=g["EmissionBarRank"], quantile=g["EmissionBarQuantile"],
                             exponent=g["EmissionGateExponent"])["next"]
    g["EmissionGateBar"] = awards["emission_gate_bar"]
    prices = {n: spot(r["SubnetMechanism"], _pool(r)) for n, r in rows.items()}
    terms, amounts, options = {}, {}, {}
    for n, a in awards["subnets"].items():
        r = rows[n]
        supply = alpha_issuance(r["SubnetAlphaIn"], r["SubnetAlphaOut"], r["BalancerAlphaReservoir"])
        term = injection_terms(t, tao_award_q32=a["tao_award_q32"], alpha_emission_rao=issuance_schedule(supply),
                               spot_q64=prices[n], root_tao=root_tao, tao_weight_parts=weight,
                               alpha_in=r["SubnetAlphaIn"], alpha_out=r["SubnetAlphaOut"],
                               alpha_reservoir=r["BalancerAlphaReservoir"])
        terms[n] = term
        amounts[n] = tuple(whole_rao(term[k]) for k in ("tao_in_q32", "alpha_in_q32", "excess_tao_q32"))
        facts = (funding or {}).get(n, {})
        options[n] = dict(account=facts.get("account", r["NetworksAdded"]),
                          initialized=facts.get("initialized", r.get("PalSwapInitialized")),
                          buy_resolves=facts.get("buy_resolves"), refund_succeeds=facts.get("refund_succeeds"),
                          injection_resolves=facts.get("injection_resolves"))
        if any(options[n][k] is None for k in FUNDING_KEYS):
            raise ValueError(f"step mode needs resolved funding for SN{n}")
    clock = dict.fromkeys(rows, t)
    budget = credit * blocks
    spent, minted, dust, oracle_at = {}, dict.fromkeys(rows, 0), 0, t
    g["TotalIssuance"] = min(U64_MAX, g["TotalIssuance"] + budget)
    g["Balances.TotalIssuance"] = min(U64_MAX, g["Balances.TotalIssuance"] + budget)

    def catch_up(n, height):
        nonlocal budget, dust
        j = height - clock[n]
        if j < 0:
            raise ArithmeticError(f"step accrual out of order at {height} SN{n}")
        clock[n] = height
        if not j or n not in terms:
            return
        tao, alpha, excess = amounts[n]
        row, rest, stake, _ = _pool_branch(height - 1, st["subnets"][n], (tao * j, alpha * j, excess * j), budget,
                                           **options[n])
        spend, budget = budget - rest, rest
        spent[n] = spent.get(n, 0) + spend
        out_q32 = terms[n]["alpha_out_q32"] * j
        # The split's root proportion reads issuance after the mint. Per block that issuance grows by the injected
        # and minted alpha; read it at the segment's mean block, (j - 1) // 2 blocks of growth before its end.
        shift = min(row["SubnetAlphaIn"], (j - 1) // 2 * (alpha + whole_rao(terms[n]["alpha_out_q32"])))
        accrued = _accrue(height - 1, row | {"SubnetAlphaIn": row["SubnetAlphaIn"] - shift}, {"alpha_out_q32": out_q32},
                          root_tao, weight, awards["root_allowed"])
        accrued["SubnetAlphaIn"] = row["SubnetAlphaIn"]
        assigned = sum(accrued[k] - row[k] for k in (*PENDINGS, "PendingGammaEmission", "AlphaRecycled", "AlphaBurned"))
        dust += whole_rao(out_q32) - assigned
        minted[n] += alpha * j + whole_rao(out_q32)
        for k in ("SubnetTaoInEmission", "SubnetAlphaInEmission", "SubnetExcessTao", "SubnetAlphaOutEmission"):
            accrued[k] //= j  # per-block counters
        st["subnets"][n] = accrued
        gl = st["globals"]
        gl["TotalStake"] = min(U64_MAX, gl["TotalStake"] + stake)
        ctx = st["gamma_context"]
        account, balances = ctx["pot_accounts"].get(n), ctx["free_rao"]
        if spend and account in balances and not isinstance(balances[account], dict):
            balances[account] = min(U64_MAX, (balances[account] or 0) + spend)

    def drift(height):
        """forecast.run_scenario's per-block oracle update, block by block up to `height`."""
        nonlocal oracle_at
        oracle = st["globals"]["TaoUsdPrice"]
        if oracle is None or height <= oracle_at:
            return
        accepted, fed, cap = oracle["accepted"], oracle["fed_at"], min(oracle["feed"], U64_MAX)
        for x in range(oracle_at + 1, height + 1):
            if accepted == cap:
                break
            accepted = min(cap, accepted + max(0, x - fed) * ((accepted * 66_000 + 10**9 - 1) // 10**9))
            fed = x
        st["globals"]["TaoUsdPrice"] = oracle | dict(accepted=accepted, fed_at=height)
        oracle_at = height

    heights, patches, deferrals, unresolved = epoch_schedule(rows, t, blocks, g["MaxEpochsPerBlock"])
    payouts, conversions = {}, []
    for height, n in sorted((hs[-1], n) for n, hs in heights.items() if hs):
        catch_up(n, height)
        r = st["subnets"][n]
        legs, labels = _light_payout(r, {})
        gross = sum(r[k] for k in PENDINGS)
        st["subnets"][n] = r | _payout(r, legs) | dict.fromkeys(PENDINGS, 0)
        payouts[n] = dict(height=height, gross=gross, legs=legs, labels=labels)
        if r["SubnetGammaEmission"]:
            for target, _ in r["SubnetGammaEmission"]:
                if target in clock:
                    catch_up(target, height)
            drift(height - 1)
            leg = convert_epoch_gamma(height - 1, n, st["subnets"], st["globals"], st["gamma_context"])
            st["subnets"], st["globals"], st["gamma_context"] = leg["subnets"], leg["globals"], leg["context"]
            conversions.extend(leg["conversions"])
        if on_epoch is not None:
            on_epoch(height, n, gross, legs, st)
    for n in operating_order(st["subnets"]):
        catch_up(n, end)
    rows, g = st["subnets"], st["globals"]
    for n, r in rows.items():
        moving, fast, gamma = step_anchors(t, blocks, n, r, prices[n], g["SubnetMovingAlpha"])
        r.update(SubnetMovingPrice=moving, SubnetFastMovingPrice=fast, SubnetGammaPrice=gamma)
        if n in terms:
            r["RootProp"] = root_proportion(rows[0]["SubnetTAO"], weight,
                                            alpha_issuance(r["SubnetAlphaIn"], r["SubnetAlphaOut"],
                                                           r["BalancerAlphaReservoir"]))
        if n in patches:
            r.update(patches[n])
    recycled = budget
    for ledger in ("TotalIssuance", "Balances.TotalIssuance"):
        g[ledger] = max(0, g[ledger] - recycled)
    drift(end)
    st["number"] = end
    return dict(block=end, phase=STEP, blocks=blocks, credit=credit * blocks, spent=spent, recycled=recycled,
                epochs=heights, deferrals=deferrals, unresolved=unresolved, payouts=payouts, conversions=conversions,
                minted=minted, unassigned_split_rao=dust, opening=opening, next_state=st)
