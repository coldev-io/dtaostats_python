"""The forecast's input: one block's snapshot (reads.Snapshot) as the decoded parent block the chain forecast reads.

The forecast reads four keys of it: number, hash, globals and subnets. Names are qualified ("SubtensorModule.Tempo",
"Swap.FeeRate", "Balances.TotalIssuance"), subnets are keyed by the decimal netuid with root as "0", fixed-point
values are wrapped as {"bits": n} and the Balancer weight as {"quote": n}: the same forms as a recorded, decoded
block (tests/fixtures/p2-golden2-pair-9631888-decoded.json). Root is in the subnets exactly once, as "0".
"""

from ..reads import GLOBALS, SUBNET_ITEMS

# The fixed-point items (U64F64, U96F32, I96F32): the decoded block wraps their bits as {"bits": n}.
FIXED_POINT = frozenset({
    "EmissionBarQuantile", "EmissionGateBar", "EmissionGateExponent", "SubnetMovingAlpha",
    "MinerBurned", "RootProp", "SubnetFastMovingPrice", "SubnetGammaPrice", "SubnetMovingPrice",
})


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


def parent(snapshot):
    """The decoded parent block at snapshot.block: root (snapshot.root) and every subnet the snapshot holds, keyed by
    the decimal netuid in the order the recorded blocks keep (the keys sorted as text: 0, 1, 10, 100 ...)."""
    rows = {**snapshot.subnets, 0: snapshot.root}
    return {
        "number": snapshot.block,
        "hash": snapshot.block_hash,
        "globals": {qualified(item): value(item, snapshot.globals[item.field]) for item in GLOBALS},
        "subnets": {str(netuid): {qualified(item): value(item, rows[netuid][item.field]) for item in SUBNET_ITEMS}
                    for netuid in sorted(rows, key=str)},
    }


def registered(snapshot):
    """{netuid: NetworkRegisteredAt} of the subnets at snapshot.block. A block file shows a run's cells only on a
    row whose netuid has the same registration block: a netuid registered again is another subnet."""
    return {netuid: row["NetworkRegisteredAt"] for netuid, row in snapshot.subnets.items()}
