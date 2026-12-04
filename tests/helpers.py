import gzip
import json
import os

from dtaostats import chain

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def snapshot(block: int) -> dict:
    with gzip.open(os.path.join(FIXTURES, f"snapshot_{block}.json.gz")) as f:
        return chain.snapshot_from_json(json.load(f))


def site_files(block: int = 9651270) -> tuple[str, str]:
    with open(os.path.join(FIXTURES, f"dtaostats_io_{block}.csv")) as f:
        c = f.read()
    with open(os.path.join(FIXTURES, f"dtaostats_io_{block}.json")) as f:
        j = f.read()
    return c, j
