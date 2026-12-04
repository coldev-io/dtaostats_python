"""Adapt the decoded add-on, read at the same block hash, to the economic hook's inputs."""

from .amm import Pool, swap_fill
from .emission import SUPPLY, schedule
from .fixed import Q64, U64_MAX, umul
from .phases import DRAIN, OBSERVED, missing
from .sim import advance_block


def _escrow_quotes(parent, options, selected, escrow):
    """staking/basket_views.rs:31-75, basket_flush.rs:773-815. Quote at the hook's own reserves."""
    if (escrow["hash"], escrow["block"]) != (parent["hash"], parent["number"]):
        raise ValueError("escrow evidence differs from parent")
    if escrow["error"] or escrow["fake"]:
        return None
    projection = advance_block(parent, **options)
    if any(v not in ("not due", "outside schedule") for v in projection["epoch"]["statuses"].values()):
        return None
    return _quote_holdings(parent["number"], projection[DRAIN]["subnets"], selected, escrow)


def _quote_holdings(block, rows, selected, escrow):
    """staking/basket_views.rs:31-75, basket_flush.rs:773-815. Both terminal sales at quiet post-drain reserves."""
    bounds = {}
    for n, credit, leg in selected:
        if leg != "batch":
            continue
        h = escrow["per_origin"].get(str(n), {})
        if (h.get("class") != leg or h.get("credit") != credit or h["retired"] or h["denominator_zero"]
                or h["row_epoch"] != h["pool_epoch"] or not h["share_present"]
                or h["held_after"] != h["held"] + h["assigned"] or h["assigned"] != credit):
            return None
        r = rows[n]
        if not isinstance(r.get("PalSwapInitialized"), bool) or any(isinstance(r[k], dict)
                for k in ("SubnetTAO", "SubnetAlphaIn", "SwapBalancer")):
            return None
        pool = Pool(int(r["SubnetTAO"]), int(r["SubnetAlphaIn"]), r["SwapBalancer"])
        quotes = []
        for alpha in (h["held"], h["held_after"]):
            if not 0 < alpha <= min(U64_MAX, pool.alpha*1000):
                return None
            fill = swap_fill(block, pool, "sell", alpha, 1000, mechanism=r["SubnetMechanism"],
                             fee_rate=r["FeeRate"], initialized=r["PalSwapInitialized"], drop_fees=True, simulate=True)
            if fill["error"] or int(fill["paid_out_rao"]) <= 0:
                return None
            quotes.append(int(fill["paid_out_rao"]))
        bounds[n] = tuple(quotes)
    return bounds


def _archive_arrears(parent, uge):
    """subtensor/src/lib.rs:4294, subnets/gamma.rs:242-262. Authenticate the decoded source/target prefix at H."""
    if (uge["hash"], uge["block"]) != (parent["hash"], parent["number"]) or uge["error"] or uge["fake"]:
        raise ValueError("UGE evidence differs from parent or is incomplete")
    lots = {}
    totals = {}
    for source, target, amount in uge["entries"]:
        if (type(source) is not int or type(target) is not int or not 0 <= target < 2**16
                or str(source) not in parent["subnets"] or (source, target) in lots
                or type(amount) is not int or not 0 <= amount <= U64_MAX):
            raise ValueError("invalid UGE entry")
        lots[source,target] = amount
        totals[str(source)] = totals.get(str(source), 0) + amount
    if (len(lots) != uge["count"] or sum(lots.values()) != uge["alpha_rao_total"]
            or totals != uge["alpha_rao_by_source"]):
        raise ValueError("inconsistent UGE archive totals")
    return lots


def captured_inputs(parent, addon, *, escrow=None, child_queue=None):
    """cb/tao.rs:246-315, runtime/src/lib.rs:525-545, staking/basket_flush.rs:286-342,504-553.

    Optional child_queue=(child header, recorded queue) certifies an observed flush outcome.
    Keep that comparison separate from parent-only predictions.
    """
    if addon["hash"] != parent["hash"]:
        raise ValueError("add-on hash differs from parent")
    g = parent["globals"]
    credit = min(schedule(g["SubtensorModule.TotalIssuance"]), max(0, SUPPLY - g["Balances.TotalIssuance"]))
    true, false = map(set, (addon["PalSwapInitialized_true"], addon["PalSwapInitialized_false"]))
    restricted = set(addon["pot_frozen_or_reserved_nonzero"])
    for kind in ("Freezes", "Holds", "Locks", "Reserves"):
        restricted.update(addon["balances_nonempty"][kind])
    funding = {}
    rows = {}
    for key, row in parent["subnets"].items():
        n = int(key)
        facts = {}
        if (n in true) != (n in false):
            facts["initialized"] = n in true
        free = addon["pot_free_rao"].get(str(n))
        if (free is not None and 500 <= free <= U64_MAX - credit and n not in restricted
                and n not in addon["pot_absent"] and addon["pot_providers_consumers"].get(str(n)) == [1, 0]
                and n not in addon["dissolve_cleanup_queue"] and row["SubtensorModule.NetworksAdded"]):
            facts.update(buy_resolves=True, injection_resolves=True, refund_succeeds=True)
        funding[n] = facts
        rows[key] = row.copy()
        if "initialized" in facts:
            rows[key]["Swap.PalSwapInitialized"] = facts["initialized"]
    if "unconverted_gamma_emission" in addon:
        for row in rows.values():
            row["SubtensorModule.UnconvertedGammaEmission"] = {}
        for n, target, amount in addon["unconverted_gamma_emission"]["entries"]:
            rows[str(n)]["SubtensorModule.UnconvertedGammaEmission"][target] = amount

    f = addon["flush_for_next_block"]
    selected = f["rows_by_netuid"]
    legs = [leg for _, _, leg in selected]
    verified = []
    for n, alpha, _ in selected:
        row = rows[str(n)]
        anchor = row["SubtensorModule.SubnetFastMovingPrice"]
        price = Q64 if n == 0 or row["SubtensorModule.SubnetMechanism"] != 1 else (anchor or {}).get("bits", 0)
        value = umul(price, alpha * Q64, 64) >> 64 if price else U64_MAX
        verified.append("dust" if value < f["threshold_rao"] else "batch")
    zero_flush = (not f["seed_migration_present"] and not f["not_exist"] and f["selected_hotkey_on_root"]
                  and f["after_cursor"] == len(selected) <= 256
                  and f["threshold_rao"] == min(U64_MAX, f["threshold_bits"] >> 32)
                  and f["rows"] == len(legs) == f["deferred"] and f["recycle"] == f["recycle_alpha_rao"] == 0
                  and legs.count("batch") == f["batch"] and legs.count("dust") == f["dust"]
                  and len(legs) == f["batch"] + f["dust"] and legs == verified)
    retry = missing("selected batch or deferred-credit evidence")
    if zero_flush:
        retry = dict(requeue={n: str(alpha) for n, alpha, leg in selected if leg == "batch"},
                     retain={n: str(alpha) for n, alpha, leg in selected if leg == "dust"}, recycled_rao="0")
    clean_refunds = all(x.get("refund_succeeds") for x in funding.values())
    parent = parent | {"subnets": rows}
    options = dict(funding=funding, refund_dust_rao=0 if clean_refunds else None, flush_recycled=None)
    quotes, evidence = None, "terminal holdings unread"
    if zero_flush and escrow is not None:
        quotes = _escrow_quotes(parent, options, selected, escrow)
        if quotes is not None:
            options["flush_recycled"], evidence = {}, "parent escrow, both realizable quotes"
    if zero_flush and child_queue is not None:
        child, q = child_queue
        if (child["parentHash"] != parent["hash"] or child["hash"] != q["hash"]
                or q["parent_block"] != parent["number"] or q["block"] != child["number"]
                or child["number"] != parent["number"]+1):
            raise ValueError("child queue evidence differs from replay")
        before = {str(n): amount for n, amount, _ in selected}
        if q["child_rows_by_netuid"] == before and not q["error"] and not q["fake"]:
            options["flush_recycled"], evidence = {}, "observed child queue: all original amounts requeued or retained"
    return dict(block=parent["number"], phase=OBSERVED, parent=parent, options=options,
                batch=f["batch"], dust=f["dust"], on_shared_failure=retry, escrow_quotes=quotes, flush_evidence=evidence)
