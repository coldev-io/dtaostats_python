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
from .util import Timer

log = logging.getLogger("dtaostats")

DEFAULT_URL = "wss://entrypoint-finney.opentensor.ai:443"
DEFAULT_ARCHIVE_URL = "wss://archive.chain.opentensor.ai:443"
TESTED_SPEC_VERSION = 497   # subtensor v497; storage layout and logic mirrored from this tag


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
    p.add_argument("--every", type=int, default=int(env("DTAOSTATS_EVERY", "5")),
                   help="blocks between regenerations in --loop mode (default 5 = 1 min)")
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
    c.add_argument("--yield-base", choices=("dividend-stake", "held"),
                   default=env("DTAOSTATS_YIELD_BASE", "dividend-stake"),
                   help="yield denominator: stake of dividend-earning hotkeys, net of take "
                        "(default), or all alpha held without take (dtaostats.io)")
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
    if args.step < 1 or args.every < 1:
        p.error("--step and --every must be positive")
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


async def generate(source, block: int, block_hash: str, spec: int, args,
                   cache: StateCache | None = None) -> tuple[str, str, dict]:
    with Timer("chain state read", log) as t_read:
        st = await fetch_state(source, block, block_hash, spec, cache)
    with Timer("metrics + simulation", log) as t_calc:
        sn = model.build(st)
        per_subnet, summary, chain_info = metrics.compute(
            sn, step=args.step, choices=args.choices, horizons=args.horizon_list)
    meta = {"generator": f"dtaostats-python {__version__}", "block_hash": block_hash,
            "spec_version": spec, "simulation_step_blocks": args.step,
            "choices": dataclasses.asdict(args.choices), "json_extras": args.json_extras,
            **chain_info}
    timings = {"read_s": round(t_read.elapsed, 2), "compute_s": round(t_calc.elapsed, 2)}
    return (output.render_json(block, st.timestamp, per_subnet, summary, meta, args.json_extras),
            output.render_csv(per_subnet), timings)


_warned_public = False


def _warn_public(url: str):
    global _warned_public
    if not _warned_public and "opentensor.ai" in url:
        _warned_public = True
        log.warning("%s is a shared public endpoint: for --loop, point --url at your own node "
                    "(README \"Node\")", url)


async def run_live(rpc: RpcClient, args, number: int | None, cache: StateCache | None = None):
    calls0, bytes0 = rpc.calls, rpc.bytes_in
    t0 = time.perf_counter()
    block, block_hash = await resolve_block(rpc, number)
    spec = (await rpc.call("state_getRuntimeVersion", [block_hash]))["specVersion"]
    log.info("reading %s at block %d (spec %d)", rpc.url, block, spec)
    if spec != TESTED_SPEC_VERSION:
        log.warning("runtime spec %d differs from the tested %d: check storage/logic changes",
                    spec, TESTED_SPEC_VERSION)
    source = LiveSource(rpc, block_hash)
    if args.save_snapshot:
        cache = None        # a snapshot must hold everything, so read it all
    js, cs, timings = await generate(source, block, block_hash, spec, args, cache)
    write_outputs(args, js, cs)
    if args.save_snapshot:
        save_snapshot(args.save_snapshot, {"block": block, "hash": block_hash, "spec": spec},
                      source.raw)
        log.info("snapshot saved to %s (%d storage entries)", args.save_snapshot, len(source.raw))
    log.info("block %d done in %.2fs: %d RPC calls, %.2f MB (read %.2fs, compute %.2fs)",
             block, time.perf_counter() - t0, rpc.calls - calls0,
             (rpc.bytes_in - bytes0) / 1e6, timings["read_s"], timings["compute_s"])
    return block


def write_outputs(args, js: str, cs: str):
    output.write_atomic(os.path.join(args.out_dir, "dtaostats.json"), js)
    output.write_atomic(os.path.join(args.out_dir, "dtaostats.csv"), cs)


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
                    args.url, args.block, e, args.archive_url)
        async with RpcClient(args.archive_url) as rpc:
            await run_live(rpc, args, args.block)


async def daemon(args):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    last = None
    cache = StateCache()     # slow-changing storage, kept across refreshes
    _warn_public(args.url)
    await wait_for_out_dir(args.out_dir, stop)
    while not stop.is_set():
        try:
            async with RpcClient(args.url) as rpc:
                while not stop.is_set():
                    head, _ = await resolve_block(rpc, None)
                    if last is None or head >= last + args.every:
                        last = await run_live(rpc, args, None, cache)
                        continue
                    wait = (last + args.every - head) * 12.0
                    try:
                        await asyncio.wait_for(stop.wait(), timeout=wait)
                    except asyncio.TimeoutError:
                        pass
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
    log.info("stopped")


async def offline(args):
    meta, raw = load_snapshot(args.from_snapshot)
    js, cs, _ = await generate(SnapshotSource(raw), meta["block"], meta["hash"], meta["spec"], args)
    write_outputs(args, js, cs)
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
    if args.loop and not args.from_snapshot:
        asyncio.run(daemon(args))
        return
    check_out_dir(args.out_dir)
    if args.from_snapshot:
        asyncio.run(offline(args))
    else:
        asyncio.run(one_shot(args))
