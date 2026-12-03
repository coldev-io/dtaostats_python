"""Compare our output with the files dtaostats.io publishes, at the same block.

    python tools/compare_live.py [--site https://dtaostats.io] [--node wss://...]

Reads the live JSON's block, reads the chain at exactly that block (use an archive node if the
block is older than the node keeps), and prints the per-column difference as a Markdown table.
"""

import argparse
import asyncio
import csv
import io
import json
import statistics
import urllib.request

from dtaostats.chain import ChainReader
from dtaostats.metrics import compute
from dtaostats.model import decode
from dtaostats.output import CSV_COLUMNS, to_csv

ARCHIVE = "wss://archive.chain.opentensor.ai:443"


def fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "dtaostats-compare"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode()


async def ours_at(node: str, block: int) -> str:
    async with ChainReader(node) as reader:
        rows, _ = compute(decode(await reader.snapshot(block)))
    return to_csv(rows)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--site", default="https://dtaostats.io")
    p.add_argument("--node", default=ARCHIVE)
    a = p.parse_args()

    live_json = json.loads(fetch(f"{a.site}/dtaostats.json"))
    live_csv = fetch(f"{a.site}/dtaostats.csv")
    block = live_json["block"]
    live = {r["sn"]: r for r in csv.DictReader(io.StringIO(live_csv))}
    ours = {r["sn"]: r for r in csv.DictReader(io.StringIO(asyncio.run(ours_at(a.node, block))))}
    common = [sn for sn in live if sn in ours]
    print(f"block {block}: {len(live)} live rows, {len(ours)} ours, {len(common)} in both\n")
    print("| column | rows | max abs diff | median abs diff | max rel diff | median rel diff |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    for c in CSV_COLUMNS[1:]:
        abs_d, rel_d = [], []
        for sn in common:
            try:
                x, y = float(ours[sn][c]), float(live[sn][c])
            except ValueError:
                continue
            abs_d.append(abs(x - y))
            rel_d.append(abs(x - y) / abs(y) if y else (0.0 if x == y else float("inf")))
        if not abs_d:
            print(f"| {c} | 0 | - | - | - | - |")
            continue
        print(f"| {c} | {len(abs_d)} | {max(abs_d):.3g} | {statistics.median(abs_d):.3g} "
              f"| {max(rel_d):.3g} | {statistics.median(rel_d):.3g} |")


if __name__ == "__main__":
    main()
