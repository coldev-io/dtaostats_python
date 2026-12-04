"""Command line: ``python -m dtaostats [options]``.

One run reads a snapshot from the node, simulates the next weeks without
trading, and writes dtaostats.json. With ``--loop`` it repeats on every new
finalized block, at most once per ``--interval`` seconds.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from pathlib import Path

from . import __version__, chain, metrics, output, verify
from .chain import BLOCKS_PER_DAY
from .rpc import Rpc, RpcError
from .simulate import SCENARIOS, Simulator, horizons

log = logging.getLogger("dtaostats")

DEFAULT_NODE = "wss://entrypoint-finney.opentensor.ai:443"


def parse_args(argv=None) -> argparse.Namespace:
    env = os.environ.get
    p = argparse.ArgumentParser(prog="dtaostats", description=__doc__,
                                formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--node", default=env("DTAOSTATS_NODE", DEFAULT_NODE),
                   help="subtensor RPC endpoint (ws://, wss://, http:// or https://)")
    p.add_argument("--out", type=Path, default=Path(env("DTAOSTATS_OUT", "data")),
                   help="output directory")
    p.add_argument("--block", type=int, help="snapshot block (default: finalized head; "
                   "older blocks need an archive node)")
    p.add_argument("--step", type=int, default=int(env("DTAOSTATS_STEP", "20")),
                   help="simulation step in blocks over the first day")
    p.add_argument("--step-long", type=int, default=int(env("DTAOSTATS_STEP_LONG", "100")),
                   help="simulation step in blocks after the first day")
    p.add_argument("--horizons", default=env("DTAOSTATS_HORIZONS", "1,7,28"),
                   help="projection horizons in days, comma separated (1, 7 and 28 fill the "
                   "page's columns)")
    p.add_argument("--root-sell-share", type=float,
                   default=float(env("DTAOSTATS_ROOT_SELL_SHARE", "1.0")),
                   help="share of root dividends claimed and sold as they accrue (both scenarios)")
    p.add_argument("--legacy", action="store_true", default=env("DTAOSTATS_LEGACY") == "1",
                   help="also write the legacy dtaostats.json/csv to OUT/legacy/")
    p.add_argument("--loop", action="store_true", default=env("DTAOSTATS_LOOP") == "1",
                   help="keep running, one update per new finalized block")
    p.add_argument("--interval", type=float, default=float(env("DTAOSTATS_INTERVAL", "12")),
                   help="seconds between checks for a new finalized block in --loop mode")
    p.add_argument("--verify", type=int, metavar="N",
                   help="check one-block predictions against the chain for N blocks and exit")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--version", action="version", version=f"dtaostats {__version__}")
    args = p.parse_args(argv)
    try:
        args.horizons = horizons(int(d) for d in str(args.horizons).split(",") if d.strip())
    except ValueError:
        p.error("--horizons takes whole days, e.g. 1,7,28")
    if not args.horizons:
        p.error("--horizons needs at least one horizon of a day or more")
    if args.step < 1 or args.step_long < 1:
        p.error("--step and --step-long must be >= 1")
    return args


def n_steps(horizon: int, step: int, step_long: int) -> int:
    day = min(horizon, BLOCKS_PER_DAY)
    return -(-day // step) + -(-(horizon - day) // step_long)


def run_once(rpc: Rpc, args: argparse.Namespace, block: int | None = None) -> int:
    started = time.monotonic()
    calls_before = rpc.stats.calls
    snap = chain.load(rpc, block)
    fetch_s = time.monotonic() - started

    sim = Simulator(snap)
    horizon = max(args.horizons.values())
    samples = (0, *args.horizons.values())
    t = time.monotonic()
    traces, first = {}, None
    for scenario in SCENARIOS:
        traces[scenario], f = sim.run(horizon, args.step, samples, scenario,
                                      args.root_sell_share, args.step_long)
        if scenario == "miners_hold":
            first = f
    sim_s = time.monotonic() - t

    results = metrics.compute(snap, sim, traces, first, args.horizons)
    simulation = {
        "step_blocks": args.step,
        "step_blocks_after_day": args.step_long,
        "horizon_blocks": horizon,
        "horizons": args.horizons,
        "scenarios": list(SCENARIOS),
        "root_sell_share": args.root_sell_share,
        "seconds": round(sim_s, 2),
    }
    miner_shares = {n: s.weights[4] for n, s in snap.subnets.items()}
    written = output.write_all(args.out, snap, results, simulation, args.legacy, miner_shares)
    log.info("block %d: %d subnets | fetch %.1f s (%d RPC calls) | simulate %.1f s "
             "(%d steps x %d scenarios) | wrote %s",
             snap.block, len(snap.subnets), fetch_s, rpc.stats.calls - calls_before, sim_s,
             n_steps(horizon, args.step, args.step_long), len(SCENARIOS), ", ".join(str(p) for p in written))
    return snap.block


NODE_HINT = ("cannot use the node at %s. Point DTAOSTATS_NODE (or --node) at your subtensor "
             "node, for example ws://host.docker.internal:9944 for a node on this host; the node "
             "is the only thing contacted at runtime.")


def loop(rpc: Rpc, args: argparse.Namespace) -> None:
    stop = False

    def handle(signum, _frame):
        nonlocal stop
        log.info("signal %d received, stopping after the current update", signum)
        stop = True

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    last_block = None
    while not stop:
        started = time.monotonic()
        try:
            head = rpc.block_number(rpc.finalized_head())
            if head != last_block:
                last_block = run_once(rpc, args, head)
            else:
                log.debug("no new finalized block (%d)", head)
        except PermissionError:
            raise
        except (RpcError, OSError, ValueError) as exc:
            log.error("update failed: %s", exc)
            if last_block is None and isinstance(exc, (RpcError, OSError)):
                log.error(NODE_HINT, rpc.url)
        wait = max(args.interval - (time.monotonic() - started), 1.0)
        while wait > 0 and not stop:
            time.sleep(min(wait, 1.0))
            wait -= 1.0


def main(argv=None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    rpc = Rpc(args.node)
    log.info("dtaostats %s, node %s", __version__, rpc.url)
    try:
        if not args.verify:
            output.check_writable(args.out)
        if args.verify:
            start = args.block or rpc.block_number(rpc.finalized_head()) - args.verify
            worst = 0.0
            for b in range(start, start + args.verify):
                for check in verify.one_block(rpc, b):
                    log.info("verify %d->%d  %s", b, b + 1, check.line())
                    worst = max(worst, check.max_abs if check.unit != "(relative)" else 0)
            return 0
        if args.loop:
            loop(rpc, args)
        else:
            run_once(rpc, args, args.block)
    except RpcError as exc:
        log.error("%s", exc)
        log.error(NODE_HINT, rpc.url)
        return 1
    except PermissionError as exc:
        log.error("cannot write output: %s. Make %s writable for uid %d "
                  "(for example: chown %d %s, or set DTAOSTATS_UID).",
                  exc, args.out, os.getuid(), os.getuid(), args.out)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
