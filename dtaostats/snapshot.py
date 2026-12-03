"""Read the chain state the model needs at one block.

One batched request reads everything once the subnets are known, and a
snapshot of a neighbouring block tells which subnets to expect.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import storage
from .rpc import NodeClient

ROOT = 0


@dataclass
class Snapshot:
    """Decoded storage at one block.

    `values` holds the plain items by name. `subnets` holds, per item name, a
    list aligned with `netuids` (root excluded). Integers are raw chain units:
    rao for balances, bit patterns for fixed-point numbers.
    """

    block: int
    block_hash: str
    netuids: list[int]
    values: dict[str, object]
    subnets: dict[str, list]
    root_tao: int
    # (subnet, target) -> alpha allotted to a gamma share and not yet converted.
    unconverted_gamma: dict[tuple[int, int], int] = field(default_factory=dict)

    def column(self, name: str) -> list:
        return self.subnets[name]

    def to_json(self) -> dict:
        """A JSON-serialisable copy, for fixtures and for handing to worker processes."""
        return {
            "block": self.block,
            "block_hash": self.block_hash,
            "netuids": self.netuids,
            "values": self.values,
            "subnets": self.subnets,
            "root_tao": self.root_tao,
            "unconverted_gamma": [[a, b, amount] for (a, b), amount in self.unconverted_gamma.items()],
        }

    @classmethod
    def from_json(cls, data: dict) -> "Snapshot":
        subnets = dict(data["subnets"])
        # JSON has no tuples; gamma shares are (netuid, share) pairs.
        subnets["SubnetGammaEmission"] = [[tuple(pair) for pair in shares] for shares in subnets["SubnetGammaEmission"]]
        return cls(
            block=data["block"],
            block_hash=data["block_hash"],
            netuids=list(data["netuids"]),
            values=dict(data["values"]),
            subnets=subnets,
            root_tao=data["root_tao"],
            unconverted_gamma={(a, b): amount for a, b, amount in data["unconverted_gamma"]},
        )


def fetch(client: NodeClient, block_hash: str, like: Snapshot | None = None) -> Snapshot:
    """Fetch and decode everything in `storage` at `block_hash`.

    The subnets have to be known before their items can be asked for.
    Given `like`, a snapshot of a nearby block, its subnets are asked for
    and the same request tells whether that was right: the chain's count of
    subnets is as it was and each of them still exists. Only otherwise is
    the node asked to list the subnets, which costs it a scan of its keys.
    """
    if like is not None:
        snapshot = _read(client, block_hash, like.netuids, list(like.unconverted_gamma))
        if snapshot.netuids == like.netuids and snapshot.values["TotalNetworks"] == like.values.get("TotalNetworks"):
            return snapshot
    return _read(client, block_hash, _listed_netuids(client, block_hash), [])


def _listed_netuids(client: NodeClient, block_hash: str) -> list[int]:
    """Every netuid the chain has an entry for, root excluded."""
    keys = client.keys(storage.value_key(storage.NETWORKS_ADDED), block_hash)
    return sorted({int.from_bytes(bytes.fromhex(key[-4:]), "little") for key in keys} - {ROOT})


def _read(client: NodeClient, block_hash: str, candidates: list[int], gamma_pairs: list[tuple[int, int]]) -> Snapshot:
    """Read every item for `candidates` in one request and keep the subnets that exist.

    `gamma_pairs` are the gamma shares expected, whose amounts are read
    along with the rest; a share that was not expected costs a second,
    small request.
    """
    root_tao_key = storage.map_key(_item("SubnetTAO"), ROOT)
    keys = [storage.value_key(item) for item in storage.GLOBALS] + [root_tao_key]
    for item in [storage.NETWORKS_ADDED] + storage.PER_SUBNET:
        keys += [storage.map_key(item, netuid) for netuid in candidates]
    keys += [_gamma_key(pair) for pair in gamma_pairs]
    raw = client.storage(keys, block_hash)

    def column(item: storage.Item, netuids: list[int]) -> list:
        return [storage.decode(item, raw.get(storage.map_key(item, netuid))) for netuid in netuids]

    # A removed subnet has no entry, or a `false` one; only `true` counts.
    netuids = [netuid for netuid, added in zip(candidates, column(storage.NETWORKS_ADDED, candidates)) if added]
    values = {item.name: storage.decode(item, raw.get(storage.value_key(item))) for item in storage.GLOBALS}
    snapshot = Snapshot(
        block=values["Number"],
        block_hash=block_hash,
        netuids=netuids,
        values=values,
        subnets={item.name: column(item, netuids) for item in storage.PER_SUBNET},
        root_tao=storage.decode(_item("SubnetTAO"), raw.get(root_tao_key)),
    )
    pairs = [
        (netuid, target)
        for netuid, shares in zip(netuids, snapshot.column("SubnetGammaEmission"))
        for target, _ in shares
    ]
    unexpected = [pair for pair in pairs if pair not in gamma_pairs]
    if unexpected:
        raw.update(client.storage([_gamma_key(pair) for pair in unexpected], block_hash))
    for pair in pairs:
        snapshot.unconverted_gamma[pair] = storage.decode(storage.UNCONVERTED_GAMMA, raw.get(_gamma_key(pair)))
    return snapshot


def _gamma_key(pair: tuple[int, int]) -> str:
    return storage.double_map_key(storage.UNCONVERTED_GAMMA, *pair)


def _item(name: str) -> storage.Item:
    return next(item for item in storage.PER_SUBNET if item.name == name)
