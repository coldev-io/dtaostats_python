"""Test doubles: a clock that only moves on sleep, and a node built from the answers recorded at one block; and
the golden-2 pins, shared by the golden test (test_main.py) and the stack smoke's check (stack_smoke.py).
Standard library only: the stack smoke imports this module without pytest."""

import json
from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = FIXTURES / "golden-9631888"
BLOCK = 9631888
PAIR3 = FIXTURES / "pair3-9632519"  # a gate-refresh block: 9,632,520 % 360 == 0
SELFCHECK_NETUID = 72  # the netuid of the recorded per-subnet self-check calls (both folders)

# The golden-2 run's files: main.run on FakeNode with FakeClock and the write time below.
GOLDEN_JSON_SHA256 = "c952d2d0f16e15c0c4ef495624dac75dfa635601c085d7cb19d18097bb4ccceb"
GOLDEN_CSV_SHA256 = "7fc58fc074fc2c48d92adb73e7431151a37cb115622bd8cf7434473c3e3316ca"
WRITE_TIME = 1_796_186_923.25
# The three JSON values that come from the run's clocks, as the golden run has them: FakeClock moves only in the
# pacing waits (2 s after POST 1, 14 s after POST 2) and spends no time inside a POST.
GOLDEN_CLOCK = {"time": WRITE_TIME, "http_seconds": 0.0, "wall_seconds": 2.0 + 14.0}


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _recorded(name, folder=GOLDEN):
    """[(request, result)] of one recorded batch, paired by id."""
    requests = json.loads((folder / f"{name}.req.json").read_text())
    results = {answer["id"]: answer["result"] for answer in json.loads((folder / f"{name}.resp.json").read_text())}
    return [(request, results[request["id"]]) for request in requests]


class FakeNode:
    """Answers any JSON-RPC batch by key from the answers recorded at one block, whatever the request order:
    folder = a fixtures folder named <label>-<block> (golden-9631888 by default, or PAIR3).

    Storage keys it has no answer for come back absent (None) and are counted in unknown_keys;
    a state_call it has no answer for comes back as a JSON-RPC error.
    """

    def __init__(self, folder=GOLDEN):
        self.head = json.loads((folder / "head.json").read_text())["chain_getFinalizedHead"]
        self.calls = {}
        self.storage = {}
        block = folder.name.rsplit("-", 1)[1]
        for request, result in _recorded(block, folder) + _recorded("selfcheck", folder):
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
