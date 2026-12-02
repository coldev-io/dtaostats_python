"""Runs: once (--once), or one every RUN_EVERY_BLOCKS finalized blocks, on one paced client."""

import argparse
import logging
import os
import time
from dataclasses import dataclass

from . import reads, selfcheck, writer
from .rpc import Client, RateLimited

NODE_SCHEMES = ("http", "https")  # NODE_URL has no default in the code (R-NET); see node_url
BLOCK_SECONDS = 12
MIN_EVERY_BLOCKS = 10  # the r3 cadence; a run's ~13 requests take 26 s of pacing, far inside 120 s
RATE_LIMIT_PAUSE = 3600
RUN_KEYS = ("calls", "requests", "bytes_up", "bytes_down", "http_seconds")

log = logging.getLogger("dtaostats")


@dataclass
class State:
    """What a run hands to the next one."""

    block_hash: str | None = None
    netuids: tuple = ()
    spec_version: int = reads.SPEC_VERSION


class Stages:
    """One INFO line per finished stage of a run, with its elapsed seconds on the client's clock
    (r3 section 8, C2091 A31 / A43: at most 10 INFO lines a run). Today a run has 6 stages: head, read
    (POSTs 2 and 3), decode, selfcheck, terms (the chain functions for H+1's hook terms), write; then the
    summary line. step and sim are not built yet."""

    def __init__(self, clock):
        self.clock = clock
        self.mark = clock()

    def done(self, name):
        now = self.clock()
        log.info("stage=%s s=%.3f", name, now - self.mark)
        self.mark = now


def run(client, state, out_dir, netuid=None, now=time.time):
    """One run at the finalized head; skipped when the head has not moved since the last run.

    The client is the process's one client, so its pacing window carries over from the last run;
    this run's counters are the difference of the client's totals.
    """
    before = client.counters()
    started = client.clock()
    stages = Stages(client.clock)
    head = client.call("chain_getFinalizedHead")
    stages.done("head")
    if head == state.block_hash:
        log.warning("skipped run: the finalized head %s has not moved", head)
        return
    answers = reads.fetch(client, head, state.netuids, netuid)
    stages.done("read")
    spec = answers.runtime_version["specVersion"]
    if spec != state.spec_version:
        log.warning("spec change %d -> %d", state.spec_version, spec)
        state.spec_version = spec
    snap = reads.snapshot(answers)
    stages.done("decode")
    checked, mismatches = selfcheck.check(snap)
    if mismatches:
        log.warning("selfcheck failed: %s", "; ".join(mismatches))
    check = {"netuid": checked, "ok": not mismatches, "mismatches": len(mismatches)}
    stages.done("selfcheck")
    terms = writer.emission_terms(snap)
    stages.done("terms")
    after = client.counters()
    counters = {key: after[key] - before[key] for key in RUN_KEYS}
    counters["http_seconds"] = round(counters["http_seconds"], 3)
    counters["wall_seconds"] = round(client.clock() - started, 3)
    path, subnets = writer.write(out_dir, snap, {**counters, "selfcheck": check}, now(), terms)
    stages.done("write")
    log.info(
        "block=%d spec=%d posts=%d reqs=%d kb=%d s=%.1f sim_s=0.0 step=1 subnets=%d selfcheck=%s out=%s",
        snap.block, spec, counters["calls"], counters["requests"],
        round((counters["bytes_up"] + counters["bytes_down"]) / 1000),
        counters["wall_seconds"], subnets, "ok" if check["ok"] else "fail", path,
    )
    state.block_hash = head
    state.netuids = answers.netuids


def loop(client, out_dir, every_blocks, netuid=None):
    """Runs forever on the one client; waits use the client's clock and sleep."""
    state = State()
    while True:
        started = client.clock()
        try:
            run(client, state, out_dir, netuid)
        except RateLimited as error:
            log.error("%s; no reads for %d s", error, RATE_LIMIT_PAUSE)
            client.sleep(RATE_LIMIT_PAUSE)
            continue
        except Exception:
            log.exception("run failed; the last good files stay")
        client.sleep(max(0.0, started + every_blocks * BLOCK_SECONDS - client.clock()))


def node_url(value):
    """NODE_URL as given when it names an http or https node, else None (unset, empty, blank, other schemes).

    The code has no default (R-NET): a run reaches only the node its environment names, so no test or run can
    reach one by accident. The one deploy default is the NODE_URL line of docker-compose.yml."""
    scheme, sep, rest = (value or "").partition("://")
    return value if scheme in NODE_SCHEMES and sep and rest and value.split() == [value] else None


def _setup_logging(level):
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%SZ")
    formatter.converter = time.gmtime
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    logging.basicConfig(level=level.upper(), handlers=[handler])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m dtaostats")
    parser.add_argument("--once", action="store_true", help="run once, write the files and exit")
    parser.add_argument("--selfcheck-netuid", type=int, metavar="N",
                        help="run the per-subnet self-checks on subnet N (default: the rotation)")
    args = parser.parse_args(argv)
    every = os.environ.get("RUN_EVERY_BLOCKS", str(MIN_EVERY_BLOCKS))
    if not every.isdigit() or int(every) < MIN_EVERY_BLOCKS:
        parser.error(f"RUN_EVERY_BLOCKS must be a whole number of at least {MIN_EVERY_BLOCKS}, not {every!r}")
    url = node_url(os.environ.get("NODE_URL"))
    if url is None:  # the value is not echoed: a node URL may carry a key
        schemes = " or ".join(f"{scheme}://" for scheme in NODE_SCHEMES)
        parser.error(f"NODE_URL must name a subtensor node, {schemes}; the program has no default")
    _setup_logging(os.environ.get("LOG_LEVEL", "INFO"))
    client = Client(url)  # the one client of this process
    out_dir = os.environ.get("OUT_DIR", "/data")
    if args.once:
        try:
            run(client, State(), out_dir, args.selfcheck_netuid)
        except Exception:
            log.exception("run failed")
            return 1
        return 0
    loop(client, out_dir, int(every), args.selfcheck_netuid)
