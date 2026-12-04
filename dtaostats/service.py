"""Settings, the per-block loop and the forecast worker."""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import logging
import multiprocessing as mp
import os
import signal
import sys
import time

from . import __version__, chain, forecast, metrics, output, verify
from .rpc import Rpc, RpcError, mask_url

log = logging.getLogger("dtaostats")
BLOCKS_PER_DAY = 7200


class Settings:
    """Every setting is an environment variable and a flag; flags win."""

    def __init__(self, ns: argparse.Namespace):
        self.node = ns.node
        self.out = ns.out
        self.horizons = _days(ns.horizons)
        self.step = _int(ns.step, "FORECAST_STEP", 1, 7200)
        self.root_sell = _float(ns.root_sell, "ROOT_SELL", 0.0, 1.0)
        self.workers = _int(ns.workers, "WORKERS", 1, 2)
        self.keep = _int(ns.keep, "KEEP_BLOCKS", 0, 10_000_000)
        self.poll = _float(ns.poll, "POLL_SECONDS", 0.2, 60.0)
        self.catch_up = _int(ns.catch_up, "CATCH_UP_BLOCKS", 0, 7200)
        self.alpha_out = ns.alpha_out
        if self.alpha_out not in ("chain", "site"):
            raise SystemExit("ALPHA_OUT must be 'chain' or 'site'")
        self.forecast = not ns.no_forecast

    def horizon_blocks(self) -> dict[int, int]:
        return {d: d * BLOCKS_PER_DAY for d in sorted(set(self.horizons) | {28})}

    def as_dict(self) -> dict:
        return {"node": mask_url(self.node), "horizon_days": self.horizons, "forecast_step": self.step,
                "root_sell": self.root_sell, "workers": self.workers, "alpha_out": self.alpha_out,
                "keep_blocks": self.keep}


def _days(text: str) -> list[int]:
    try:
        days = [int(x) for x in str(text).split(",") if x.strip()]
    except ValueError:
        raise SystemExit(f"HORIZON_DAYS must be whole days separated by commas, got {text!r}")
    if not days or any(d < 1 or d > 365 for d in days) or len(set(days)) != len(days):
        raise SystemExit(f"HORIZON_DAYS must be distinct days from 1 to 365, got {text!r}")
    return days


def _int(v, name, lo, hi):
    try:
        x = int(v)
    except (TypeError, ValueError):
        raise SystemExit(f"{name} must be an integer, got {v!r}")
    if not lo <= x <= hi:
        raise SystemExit(f"{name} must be from {lo} to {hi}, got {x}")
    return x


def _float(v, name, lo, hi):
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise SystemExit(f"{name} must be a number, got {v!r}")
    if not lo <= x <= hi:
        raise SystemExit(f"{name} must be from {lo} to {hi}, got {x}")
    return x


def parser() -> argparse.ArgumentParser:
    env = os.environ.get
    p = argparse.ArgumentParser(prog="python -m dtaostats",
                                description="dtaostats.json / dtaostats.csv for every finalized block")
    p.add_argument("--node", default=env("NODE_URL", "ws://127.0.0.1:9944"),
                   help="subtensor node, ws(s):// or http(s):// (NODE_URL)")
    p.add_argument("--out", default=env("OUT_DIR", "./data"), help="output folder (OUT_DIR)")
    p.add_argument("--horizons", default=env("HORIZON_DAYS", "1,7,28"),
                   help="forecast horizons in days (HORIZON_DAYS)")
    p.add_argument("--step", default=env("FORECAST_STEP", "1"),
                   help="blocks per forecast step, 1 = every block (FORECAST_STEP)")
    p.add_argument("--root-sell", default=env("ROOT_SELL", "1.0"),
                   help="share of root's dividend alpha sold when paid, 0..1 (ROOT_SELL)")
    p.add_argument("--workers", default=env("WORKERS", "2"),
                   help="forecast processes, 1 or 2 (WORKERS)")
    p.add_argument("--keep", default=env("KEEP_BLOCKS", "0"),
                   help="also keep the JSON of the newest N blocks in blocks/ (KEEP_BLOCKS)")
    p.add_argument("--poll", default=env("POLL_SECONDS", "2"), help="head poll interval (POLL_SECONDS)")
    p.add_argument("--catch-up", default=env("CATCH_UP_BLOCKS", "20"),
                   help="write every missed block up to this many behind, else jump (CATCH_UP_BLOCKS)")
    p.add_argument("--alpha-out", default=env("ALPHA_OUT", "chain"),
                   help="'chain' (SubnetAlphaOut) or 'site' (dtaostats.io's +17473 patch) (ALPHA_OUT)")
    p.add_argument("--no-forecast", action="store_true", help="skip the price forecast")
    p.add_argument("--log-level", default=env("LOG_LEVEL", "INFO"))
    g = p.add_mutually_exclusive_group()
    g.add_argument("--once", action="store_true", help="write the finalized head, then exit")
    g.add_argument("--block", type=int, help="write block N (archive node for old blocks), then exit")
    g.add_argument("--check", nargs="*", type=int, metavar="BLOCK",
                   help="replay blocks from their parent's state and compare with the chain "
                        "(default: the finalized head)")
    g.add_argument("--compare", nargs="?", const="https://dtaostats.io/", metavar="URL_OR_DIR",
                   help="compare with dtaostats.io's files at their own block (needs an archive "
                        "node for that block, and the site or a folder with its two files)")
    g.add_argument("--record", type=int, metavar="BLOCK",
                   help="save the snapshots of BLOCK-1 and BLOCK as test fixtures in --out")
    return p


# -- forecast -----------------------------------------------------------------------------
def _forecast_job(snap_json: dict, horizons_blocks: list[int], step: int, root_sell: float,
                  miner_sell: bool) -> dict:
    snap = chain.snapshot_from_json(snap_json)
    t = time.time()
    res = forecast.run(snap, horizons_blocks, step=step, root_sell=root_sell, miner_sell=miner_sell)
    res["run_s"] = time.time() - t
    res["prices"] = {str(h): {str(n): p for n, p in ps.items()} for h, ps in res["prices"].items()}
    return res


def _decode_run(res: dict) -> dict:
    res = dict(res)
    res["prices"] = {int(h): {int(n): p for n, p in ps.items()} for h, ps in res["prices"].items()}
    return res


def make_forecast(snap: dict, settings: Settings, runs: tuple[dict, dict]) -> dict:
    hb = settings.horizon_blocks()
    main, est = (_decode_run(r) for r in runs)
    return {
        "from_block": snap["block"],
        "drop": metrics.drops_from_run(main, hb),
        "est_drop": metrics.drops_from_run(est, hb),
        "run_s": max(main["run_s"], est["run_s"]),
        "root_sold_tao": main["root_sold_tao"],
        "miner_sold_tao": est["miner_sold_tao"],
    }


def forecast_now(snap: dict, settings: Settings) -> dict:
    hb = list(settings.horizon_blocks().values())
    snap_json = chain.snapshot_to_json(snap)
    a = _forecast_job(snap_json, hb, settings.step, settings.root_sell, False)
    b = _forecast_job(snap_json, hb, settings.step, settings.root_sell, True)
    return make_forecast(snap, settings, (a, b))


# -- one block ---------------------------------------------------------------------------
def render(snap: dict, settings: Settings, fc: dict | None, rpc_usage: dict, read_s: float,
           spec: int | None) -> tuple[str, str, dict]:
    t0 = time.time()
    res = metrics.subnet_rows(snap, settings.alpha_out)
    rows = res["rows"]
    metrics.add_forecast(rows, fc, settings.horizons)
    meta = {
        "version": __version__,
        "block_hash": snap["hash"],
        "block_time": snap["globals"]["now_ms"] / 1000.0,
        "spec_version": spec,
        "settings": settings.as_dict(),
        "forecast": None if fc is None else {
            "from_block": fc["from_block"], "age_blocks": snap["block"] - fc["from_block"],
            "horizon_days": settings.horizons, "run_s": round(fc["run_s"], 2),
            "root_sold_tao": fc["root_sold_tao"], "miner_sold_tao": fc["miner_sold_tao"],
        },
        "rpc": rpc_usage,
        "read_s": round(read_s, 3),
        "compute_s": round(time.time() - t0, 3),
    }
    totals = res["totals"]
    js = output.build_json(snap["block"], time.time(), rows, meta, totals)
    cs = output.build_csv(rows, settings.horizons)
    return js, cs, meta


def write_block(settings: Settings, snap: dict, js: str, cs: str) -> None:
    out = settings.out
    output.atomic_write(os.path.join(out, "dtaostats.json"), js)
    output.atomic_write(os.path.join(out, "dtaostats.csv"), cs)
    if settings.keep:
        bdir = os.path.join(out, "blocks")
        output.atomic_write(os.path.join(bdir, f"{snap['block']}.json"), js)
        old = snap["block"] - settings.keep
        p = os.path.join(bdir, f"{old}.json")
        if os.path.exists(p):
            os.unlink(p)


def _save_forecast(settings: Settings, fc: dict) -> None:
    data = {"from_block": fc["from_block"], "run_s": fc["run_s"], "root_sold_tao": fc["root_sold_tao"],
            "miner_sold_tao": fc["miner_sold_tao"], "settings": settings.as_dict(),
            "drop": {str(d): {str(n): v for n, v in m.items()} for d, m in fc["drop"].items()},
            "est_drop": {str(d): {str(n): v for n, v in m.items()} for d, m in fc["est_drop"].items()}}
    output.atomic_write(os.path.join(settings.out, "state", "forecast.json"), json.dumps(data))


def _load_forecast(settings: Settings) -> dict | None:
    p = os.path.join(settings.out, "state", "forecast.json")
    try:
        with open(p) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    s = settings.as_dict()
    keep = ("horizon_days", "forecast_step", "root_sell")
    if any(data.get("settings", {}).get(k) != s[k] for k in keep):
        return None
    conv = lambda m: {int(d): {int(n): v for n, v in x.items()} for d, x in m.items()}  # noqa: E731
    return {"from_block": data["from_block"], "run_s": data["run_s"], "root_sold_tao": data["root_sold_tao"],
            "miner_sold_tao": data["miner_sold_tao"], "drop": conv(data["drop"]), "est_drop": conv(data["est_drop"])}


class Loop:
    def __init__(self, settings: Settings):
        self.s = settings
        self.rpc = Rpc(settings.node)
        self.netuids: list[int] | None = None
        self.netuids_count = None
        self.pairs: list | None = None
        self.last_written: int | None = None
        self.fc = _load_forecast(settings)
        self.pool = None
        self.pending: tuple | None = None
        self.stop = False
        self.spec = None

    def _snapshot(self, number: int, block_hash: str) -> dict:
        snap = chain.fetch_snapshot(self.rpc, block_hash, self.netuids or [], self.pairs)
        if (self.netuids is None or snap["globals"]["total_networks"] != self.netuids_count
                or number % 100 == 0):
            # first run, a changed subnet count, or every 100 blocks (a dissolve and a new
            # registration in one block keep the count): list the netuids again here
            self.netuids = chain.list_netuids(self.rpc, block_hash)
            self.netuids_count = snap["globals"]["total_networks"]
            snap = chain.fetch_snapshot(self.rpc, block_hash, self.netuids, self.pairs)
        self.pairs = chain.gamma_pairs(snap)
        if snap["block"] != number:
            raise RpcError(f"node returned block {snap['block']} for {number}")
        return snap

    def _start_forecast(self, snap: dict) -> None:
        if not self.s.forecast or self.pending is not None:
            return
        if self.pool is None:
            ctx = mp.get_context("spawn")
            self.pool = cf.ProcessPoolExecutor(max_workers=self.s.workers, mp_context=ctx)
        hb = list(self.s.horizon_blocks().values())
        sj = chain.snapshot_to_json(snap)
        futs = (self.pool.submit(_forecast_job, sj, hb, self.s.step, self.s.root_sell, False),
                self.pool.submit(_forecast_job, sj, hb, self.s.step, self.s.root_sell, True))
        self.pending = (snap, futs, time.time())
        log.info("forecast start from=%d horizons=%s step=%d root_sell=%g", snap["block"],
                 ",".join(map(str, self.s.horizons)), self.s.step, self.s.root_sell)

    def _collect_forecast(self) -> None:
        if self.pending is None:
            return
        snap, futs, t0 = self.pending
        if not all(f.done() for f in futs):
            return
        self.pending = None
        try:
            self.fc = make_forecast(snap, self.s, tuple(f.result() for f in futs))
            _save_forecast(self.s, self.fc)
            log.info("forecast done from=%d run_s=%.1f wall_s=%.1f root_sold_tao=%.1f miner_sold_tao=%.1f",
                     snap["block"], self.fc["run_s"], time.time() - t0, self.fc["root_sold_tao"],
                     self.fc["miner_sold_tao"])
        except Exception:  # a failed forecast leaves the last good one in place
            log.exception("forecast failed")

    def process(self, number: int, block_hash: str) -> None:
        u0 = self.rpc.usage()
        t0 = time.time()
        snap = self._snapshot(number, block_hash)
        if self.spec is None or number % 100 == 0:
            self.spec = chain.runtime_version(self.rpc, block_hash)
            if self.spec != 498:
                log.warning("runtime spec %s: this model follows spec 498", self.spec)
        read_s = time.time() - t0
        u1 = self.rpc.usage()
        usage = {k: u1[k] - u0[k] for k in u1}
        self._collect_forecast()
        js, cs, meta = render(snap, self.s, self.fc, usage, read_s, self.spec)
        write_block(self.s, snap, js, cs)
        self.last_written = number
        fc = meta["forecast"]
        log.info("block=%d subnets=%d read_s=%.2f compute_s=%.2f requests=%d kb=%d forecast_from=%s dereg=%s",
                 number, len(snap["subnets"]) - 1, read_s, meta["compute_s"], usage["requests"],
                 usage["bytes"] // 1024, fc["from_block"] if fc else "-",
                 json.loads(js)["totals"]["dereg_next"])
        self._start_forecast(snap)

    def run(self) -> None:
        log.info("dtaostats %s node=%s out=%s horizons=%s step=%d root_sell=%g workers=%d",
                 __version__, mask_url(self.s.node), self.s.out, ",".join(map(str, self.s.horizons)),
                 self.s.step, self.s.root_sell, self.s.workers)
        backoff = 1.0
        while not self.stop:
            try:
                head, head_hash = chain.finalized_block(self.rpc)
                if self.last_written is not None and head <= self.last_written:
                    self._collect_forecast()
                    time.sleep(self.s.poll)
                    continue
                todo = [head]
                if self.last_written is not None and head - self.last_written <= self.s.catch_up + 1:
                    todo = list(range(self.last_written + 1, head + 1))
                elif self.last_written is not None:
                    log.warning("%d blocks behind: jumping to %d", head - self.last_written, head)
                for n in todo:
                    h = head_hash if n == head else chain.block_hash(self.rpc, n)
                    self.process(n, h)
                backoff = 1.0
            except RpcError as e:
                log.error("node: %s (retry in %.0f s)", e, backoff)
                self.rpc.close()
                time.sleep(backoff)
                backoff = min(backoff * 2, 60.0)
            except Exception:
                log.exception("block failed; the last files stay")
                time.sleep(self.s.poll)
        if self.pool is not None:
            self.pool.shutdown(cancel_futures=True)


def _read_site(src: str, name: str) -> str:
    if src.startswith(("http://", "https://")):
        import urllib.request
        with urllib.request.urlopen(src.rstrip("/") + "/" + name, timeout=60) as r:
            return r.read().decode()
    with open(os.path.join(src, name)) as f:
        return f.read()


def run_compare(src: str, settings: Settings) -> int:
    from . import compare
    site_csv = _read_site(src, "dtaostats.csv")
    site_json = _read_site(src, "dtaostats.json")
    block = json.loads(site_json)["block"]
    rpc = Rpc(settings.node)
    snap = chain.fetch_snapshot(rpc, chain.block_hash(rpc, block))
    for mode in ("site", "chain"):
        rep = compare.compare_rows(snap, site_csv, site_json, mode)
        print(f"== ALPHA_OUT={mode}")
        print(compare.format_report(rep))
    ours = output.csv_header(settings.horizons)
    site_head = next(iter(site_csv.splitlines())).split(",")
    print(f"CSV header: ours starts with the site's {len(site_head)} columns in order: "
          f"{ours[:len(site_head)] == site_head}")
    return 0


def drop_root(out_dir: str) -> None:
    """In the container the process starts as root only to take the data folder's owner:
    it then runs as that user (or as nobody if the folder belongs to root)."""
    if os.environ.get("DTAOSTATS_DROP_ROOT") != "1" or not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    os.makedirs(out_dir, exist_ok=True)
    st = os.stat(out_dir)
    uid, gid = st.st_uid, st.st_gid
    if uid == 0:
        uid = gid = 65534
        os.chown(out_dir, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)


def main(argv=None) -> int:
    ns = parser().parse_args(argv)
    drop_root(ns.out)
    logging.basicConfig(level=ns.log_level.upper(), stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")
    logging.Formatter.converter = time.gmtime
    if ns.check is not None:
        rpc = Rpc(ns.node)
        blocks = ns.check or [chain.finalized_block(rpc)[0]]
        results = verify.check_blocks(rpc, blocks)
        bad = sum(r["mismatches"] for r in results)
        print(f"checked {len(results)} block(s): "
              f"{sum(r['values_checked'] for r in results)} values, {bad} mismatches")
        return 0 if bad == 0 else 1
    settings = Settings(ns)
    if ns.compare is not None:
        return run_compare(ns.compare, settings)
    if ns.record is not None:
        rpc = Rpc(settings.node)
        for b in (ns.record - 1, ns.record):
            snap = chain.fetch_snapshot(rpc, chain.block_hash(rpc, b))
            output.atomic_write(os.path.join(settings.out, f"snapshot_{b}.json"),
                                json.dumps(chain.snapshot_to_json(snap)))
            print(f"saved {settings.out}/snapshot_{b}.json")
        return 0
    if ns.once or ns.block is not None:
        rpc = Rpc(settings.node)
        if ns.block is not None:
            number, h = ns.block, chain.block_hash(rpc, ns.block)
        else:
            number, h = chain.finalized_block(rpc)
        t0 = time.time()
        snap = chain.fetch_snapshot(rpc, h)
        read_s = time.time() - t0
        spec = chain.runtime_version(rpc, h)
        fc = forecast_now(snap, settings) if settings.forecast else None
        js, cs, meta = render(snap, settings, fc, rpc.usage(), read_s, spec)
        write_block(settings, snap, js, cs)
        log.info("block=%d written to %s (read_s=%.2f forecast_s=%s)", number, settings.out, read_s,
                 f"{fc['run_s']:.1f}" if fc else "-")
        return 0
    loop = Loop(settings)

    def _stop(*_):
        loop.stop = True
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    loop.run()
    return 0
