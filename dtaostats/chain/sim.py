"""One v497 block-step projected from decoded parent state; no transport or clock."""

from .amm import Pool, prices_and_anchors, spot
from .buys import execute_chain_buy_and_inject, injection_terms
from .emission import Subnet, alpha_issuance, issuance_emission, root_proportion, schedule as issuance_schedule
from .etao import accrue_split
from .fixed import U64_MAX, udiv
from .gate import gate_and_awards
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


def schedule_and_settle(block, rows, max_epochs, *, keys=None, epoch_outcomes=None):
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
            mode = r.get("SubnetEpochConsensus")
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
            if row["SubnetGammaEmission"]:
                gamma_sources.add(n)
            for field, result in _payout(row, (epoch_outcomes or {}).get(n, {})).items():
                after[n][field] = common([result if s == "drained" else row[field] for s, _ in paths], reason)
            after[n]["LastMechansimStepBlock"] = common(
                [height if s == "drained" else row["LastMechansimStepBlock"] for s, _ in paths], reason)
            if "LastYumaStepBlock" in row or row.get("SubnetEpochConsensus") != "Null":
                old = row.get("LastYumaStepBlock", missing("LastYumaStepBlock"))
                mode = row.get("SubnetEpochConsensus")
                stamp = height if mode == "Yuma" else old if mode == "Null" else missing("SubnetEpochConsensus")
                after[n]["LastYumaStepBlock"] = common([stamp if s == "drained" else old for s, _ in paths], reason)
    drained_amounts = {n: bucket if "missing" in bucket else
                       {k: str(v) if isinstance(v, int) else v for k, v in bucket.items()}
                       for n, bucket in buckets.items()}
    return dict(block=height, phase=DRAIN, subnets=drained, settled=after, statuses=statuses,
                settled_stage="after supplied payouts, before flush/anchors", drained_rao=drained_amounts,
                gamma_sources=sorted(gamma_sources),
                meta={"payout": "actual burned, recycled, withheld and total incentive amounts after recipient "
                                "rounding for each successful epoch. Omitted legs stay unresolved.",
                      "epoch_outcomes": epoch_outcomes or {},
                      "keys": "only complete supplied prefixes certify consistency",
                      "supplied_keys_prefixes": sorted(keys or {}),
                      "max_epochs": max_epochs,
                      "gamma": "epoch allotment and conversion bypassed; accrued pendings and arrears carried"})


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
    return {k: common([v.get(k) for v in variants], reason) for k in set().union(*(v.keys() for v in variants))}


def _accrue(block, row, terms, root_tao, weight, root_allowed):
    """run_coinbase.rs:313-406. Use this branch's post-buy balances."""
    result = accrue_split(block, alpha_out_q32=terms["alpha_out_q32"], weights=row["SubnetEmissionWeights"],
                          gamma_targets=row["SubnetGammaEmission"], root_allowed=root_allowed,
                          root_tao=root_tao, tao_weight_parts=weight, alpha_in=row["SubnetAlphaIn"],
                          alpha_reservoir=row["BalancerAlphaReservoir"],
                          state={key: row[key] for key in ACCRUAL_STATE})
    return row | {key: int(value) for key, value in result["before_epoch_rao"].items()}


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


def advance_block(parent, *, funding=None, keys=None, epoch_outcomes=None, flush_recycled=None,
                  refund_dust_rao=None, no_late_writes=False):
    """block_step.rs:7-38,55-97; run_coinbase.rs:30-76,289-325,458-578.

    parent is one decoded block (worker3 format) or a closed prior next_state. Inputs with
    unknown Currency/initialization outcomes are branched. flush_recycled is an explicit
    complete map of active-subnet recycle amounts from the queued batch, {} for none.
    refund_dust_rao is the total actual currency dust from undoing failed buys (ps/lib.rs:268-280).
    """
    block = parent["number"]
    height = block + 1
    g = _unpack(parent["globals"])
    # NetworksAdded Identity storage iterates the encoded little-endian u16, not decimal JSON keys.
    ordered = sorted(parent["subnets"].items(), key=lambda item: int(item[0]).to_bytes(2, "little"))
    rows = {int(n): _unpack(raw) for n, raw in ordered}
    observed = _receipt(block, OBSERVED, rows, g)
    observed["provenance"] = "simulated parent" if parent.get("phase") == END else "decoded parent"
    observed["hash"] = parent.get("hash")
    if parent.get("phase") == END:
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
    schedule = schedule_and_settle(block, pre, g["MaxEpochsPerBlock"], keys=keys, epoch_outcomes=epoch_outcomes)
    settled = schedule["settled"]
    gamma = {n: dict(PendingGammaEmission=r["PendingGammaEmission"],
                     UnconvertedGammaEmission=r.get("UnconvertedGammaEmission", missing("gamma arrears not captured")))
             for n, r in settled.items()}
    crossed = set()
    for n in schedule["gamma_sources"]:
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
        outputs = [prices_and_anchors(block, n, r["SubnetMechanism"], _pool(rows[n]),
                                      moving_price=r["SubnetMovingPrice"], fast_price=r["SubnetFastMovingPrice"],
                                      gamma_price=r["SubnetGammaPrice"], networks_added=r["NetworksAdded"],
                                      first_emission=r["FirstEmissionBlockNumber"], moving_alpha=g["SubnetMovingAlpha"],
                                      halving_blocks=r["EMAPriceHalvingBlocks"], post_coinbase_pool=_pool(v))["next"]
                   for v in candidates[n]]
        for field, attr in (("SubnetMovingPrice", "moving_price"), ("SubnetFastMovingPrice", "fast_moving_price"),
                            ("SubnetGammaPrice", "gamma_price")):
            row[field] = common([o[attr] for o in outputs], execution["branch_reasons"].get(n, "pool outcome"))
        if n in terms:
            status = schedule["statuses"][n]
            if recycle is None or isinstance(status, dict) or (status == "drained" and isinstance(r["SubnetAlphaOut"], dict)):
                row["RootProp"] = missing("outstanding alpha after epoch/flush")
            else:
                proportions = []
                for v in candidates[n]:
                    out = r["SubnetAlphaOut"] if status == "drained" else v["SubnetAlphaOut"]
                    issuance = alpha_issuance(v["SubnetAlphaIn"], max(0, out - recycle), v["BalancerAlphaReservoir"])
                    proportions.append(root_proportion(root_tao, weight, issuance))
                row["RootProp"] = common(proportions, "pool/epoch outcome")
        model[n] = row.copy()
        if n in schedule["gamma_sources"]:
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
    post_g = next_g.copy()
    if crossed:
        post_g["TotalStake"] = missing("excluded gamma swaps")
        for ledger in ("TotalIssuance", "Balances.TotalIssuance"):
            post_g[ledger] = missing("excluded gamma transfer/fee dust")
    unknown_end = missing("later hooks, extrinsics and idle/lifecycle effects not supplied")
    end_rows = post if no_late_writes else {n: dict.fromkeys(r, unknown_end) for n, r in post.items()}
    end_g = post_g.copy() if no_late_writes else dict.fromkeys(post_g, unknown_end)
    if "Timestamp.Now" in end_g:
        end_g["Timestamp.Now"] = missing("child timestamp inherent")
    pre_receipt = _receipt(height, PRE, pre, next_g)
    pre_receipt["fills"] = execution["fills"]
    pre_receipt["block_credit_rao"] = str(credit)
    seed_g = next_g if no_late_writes else end_g
    return {
        "meta": {"parent_hash": parent.get("hash"), "child_height": height,
                 "generation": {n: r["NetworkRegisteredAt"] for n, r in rows.items()},
                 "funding": funding or {}, "omitted_funding": "branch over Currency outcomes and PalSwapInitialized",
                 "refund_dust_rao": None if dust is None else str(dust),
                 "payout": schedule["meta"], "gamma": "pass-through after gross accrual in the simulation seed; "
                                                     "real post-step fields exposed only when independent",
                 "flush": flush_recycled if flush_recycled is not None else "unrecorded",
                 "end": "explicit no later economic writes" if no_late_writes else unknown_end,
                 "scope": "v497 with parent parameters and membership at hook entry. Registration prices, reveal "
                          "queues and relationship indices are outside the projected fields. Explicit epoch outcomes "
                          "supply recipient, lock, lease, childkey and reveal effects on payout aggregates."},
        OBSERVED: observed, PRE: pre_receipt, DRAIN: _receipt(height, DRAIN, schedule["subnets"], next_g),
        STEP: _receipt(height, STEP, post, post_g), END: _receipt(height, END, end_rows, end_g),
        "epoch": {"block": height, "phase": DRAIN, "statuses": schedule["statuses"], "drained_rao": schedule["drained_rao"]},
        "gamma_pass_through": _receipt(height, STEP, gamma, {}),
        "recycled_credit_rao": {"block": height, "phase": PRE, "value": recycled},
        "next_state": {"number": height, "phase": END, "label": "SIMULATED", "gamma": "pass-through",
                       "subnets": model if no_late_writes else end_rows,
                       "globals": {k: v for k, v in seed_g.items() if k != "Timestamp.Now"}},
    }
