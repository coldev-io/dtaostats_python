"""Test doubles: a clock that only moves on sleep, and a node built from the answers recorded at one block; and
the golden-2 pins, shared by the golden test (test_main.py) and the stack smoke's check (stack_smoke.py).
Standard library only (and the package's settings module): the stack smoke imports this module without pytest."""

import json
from pathlib import Path

from dtaostats.config import Config

FIXTURES = Path(__file__).parent / "fixtures"
GOLDEN = FIXTURES / "golden-9631888"
BLOCK = 9631888
PAIR3 = FIXTURES / "pair3-9632519"  # a gate-refresh block: 9,632,520 % 360 == 0
SELFCHECK_NETUID = 72  # the netuid of the recorded per-subnet self-check calls (both folders)

# The golden-2 run's files: main.run on FakeNode with FakeClock and the write time below.
GOLDEN_JSON_SHA256 = "f82439ca9add629aa3863458826957fa6ed35be9dd3303daf54d40f55719fed3"
GOLDEN_CSV_SHA256 = "34b70eecc73ddfcdf90d46b24d502411ff9107d59f708b570048c89e3099249d"
WRITE_TIME = 1_796_186_923.25
# The three JSON values that come from the run's clocks, as the golden run has them: FakeClock moves only in the
# pacing waits (2 s after POST 1, 16 s after POST 2, at GOLDEN_SPACING) and spends no time inside a POST.
GOLDEN_CLOCK = {"time": WRITE_TIME, "http_seconds": 0.0, "wall_seconds": 2.0 + 16.0}
GOLDEN_SPACING = 2.0  # the golden run's REQUEST_SPACING (0.5 requests/s); the setting's default is 0.0
# The settings the golden run records in meta.settings: the stack smoke's backend (docker-compose.yml, NODE_URL and
# REQUEST_SPACING set, every other setting its default), so the pinned JSON is the file the smoke serves. The golden
# test writes to a temp folder; the out_dir recorded is the smoke's.
GOLDEN_SETTINGS = Config(node_url="http://node-standin:8765", request_spacing=GOLDEN_SPACING, poll_seconds=1.0,
                         retention_blocks=7200, horizons=(7200, 50400, 201600), out_dir="/data", log_level="INFO",
                         catch_up_blocks=100)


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
    folder = a fixtures folder named <label>-<block> (golden-9631888 by default, or PAIR3). Every recorded batch in
    the folder (<name>.req.json with its <name>.resp.json) is served: storage values by their exact key, whichever
    batch recorded them, and every other call by its method and parameters.

    Storage keys it has no answer for come back absent (None) and are counted in unknown_keys;
    a state_call or a key walk it has no answer for comes back as a JSON-RPC error.
    """

    def __init__(self, folder=GOLDEN):
        self.head = json.loads((folder / "head.json").read_text())["chain_getFinalizedHead"]
        self.calls = {}
        self.storage = {}
        self.block = int(folder.name.rsplit("-", 1)[1])
        batches = sorted(path.name[:-len(".req.json")] for path in folder.glob("*.req.json"))
        for request, result in (pair for name in batches for pair in _recorded(name, folder)):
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
        if method == "chain_getBlockHash":  # an archive node: the recorded block's hash, null for any other number
            return {"result": self.head if params == [self.block] else None}
        if method == "state_queryStorageAt":
            keys, block_hash = params
            self.unknown_keys.update(key for key in keys if key not in self.storage)
            return {"result": [{"block": block_hash, "changes": [[key, self.storage.get(key)] for key in keys]}]}
        call = self._call(method, params)
        if call not in self.calls:
            return {"error": {"code": -32000, "message": f"no recorded answer for {call}"}}
        return {"result": self.calls[call]}
