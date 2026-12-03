"""The netuid list is kept between runs and taken again only when it may have changed."""

import asyncio
from types import SimpleNamespace

from dtaostats import chain


class Key:
    def __init__(self, name, params):
        self.name, self.netuid = name, (params[0] if params else None)

    def to_hex(self):
        return f"{self.name}/{self.netuid}"


class FakeSubstrate:
    """Chain state as {netuid: added}; every other storage item reads as 1."""

    def __init__(self, url):
        self.added = {0: True, 1: True, 2: True}
        self.total = 3
        self.version = 497
        self.calls = {"query_map": 0, "query_multi": 0}
        self.rpc = 0

    async def init_runtime(self, block_hash=None):
        return SimpleNamespace(runtime_version=self.version)

    async def query_map(self, pallet, name, block_hash=None, page_size=None):
        self.calls["query_map"] += 1

        async def pages():
            for netuid, added in self.added.items():
                yield netuid, added

        return pages()

    async def create_storage_key(self, pallet, name, params, block_hash=None):
        return Key(name, params)

    async def query_multi(self, keys, block_hash=None):
        self.calls["query_multi"] += 1

        def value(k):
            if k.name == "TotalNetworks":
                return self.total
            if k.name == "NetworksAdded":
                return self.added.get(k.netuid)  # None once the key is removed
            return 1

        return [(k, value(k)) for k in keys]

    async def rpc_request(self, method, params):
        """The root dividend reads: no queue, no dividends, no baskets."""
        self.rpc += 1
        empty = {"state_getKeysPaged": [], "state_queryStorageAt": [{"changes": []}], "state_call": "0x00"}
        return {"result": empty[method]}


def reader(monkeypatch):
    monkeypatch.setattr(chain, "AsyncSubstrateInterface", FakeSubstrate)
    return chain.ChainReader("wss://fake")


def snapshot(r, block):
    return asyncio.run(r.snapshot(block, f"0x{block}"))


def test_unchanged_netuids_are_not_listed_again(monkeypatch):
    r = reader(monkeypatch)
    first, second = snapshot(r, 1), snapshot(r, 2)
    assert r.substrate.calls == {"query_map": 1, "query_multi": 2}
    assert list(first["subnets"]) == list(second["subnets"]) == ["0", "1", "2"]
    assert second["globals"]["TotalNetworks"] == 3


def test_a_new_subnet_is_listed_at_the_same_block(monkeypatch):
    r = reader(monkeypatch)
    snapshot(r, 1)
    r.substrate.added[3], r.substrate.total = True, 4
    raw = snapshot(r, 2)
    assert r.substrate.calls == {"query_map": 2, "query_multi": 3}
    assert list(raw["subnets"]) == ["0", "1", "2", "3"] and raw["block"] == 2
    snapshot(r, 3)
    assert r.substrate.calls["query_map"] == 2


def test_a_swap_with_the_count_unchanged_is_still_seen(monkeypatch):
    """Subnet 2 dissolved and subnet 5 registered between two runs: TotalNetworks is the same."""
    r = reader(monkeypatch)
    snapshot(r, 1)
    del r.substrate.added[2]
    r.substrate.added[5] = True
    raw = snapshot(r, 2)
    assert r.substrate.calls["query_map"] == 2
    assert list(raw["subnets"]) == ["0", "1", "5"]


def test_a_runtime_upgrade_lists_again(monkeypatch):
    r = reader(monkeypatch)
    snapshot(r, 1)
    r.substrate.version = 498
    raw = snapshot(r, 2)
    assert r.substrate.calls == {"query_map": 2, "query_multi": 2}
    assert raw["spec_version"] == 498


def test_the_root_queue_is_read_only_when_asked(monkeypatch):
    """Only a block that starts a price-drop run reads the root dividend queue."""
    r = reader(monkeypatch)
    raw = asyncio.run(r.snapshot(1, "0x1", roots=False))
    assert r.substrate.rpc == 0 and "roots" not in raw
    raw = asyncio.run(r.snapshot(2, "0x2"))
    assert r.substrate.rpc > 0 and raw["roots"]["queue"] == []
