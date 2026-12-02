"""Run: python -m dtaostats [--once] [--block N] [--save-snapshot FILE]

Config by environment:
  NODE_URL    subtensor websocket (default: the public finney entrypoint)
  OUTPUT_DIR  where dtaostats.json and dtaostats.csv are written (default: ./data)
  INTERVAL    seconds between checks for a new block (default: 12, one block)
  SIM_STEP    blocks per simulation step (default: 20, as the old script)
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import time
from pathlib import Path

from .chain import ChainReader, save_snapshot
from .emission import root_sells
from .metrics import compute
from .model import decode
from .output import to_csv, to_json, write_files

log = logging.getLogger("dtaostats")

NODE_URL = os.environ.get("NODE_URL", "wss://entrypoint-finney.opentensor.ai:443")
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "data"))
INTERVAL = float(os.environ.get("INTERVAL", "12"))
SIM_STEP = int(os.environ.get("SIM_STEP", "20"))
RUN_TIMEOUT = 60  # seconds before a hung connection or read is abandoned and retried
CLOSE_TIMEOUT = 10  # seconds to wait for a broken connection to close


async def run_once(reader: ChainReader, block: int | None, save: Path | None, block_hash: str | None = None) -> int:
    t0 = time.monotonic()
    raw = await reader.snapshot(block, block_hash)
    t1 = time.monotonic()
    if save:
        save_snapshot(raw, save)
    snap = decode(raw)
    rows, totals = compute(snap, SIM_STEP)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    write_files(OUTPUT_DIR, {
        "dtaostats.csv": to_csv(rows),
        "dtaostats.json": to_json(snap.block, time.time(), rows, totals, block_time=snap.time),
    })
    t2 = time.monotonic()
    dereg = next((r.values["sn"] for r in rows if r.dereg), "-")
    log.info(
        "run block=%d subnets=%d read_s=%.2f compute_s=%.2f total_s=%.2f root_sells=%s dereg=%s node=%s",
        snap.block, len(rows), t1 - t0, t2 - t1, t2 - t0, str(root_sells(snap)).lower(), dereg, reader.url,
    )
    return snap.block


async def loop(iterations: int | None = None) -> None:
    """Run until stopped (`iterations` limits the passes, for tests)."""
    last_block = None
    reader = None
    while iterations is None or iterations > 0:
        if iterations is not None:
            iterations -= 1
        started = time.monotonic()
        try:
            if reader is None:
                reader = ChainReader(NODE_URL)
                await asyncio.wait_for(reader.__aenter__(), RUN_TIMEOUT)
            head, head_hash = await asyncio.wait_for(reader.block_hash(), RUN_TIMEOUT)
            if head == last_block:
                log.debug("skip block=%d unchanged", head)
            else:
                last_block = await asyncio.wait_for(run_once(reader, head, None, head_hash), RUN_TIMEOUT)
        except Exception as e:  # a dropped socket, timeout or node error must not end the service
            log.error("run failed: %s: %s; reconnecting next run", type(e).__name__, str(e) or "timed out")
            if reader is not None:
                try:
                    await asyncio.wait_for(reader.__aexit__(None, None, None), CLOSE_TIMEOUT)
                except Exception:
                    pass  # the socket is being dropped anyway
            reader = None
        await asyncio.sleep(max(0.0, INTERVAL - (time.monotonic() - started)))


async def once(block: int | None, save: Path | None) -> None:
    async with ChainReader(NODE_URL) as reader:
        await run_once(reader, block, save)


def main() -> None:
    parser = argparse.ArgumentParser(prog="dtaostats", description=__doc__.split("\n")[0])
    parser.add_argument("--once", action="store_true", help="one run, then exit")
    parser.add_argument("--block", type=int, help="read this block (needs an archive node if old); implies --once")
    parser.add_argument("--save-snapshot", type=Path, help="also save the raw chain snapshot (test fixture)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.once or args.block is not None or args.save_snapshot:
        asyncio.run(once(args.block, args.save_snapshot))
    else:
        log.info("start node=%s output=%s interval_s=%g", NODE_URL, OUTPUT_DIR, INTERVAL)
        asyncio.run(loop())


if __name__ == "__main__":
    main()
