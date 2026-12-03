"""Shared fixtures: real chain state at two pairs of consecutive blocks.

`snapshot_<block>.json` holds what `snapshot.fetch` read from a Finney
archive node (runtime spec 498): blocks 9640282 and 9640283, and blocks
9640453 and 9640454, the second of which converts two gamma shares.
`legacy_9640282.json` holds what the previous dtaostats.io published for
block 9640282, cut down to the fields whose meaning is unchanged.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from dtaostats.snapshot import Snapshot

DATA = Path(__file__).parent / "data"
BLOCK = 9640282


@lru_cache(maxsize=None)
def snapshot(block: int = BLOCK) -> Snapshot:
    return Snapshot.from_json(json.loads((DATA / f"snapshot_{block}.json").read_text()))


@lru_cache(maxsize=None)
def legacy() -> dict:
    return json.loads((DATA / f"legacy_{BLOCK}.json").read_text())
