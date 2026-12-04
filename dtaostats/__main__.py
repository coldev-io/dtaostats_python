"""Command line: one report, or one per finalized block with --loop."""

import argparse
import logging
import os
import sys
import time

from . import __version__, chain, report, simulate
from .rpc import Rpc, RpcError, redact

log = logging.getLogger("dtaostats")


def parse_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(prog="dtaostats", description="dtaostats.json from a subtensor node")
    p.add_argument("--node", default=env("DTAOSTATS_NODE", "wss://entrypoint-finney.opentensor.ai:443"),
                   help="node RPC endpoint (a node of your own is best)")
    p.add_argument("--out", default=env("DTAOSTATS_OUT", "data"), help="output directory")
    p.add_argument("--block", type=int, help="report on this block (needs an archive node)")
    p.add_argument("--horizons", default=env("DTAOSTATS_HORIZONS", "1,7,28"), help="forecast horizons in days")
    p.add_argument("--step", type=int, default=int(env("DTAOSTATS_STEP", "20")), help="blocks per simulation step")
    p.add_argument("--loop", action="store_true", default=env("DTAOSTATS_LOOP") == "1", help="update on every new finalized block")
    p.add_argument("--interval", type=float, default=float(env("DTAOSTATS_INTERVAL", "12")), help="seconds between head checks in --loop")
    p.add_argument("-v", "--verbose", action="store_true")
    return p.parse_args(argv)


def update(rpc: Rpc, args, block=None):
    started, calls = time.monotonic(), rpc.calls
    snapshot = chain.fetch(rpc, block)
    fetched = time.monotonic()
    horizons = [int(d) * simulate.BLOCKS_PER_DAY for d in args.horizons.split(",") if d.strip()]
    hold = simulate.run(snapshot, horizons, "hold", args.step)
    sell = simulate.run(snapshot, horizons, "sell", args.step)
    simulated = time.monotonic()
    report.write(report.build(snapshot, hold, sell, time.time()), args.out)
    log.info("block %s: %d subnets | fetch %.1fs (%d RPC calls) | simulate %.1fs (step %d) | wrote %s",
             snapshot.block, len(snapshot.subnets), fetched - started, rpc.calls - calls,
             simulated - fetched, args.step, args.out)
    return snapshot.block


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    log.info("dtaostats %s, node %s", __version__, redact(args.node))
    rpc = Rpc(args.node)
    if not args.loop:
        update(rpc, args, args.block)
        return 0
    last = None
    while True:
        try:
            head, _ = chain.resolve(rpc)
            if head != last:
                last = update(rpc, args, head)
        except (RpcError, ValueError, OSError) as e:
            log.error("update failed: %s (retrying)", e)
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
