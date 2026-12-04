"""Cross-check: the forecast's none scenario from the recorded golden block 2, with the exact inputs of every cell.

What is compared, and why: in the none scenario nobody calls the chain (no stake, unstake, claim or swap) and the
alpha paid to root and to the miners stays unsold, which is the chain's own rule: a drain makes no trade, and only a
staker's root claim sells root's alpha. Under these plain rules every implementation of the forecast should give the
same numbers at each horizon, the 4-week ones included, so another implementation's run of the same block can be
compared with ours cell by cell.

How ours is made, in one process and offline: the recorded golden-2 node answers in process (tests.fakes.FakeNode,
the answers tests/golden_node.py serves); the base is read and built as the program builds it (reads.fetch,
reads.snapshot, forecast.adapter.parent); the forecast is dtaostats.chain.forecast.forecast(parent, "none",
horizons, checkpoint=...), the loop's engine, in the none scenario. The forecast's cell function is wrapped, read only, to keep
the exact inputs of each cell; the original is put back when the run ends. No ROOT_SELL / MINER_SELL choice of the
program runs this scenario (the program refuses ROOT_SELL=none at start), so the files name the scenario, not choices.

Files in --out, each compact JSON with sorted keys, written by a temp file and a rename:
- none-<h>.json at each horizon h, the moment the pass reaches it: "cells", every subnet's alpha_yield_pct and
  price_drop_pct, and "exact", the inputs they are made from (earned_alpha_rao, held_alpha_rao, price,
  opening_price; a fraction as {"num", "den"}, an integer as a decimal string);
- none-final.json: the finished result as the loop's child keeps it ("kept"), its "meta" and "first_flush".

    python tools/cross_check.py --out DIR [--horizons 7200,50400,201600]
"""

import argparse
import hashlib
import json
import os
import sys
import time
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dtaostats import reads
from dtaostats.chain import forecast as chain_forecast
from dtaostats.forecast import adapter, publish
from dtaostats.rpc import Client
from tests.fakes import FakeNode

SCENARIO = "none"
SELFCHECK_NETUID = 72  # the netuid of the golden run's self-checks (--selfcheck-netuid 72)
ORACLE = "held at block H's feed, refreshed after each hook (no correction step)"


def horizon_list(text):
    """"7200,50400,201600" -> (7200, 50400, 201600); the forecast itself checks that they increase."""
    try:
        return tuple(int(part) for part in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(f"must be block counts separated by commas, not {text!r}") from None


def exact(value):
    """A cell input as JSON: a fraction as {"num", "den"} (decimal strings), an integer as a decimal string."""
    if isinstance(value, Fraction):
        return {"num": str(value.numerator), "den": str(value.denominator)}
    return str(value) if isinstance(value, int) else value


def stamp():
    return time.strftime("%H:%M:%SZ", time.gmtime())


def main(argv=None):
    parser = argparse.ArgumentParser(prog="tools/cross_check.py", description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, help="the folder for the files (made when missing)")
    parser.add_argument("--horizons", type=horizon_list, default=(7200, 50400, 201600),
                        help="the horizons in blocks, comma-separated (default 7200,50400,201600)")
    args = parser.parse_args(argv)
    os.makedirs(args.out, exist_ok=True)
    started = time.time()

    def write(name, obj):
        text = json.dumps(obj, sort_keys=True, separators=(",", ":"))
        temp = os.path.join(args.out, name + ".tmp")
        with open(temp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(temp, os.path.join(args.out, name))
        print(f"{stamp()} wrote {name} sha12={hashlib.sha256(text.encode()).hexdigest()[:12]} bytes={len(text)} "
              f"t={time.time() - started:.1f}s", flush=True)

    client = Client("http://golden-node.invalid", spacing=0.0, post=FakeNode())
    head = client.call("chain_getFinalizedHead")
    snap = reads.snapshot(reads.fetch(client, head, (), SELFCHECK_NETUID))
    parent = adapter.parent(snap)
    print(f"{stamp()} start block={snap.block} scenario={SCENARIO} horizons={','.join(map(str, args.horizons))} "
          f"pid={os.getpid()}", flush=True)
    base = {"sim_block": parent["number"], "scenario": SCENARIO, "oracle": ORACLE,
            "assumptions": list(chain_forecast.ASSUMPTIONS)}
    calls, cell = [], chain_forecast._metrics

    def recording(alpha, held, price, opening_price, fpy, scenario, horizon):
        calls.append({"earned_alpha_rao": exact(alpha), "held_alpha_rao": exact(held), "price": exact(price),
                      "opening_price": exact(opening_price)})
        return cell(alpha, held, price, opening_price, fpy, scenario, horizon)

    def reached(horizon, cells, root_sell):
        if len(calls) != len(cells):
            raise RuntimeError(f"{len(calls)} cell inputs recorded for {len(cells)} cells at horizon {horizon}")
        inputs = dict(zip(cells, calls))
        calls.clear()
        write(f"none-{horizon}.json", {**base, "horizon": horizon, "cells": cells, "exact": inputs})

    chain_forecast._metrics = recording
    try:
        result = chain_forecast.forecast(parent, SCENARIO, args.horizons, checkpoint=reached)
    finally:
        chain_forecast._metrics = cell
    write("none-final.json", {**base, "kept": publish.kept(result, SCENARIO, args.horizons), "meta": result["meta"],
                              "first_flush": result["first_flush"]})
    print(f"{stamp()} done t={time.time() - started:.1f}s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
