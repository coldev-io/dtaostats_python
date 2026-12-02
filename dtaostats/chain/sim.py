"""One v497 block-step projected from decoded parent state; no transport or clock."""

from .amm import Pool, prices_and_anchors, spot
from .buys import execute_chain_buy_and_inject, injection_terms
from .emission import Subnet, alpha_issuance, issuance_emission, root_proportion, schedule as issuance_schedule
from .etao import accrue_split
from .fixed import U64_MAX, udiv
from .gate import gate_and_awards
from .gamma import convert_epoch_gamma
from .phases import DRAIN, END, OBSERVED, PRE, STEP, common, missing


PENDINGS = ("PendingServerEmission", "PendingValidatorEmission", "PendingRootAlphaDivs", "PendingOwnerCut")
POOL_COUNTERS = ("SubnetTaoInEmission", "SubnetExcessTao", "SubnetAlphaInEmission",
                 "SubnetAlphaOutEmission", "SubnetProtocolAlpha")
GOLDEN_ROWS = POOL_COUNTERS + PENDINGS + ("PendingGammaEmission", "SubnetMovingPrice", "RootProp")
ACCRUAL_STATE = PENDINGS + ("PendingGammaEmission", "SubnetOwnerCutAccrued", "SubnetAlphaOut",
                            "TotalAlphaIssuance", "AlphaBurned", "AlphaRecycled")


def _due(row, height, age):
    """coinbase/run_coinbase.rs:1290-1304. Null priority reads age before increment."""
    tempo, pending = row["Tempo"], row["PendingEpochAt"]
    return tempo != 0 and (0 < pending <= height or age > tempo or
                           max(0, height - row["LastEpochBlock"]) >= tempo)


def _payout(row, outcome):
    """run_coinbase.rs:817-851,887-892,1078-1085,1231-1242; coinbase/alpha.rs:38-58.

    All amounts are explicit epoch-only totals, after recipient rounding, before gamma and flush.
    """
    changes = {}
    for field, leg in (("SubnetAlphaOut", "recycled_rao"), ("TotalAlphaIssuance", "recycled_rao"),
                       ("AlphaRecycled", "recycled_rao"), ("AlphaBurned", "burned_rao")):
        amount = outcome.get(leg)
        old = row[field]
        if amount is None:
            changes[field] = missing(f"explicit epoch outcome for {leg}")
        elif isinstance(old, dict):
            changes[field] = old
        elif field in ("AlphaBurned", "AlphaRecycled"):
            changes[field] = min(U64_MAX, old + amount)
        else:
            changes[field] = max(0, old - amount)
    if "withheld_miner_rao" in outcome and "total_incentive_rao" in outcome:
        changes["MinerBurned"] = udiv(outcome["withheld_miner_rao"], outcome["total_incentive_rao"], 32)
    else:
        changes["MinerBurned"] = missing("explicit withheld_miner_rao and total_incentive_rao")
    return changes


def _light_payout(row, explicit):
    """run_coinbase.rs:749-779,829-892,1035-1093. Aggregate forecast over the four drained buckets."""
    server, validator, root, owner = (row[k] for k in PENDINGS)
    incentive = explicit.get("total_incentive_rao", server)
    withheld = explicit.get("withheld_miner_rao", min(incentive, incentive * row["MinerBurned"] >> 32))
    recycle = row.get("RecycleOrBurn") in ("Recycle", 1)  # enum order, ps/lib.rs:633-638
    legs = dict(server_paid_rao=incentive-withheld, validator_paid_rao=validator+(server if not incentive else 0),
                root_paid_rao=root, owner_paid_rao=owner, burned_rao=0 if recycle else withheld,
                recycled_rao=withheld if recycle else 0, withheld_miner_rao=withheld, total_incentive_rao=incentive)
    labels = {k: "EXPLICIT" if k in explicit else "SIMULATED light aggregate" for k in legs}
    legs.update(explicit)
    if any(not isinstance(legs[k], int) or not 0 <= legs[k] <= U64_MAX for k in labels):
        raise ValueError("epoch payout outside u64")
    return legs, labels


def schedule_and_settle(block, rows, max_epochs, *, keys=None, consistency_witness=None, epoch_outcomes=None,
                        light=False):
    """run_coinbase.rs:417-432,458-548,553-578; epoch/run_epoch.rs:1884-1898.

    rows are in NetworksAdded iteration order. keys[n] is the complete Keys UID-to-hotkey
    map (empty is consistent). Optional explicit payout legs exclude gamma and the later flush.
    """
    height = block + 1
    live = [n for n, r in rows.items() if n and r["NetworksAdded"]]
    priorities = []
    for n in live:
        r = rows[n]
        if _due(r, height, r["BlocksSinceLastStep"]):
            mode = r.get("SubnetEpochConsensus", "Yuma" if light else None)
            if mode != "Yuma":
                priorities.append(n)
            if mode == "Null":
                break
    else:
        priorities.append(None)
    options = {n: [] for n in rows}
    for priority in priorities:
        cap = min(max_epochs, 1) if priority is not None else max_epochs
        order = live if priority is None else [priority] + [n for n in live if n != priority]
        possible_used = {0}
        for n in order:
            row = rows[n]
            age = min(row["Tempo"] + 1, row["BlocksSinceLastStep"] + 1)
            if not _due(row, height, age):
                options[n].append(("not due", {"BlocksSinceLastStep": age}))
                continue
            seen = None if keys is None else keys.get(n)
            consistency = (True, False) if seen is None else (len(set(seen.values())) == len(seen),)
            if seen is None and n in (consistency_witness or {}):
                consistency = (consistency_witness[n],)
            elif seen is None and light:
                consistency = (True,)
            next_used = set()
            for used in possible_used:
                if used >= cap:
                    options[n].append(("deferred", dict(BlocksSinceLastStep=age, PendingEpochAt=min(U64_MAX, height + 1))))
                    next_used.add(used)
                    continue
                for consistent in consistency:
                    patch = dict(LastEpochBlock=height, PendingEpochAt=0,
                                 SubnetEpochIndex=min(U64_MAX, row["SubnetEpochIndex"] + 1),
                                 BlocksSinceLastStep=0 if consistent else age)
                    if consistent:
                        patch.update(dict.fromkeys(PENDINGS, 0))
                    options[n].append(("drained" if consistent else "inconsistent Keys", patch))
                    next_used.add(used + int(consistent))
            possible_used = next_used

    statuses, drained, after, buckets = {}, {}, {}, {}
    gamma_sources = set()
    outcomes = {}
    labels = {}
    for n in sorted(rows):  # BTreeMap settlement order, run_coinbase.rs:559-574
        row = rows[n]
        paths = options[n] or [("outside schedule", {})]
        reason = "due slot depends on unrecorded SubnetEpochConsensus or Keys"
        statuses[n] = common([status for status, _ in paths], reason)
        changed = set().union(*(p.keys() for _, p in paths))
        drained[n] = row | {k: common([p.get(k, row[k]) for _, p in paths], reason) for k in changed}
        buckets[n] = common([{k: row[k] for k in PENDINGS} if status == "drained" else {}
                             for status, _ in paths], reason)
        after[n] = drained[n].copy()
        if any(status == "drained" for status, _ in paths):
            explicit = (epoch_outcomes or {}).get(n, {})
            if light:
                outcomes[n], labels[n] = _light_payout(row, explicit)
            elif explicit:
                outcomes[n] = explicit
                labels[n] = dict.fromkeys(explicit, "EXPLICIT")
            if row["SubnetGammaEmission"]:
                gamma_sources.add(n)
            for field, result in _payout(row, outcomes.get(n, {})).items():
                after[n][field] = common([result if s == "drained" else row[field] for s, _ in paths], reason)
            after[n]["LastMechansimStepBlock"] = common(
                [height if s == "drained" else row["LastMechansimStepBlock"] for s, _ in paths], reason)
            if "LastYumaStepBlock" in row or row.get("SubnetEpochConsensus") != "Null":
                old = row.get("LastYumaStepBlock", missing("LastYumaStepBlock"))
                mode = row.get("SubnetEpochConsensus", "Yuma" if light else None)
                stamp = height if mode == "Yuma" else old if mode == "Null" else missing("SubnetEpochConsensus")
                after[n]["LastYumaStepBlock"] = common([stamp if s == "drained" else old for s, _ in paths], reason)
    drained_amounts = {n: bucket if "missing" in bucket else
                       {k: str(v) if isinstance(v, int) else v for k, v in bucket.items()}
                       for n, bucket in buckets.items()}
    return dict(block=height, phase=DRAIN, subnets=drained, settled=after, statuses=statuses,
                settled_stage="after supplied payouts, before flush/anchors", drained_rao=drained_amounts,
                gamma_sources=sorted(gamma_sources), outcomes=outcomes, leg_labels=labels,
                meta={"payout": ("explicit totals with individually labelled light estimates for missing legs" if light
                                 else "actual epoch totals after recipient rounding; omitted legs remain unresolved"),
                      "epoch_outcomes": epoch_outcomes or {},
                      "light": light,
                      "light_assumptions": ("consistent unread Keys, unread consensus Yuma, full miner assignment, "
                                            "last withholding fraction, unread RecycleOrBurn treated as Burn, "
                                            "assignable local/root/owner budgets, zero parent or collateral diversion"
                                            if light else None),
                      "keys": "complete prefixes override scenario assumptions",
                      "supplied_keys_prefixes": sorted(keys or {}),
                      "consistency_witness": consistency_witness or {},
                      "max_epochs": max_epochs,
                      "gamma": "after each executed payout in ascending netuid order"})


def _unpack(items):
    """Decode the golden integer/bit wrappers, p2-golden1-README.md:23-30. Keep both TAO ledgers."""
    fields = {}
    for key, value in items.items():
        name = key if key in ("Balances.TotalIssuance", "Timestamp.Now") else key.split(".")[-1]
        if isinstance(value, dict) and "bits" in value:
            value = value["bits"]
        if name == "SwapBalancer" and isinstance(value, dict) and "quote" in value:
            value = value["quote"]
        fields[name] = value
    return fields


def _pool(r):
    """sw/pallet/impls.rs:22-35; runtime/src/lib.rs:1177-1185."""
    return Pool(r["SubnetTAO"], r["SubnetAlphaIn"], r["SwapBalancer"])


def _group_rows(variants, reason):
    """Compare corresponding outcomes after each funding branch, run_coinbase.rs:295-325."""
    if len(variants) == 1:
        return variants[0].copy()
    return {k: common([v.get(k) for v in variants], reason) for k in set().union(*(v.keys() for v in variants))}


def _accrue(block, row, terms, root_tao, weight, root_allowed):
    """run_coinbase.rs:313-406. Use this branch's post-buy balances."""
    result = accrue_split(block, alpha_out_q32=terms["alpha_out_q32"], weights=row["SubnetEmissionWeights"],
                          gamma_targets=row["SubnetGammaEmission"], root_allowed=root_allowed,
                          root_tao=root_tao, tao_weight_parts=weight, alpha_in=row["SubnetAlphaIn"],
                          alpha_reservoir=row["BalancerAlphaReservoir"],
                          state={key: row[key] for key in ACCRUAL_STATE})
    return row | {key: int(value) for key, value in result["before_epoch_rao"].items()}


def _distribute_with_gamma(block, schedule, outcomes, globals_, context):
    """cb/run_coinbase.rs:553-578. Pay each drained subnet, then convert its lots before the next payout."""
    rows = schedule["subnets"].copy()
    touched, receipts = set(), []
    for n in sorted(rows):
        status = schedule["statuses"][n]
        if n not in touched:
            rows[n] = schedule["settled"][n]
        elif status == "drained" or isinstance(status, dict):
            # Earlier gamma swaps have already changed this pool's outstanding alpha.
            row = rows[n].copy()
            for key, value in _payout(row, outcomes.get(n, {})).items():
                row[key] = value if status == "drained" else common([value, row[key]], "unrecorded Keys or slot")
            for key in ("LastMechansimStepBlock", "LastYumaStepBlock"):
                if key in schedule["settled"][n]:
                    row[key] = schedule["settled"][n][key]
            rows[n] = row
        if n in schedule["gamma_sources"]:
            leg = convert_epoch_gamma(block, n, rows, globals_, context, certain_epoch=status == "drained")
            rows, globals_, context = leg["subnets"], leg["globals"], leg["context"]
            receipts.extend(leg["conversions"])
            touched.update(leg["touched"])
    return rows, globals_, context, touched, receipts


def _receipt(height, phase, rows, globals_):
    """Whole monetary storage values are decimal strings; fixed-point fields retain bits (golden-fields §1-3)."""
    money = {*POOL_COUNTERS, *PENDINGS, "PendingGammaEmission", "SubnetTAO", "SubnetAlphaIn",
             "SubnetAlphaOut", "TotalAlphaIssuance", "AlphaBurned", "AlphaRecycled", "SubnetOwnerCutAccrued",
             "BalancerTaoReservoir", "BalancerAlphaReservoir", "TotalIssuance", "Balances.TotalIssuance",
             "TotalStake", "SubnetLocked", "SubnetRootSellTao", "SubnetVolume"}
    def report(fields):
        result = {k: str(v) if k in money and isinstance(v, int) else v for k, v in fields.items()}
        arrears = result.get("UnconvertedGammaEmission")
        if isinstance(arrears, dict) and "missing" not in arrears:
            result["UnconvertedGammaEmission"] = {n: str(v) if isinstance(v, int) else v for n, v in arrears.items()}
        return result
    return dict(block=height, phase=phase, subnets={n: report(r) for n, r in rows.items()}, globals=report(globals_))


def advance_block(parent, *, funding=None, keys=None, consistency_witness=None, epoch_outcomes=None,
                  flush_recycled=None, refund_dust_rao=None, no_late_writes=False, gamma_context=None,
                  legacy_gamma=False, light=False, compact=False):
    """block_step.rs:7-38,55-97; run_coinbase.rs:30-76,289-325,458-578.

    parent is one decoded block (worker3 format) or a closed prior next_state. Inputs with
    unknown Currency/initialization outcomes are branched. flush_recycled is an explicit
    complete map of active-subnet recycle amounts from the queued batch, {} for none.
    refund_dust_rao is the total actual currency dust from undoing failed buys (ps/lib.rs:268-280).
    """
    block = parent["number"]
    height = block + 1
    decoded = compact and parent.get("phase") == END
    g = parent["globals"] if decoded else _unpack(parent["globals"])
    # NetworksAdded Identity storage iterates the encoded little-endian u16, not decimal JSON keys.
    ordered = sorted(parent["subnets"], key=lambda n: int(n).to_bytes(2, "little"))
    rows = {int(n): parent["subnets"][n] if decoded else _unpack(parent["subnets"][n]) for n in ordered}
    if not compact:
        observed = _receipt(block, OBSERVED, rows, g)
        observed["provenance"] = "simulated parent" if parent.get("phase") == END else "decoded parent"
        observed["hash"] = parent.get("hash")
    if parent.get("phase") == END and not decoded:
        for loc, fields in [("globals", g), *rows.items()]:
            for name, value in fields.items():
                if isinstance(value, dict) and "missing" in value and name != "UnconvertedGammaEmission":
                    raise ValueError(f"cannot seed another step: {loc}.{name}: {value['missing']}")
    root_tao, weight = rows[0]["SubnetTAO"], g["TaoWeight"]
    demand = {n: Subnet(r["NetworksAdded"], r["FirstEmissionBlockNumber"], r["SubtokenEnabled"],
                        r["NetworkRegistrationAllowed"], r["SubnetEmissionEnabled"], r["SubnetMechanism"],
                        r["SubnetMovingPrice"], r["MinerBurned"]) for n, r in rows.items()}
    root = rows[0]
    minted = issuance_emission(block, g["TotalIssuance"], g["Balances.TotalIssuance"],
                               root["SubnetAlphaIn"], root["SubnetAlphaOut"], root["BalancerAlphaReservoir"])
    credit = int(minted["next"]["block_credit_rao"])
    awards = gate_and_awards(block, demand, credit_rao=credit, bar=g["EmissionGateBar"], rank=g["EmissionBarRank"],
                             quantile=g["EmissionBarQuantile"], exponent=g["EmissionGateExponent"])["next"]
    terms = {}
    for n, a in awards["subnets"].items():
        r = rows[n]
        supply = alpha_issuance(r["SubnetAlphaIn"], r["SubnetAlphaOut"], r["BalancerAlphaReservoir"])
        terms[n] = injection_terms(block, tao_award_q32=a["tao_award_q32"],
                                   alpha_emission_rao=issuance_schedule(supply),
                                   spot_q64=spot(r["SubnetMechanism"], _pool(r)), root_tao=root_tao,
                                   tao_weight_parts=weight, alpha_in=r["SubnetAlphaIn"], alpha_out=r["SubnetAlphaOut"],
                                   alpha_reservoir=r["BalancerAlphaReservoir"])
    cleared = {n: r | {"SubnetRootSellTao": 0} for n, r in rows.items()}
    execution = execute_chain_buy_and_inject(block, cleared, terms, credit, funding=funding)
    recycled = execution["recycled_credit_rao"]
    next_g = g | {"EmissionGateBar": awards["emission_gate_bar"]}
    dust = refund_dust_rao if execution["refund_possible"] else 0
    for ledger in ("TotalIssuance", "Balances.TotalIssuance"):
        if isinstance(recycled, dict):
            next_g[ledger] = recycled
        elif dust is None:
            next_g[ledger] = missing("refunding pot System.Account/dust removal")
        else:
            next_g[ledger] = max(0, min(U64_MAX, g[ledger] + credit) - int(recycled) - dust)
    delta = execution["stake_delta"]
    next_g["TotalStake"] = delta if isinstance(delta, dict) else min(U64_MAX, g["TotalStake"] + delta)
    pre, candidates = {}, {}
    for n, variants in execution["alternatives"].items():
        if n in terms:
            variants = [_accrue(block, v, terms[n], root_tao, weight, awards["root_allowed"]) for v in variants]
        candidates[n] = variants
        pre[n] = _group_rows(variants, execution["branch_reasons"].get(n, "pool outcome"))
    schedule = schedule_and_settle(block, pre, g["MaxEpochsPerBlock"], keys=keys,
                                   consistency_witness=consistency_witness, epoch_outcomes=epoch_outcomes, light=light)
    settled = schedule["settled"]
    gamma = {n: dict(PendingGammaEmission=r["PendingGammaEmission"],
                     UnconvertedGammaEmission=r.get("UnconvertedGammaEmission", missing("gamma arrears not captured")))
             for n, r in settled.items()}
    post_g = next_g.copy()
    ctx = parent.get("gamma_context", {}) | (gamma_context or {})
    if "free_rao" in ctx and "pot_accounts" in ctx:
        balances = ctx["free_rao"].copy()
        for n, delta in execution["pot_spend"].items():
            account = ctx["pot_accounts"].get(n)
            if account in balances and delta != 0:
                free = balances[account]
                balances[account] = (min(U64_MAX, (free or 0) + delta)
                                     if isinstance(delta, int) and not isinstance(free, dict) else missing("pot credit"))
        ctx = ctx | {"free_rao": balances}
    crossed, touched, conversions = set(), set(), []
    if not legacy_gamma and schedule["gamma_sources"]:
        settled, post_g, ctx, touched, conversions = _distribute_with_gamma(
            block, schedule, schedule["outcomes"], post_g, ctx)
        for n in touched:
            candidates[n] = [settled[n]]
    for n in schedule["gamma_sources"] if legacy_gamma else ():
        for target, _ in pre[n]["SubnetGammaEmission"]:
            dest = pre.get(target)
            if (dest and dest["NetworksAdded"] and g["GammaEnabled"] and pre[n]["SubtokenEnabled"]
                    and dest["SubtokenEnabled"] and dest["SubnetGammaEnabled"]):
                crossed.update((n, target))
    post, model = {}, {}
    for n, r in settled.items():
        row = r.copy()
        # A flush can recycle outstanding alpha without moving the pool price.
        recycle = None if flush_recycled is None else flush_recycled.get(n, 0)
        if n and row["NetworksAdded"]:
            for name in ("SubnetAlphaOut", "TotalAlphaIssuance", "AlphaRecycled"):
                if recycle is None:
                    row[name] = missing("PendingBasketDeposits/PendingBasketFlushCursor and flush outcome")
                elif isinstance(row[name], int):
                    row[name] = (min(U64_MAX, row[name] + recycle) if name == "AlphaRecycled"
                                 else max(0, row[name] - recycle))
        unknown_pool = n in touched and isinstance(r["SubnetTAO"], dict)
        outputs = [] if unknown_pool else [prices_and_anchors(block, n, r["SubnetMechanism"], _pool(rows[n]),
                                      moving_price=r["SubnetMovingPrice"], fast_price=r["SubnetFastMovingPrice"],
                                      gamma_price=r["SubnetGammaPrice"], networks_added=r["NetworksAdded"],
                                      first_emission=r["FirstEmissionBlockNumber"], moving_alpha=g["SubnetMovingAlpha"],
                                      halving_blocks=r["EMAPriceHalvingBlocks"], post_coinbase_pool=_pool(v))["next"]
                   for v in candidates[n]]
        for field, attr in (("SubnetMovingPrice", "moving_price"), ("SubnetFastMovingPrice", "fast_moving_price"),
                            ("SubnetGammaPrice", "gamma_price")):
            row[field] = (missing("gamma pool at the anchor hook") if unknown_pool else
                          common([o[attr] for o in outputs], execution["branch_reasons"].get(n, "pool outcome")))
        if n in terms:
            status = schedule["statuses"][n]
            if (unknown_pool or isinstance(settled[0]["SubnetTAO"], dict) or recycle is None or isinstance(status, dict)
                    or (status == "drained" or n in touched) and isinstance(r["SubnetAlphaOut"], dict)):
                row["RootProp"] = missing("outstanding alpha after epoch/flush")
            else:
                proportions = []
                for v in candidates[n]:
                    out = r["SubnetAlphaOut"] if status == "drained" else v["SubnetAlphaOut"]
                    issuance = alpha_issuance(v["SubnetAlphaIn"], max(0, out - recycle), v["BalancerAlphaReservoir"])
                    proportions.append(root_proportion(settled[0]["SubnetTAO"], weight, issuance))
                row["RootProp"] = common(proportions, "pool/epoch outcome")
        model[n] = row.copy()
        if legacy_gamma and n in schedule["gamma_sources"]:
            row["PendingGammaEmission"] = missing("excluded epoch gamma allotment")
            row["UnconvertedGammaEmission"] = missing("excluded epoch gamma arrears")
        if n in crossed:
            for name in ("SubnetTAO", "SubnetAlphaIn", "SubnetAlphaOut", "AlphaBurned", "SwapBalancer", "PalSwapInitialized",
                         "SubnetMovingPrice", "SubnetFastMovingPrice", "SubnetGammaPrice", "RootProp"):
                row[name] = missing("excluded gamma conversion can change source/target state")
            if "SubnetVolume" in row:
                row["SubnetVolume"] = missing("excluded gamma swaps")
        if 0 in crossed and n in terms:
            row["RootProp"] = missing("excluded conversion changes root TAO")
        post[n] = row
    if crossed:
        post_g["TotalStake"] = missing("excluded gamma swaps")
        for ledger in ("TotalIssuance", "Balances.TotalIssuance"):
            post_g[ledger] = missing("excluded gamma transfer/fee dust")
    if compact:
        if not (light and no_late_writes and flush_recycled is not None) or legacy_gamma:
            raise ValueError("compact receipts require a closed light forecast")
        return dict(block=height, phase=STEP, pre=pre, opening=rows, emitted=terms,
                    spent=execution["pot_spend"], credit=credit, recycled=int(recycled), conversions=conversions,
                    payouts=schedule["outcomes"], leg_labels=schedule["leg_labels"], statuses=schedule["statuses"],
                    next_state=dict(number=height, phase=END, globals=post_g, subnets=model, gamma_context=ctx))
    unknown_end = missing("later hooks, extrinsics and idle/lifecycle effects not supplied")
    end_rows = post if no_late_writes else {n: dict.fromkeys(r, unknown_end) for n, r in post.items()}
    end_g = post_g.copy() if no_late_writes else dict.fromkeys(post_g, unknown_end)
    if "Timestamp.Now" in end_g:
        end_g["Timestamp.Now"] = missing("child timestamp inherent")
    pre_receipt = _receipt(height, PRE, pre, next_g)
    pre_receipt["fills"] = execution["fills"]
    pre_receipt["block_credit_rao"] = str(credit)
    seed_g = (next_g if legacy_gamma else post_g) if no_late_writes else end_g
    gamma_mode = "pass-through" if legacy_gamma else "epoch conversion"
    return {
        "meta": {"parent_hash": parent.get("hash"), "child_height": height,
                 "generation": {n: r["NetworkRegisteredAt"] for n, r in rows.items()},
                 "funding": funding or {}, "omitted_funding": "branch over Currency outcomes and PalSwapInitialized",
                 "refund_dust_rao": None if dust is None else str(dust),
                 "payout": schedule["meta"], "gamma": gamma_mode,
                 "flush": flush_recycled if flush_recycled is not None else "unrecorded",
                 "end": "explicit no later economic writes" if no_late_writes else unknown_end,
                 "scope": "v497 with parent parameters and membership at hook entry. Registration prices, reveal "
                          "queues and relationship indices are outside the projected fields. Explicit epoch outcomes "
                          "supply recipient, lock, lease, childkey and reveal effects on payout aggregates."},
        OBSERVED: observed, PRE: pre_receipt, DRAIN: _receipt(height, DRAIN, schedule["subnets"], next_g),
        STEP: _receipt(height, STEP, post, post_g), END: _receipt(height, END, end_rows, end_g),
        "epoch": {"block": height, "phase": DRAIN, "statuses": schedule["statuses"], "drained_rao": schedule["drained_rao"],
                  "payouts": {n: {leg: str(value) for leg, value in legs.items()}
                              for n, legs in schedule["outcomes"].items()}, "leg_labels": schedule["leg_labels"]},
        **({"gamma_pass_through": _receipt(height, STEP, gamma, {})} if legacy_gamma else {}),
        "epoch_gamma": dict(block=height, phase=STEP, conversions=conversions),
        "recycled_credit_rao": {"block": height, "phase": PRE, "value": recycled},
        "next_state": {"number": height, "phase": END, "label": "SIMULATED", "gamma": gamma_mode,
                       "gamma_context": {k: v for k, v in ctx.items() if k not in ("author", "SubnetOwner", "SubnetOwnerHotkey")},
                       "subnets": model if no_late_writes else end_rows,
                       "globals": {k: v for k, v in seed_g.items() if k != "Timestamp.Now"}},
    }


def simulate_yield(parent, *, pot_free=None, epoch_outcomes=None, gamma_arrears=None):
    """cm-C0031-sa01b-ruling.md:2-6, schema r1c:475-627. All nine post-step horizon objects per listed subnet."""
    from .forecast import HORIZONS, SCENARIOS, run_scenario
    trajectories = {s: run_scenario(parent, s, HORIZONS, pot_free=pot_free, epoch_outcomes=epoch_outcomes,
                                    gamma_arrears=gamma_arrears)
                    for s in SCENARIOS}
    rows = {}
    for n, observed in trajectories["none"]["observed"].items():
        sim = {s: trajectories[s]["horizons"][n] for s in SCENARIOS}
        rows[f"sn{n}"] = dict(observed=observed, sim=sim, yield_4wpct=sim["root_miner"]["201600"]["est_yield_pct"])
    return dict(block=parent["number"], phase="SIMULATED", rows=rows,
                yield_base=trajectories["none"]["yield_base"],
                audit={s:t["audit"] for s,t in trajectories.items()}, assumptions=trajectories["none"]["assumptions"])
