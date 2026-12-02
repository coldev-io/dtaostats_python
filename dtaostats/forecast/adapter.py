"""The forecast's input: one block's snapshot (reads.Snapshot) as the decoded parent block the chain forecast reads.

The forecast reads five keys of it: number, hash, globals, subnets and uge. Names are qualified
("SubtensorModule.Tempo", "Swap.FeeRate", "Balances.TotalIssuance"), subnets are keyed by the decimal netuid with root
as "0", fixed-point values are wrapped as {"bits": n} and the Balancer weight as {"quote": n}: the same forms as a
recorded, decoded block (tests/fixtures/p2-golden2-pair-9631888-decoded.json). Root is in the subnets exactly once, as
"0". uge is the block's UnconvertedGammaEmission map in the form of a recorded archive read
(tests/fixtures/p2-golden2-uge-9631888-summary.json). The forecast's other optional inputs, the add-on and the escrow
(chain/forecast.py), are left out: the run reads neither, and the forecast's labels say so.
"""

from ..reads import GLOBALS, SUBNET_ITEMS

# The fixed-point items (U64F64, U96F32, I96F32): the decoded block wraps their bits as {"bits": n}.
FIXED_POINT = frozenset({
    "EmissionBarQuantile", "EmissionGateBar", "EmissionGateExponent", "SubnetMovingAlpha",
    "MinerBurned", "RootProp", "SubnetFastMovingPrice", "SubnetGammaPrice", "SubnetMovingPrice",
})
# Items the run reads for the files that the forecast does not read: left out of its input.
NOT_READ = frozenset({"TotalAlphaStaked"})


def qualified(item):
    return f"{item.pallet}.{item.name}"


def value(item, raw):
    """One snapshot value in the decoded block's form; an absent optional value (None) stays None."""
    if raw is None:
        return None
    if item.name in FIXED_POINT:
        return {"bits": raw}
    if item.name == "SwapBalancer":
        return {"quote": raw}
    if isinstance(raw, tuple):
        return [list(part) if isinstance(part, tuple) else part for part in raw]
    if isinstance(raw, dict):
        return dict(raw)
    return raw


def uge(snapshot):
    """The block's UnconvertedGammaEmission entries as the forecast checks them: [source, target, alpha rao] in key
    order, with their count and totals. None when an entry's source netuid is not a subnet at the block: the forecast
    holds arrears only on its subnets, so it then runs without the map and labels every row's gamma arrear
    uncaptured."""
    if any(source not in snapshot.subnets for source, _ in snapshot.unconverted_gamma):
        return None
    entries = [[source, target, amount] for (source, target), amount in sorted(snapshot.unconverted_gamma.items())]
    by_source = {}
    for source, _, amount in entries:
        by_source[str(source)] = by_source.get(str(source), 0) + amount
    return {"hash": snapshot.block_hash, "block": snapshot.block, "error": None, "fake": False, "entries": entries,
            "count": len(entries), "alpha_rao_total": sum(by_source.values()), "alpha_rao_by_source": by_source}


def parent(snapshot):
    """The decoded parent block at snapshot.block: root (snapshot.root) and every subnet the snapshot holds, keyed by
    the decimal netuid in the order the recorded blocks keep (the keys sorted as text: 0, 1, 10, 100 ...), and the
    block's UnconvertedGammaEmission map (uge; left out when it cannot be held, see uge)."""
    rows = {**snapshot.subnets, 0: snapshot.root}
    items = [item for item in SUBNET_ITEMS if item.name not in NOT_READ]
    found = {
        "number": snapshot.block,
        "hash": snapshot.block_hash,
        "globals": {qualified(item): value(item, snapshot.globals[item.field]) for item in GLOBALS},
        "subnets": {str(netuid): {qualified(item): value(item, rows[netuid][item.field]) for item in items}
                    for netuid in sorted(rows, key=str)},
    }
    arrears = uge(snapshot)
    if arrears is not None:
        found["uge"] = arrears
    return found


def registered(snapshot):
    """{netuid: NetworkRegisteredAt} of the subnets at snapshot.block. A block file shows a run's cells only on a
    row whose netuid has the same registration block: a netuid registered again is another subnet."""
    return {netuid: row["NetworkRegisteredAt"] for netuid, row in snapshot.subnets.items()}
