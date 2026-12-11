"""Command line: one-shot generation at a block, or a daemon that follows the chain."""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import os
import signal
import time

from . import __version__, metrics, model, output, simulate
from .rpc import RpcClient, RpcError
from .storage import (LiveSource, SnapshotSource, StateCache, fetch_state, load_snapshot,
                      save_snapshot)
from .util import RedactFilter, Timer, redact_url

log = logging.getLogger("dtaostats")

# Your own node on this machine. Nothing else is contacted at runtime: no public fallback.
DEFAULT_URL = "ws://127.0.0.1:9944"
TESTED_SPEC_VERSION = 498   # subtensor v498; storage layout and logic mirrored from this tag
# 497 runs finney up to block 9638795 and equals 498 in every storage item and code path read
# here (DESIGN.md "Runtime upgrade 497 -> 498"), so past blocks need no warning either
TESTED_SPEC_VERSIONS = (497, TESTED_SPEC_VERSION)


def parse_args(argv=None):
    env = os.environ.get
    p = argparse.ArgumentParser(prog="dtaostats", description=__doc__)
    p.add_argument("--url", default=env("DTAOSTATS_URL") or DEFAULT_URL,
                   help=f"subtensor websocket endpoint (env DTAOSTATS_URL, default {DEFAULT_URL}); "
                        "the only host contacted")
    p.add_argument("--archive-url", default=env("DTAOSTATS_ARCHIVE_URL") or None,
                   help="one-shot --block only: endpoint to retry on when --url has pruned that "
                        "block's state (default: none)")
    p.add_argument("--block", type=int, help="block number (default: latest finalized)")
    p.add_argument("--out-dir", default=env("DTAOSTATS_OUT_DIR", "."),
                   help="where dtaostats.json / dtaostats.csv are written (env DTAOSTATS_OUT_DIR)")
    p.add_argument("--step", type=int, default=int(env("DTAOSTATS_STEP", "10")),
                   help="simulation step in blocks up to the first horizon (default 10)")
    p.add_argument("--max-step", type=int, default=int(env("DTAOSTATS_MAX_STEP", "360")),
                   help="later horizons get as many steps as the first, with steps of at most "
                        "this many blocks (default 360; 0 = --step everywhere). DESIGN.md "
                        "\"Step size\" has the accuracy of each choice")
    p.add_argument("--horizons", default=env("DTAOSTATS_HORIZONS", metrics.DEFAULT_HORIZONS),
                   help="forecast horizons, units b(locks) m h d w (default 1d,7d,28d: the "
                        "original columns; others add e.g. yield_per_3d, price_drop_3d)")
    p.add_argument("--loop", action="store_true", default=env("DTAOSTATS_LOOP") == "1",
                   help="keep running, regenerating every --every blocks (env DTAOSTATS_LOOP=1)")
    p.add_argument("--every", type=int, default=int(env("DTAOSTATS_EVERY", "1")),
                   help="blocks between regenerations in --loop mode (default 1: every block)")
    p.add_argument("--forecast-every", type=int, default=int(env("DTAOSTATS_FORECAST_EVERY", "1")),
                   metavar="N",
                   help="--loop: simulate again when the last forecast is N blocks old (default 1: "
                        "every block's forecast is simulated from that block). N > 1 saves CPU; "
                        "the blocks in between reuse it, and meta.forecast_block says so")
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
    c.add_argument("--miner-sell", choices=("all", "own-hotkey"),
                   default=env("DTAOSTATS_MINER_SELL", "all"),
                   help="in the miners-sell columns, miners sell all the incentive an epoch pays "
                        "them (default, as the original) or only what is staked on their own hotkey")
    c.add_argument("--basket-check", choices=("chain", "off"),
                   default=env("DTAOSTATS_BASKET_CHECK", "chain"),
                   help="root dividends reach the baskets only when basket_flush.rs's price checks "
                        "admit them (default, as the chain) or on every flush visit (off)")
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
    if args.step < 1 or args.every < 1 or args.forecast_every < 1 or args.per_block_keep < 0 \
            or args.max_step < 0:
        p.error("--step, --every and --forecast-every must be positive")
    try:
        args.horizon_list = metrics.parse_horizons(args.horizons)
        args.choices = metrics.Choices(root_sell=args.root_sell, alpha_held=args.alpha_held,
                                       alpha_burned=args.alpha_burned, yield_base=args.yield_base,
                                       takeover_tao=args.takeover_tao, miner_sell=args.miner_sell,
                                       basket_check=args.basket_check)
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
    """--loop: the forecast of each block. By default it is simulated from that block's
    state before anything is written (~1 s), so every file is one block's numbers. With
    --forecast-every N > 1 a forecast is reused for N - 1 later blocks
    (meta.forecast_block). The simulation runs in a thread, so the websocket stays served."""

    def __init__(self, args):
        self.args = args
        self.latest: metrics.Forecast | None = None

    async def get(self, sn) -> metrics.Forecast:
        netuids = tuple(int(n) for n in sn.netuid)
        if self.latest is None or self.latest.netuids != netuids \
                or sn.block - self.latest.block >= self.args.forecast_every \
                or sn.block < self.latest.block:
            self.latest = await asyncio.to_thread(
                metrics.forecast, sn, self.args.step, self.args.choices, self.args.horizon_list,
                self.args.max_step)
        return self.latest

    def close(self):
        pass


async def generate(source, block: int, block_hash: str, spec: int, args,
                   cache: StateCache | None = None,
                   forecaster: Forecaster | None = None) -> tuple[str, str, dict]:
    with Timer("chain state read", log) as t_read:
        st = await fetch_state(source, block, block_hash, spec, cache)
    with Timer("metrics + forecast", log) as t_calc:
        sn = model.build(st)
        fc = await forecaster.get(sn) if forecaster else None
        per_subnet, summary, chain_info = metrics.compute(
            sn, step=args.step, choices=args.choices, horizons=args.horizon_list, fc=fc,
            max_step=args.max_step)
    # a document is written only if it is complete: every subnet has every key, and every
    # forecast key is a finite number (output.check_complete raises otherwise)
    output.check_complete(per_subnet, args.horizon_list)
    schedule = simulate.step_schedule([h.blocks for h in args.horizon_list], args.step,
                                      args.max_step)
    meta = {"generator": f"dtaostats-python {__version__}", "block_hash": block_hash,
            "spec_version": st.spec_version, "simulation_step_blocks": args.step,
            "simulation_steps": [{"to_block": b, "step": k} for b, k in schedule],
            "choices": dataclasses.asdict(args.choices), "json_extras": args.json_extras,
            "settings": effective_settings(args), **chain_info}
    timings = {"read_s": round(t_read.elapsed, 2), "compute_s": round(t_calc.elapsed, 2),
               "forecast_block": chain_info["forecast_block"], "spec": st.spec_version}
    return (output.render_json(block, st.timestamp, per_subnet, summary, meta, args.json_extras),
            output.render_csv(per_subnet, block), timings)


def effective_settings(args) -> dict:
    """Every setting this run uses (meta.settings), node URL redacted."""
    return {"url": redact_url(args.url),
            "archive_url": redact_url(args.archive_url) if args.archive_url else None,
            "loop": args.loop, "every": args.every, "forecast_every": args.forecast_every,
            "horizons": args.horizons, "step": args.step, "max_step": args.max_step,
            "per_block_dir": bool(args.per_block_dir),
            "per_block_keep": args.per_block_keep, "json_extras": args.json_extras}


_warned_public = False


def _warn_public(url: str):
    global _warned_public
    if not _warned_public and "opentensor.ai" in url:
        _warned_public = True
        log.warning("%s is a shared public endpoint: for --loop, point --url at your own node "
                    "(README \"Running it\")", redact_url(url))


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
    # both files are written in full first, then renamed in place, CSV first: a reader
    # that sees the JSON of block N also finds the CSV of block N (its "block" column)
    output.write_pair_atomic(os.path.join(args.out_dir, "dtaostats.json"), js,
                             os.path.join(args.out_dir, "dtaostats.csv"), cs)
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
        if args.block is None or not args.archive_url or not _state_pruned(e) \
                or args.url == args.archive_url:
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
            f"(docker compose: DTAOSTATS_UID and DTAOSTATS_GID must name a user that may "
            f"write there, or leave both unset to run as root; see README) or pass --out-dir.")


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
    redact = RedactFilter([u for u in (args.url, args.archive_url) if u])   # also in tracebacks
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
