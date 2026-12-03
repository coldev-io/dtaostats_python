"""Run: python -m dtaostats [--once] [--block N] [--save-snapshot FILE]

Config by environment:
  NODE_URL    subtensor websocket (default: the public finney entrypoint)
  OUTPUT_DIR  where dtaostats.json and dtaostats.csv are written (default: ./data)
  INTERVAL    seconds between checks for a new block (default: 12, one block)
  HORIZON_DAYS  price-drop horizons in days, comma separated (default: 1,7,28)
  ROOT_SELLING  chain (sell the root dividend α that reaches the validators' baskets) or none
                (default: chain)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import time
from concurrent.futures import Future, ProcessPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

from async_substrate_interface.errors import SubstrateRequestException
from websockets.exceptions import WebSocketException

from .chain import ChainReader, save_snapshot
from .metrics import ROOT_SELLING_MODES, compute, listed, simulated_days
from .model import Snapshot, decode
from .output import to_csv, to_json, write_files
from .simulate import Drops, price_drops, run

log = logging.getLogger("dtaostats")
MAX_HORIZON_DAYS = 365  # a horizon run's time grows with the longest horizon (28 days: about 48 s)


def parse_horizon_days(text: str) -> tuple[int, ...]:
    """"1,7,28" -> (1, 7, 28). Whole days from 1 to 365, ascending, no repeats."""
    try:
        days = tuple(int(part) for part in text.split(","))
    except ValueError:
        raise ValueError(f"HORIZON_DAYS must be whole days separated by commas, not {text!r}") from None
    if not all(1 <= d <= MAX_HORIZON_DAYS for d in days):
        raise ValueError(f"HORIZON_DAYS must each be from 1 to {MAX_HORIZON_DAYS}, not {text!r}")
    if list(days) != sorted(set(days)):
        raise ValueError(f"HORIZON_DAYS must be ascending with no repeats, not {text!r}")
    return days


def parse_root_selling(text: str) -> str:
    if text not in ROOT_SELLING_MODES:
        raise ValueError(f"ROOT_SELLING must be one of {', '.join(ROOT_SELLING_MODES)}, not {text!r}")
    return text


NODE_URL = os.environ.get("NODE_URL", "wss://entrypoint-finney.opentensor.ai:443")
OUTPUT_DIR = Path(os.environ.get("OUTPUT_DIR", "data"))
INTERVAL = float(os.environ.get("INTERVAL", "12"))
HORIZON_DAYS = parse_horizon_days(os.environ.get("HORIZON_DAYS", "1,7,28"))
ROOT_SELLING = parse_root_selling(os.environ.get("ROOT_SELLING", "chain"))
RUN_TIMEOUT = 60  # seconds before a hung connection or read is abandoned and retried
CLOSE_TIMEOUT = 10  # seconds to wait for a broken connection to close
TIMEOUTS = (asyncio.TimeoutError, TimeoutError)  # distinct classes on Python 3.10
# WebSocketException covers a dropped socket and a refused handshake (HTTP 429 or 502).
NETWORK_ERRORS = (OSError, WebSocketException, SubstrateRequestException, *TIMEOUTS)


def safe_url(url: str) -> str:
    """Scheme, host and port only: a paid node URL can carry its key in the user, path or query."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        port = f":{parts.port}" if parts.port else ""
    except ValueError:  # an unparseable URL is not logged at all
        return "<node url hidden>"
    return f"{parts.scheme}://{host}{port}" if parts.scheme and host else "<node url hidden>"


class RedactingFormatter(logging.Formatter):
    """Replaces the full node URL wherever it appears, tracebacks and library messages included."""

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        return text.replace(NODE_URL, safe_url(NODE_URL)) if NODE_URL else text


class Horizons:
    """The price-drop runs, in two worker processes (root selling as set; with the miners selling
    too). A 28-day run takes under a minute, so each block's files use the newest finished run,
    and a new run starts from the newest block as soon as the last one is done."""

    def __init__(self) -> None:
        self.pool: ProcessPoolExecutor | None = None
        self.jobs: tuple[Future, Future] | None = None
        self.started = (0, 0.0)              # block and monotonic time of the running jobs
        self.drops: dict[int, Drops] = {}    # of the last finished run
        self.from_block: int | None = None
        self.run_s: float | None = None

    def idle(self) -> bool:
        """True when the next block starts a new run (so its snapshot needs the root queue)."""
        return self.jobs is None or all(job.done() for job in self.jobs)

    def update(self, snap: Snapshot, can_start: bool) -> None:
        """Take a finished run's drops; start a new run from `snap` if `can_start` (it was read
        with the root queue)."""
        if self.jobs and all(job.done() for job in self.jobs):
            try:
                plain, miners = (job.result() for job in self.jobs)
                days = simulated_days(HORIZON_DAYS)
                zeros = (0.0,) * len(days)
                self.drops = {n: Drops(plain[0].get(n, zeros), miners[0].get(n, zeros)) for n in plain[0]}
                self.from_block, self.run_s = self.started[0], time.monotonic() - self.started[1]
                log.info("horizon from=%d run_s=%.1f epochs=%d gamma_due=%d gamma_minted=%d flushes=%d "
                         "basket_credits=%d unsold=%d root_sold_alpha=%.3f", self.from_block, self.run_s,
                         plain[1].epochs, plain[1].gamma_due, plain[1].gamma_minted, plain[1].flushes,
                         plain[1].credits, plain[1].unsold, plain[1].root_sold)
            except Exception as e:  # a failed run is logged, and the next block starts another
                log.exception("horizon run failed: %s: %s", type(e).__name__, e)
                self.close()
            self.jobs = None
        if self.jobs is None and can_start:
            if self.pool is None:
                self.pool = ProcessPoolExecutor(max_workers=2)
            sells, days = ROOT_SELLING == "chain", simulated_days(HORIZON_DAYS)
            self.jobs = (self.pool.submit(run, snap, sells, False, days), self.pool.submit(run, snap, sells, True, days))
            self.started = (snap.block, time.monotonic())

    def close(self) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=False, cancel_futures=True)
        self.pool, self.jobs = None, None


def horizon_info(from_block: int | None, run_s: float | None) -> dict:
    """The JSON's `horizons`, in Part 3's shape: one entry per horizon, all from one run here."""
    run_s = None if run_s is None else round(run_s, 1)
    jobs = [(f"{d}d", d, False) for d in simulated_days(HORIZON_DAYS)] + [("28d_miners_sell", 28, True)]
    return {name: {"days": d, "miners_sell": m, "from_block": from_block, "run_s": run_s} for name, d, m in jobs}


async def run_once(reader: ChainReader, block: int | None, save: Path | None, block_hash: str | None = None,
                   horizons: Horizons | None = None) -> int:
    """One block's files. With `horizons`, the price drops are those of its newest finished run;
    without, they are worked out from this block first."""
    t0 = time.monotonic()
    roots = horizons is None or horizons.idle()
    raw = await reader.snapshot(block, block_hash, roots)
    t1 = time.monotonic()
    if save:
        save_snapshot(raw, save)
    snap = decode(raw)
    if horizons is None:
        drops = price_drops(snap, listed(snap), ROOT_SELLING == "chain", simulated_days(HORIZON_DAYS))
        from_block, run_s = snap.block, time.monotonic() - t1
    else:
        horizons.update(snap, roots)
        drops, from_block, run_s = horizons.drops, horizons.from_block, horizons.run_s
    info = horizon_info(from_block, run_s)
    rows, totals = compute(snap, HORIZON_DAYS, ROOT_SELLING, drops)
    settings = {"horizon_days": list(HORIZON_DAYS), "root_selling": ROOT_SELLING}
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    write_files(OUTPUT_DIR, {
        "dtaostats.csv": to_csv(rows, HORIZON_DAYS),
        "dtaostats.json": to_json(snap.block, time.time(), rows, totals, block_time=snap.time, settings=settings,
                                  horizons=info),
    })
    t2 = time.monotonic()
    dereg = next((r.values["sn"] for r in rows if r.dereg), "-")
    log.info(
        "run block=%d subnets=%d read_s=%.2f compute_s=%.2f total_s=%.2f root_sells=%s dereg=%s horizon_from=%s node=%s",
        snap.block, len(rows), t1 - t0, t2 - t1, t2 - t0, str(totals.root_sells).lower(), dereg,
        from_block if from_block is not None else "-", safe_url(reader.url),
    )
    return snap.block


async def loop(iterations: int | None = None) -> None:
    """Run until stopped (`iterations` limits the passes, for tests)."""
    last_block = None
    reader = None
    horizons = Horizons()
    try:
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
                    last_block = await asyncio.wait_for(run_once(reader, head, None, head_hash, horizons), RUN_TIMEOUT)
            except Exception as e:  # any error, a code bug included, must not end the service
                reason = str(e) or ("timed out" if isinstance(e, TIMEOUTS) else "no message")
                if isinstance(e, NETWORK_ERRORS):
                    log.error("run failed: %s: %s; reconnecting next run", type(e).__name__, reason)
                else:  # not a network fault, so probably a bug: keep the traceback
                    log.exception("run failed: %s: %s; reconnecting next run", type(e).__name__, reason)
                if reader is not None:
                    # The socket is being dropped anyway, so a failed close does not matter.
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(reader.__aexit__(None, None, None), CLOSE_TIMEOUT)
                reader = None
            await asyncio.sleep(max(0.0, INTERVAL - (time.monotonic() - started)))
    finally:
        horizons.close()


async def once(block: int | None, save: Path | None) -> None:
    async with ChainReader(NODE_URL) as reader:
        await run_once(reader, block, save)


def main() -> None:
    parser = argparse.ArgumentParser(prog="dtaostats", description=__doc__.split("\n")[0])
    parser.add_argument("--once", action="store_true", help="one run, then exit")
    parser.add_argument("--block", type=int, help="read this block (needs an archive node if old); implies --once")
    parser.add_argument("--save-snapshot", type=Path, help="also save the raw chain snapshot (test fixture)")
    args = parser.parse_args()
    handler = logging.StreamHandler()
    handler.setFormatter(RedactingFormatter("%(asctime)s %(levelname)s %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    log.info(
        "settings horizon_days=%s root_selling=%s", ",".join(map(str, HORIZON_DAYS)), ROOT_SELLING,
    )
    if args.once or args.block is not None or args.save_snapshot:
        try:
            asyncio.run(once(args.block, args.save_snapshot))
        except Exception:  # logged, so the traceback goes through the URL mask too
            log.exception("run failed")
            raise SystemExit(1) from None
    else:
        log.info("start node=%s output=%s interval_s=%g", safe_url(NODE_URL), OUTPUT_DIR, INTERVAL)
        asyncio.run(loop())


if __name__ == "__main__":
    main()
