"""Command line: one-shot generation at a block, or a daemon that follows the chain."""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import os
import signal
import time

from . import __version__, metrics, model, output
from .rpc import RpcClient, RpcError
from .storage import (LiveSource, SnapshotSource, StateCache, fetch_state, load_snapshot,
                      save_snapshot)
from .util import RedactFilter, Timer, redact_url

log = logging.getLogger("dtaostats")

DEFAULT_URL = "wss://entrypoint-finney.opentensor.ai:443"
DEFAULT_ARCHIVE_URL = "wss://archive.chain.opentensor.ai:443"
TESTED_SPEC_VERSION = 498   # subtensor v498; storage layout and logic mirrored from this tag
# 497 runs finney up to block 9638795 and equals 498 in every storage item and code path read
# here (DESIGN.md "Runtime upgrade 497 -> 498"), so past blocks need no warning either
TESTED_SPEC_VERSIONS = (497, TESTED_SPEC_VERSION)


def parse_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(prog="dtaostats", description=__doc__)
    p.add_argument("--url", default=env("DTAOSTATS_URL", DEFAULT_URL),
                   help="subtensor websocket endpoint (env DTAOSTATS_URL)")
    p.add_argument("--archive-url", default=env("DTAOSTATS_ARCHIVE_URL", DEFAULT_ARCHIVE_URL),
                   help="endpoint used when --url has pruned the requested block's state")
    p.add_argument("--block", type=int, help="block number (default: latest finalized)")
    p.add_argument("--out-dir", default=env("DTAOSTATS_OUT_DIR", "."),
                   help="where dtaostats.json / dtaostats.csv are written (env DTAOSTATS_OUT_DIR)")
    p.add_argument("--step", type=int, default=int(env("DTAOSTATS_STEP", "20")),
                   help="simulation step in blocks (default 20)")
    p.add_argument("--horizons", default=env("DTAOSTATS_HORIZONS", metrics.DEFAULT_HORIZONS),
                   help="forecast horizons, units b(locks) m h d w (default 1d,7d,28d: the "
                        "original columns; others add e.g. yield_per_3d, price_drop_3d)")
    p.add_argument("--loop", action="store_true", default=env("DTAOSTATS_LOOP") == "1",
                   help="keep running, regenerating every --every blocks (env DTAOSTATS_LOOP=1)")
    p.add_argument("--every", type=int, default=int(env("DTAOSTATS_EVERY", "1")),
                   help="blocks between regenerations in --loop mode (default 1: every block)")
    p.add_argument("--forecast-every", type=int, default=int(env("DTAOSTATS_FORECAST_EVERY", "1")),
                   metavar="N",
                   help="--loop: start a new forecast when the last one is N blocks old (default 1). "
                        "Forecasts run in a worker process; each block's output uses the latest "
                        "finished one (meta.forecast_block)")
    p.add_argument("--per-block-dir", default=env("DTAOSTATS_PER_BLOCK_DIR"), metavar="DIR",
                   help="also keep each block's JSON as DIR/<block>.json")
    p.add_argument("--per-block-keep", type=int, default=int(env("DTAOSTATS_PER_BLOCK_KEEP", "7200")),
                   metavar="N", help="per-block files to keep, oldest deleted first (default 7200 "
                                     "= one day; 0 = keep all)")
    c = p.add_argument_group("choices", "modelling choices the chain does not decide (README)")
    c.add_argument("--root-sell", type=float, default=float(env("DTAOSTATS_ROOT_SELL", "1")),
                   metavar="FRACTION",
                   help="fraction of root dividends assumed claimed and sold in the headline "
                        "drop/yield columns (default 1 = all, as on dtaostats.io)")
    c.add_argument("--alpha-held", choices=("with-pending", "staked-only"),
                   default=env("DTAOSTATS_ALPHA_HELD", "with-pending"),
                   help="count emitted-but-unstaked alpha as held (default) or only staked+protocol")
    c.add_argument("--alpha-burned", choices=("conservation", "counter"),
                   default=env("DTAOSTATS_ALPHA_BURNED", "conservation"),
                   help="alpha_burned = alpha_out - held (default) or the AlphaBurned counter")
    c.add_argument("--yield-base", choices=("dividend-stake", "all-staked"),
                   default=env("DTAOSTATS_YIELD_BASE", "dividend-stake"),
                   help="yield denominator: stake of dividend-earning hotkeys, net of take "
                        "(default, what nominators receive), or all staked alpha without take "
                        "(dtaostats.io's definition)")
    c.add_argument("--miner-sell", choices=("own-hotkey", "all"),
                   default=env("DTAOSTATS_MINER_SELL", "own-hotkey"),
                   help="in the miners-sell columns, miners sell the incentive staked on their own "
                        "hotkey (default) or also what they autostake to another hotkey")
    c.add_argument("--takeover-tao", type=float, default=float(env("DTAOSTATS_TAKEOVER_TAO", "3000")),
                   metavar="TAO", help="budget TH of the takeover columns (default 3000)")
    p.add_argument("--json-extras", action="store_true", default=env("DTAOSTATS_JSON_EXTRAS") == "1",
                   help="put every per-subnet key in dtaostats.json, not only the core set "
                        "(the CSV always has all; env DTAOSTATS_JSON_EXTRAS=1)")
    p.add_argument("--save-snapshot", metavar="FILE",
                   help="also save the raw storage that was read (gzip JSON) for offline replays")
    p.add_argument("--from-snapshot", metavar="FILE", help="run offline from a saved snapshot")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("-q", "--quiet", action="store_true", help="warnings only")
    args = p.parse_args(argv)
    if args.step < 1 or args.every < 1 or args.forecast_every < 1 or args.per_block_keep < 0:
        p.error("--step, --every and --forecast-every must be positive")
    try:
        args.horizon_list = metrics.parse_horizons(args.horizons)
        args.choices = metrics.Choices(root_sell=args.root_sell, alpha_held=args.alpha_held,
                                       alpha_burned=args.alpha_burned, yield_base=args.yield_base,
                                       takeover_tao=args.takeover_tao, miner_sell=args.miner_sell)
    except ValueError as e:
        p.error(str(e))
    return args


async def resolve_block(rpc: RpcClient, number: int | None) -> tuple[int, str]:
    if number is None:
        block_hash = await rpc.call("chain_getFinalizedHead")
        header = await rpc.call("chain_getHeader", [block_hash])
        return int(header["number"], 16), block_hash
    block_hash = await rpc.call("chain_getBlockHash", [number])
    if block_hash is None:
        raise RpcError(f"block {number} not found")
    return number, block_hash


class Forecaster:
    """Runs the multi-week simulation in a worker process (--loop), so that a block's
    outputs never wait for it: each block uses the latest finished forecast, and a new one
    starts once that is --forecast-every blocks old. Only the first block (or a change in
    the subnet set) waits for a forecast."""

    def __init__(self, args):
        self.args = args
        self.latest: metrics.Forecast | None = None
        self._job = None
        self._pool = None

    def _run(self, sn):
        if self._pool is None:
            import concurrent.futures
            import multiprocessing
            self._pool = concurrent.futures.ProcessPoolExecutor(
                1, mp_context=multiprocessing.get_context("spawn"))
        return asyncio.get_running_loop().run_in_executor(
            self._pool, metrics.forecast, sn, self.args.step, self.args.choices,
            self.args.horizon_list)

    async def get(self, sn) -> metrics.Forecast:
        if self._job is not None and self._job.done():
            try:
                self.latest = self._job.result()
            except Exception:
                log.exception("forecast failed; keeping the previous one")
                self.close()          # a broken worker is replaced on the next run
            self._job = None
        netuids = tuple(int(n) for n in sn.netuid)
        if self.latest is None or self.latest.netuids != netuids:
            self.latest = await self._run(sn)
        elif self._job is None and sn.block - self.latest.block >= self.args.forecast_every:
            self._job = self._run(sn)
        return self.latest

    def close(self):
        if self._job is not None:    # consume its outcome: no "exception never retrieved"
            self._job.add_done_callback(lambda f: f.cancelled() or f.exception())
            self._job = None
        if self._pool is not None:
            self._pool.shutdown(wait=False, cancel_futures=True)
            self._pool = None


async def generate(source, block: int, block_hash: str, spec: int, args,
                   cache: StateCache | None = None,
                   forecaster: Forecaster | None = None) -> tuple[str, str, dict]:
    with Timer("chain state read", log) as t_read:
        st = await fetch_state(source, block, block_hash, spec, cache)
    with Timer("metrics + forecast", log) as t_calc:
        sn = model.build(st)
        fc = await forecaster.get(sn) if forecaster else None
        per_subnet, summary, chain_info = metrics.compute(
            sn, step=args.step, choices=args.choices, horizons=args.horizon_list, fc=fc)
    meta = {"generator": f"dtaostats-python {__version__}", "block_hash": block_hash,
            "spec_version": st.spec_version, "simulation_step_blocks": args.step,
            "choices": dataclasses.asdict(args.choices), "json_extras": args.json_extras,
            "settings": effective_settings(args), **chain_info}
    timings = {"read_s": round(t_read.elapsed, 2), "compute_s": round(t_calc.elapsed, 2),
               "forecast_block": chain_info["forecast_block"], "spec": st.spec_version}
    return (output.render_json(block, st.timestamp, per_subnet, summary, meta, args.json_extras),
            output.render_csv(per_subnet), timings)


def effective_settings(args) -> dict:
    """Every setting this run uses (meta.settings), node URL redacted."""
    return {"url": redact_url(args.url), "archive_url": redact_url(args.archive_url),
            "loop": args.loop, "every": args.every, "forecast_every": args.forecast_every,
            "horizons": args.horizons, "step": args.step, "per_block_dir": bool(args.per_block_dir),
            "per_block_keep": args.per_block_keep, "json_extras": args.json_extras}


_warned_public = False


def _warn_public(url: str):
    global _warned_public
    if not _warned_public and "opentensor.ai" in url:
        _warned_public = True
        log.warning("%s is a shared public endpoint: for --loop, point --url at your own node "
                    "(README \"Node\")", redact_url(url))


_last_spec = None


async def run_live(rpc: RpcClient, args, number: int | None, cache: StateCache | None = None,
                   forecaster: Forecaster | None = None):
    global _last_spec
    calls0, bytes0 = rpc.calls, rpc.bytes_in
    t0 = time.perf_counter()
    block, block_hash = await resolve_block(rpc, number)
    if args.save_snapshot:
        cache = None        # a snapshot must hold everything, so read it all
    spec = cache.spec if cache is not None else None
    if spec is None:        # asked once; afterwards System.LastRuntimeUpgrade tells a change
        spec = (await rpc.call("state_getRuntimeVersion", [block_hash]))["specVersion"]
        if cache is not None:
            cache.spec = spec
    source = LiveSource(rpc, block_hash)
    js, cs, timings = await generate(source, block, block_hash, spec, args, cache, forecaster)
    if timings["spec"] != _last_spec:      # first run, or a runtime upgrade
        log.info("reading %s at block %d (spec %d)", redact_url(rpc.url), block, timings["spec"])
        if timings["spec"] not in TESTED_SPEC_VERSIONS:
            log.warning("runtime spec %d differs from the tested %s: check storage/logic "
                        "changes", timings["spec"], "/".join(map(str, TESTED_SPEC_VERSIONS)))
        _last_spec = timings["spec"]
    write_outputs(args, block, js, cs)
    if args.save_snapshot:
        save_snapshot(args.save_snapshot, {"block": block, "hash": block_hash, "spec": spec},
                      source.raw)
        log.info("snapshot saved to %s (%d storage entries)", args.save_snapshot, len(source.raw))
    log.info("block %d done in %.2fs: %d RPC calls, %.2f MB (read %.2fs, compute %.2fs, "
             "forecast of block %d)", block, time.perf_counter() - t0, rpc.calls - calls0,
             (rpc.bytes_in - bytes0) / 1e6, timings["read_s"], timings["compute_s"],
             timings["forecast_block"])
    return block


def write_outputs(args, block: int, js: str, cs: str):
    output.write_atomic(os.path.join(args.out_dir, "dtaostats.json"), js)
    output.write_atomic(os.path.join(args.out_dir, "dtaostats.csv"), cs)
    if args.per_block_dir:
        output.write_atomic(os.path.join(args.per_block_dir, f"{block}.json"), js)
        output.prune_per_block(args.per_block_dir, args.per_block_keep)


def _state_pruned(err: Exception) -> bool:
    msg = str(err).lower()
    return any(s in msg for s in ("discarded", "unknown block", "not found", "pruned"))


async def one_shot(args):
    try:
        async with RpcClient(args.url) as rpc:
            await run_live(rpc, args, args.block)
            log.debug(rpc.stats())
    except RpcError as e:
        if args.block is None or not _state_pruned(e) or args.url == args.archive_url:
            raise
        log.warning("%s has no state for block %d (%s); retrying on %s",
                    redact_url(args.url), args.block, e, redact_url(args.archive_url))
        async with RpcClient(args.archive_url) as rpc:
            await run_live(rpc, args, args.block)


async def daemon(args):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    last = None
    cache = StateCache()     # slow-changing storage, kept across refreshes
    forecaster = Forecaster(args)
    _warn_public(args.url)
    await wait_for_out_dir(args.out_dir, stop)
    while not stop.is_set():
        try:
            async with RpcClient(args.url) as rpc:
                # the node pushes each finalized header: no polling calls
                heads = await rpc.subscribe("chain_subscribeFinalizedHeads")
                head = None
                while not stop.is_set():
                    target = next_block(last, head, args.every) if head is not None else None
                    if target is not None:
                        last = await run_live(rpc, args, target, cache, forecaster)
                        continue
                    header = await _next_header(heads, stop)
                    if header is not None:
                        head = max(head or 0, int(header["number"], 16))
        except PermissionError:      # output directory lost its permissions
            await wait_for_out_dir(args.out_dir, stop)
            continue
        except (RpcError, OSError) as e:
            log.error("run failed: %s; retrying in 30s", e)
        except Exception:  # keep serving the last good files; a bug must not stop the loop
            log.exception("unexpected error; retrying in 30s")
        if not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=30)
            except asyncio.TimeoutError:
                pass
    forecaster.close()
    log.info("stopped")


HEAD_TIMEOUT = 120.0  # s without a finalized header: reconnect
MAX_LAG = 50          # blocks; further behind than this, skip ahead to the head


async def _next_header(heads: asyncio.Queue, stop: asyncio.Event):
    """The next finalized header, or None once stop is set. Raises ConnectionError when
    the subscription ended or stayed silent for HEAD_TIMEOUT."""
    if not heads.empty():
        header = heads.get_nowait()
    else:
        get, halt = asyncio.ensure_future(heads.get()), asyncio.ensure_future(stop.wait())
        done, _ = await asyncio.wait({get, halt}, timeout=HEAD_TIMEOUT,
                                     return_when=asyncio.FIRST_COMPLETED)
        for t in (get, halt):
            if t not in done:
                t.cancel()
        if halt in done:
            return None
        if get not in done:
            raise ConnectionError(f"no finalized header for {HEAD_TIMEOUT:.0f}s")
        header = get.result()
    if header is None:
        raise ConnectionError("finalized-head subscription ended")
    return header


def next_block(last: int | None, head: int, every: int) -> int | None:
    """The next block the daemon should process, or None to wait. Every --every-th
    finalized block is processed in order, so a short stall is caught up block by block;
    after a long one (> MAX_LAG blocks) it jumps to the head."""
    if last is None:
        return head
    target = last + every
    if target > head:
        return None
    if head - target > MAX_LAG:
        log.warning("%d blocks behind the finalized head: skipping to block %d",
                    head - target, head)
        return head
    return target


async def offline(args):
    meta, raw = load_snapshot(args.from_snapshot)
    js, cs, _ = await generate(SnapshotSource(raw), meta["block"], meta["hash"], meta["spec"], args)
    write_outputs(args, meta["block"], js, cs)
    log.info("block %d generated offline from %s", meta["block"], args.from_snapshot)


def _out_dir_message(path: str, err: Exception) -> str:
    return (f"dtaostats: cannot write to the output directory {os.path.abspath(path)!r} "
            f"as uid {os.getuid()}: {err.strerror or err}. Make it writable for this user "
            f"(docker compose: run with DTAOSTATS_UID=$(id -u) DTAOSTATS_GID=$(id -g), "
            f"see README) or pass --out-dir.")


def out_dir_problem(path: str) -> str | None:
    """Why the outputs cannot be written to ``path``, or None if they can."""
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, f".dtaostats-write-test-{os.getpid()}")
        with open(probe, "w"):
            pass
        os.remove(probe)
    except OSError as e:
        return _out_dir_message(path, e)
    return None


def check_out_dir(path: str):
    """One-shot runs: stop at once, with a clear message, if the outputs cannot be written."""
    problem = out_dir_problem(path)
    if problem:
        raise SystemExit(problem)


async def wait_for_out_dir(path: str, stop: asyncio.Event):
    """Daemon: report an unwritable output directory once, then wait quietly until it is
    fixed (e.g. chown) instead of exiting into a container restart loop."""
    problem = out_dir_problem(path)
    if problem:
        log.error("%s Waiting until it is writable.", problem)
    while problem and not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except asyncio.TimeoutError:
            problem = out_dir_problem(path)
    if not stop.is_set():
        log.debug("output directory %s is writable", path)


def main(argv=None):
    args = parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING if args.quiet
                        else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("websockets").setLevel(logging.WARNING)
    redact = RedactFilter([args.url, args.archive_url])     # also inside tracebacks
    for handler in logging.getLogger().handlers:
        handler.addFilter(redact)
    if args.loop and not args.from_snapshot:
        asyncio.run(daemon(args))
        return
    check_out_dir(args.out_dir)
    if args.from_snapshot:
        asyncio.run(offline(args))
    else:
        asyncio.run(one_shot(args))
