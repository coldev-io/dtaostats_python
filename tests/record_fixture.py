"""Record the RPC traffic of a one-block verification for offline tests.

    python -m tests.record_fixture BLOCK [NODE]

writes tests/fixtures/verify_<BLOCK>.json.gz.
"""

from __future__ import annotations

import gzip
import json
import sys

from dtaostats import verify
from dtaostats.rpc import Rpc

from .helpers import FIXTURES


class RecordingRpc(Rpc):
    def __post_init__(self):
        super().__post_init__()
        self.recorded = {}

    def call(self, method, params=None):
        result = super().call(method, params)
        self.recorded[json.dumps([method, params or []])] = result
        return result

    def batch(self, calls):
        results = super().batch(calls)
        for (method, params), result in zip(calls, results, strict=True):
            self.recorded[json.dumps([method, params])] = result
        return results


def main() -> None:
    block = int(sys.argv[1])
    rpc = RecordingRpc(sys.argv[2] if len(sys.argv) > 2 else "https://entrypoint-finney.opentensor.ai:443")
    for check in verify.one_block(rpc, block):
        print(check.line())
    path = FIXTURES / f"verify_{block}.json.gz"
    with gzip.open(path, "wt") as fh:
        json.dump(rpc.recorded, fh)
    print(f"wrote {path} ({len(rpc.recorded)} responses)")


if __name__ == "__main__":
    main()
