"""Test doubles: a clock that only moves on sleep, and a node built from the answers recorded at one block."""

import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = FIXTURES / "golden-9631888"
BLOCK = 9631888
SELFCHECK_NETUID = 72  # the netuid of the recorded per-subnet self-check calls


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _recorded(name):
    """[(request, result)] of one recorded batch, paired by id."""
    requests = json.loads((GOLDEN / f"{name}.req.json").read_text())
    results = {answer["id"]: answer["result"] for answer in json.loads((GOLDEN / f"{name}.resp.json").read_text())}
    return [(request, results[request["id"]]) for request in requests]


class FakeNode:
    """Answers any JSON-RPC batch by key from the answers recorded at BLOCK, whatever the request order.

    Storage keys it has no answer for come back absent (None) and are counted in unknown_keys;
    a state_call it has no answer for comes back as a JSON-RPC error.
    """

    def __init__(self):
        self.head = json.loads((GOLDEN / "head.json").read_text())["chain_getFinalizedHead"]
        self.calls = {}
        self.storage = {}
        for request, result in _recorded("9631888") + _recorded("selfcheck"):
            if request["method"] == "state_queryStorageAt":
                self.storage.update(result[0]["changes"])
            else:
                self.calls[self._call(request["method"], request["params"])] = result
        self.batches = []
        self.unknown_keys = set()

    @staticmethod
    def _call(method, params):
        """A recorded call without its block hash (the last parameter)."""
        return (method, *map(json.dumps, params[:-1]))

    def __call__(self, url, body):
        batch = json.loads(body)
        self.batches.append(batch)
        answers = [{"jsonrpc": "2.0", "id": request["id"], **self.answer(request["method"], request["params"])}
                   for request in batch]
        return 200, json.dumps(answers).encode()

    def answer(self, method, params):
        if method == "chain_getFinalizedHead":
            return {"result": self.head}
        if method == "state_queryStorageAt":
            keys, block_hash = params
            self.unknown_keys.update(key for key in keys if key not in self.storage)
            return {"result": [{"block": block_hash, "changes": [[key, self.storage.get(key)] for key in keys]}]}
        call = self._call(method, params)
        if call not in self.calls:
            return {"error": {"code": -32000, "message": f"no recorded answer for {call}"}}
        return {"result": self.calls[call]}
