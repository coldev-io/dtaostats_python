"""Record a node's answers once, replay them in tests (no network needed)."""

import gzip
import json

from dtaostats.rpc import Node


class RecordingNode(Node):
    def __init__(self, url):
        super().__init__(url)
        self.log = {}

    def _post(self, payload):
        out = super()._post(payload)
        reqs = payload if isinstance(payload, list) else [payload]
        res = out if isinstance(out, list) else [out]
        by_id = {o["id"]: o for o in res}
        for r in reqs:
            self.log[_key(r)] = by_id[r["id"]].get("result")
        return out

    def save(self, path):
        with gzip.open(path, "wt") as f:
            json.dump(self.log, f)


class ReplayNode(Node):
    def __init__(self, path):
        super().__init__("http://replay.invalid")
        with gzip.open(path, "rt") as f:
            self.log = json.load(f)

    def _post(self, payload):
        reqs = payload if isinstance(payload, list) else [payload]
        res = []
        for r in reqs:
            k = _key(r)
            if k not in self.log:
                raise KeyError(f"request not in fixture: {k[:120]}")
            res.append({"jsonrpc": "2.0", "id": r["id"], "result": self.log[k]})
        self.calls += 1
        return res if isinstance(payload, list) else res[0]


def _key(req):
    return json.dumps([req["method"], req["params"]], separators=(",", ":"))
