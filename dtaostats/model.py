"""Transparent aggregate forecast, distinct from full-runtime execution (Part 3)."""

import copy
import math

BLOCKS_PER_DAY = 7200


def price(s):
    if s["mechanism"] == 0:
        return 1.0
    if s["alpha_in"] <= 0 or s["tao"] <= 0:
        return 0.0
    w = s["quote_weight"]
    return (1 - w) / w * s["tao"] / s["alpha_in"]


def emission(issuance, supply=21_000_000):
    if issuance >= supply:
        return 0.0
    if issuance < 0:
        raise ValueError("Negative issuance")
    halvings = max(0, math.floor(-math.log2(1 - issuance / supply)))
    return 2.0 ** -halvings


def normalize(values):
    total = sum(values)
    return [v / total for v in values] if total > 0 else [0.0] * len(values)


def shares(subnets, g, block):
    """Eligibility -> EMA demand -> miner-burn scaling -> Hill gate -> enabled shares."""
    eligible = [s for s in subnets if s["first_emission"] is not None and s["subtoken_enabled"] and s["registration_allowed"]]
    values = normalize([1.0 if s["mechanism"] == 0 else max(0.0, s["moving_price"]) for s in eligible])
    adjusted = [v * (1 - s["miner_burned"]) for v, s in zip(values, eligible)]
    if sum(adjusted) > 0:
        values = normalize(adjusted)
    if g["gate_bar"] == 0 or block % 360 == 0:
        ordered = sorted((v for v in values if v > 0), reverse=True)
        if ordered:
            if g["gate_rank"] > 0:
                g["gate_bar"] = ordered[min(g["gate_rank"], len(ordered)) - 1]
            else:
                cumulative = 0
                for v in ordered:
                    cumulative += v
                    g["gate_bar"] = v
                    if cumulative >= g["gate_quantile"]:
                        break
    if g["gate_bar"] > 0:
        gated = []
        for v in values:
            if v <= 0:
                gated.append(0.0)
                continue
            exponent = g["gate_exponent"] * math.log(g["gate_bar"] / v)
            gate = 0.0 if exponent > 700 else 1.0 / (1 + math.exp(exponent))
            gated.append(v * gate)
        if sum(gated) > 0:
            values = normalize(gated)
    values = normalize([v if s["emission_enabled"] else 0 for v, s in zip(values, eligible)])
    return dict(zip((s["netuid"] for s in eligible), values))


def buy(s, tao, fee=False):
    if tao <= 0 or min(s["tao"], s["alpha_in"]) <= 0:
        return 0.0
    active = tao * (1 - s["fee_rate"] / 65535) if fee else tao
    w = s["quote_weight"]
    out = -s["alpha_in"] * math.expm1(-w / (1 - w) * math.log1p(active / s["tao"]))
    s["tao"] += active
    s["alpha_in"] -= out
    return out


def sell(s, alpha, fee=False):
    if alpha <= 0 or min(s["tao"], s["alpha_in"]) <= 0:
        return 0.0
    active = alpha * (1 - s["fee_rate"] / 65535) if fee else alpha
    w = s["quote_weight"]
    out = -s["tao"] * math.expm1(-(1 - w) / w * math.log1p(active / s["alpha_in"]))
    s["alpha_in"] += active
    s["tao"] -= out
    return out


def inject(s, tao, alpha):
    """Port the runtime's both/alpha-only/TAO-only reservoir selection order."""
    tao += s["tao_reservoir"]
    alpha += s["alpha_reservoir"]
    w, x, y = s["quote_weight"], s["alpha_in"], s["tao"]
    for dt, da in ((tao, alpha), (0.0, alpha), (tao, 0.0)):
        q1, q2 = (1 - w) * y * (x + da), w * x * (y + dt)
        new_w = q2 / (q1 + q2) if q1 + q2 > 0 else 0.5
        if 0.01 <= new_w <= 0.99:
            s["quote_weight"] = new_w
            s["tao"], s["alpha_in"] = y + dt, x + da
            s["tao_reservoir"], s["alpha_reservoir"] = tao - dt, alpha - da
            return dt, da
    s["tao_reservoir"], s["alpha_reservoir"] = tao, alpha
    return 0.0, 0.0


def root_proportion(s, g):
    weighted = g["root_tao"] * g["tao_weight"]
    return weighted / (weighted + s["issuance"]) if weighted + s["issuance"] > 0 else 0.0


def simulate(snapshot, blocks, step=20, miners_sell=False):
    """Local integration only; protocol parameters and miner-burn ratios are frozen.

    Split at every gate update; step=1 is the highest-resolution aggregate model.
    Gamma conversion, miner selling and epoch distribution use smoothed flows.
    Root basket claims and discretionary transactions are absent by construction.
    """
    if blocks < 0 or not 1 <= step <= 360:
        raise ValueError("blocks must be nonnegative and step must be 1..360")
    state = copy.deepcopy(snapshot)
    subnets, g = state["subnets"], state["globals"]
    by_id = {s["netuid"]: s for s in subnets}
    rewards = {s["netuid"]: 0.0 for s in subnets}
    elapsed = 0
    while elapsed < blocks:
        block = snapshot["source"]["block"] + elapsed + 1
        dt = min(step, blocks - elapsed, 360 - block % 360 if block % 360 else 1)
        allocation = shares(subnets, g, block)
        tao_emission = emission(g["total_issuance"]) * g["default_block_emission"]
        g["total_issuance"] += tao_emission * dt
        root_on = sum(1 if s["mechanism"] == 0 else s["moving_price"] for s in subnets if s["netuid"] in allocation) > 1
        gamma_flows = []
        for s in subnets:
            if s["netuid"] not in allocation:
                continue
            alpha_emission = emission(s["issuance"]) * g["default_block_emission"]
            issued = alpha_emission * dt
            p, rp = price(s), root_proportion(s, g)
            tao = tao_emission * allocation[s["netuid"]] * dt
            ai = min(tao / p, rp * issued) if p > 0 else 0.0
            ti = ai * p
            excess = max(0.0, tao - ti)
            if s["mechanism"] == 0:
                excess = 0.0
            bought = buy(s, excess)
            s["protocol_alpha"] += bought
            s["alpha_out"] += bought
            inject(s, ti, ai)
            burn, recycle, owner, validator, miner = s["weights"]
            root = min(validator, g["default_validator_share"] * rp)
            root_recycle = 0 if root_on else root
            withheld = miner * s["miner_burned"]
            recycled_miner = withheld if s["recycle_or_burn"] else 0.0
            burned_miner = withheld - recycled_miner
            recycled = (recycle + root_recycle + recycled_miner) * issued
            burned = (burn + burned_miner) * issued
            s["issuance"] += issued + ai - recycled
            s["alpha_out"] += issued - recycled
            s["alpha_burned"] += burned
            # A representative alpha validator stake, before validator take, compounds.
            staked = s["total_staked"]
            validator_reward = max(0.0, validator - root) * issued
            if staked > 0:
                rewards[s["netuid"]] += validator_reward / staked
            s["total_staked"] += (owner + validator - root_recycle + miner - withheld) * issued
            if miners_sell:
                amount = (miner - withheld) * issued
                sell(s, amount, fee=True)
                s["alpha_out"] = max(0.0, s["alpha_out"] - amount)
                s["total_staked"] = max(0.0, s["total_staked"] - amount)
            for target, share in s["gamma_shares"]:
                gamma_flows.append((s, target, issued * share))
        for source, target_id, amount in gamma_flows:
            target = by_id.get(target_id)
            oracle = g["oracle_valid"]
            fresh = oracle and block - oracle["fed_at"] <= 300 and oracle["accepted"] > 0
            if not g["gamma_enabled"] or not target or not target["gamma_enabled"] or not fresh:
                source["pending_gamma"] += amount
                continue
            tao = sell(source, amount, fee=True)
            source["alpha_out"] = max(0.0, source["alpha_out"] - amount)
            burned = buy(target, tao, fee=True)
            target["alpha_out"] += burned
            target["alpha_burned"] += burned
        for s in subnets:
            if s["mechanism"] == 1:
                age = max(0, block - ((s["first_emission"] or (block + 1)) - 1))
                a = g["moving_alpha"] * age / (age + s["ema_halving_blocks"]) if age else 0.0
                s["moving_price"] += (min(price(s), 1.0) - s["moving_price"]) * -math.expm1(dt * math.log1p(-min(a, 0.999999)))
        elapsed += dt
    return state, {uid: math.expm1(r) for uid, r in rewards.items()}


def metrics(s, g):
    held = s["total_staked"] + s["protocol_alpha"]
    copy_ = dict(s)
    sell(copy_, held)
    locked = copy_["tao"]
    return {"price": price(s), "trading_price": price(s),
            "low_price": price(copy_), "tao_in": s["tao"], "alpha_in": s["alpha_in"],
            "alpha_out": s["alpha_out"], "alpha_held": held, "alpha_burned": s["alpha_burned"],
            "alpha_ratio": s["alpha_in"] / held if held else None,
            "tao_locked": locked, "tao_dereg_excess": None,
            "liq_price": s["tao"] / held if held else None,
            "root_prop": root_proportion(s, g), "yield_4wpct": None,
            "burnpct": s["weights"][4] * s["miner_burned"],
            "moving_price": s["moving_price"], "quote_weight": s["quote_weight"],
            "protocol_alpha": s["protocol_alpha"], "miner_burn_fraction": s["miner_burned"],
            "emission_weights": s["weights"], "gamma_shares": s["gamma_shares"],
            "total_staked": s["total_staked"], "alpha_issuance": s["issuance"],
            "tao_reservoir": s["tao_reservoir"], "alpha_reservoir": s["alpha_reservoir"]}


def report(snapshot, blocks=201600, step=20, miners_sell=False):
    end, yields = simulate(snapshot, blocks, step, miners_sell) if blocks else (snapshot, {})
    ends = {s["netuid"]: s for s in end["subnets"]}
    result = {"time": snapshot["source"]["timestamp"], "block": snapshot["source"]["block"],
              "_meta": {"schema_version": 1, "source": snapshot["source"],
                        "engine": "python-aggregate", "simulation_blocks": blocks, "step": step,
                        "scenario": "miners-sell" if miners_sell else "no-user-transactions",
                        "accuracy": "approximate forecast; snapshot balances are direct chain reads",
                        "assumptions": ["Runtime and governance parameters frozen", "Miner burn ratios frozen",
                            "Epoch payouts and gamma flows smoothed", "No root basket claims or discretionary trades",
                            "No validator-take or individual Yuma forecast", "IEEE-754 arithmetic, not runtime fixed-point"],
                        "unavailable": {"tao_dereg_excess": "Legacy/custom dissolution semantics are not inferred"},
                        "acquisition": snapshot.get("acquisition", {})}}
    for s in snapshot["subnets"]:
        uid = s["netuid"]
        row = metrics(s, snapshot["globals"])
        final_price = price(ends[uid])
        ratio = final_price / row["price"] if row["price"] > 0 else None
        gain = yields.get(uid, 0.0)
        combined = ((1 + gain) * ratio - 1) * 100 if ratio is not None else None
        row["forecast"] = {"blocks": blocks, "price": final_price,
                           "staking_yield_pct": gain * 100 if blocks else None,
                           "total_return_pct": combined if blocks else None}
        row["yield_4wpct"] = combined if blocks == 201600 else None
        result[f"sn{uid}"] = row
    return result
