"""CLI with atomic publication and an optional periodic refresh loop."""

import argparse
import csv
import io
import json
import logging
import os
from pathlib import Path
import signal
import tempfile
import threading
import time

from .model import report
from .rpc import Rpc
from .snapshot import acquire, validate

LOG = logging.getLogger(__name__)


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name, dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def publish(result, directory):
    output = Path(directory)
    rows = [{"sn": int(key[2:]), **{k: v for k, v in row.items() if not isinstance(v, (dict, list))}}
            for key, row in result.items() if key.startswith("sn") and key[2:].isdigit()]
    csv_file = io.StringIO(newline="")
    if rows:
        writer = csv.DictWriter(csv_file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    atomic_write(output / "dtaostats.csv", csv_file.getvalue())
    atomic_write(output / "dtaostats.json", json.dumps(result, indent=2, allow_nan=False) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only Subtensor statistics and forecasts")
    parser.add_argument("--endpoint", default=os.getenv("SUBTENSOR_ENDPOINT", "https://archive.chain.opentensor.ai:443"))
    parser.add_argument("--block", help="Block height or 0x hash; default: finalized head")
    parser.add_argument("--snapshot", type=Path, help="Use a saved aggregate snapshot, without network calls")
    parser.add_argument("--save-snapshot", type=Path)
    parser.add_argument("--output", type=Path, default=Path("output"))
    parser.add_argument("--blocks", type=int, default=201600, help="Forecast horizon; 201600 = 28 days; 0 = snapshot only")
    parser.add_argument("--step", type=int, default=20, help="Aggregate integration step, 1..360")
    parser.add_argument("--miners-sell", action="store_true", help="Add a hypothetical sale of all new miner rewards")
    parser.add_argument("--interval", type=float, default=0, help="Refresh period in seconds; 0 = run once")
    parser.add_argument("--timeout", type=float, default=30)
    parser.add_argument("--batch-size", type=int, default=32)
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    if args.blocks < 0 or args.blocks > 2_628_000 or not 1 <= args.step <= 360:
        parser.error("--blocks must be 0..2628000 and --step must be 1..360")
    if args.interval < 0 or args.timeout <= 0:
        parser.error("--interval must be nonnegative and --timeout must be positive")
    if args.snapshot and (args.block or args.interval):
        parser.error("--snapshot cannot be combined with --block or --interval")
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        started = time.monotonic()
        try:
            state = json.loads(args.snapshot.read_text()) if args.snapshot else acquire(
                Rpc(args.endpoint, args.timeout, args.batch_size), args.block)
            validate(state)
            if args.save_snapshot:
                atomic_write(args.save_snapshot, json.dumps(state, indent=2, allow_nan=False) + "\n")
            result = report(state, args.blocks, args.step, args.miners_sell)
            result["_meta"]["total_seconds"] = round(time.monotonic() - started, 6)
            publish(result, args.output)
            LOG.info("Published block=%s subnets=%s seconds=%.3f", result["block"], len(state["subnets"]), time.monotonic() - started)
        except (ValueError, KeyError, OSError, RuntimeError) as error:
            LOG.error("Run failed; previous published files retained: %s", error)
            if not args.interval:
                return 1
        if not args.interval:
            return 0
        stop.wait(max(0, args.interval - (time.monotonic() - started)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
