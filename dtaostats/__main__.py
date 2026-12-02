"""Run: python -m dtaostats [--once] [--block N] [--save-snapshot FILE]

Config by environment:
  NODE_URL    subtensor websocket (default: the public finney entrypoint)
  OUTPUT_DIR  where dtaostats.json and dtaostats.csv are written (default: ./data)
  INTERVAL    seconds between checks for a new block (default: 12, one block)
  SIM_STEP    blocks per simulation step (default: 20, as the old script)
  HORIZON_DAYS  price-drop horizons in days, comma separated (default: 1,7,28)
  ROOT_SELLING  chain (sell root's dividend α when the chain pays it) or none (default: chain)
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import time
from pathlib import Path
from urllib.parse import urlsplit

from async_substrate_interface.errors import SubstrateRequestException
from websockets.exceptions import WebSocketException

from .chain import ChainReader, save_snapshot
from .metrics import ROOT_SELLING_MODES, compute
from .model import decode
from .output import to_csv, to_json, write_files

log = logging.getLogger("dtaostats")
MAX_HORIZON_DAYS = 365  # a run's simulation time grows with the longest horizon (28 days: about 0.7 s)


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
SIM_STEP = int(os.environ.get("SIM_STEP", "20"))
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


async def run_once(reader: ChainReader, block: int | None, save: Path | None, block_hash: str | None = None) -> int:
    t0 = time.monotonic()
    raw = await reader.snapshot(block, block_hash)
    t1 = time.monotonic()
    if save:
        save_snapshot(raw, save)
    snap = decode(raw)
    rows, totals = compute(snap, SIM_STEP, HORIZON_DAYS, ROOT_SELLING)
    settings = {"horizon_days": list(HORIZON_DAYS), "root_selling": ROOT_SELLING}
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    write_files(OUTPUT_DIR, {
        "dtaostats.csv": to_csv(rows, HORIZON_DAYS),
        "dtaostats.json": to_json(snap.block, time.time(), rows, totals, block_time=snap.time, settings=settings),
    })
    t2 = time.monotonic()
    dereg = next((r.values["sn"] for r in rows if r.dereg), "-")
    log.info(
        "run block=%d subnets=%d read_s=%.2f compute_s=%.2f total_s=%.2f root_sells=%s dereg=%s node=%s",
        snap.block, len(rows), t1 - t0, t2 - t1, t2 - t0, str(totals.root_sells).lower(), dereg, safe_url(reader.url),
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
        "settings horizon_days=%s root_selling=%s sim_step=%d",
        ",".join(map(str, HORIZON_DAYS)), ROOT_SELLING, SIM_STEP,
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
