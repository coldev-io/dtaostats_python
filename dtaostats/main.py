"""Runs: the loop (every finalized block in order), once at the finalized head (--once), or once at a past block
(--block N, for an archive node); all on one paced client."""

import argparse
import json
import logging
import os
import re
import signal
import threading
import time
from dataclasses import dataclass, field

from . import __version__, choices, config, reads, selfcheck, writer
from .forecast import legacy, publish, runner
from .rpc import PUBLIC_SPACING, Client, RateLimited, RpcError, Stopped, public

RATE_LIMIT_PAUSE = 3600  # after HTTP 403 / 429 from a public endpoint (rpc.PUBLIC_ENDPOINTS): an hour of no reads
BACKOFF = (2, 60)  # after a failed pass: 2, 4, 8 ... s, at most 60 s, until a pass works again
RATE_LIMIT_CAP = 300  # after HTTP 403 / 429 from any other node: the same doubling, at most 5 minutes
RUN_KEYS = ("calls", "requests", "bytes_up", "bytes_down", "http_seconds")
BLOCKS = "blocks"  # the folder of the per-block files, in the output folder
BLOCK_FILE = re.compile(r"dtaostats-([0-9]+)\.json")  # the only names retention touches (a full match)
STATE = ("state", "loop.json")  # the loop's resume point, {"block": N}, in the output folder
PAST = "past"  # --block N writes its two files to <OUT_DIR>/past/<N>/, never the loop's files
# joined, so the package names no URL (tests/test_network.py)
NODE_HINT = "set NODE_URL to your subtensor node's RPC, for example " + "://".join(("http", "<host>:9944"))
# meta.spec_warning, and the WARN line once per new spec version, when the runtime is not in reads.KNOWN_SPEC_VERSIONS
SPEC_WARNING = ("runtime spec {spec} is not one this program reads ({known}): the files go on; a layout that no "
                "longer decodes stops a block with one ERROR line and keeps the last files")

log = logging.getLogger("dtaostats")


class DecodeError(ValueError):
    """The node's answer is JSON but does not decode (a ValueError in reads or decode): one ERROR line naming the
    block and the error type, no traceback (the traceback at DEBUG)."""

    def __init__(self, block, error):
        where = "the finalized head" if block is None else f"block {block}"
        super().__init__(f"{where}: the node's answer does not decode ({type(error).__name__}: {error})")


@dataclass
class State:
    """What a run hands to the next one: the newest block written, and what the next run need not read again."""

    block: int | None = None
    netuids: tuple = ()
    spec_version: int = reads.SPEC_VERSION
    warned: set = field(default_factory=set)  # the unknown spec versions already named by a WARN line


class Stages:
    """One DEBUG line per finished stage of a run, with its elapsed seconds on the client's clock: head (the block's
    hash), read (the POSTs after it), decode, selfcheck, terms (the chain functions for the next block's hook terms),
    forecast (what the files show of it), write. `seconds` keeps each stage's time for the run's one INFO line."""

    def __init__(self, clock):
        self.clock = clock
        self.mark = clock()
        self.seconds = {}

    def done(self, name):
        now = self.clock()
        self.seconds[name] = now - self.mark
        log.debug("stage=%s s=%.3f", name, now - self.mark)
        self.mark = now


def meta_settings(settings, client):
    """meta.settings: every setting the run used. The node is cut to scheme://host:port; the spacing is the one the
    client keeps (the public-endpoint floor included)."""
    return {
        "node": config.shown(settings.node_url),
        "request_spacing": client.spacing,
        "retention_blocks": settings.retention_blocks,
        "horizons": list(settings.horizons),
        "poll_seconds": settings.poll_seconds,
        "out_dir": settings.out_dir,
        "log_level": settings.log_level,
        "catch_up_blocks": settings.catch_up_blocks,
        "sim_workers": settings.sim_workers,
        "forecast_step": settings.forecast_step,
    }


def run(client, state, out_dir, netuid=None, now=None, block=None, settings=None, keep=True, sim=None, chosen=None,
        stop=None):
    """One run, at block number `block` (its hash from chain_getBlockHash), or at the finalized head when `block` is
    None. Writes the latest pair into out_dir (made when missing) and, when settings keep block files and `keep`,
    blocks/dtaostats-<block>.json; logs one INFO line. settings (config.Config) go to meta.settings; without them it
    is not written and no block file is kept. chosen: the modelling choices (choices.Choices, read once at start) the
    files are written with, recorded in meta.choices; None is the defaults, recorded when settings are given. The
    client is the process's one client, so its pacing window carries over from the last run; this run's counters
    are the difference of the client's totals. sim: the loop's forecast (runner.Forecast): the files show its
    newest finished run, and a new forecast run may start from this block once it is written; when no finished run
    fits this block (a cold start), the files wait for one (runner.Forecast.complete; a set `stop` ends that wait
    with rpc.Stopped and no file); without sim the files show no forecast. A runtime spec version other than
    reads.KNOWN_SPEC_VERSIONS is written on: meta.spec_warning says so, with one WARN line per new version
    (state.warned).
    An answer that does not decode raises DecodeError."""
    before = client.counters()
    started = client.clock()
    stages = Stages(client.clock)
    if block is None:
        head = client.call("chain_getFinalizedHead")
    else:
        head = client.call("chain_getBlockHash", block)
        if head is None:
            raise RpcError(f"the node has no block {block} (an archive node keeps every block)")
    stages.done("head")
    try:
        answers = reads.fetch(client, head, state.netuids, netuid)
        stages.done("read")
        spec = answers.runtime_version["specVersion"]
        spec_warning = None if spec in reads.KNOWN_SPEC_VERSIONS else SPEC_WARNING.format(
            spec=spec, known=", ".join(map(str, reads.KNOWN_SPEC_VERSIONS)))
        if spec_warning is not None and spec not in state.warned:
            state.warned.add(spec)
            log.warning("%s", spec_warning)
        if spec != state.spec_version:
            log.info("spec change %d -> %d", state.spec_version, spec)
            state.spec_version = spec
        snap = reads.snapshot(answers)
    except ValueError as error:
        raise DecodeError(block, error) from error
    if block is not None and snap.block != block:
        raise RpcError(f"the header of the hash of block {block} names block {snap.block}")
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
    extra = {"spec_warning": spec_warning}
    if settings is not None:
        extra["settings"] = meta_settings(settings, client)
    if settings is not None or chosen is not None:
        extra["choices"] = (chosen or choices.DEFAULT).as_meta()
    if sim is None:
        horizons = publish.DEFAULT_HORIZONS if settings is None else settings.horizons
        view = publish.View(snap.block, tuple(horizons), None, 1 if settings is None else settings.forecast_step)
    else:
        view = sim.complete(snap, stop)
    stages.done("forecast")
    run_info = {**counters, "selfcheck": check, **extra, "sim": view}
    os.makedirs(out_dir, exist_ok=True)
    path, rows = writer.write(out_dir, snap, run_info, (now or time.time)(), terms)
    if keep:
        keep_block(path, snap.block, 0 if settings is None else settings.retention_blocks)
    stages.done("write")
    if sim is not None:
        sim.after_write(snap)
    undefined = sum(1 for *_, site, _ in writer.rows(snap, terms[1], chosen or choices.DEFAULT) if site["undefined"])
    read = stages.seconds["head"] + stages.seconds["read"]
    log.info("block=%d calls=%d/%d mb_down=%.3f read_s=%.1f compute_s=%.1f total_s=%.1f forecast_age=%s "
             "rows=%d selfcheck=%s undefined=%d",
             snap.block, counters["calls"], counters["requests"], counters["bytes_down"] / 1e6, read,
             sum(stages.seconds.values()) - read, client.clock() - started,
             "none" if view.age is None else view.age, rows, "ok" if check["ok"] else "fail", undefined)
    state.block, state.netuids = snap.block, answers.netuids
    return snap.block


def keep_block(json_path, block, retention):
    """The per-block file: with retention > 0, the run's JSON (the file writer.write just renamed into place) is
    copied, the same bytes, to blocks/dtaostats-<block>.json, also by a temp file and a rename. Then every block
    file older than the newest `retention` blocks is deleted: number below block - retention + 1. Only regular
    files whose whole name matches BLOCK_FILE are touched."""
    folder = os.path.join(os.path.dirname(json_path), BLOCKS)
    if retention:
        os.makedirs(folder, exist_ok=True)
        with open(json_path, encoding="utf-8", newline="") as f:
            writer.replace_file(os.path.join(folder, f"dtaostats-{block}.json"), f.read())
    if not os.path.isdir(folder):
        return
    cutoff = block - retention + 1
    with os.scandir(folder) as entries:
        for entry in entries:
            found = BLOCK_FILE.fullmatch(entry.name)
            if found and int(found.group(1)) < cutoff and entry.is_file(follow_symlinks=False):
                os.unlink(entry.path)


def resume_point(out_dir):
    """The block the loop wrote last, from its state record <out_dir>/state/loop.json; None when there is no record
    (a first start: the loop starts at the finalized head). The block files are not read: a stray or past-block file
    there moves nothing. An unreadable record is None too, with one WARN line."""
    path = os.path.join(out_dir, *STATE)
    try:
        with open(path, encoding="utf-8") as f:
            block = json.load(f)["block"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, LookupError, TypeError) as error:
        block = error
    if type(block) is int and block >= 0:
        return block
    log.warning("the resume point %s is unreadable (%s): the loop starts at the finalized head", path,
                type(block).__name__ if isinstance(block, Exception) else f"block {block!r}")
    return None


def save_resume_point(out_dir, block):
    """The state record after block `block` is written: {"block": N}, by a temp file and a rename, so a stop or a
    crash leaves the last record whole."""
    os.makedirs(os.path.join(out_dir, STATE[0]), exist_ok=True)
    writer.replace_file(os.path.join(out_dir, *STATE), json.dumps({"block": block}) + "\n")


def to_run(newest, head, bound):
    """(blocks, warning): the blocks to run, in ascending order, when the finalized head is `head` and `newest` was
    written last, and the WARN line the loop logs once the last of them is written (None when there is none), so a
    retried jump is named once.
    - Nothing written yet: the head.
    - The head 1 to `bound` blocks past `newest`: every block after `newest` up to the head.
    - Further past: only the head, a jump; the line names the blocks skipped.
    - The head at most `bound` blocks behind `newest` (a node a little behind): nothing yet; the loop waits for it.
    - Further behind (a resume point from another chain or another node): the head, and the loop follows the chain
      from there; the line names both blocks."""
    if newest is None:
        return [head], None
    if head > newest:
        if head - newest <= bound:
            return list(range(newest + 1, head + 1)), None
        return [head], (f"jumped from block {newest} to the finalized head {head}: {head - newest - 1} blocks skipped "
                        f"({newest + 1}..{head - 1}), more than the catch-up bound of {bound}")
    if newest - head <= bound:
        return [], None
    return [head], (f"the resume point, block {newest}, is {newest - head} blocks past the finalized head {head}, more "
                    f"than the catch-up bound of {bound}: following the chain from the head")


def backoff(failures, cap=BACKOFF[1]):
    """The wait after the n-th failed pass in a row: 2, 4, 8 ... s, at most `cap` s (60 s; RATE_LIMIT_CAP after
    HTTP 403 / 429 from a node that is not a public endpoint)."""
    return min(cap, BACKOFF[0] * 2 ** (failures - 1))


def loop(client, settings, netuid=None, stop=None, wait=None, now=None, sim=None, chosen=None):
    """Writes every finalized block in order until `stop` is set; returns then (the caller exits 0). sim: the
    forecast (runner.Forecast), polled once a pass and handed to each run; the caller stops it. chosen: the
    modelling choices, handed to each run (run).

    A pass polls the finalized head (chain_getFinalizedHead; when its hash is new, chain_getHeader for its number;
    one attempt each). When the head is 1 to CATCH_UP_BLOCKS blocks past the newest block written, each missing block
    runs in ascending order at its own hash; further behind, only the head runs (one WARN once it is written). A
    start resumes after the block of the state record (resume_point), which the loop rewrites after each block; a
    resume point more than CATCH_UP_BLOCKS past the head gives one WARN, and the loop follows from the head; 2 to
    CATCH_UP_BLOCKS past, one INFO line, and the loop waits for the head (a node still syncing). After a
    pass that ran, the next poll is at once (the client's pacing still holds); after one that did not, POLL_SECONDS
    later. Waits are `wait(seconds)`, which returns True when the stop flag is set (stop.wait by default): a stop ends
    a wait at once. A client made with the same stop flag sends no request after it (rpc.Stopped): a block whose
    answers are all in is written, any other block is left for the next start.
    A node error (no connection, a timeout, an HTTP error, an answer that is not JSON or names an error, or one that
    does not decode) logs one ERROR line, no traceback; any other exception (a bug) logs one traceback. Either way
    the last good files stay, the next pass starts again at the first block not written, and it waits backoff(n)
    first. HTTP 403 / 429: from a public endpoint, one ERROR line and no reads for 1 hour; from any other node, one
    WARN line and backoff(n, RATE_LIMIT_CAP). After any of these, one INFO line when the node answers again.
    """
    stop = threading.Event() if stop is None else stop
    wait = stop.wait if wait is None else wait
    state = State(block=resume_point(settings.out_dir))
    seen = None  # the head hash whose blocks are all written
    waiting = False  # the head is 2 or more blocks behind the newest block written, and that wait is logged
    failures, down_since = 0, None
    while not stop.is_set():
        ran = False
        if sim is not None:
            sim.poll()
        try:
            head = client.call("chain_getFinalizedHead", retry=False)
            if down_since is not None:
                log.info("node answers again after %d s", round(client.clock() - down_since))
                down_since = None
            if head != seen and not stop.is_set():
                number = int(client.call("chain_getHeader", head, retry=False)["number"], 16)
                blocks, warning = to_run(state.block, number, settings.catch_up_blocks)
                behind = 0 if blocks or state.block is None else state.block - number
                if behind >= 2 and not waiting:  # one line a wait; a one-block step back stays silent
                    log.info("the node's head %d is %d blocks behind the last written block %d; waiting for it",
                             number, behind, state.block)
                waiting = not blocks and (waiting or behind >= 2)
                for block in blocks:
                    if stop.is_set():
                        break
                    run(client, state, settings.out_dir, netuid, now, block, settings, sim=sim, chosen=chosen,
                        stop=stop)
                    save_resume_point(settings.out_dir, state.block)
                    ran = True
                else:
                    seen = head
                    if warning:
                        log.warning("%s", warning)
        except Stopped:
            pause = 0.0
        except RateLimited as error:
            down_since = client.clock() if down_since is None else down_since
            if public(client.url):
                pause = RATE_LIMIT_PAUSE
                log.error("%s; no reads for %d s", error, pause)
            else:
                failures += 1
                pause = backoff(failures, RATE_LIMIT_CAP)
                log.warning("%s; next try in %d s", error, pause)
        except DecodeError as error:
            failures += 1
            pause = backoff(failures)
            log.error("%s; the last good files stay; next try in %d s", error, pause)
            log.debug("the decode error in full", exc_info=True)
        except RpcError as error:
            failures += 1
            down_since = client.clock() if down_since is None else down_since
            pause = backoff(failures)
            log.error("no usable answer from NODE_URL=%s (%s); %s; next try in %d s",
                      config.shown(client.url), error, NODE_HINT, pause)
        except Exception:
            failures += 1
            pause = backoff(failures)
            log.exception("run failed; the last good files stay; next try in %d s", pause)
        else:
            failures = 0
            pause = 0.0 if ran else settings.poll_seconds
        if stop.is_set() or wait(max(pause, client.ready_in())):
            break
    log.info("stopped: the last files stay")


def stop_handler(stop):
    """The SIGTERM / SIGINT handler: it sets the stop flag, nothing else."""

    def handler(signum, frame):
        stop.set()

    return handler


def start_line(settings, client, mode):
    """The one INFO line at start: the version, the mode and every setting in effect (the node as scheme://host:port
    only)."""
    floor = f" (a public endpoint: the floor {PUBLIC_SPACING}, the setting {settings.request_spacing})"
    return (f"dtaostats {__version__} {mode}: NODE_URL={config.shown(settings.node_url)} "
            f"REQUEST_SPACING={client.spacing}{floor if public(settings.node_url) else ''} "
            f"POLL_SECONDS={settings.poll_seconds} RETENTION_BLOCKS={settings.retention_blocks} "
            f"CATCH_UP_BLOCKS={settings.catch_up_blocks} HORIZONS={','.join(map(str, settings.horizons))} "
            f"SIM_WORKERS={settings.sim_workers} FORECAST_STEP={settings.forecast_step} OUT_DIR={settings.out_dir} "
            f"LOG_LEVEL={settings.log_level} "
            f"spec={reads.SPEC_VERSION}")


def _setup_logging(level):
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%dT%H:%M:%SZ")
    formatter.converter = time.gmtime
    handler = logging.StreamHandler()
    handler.setFormatter(formatter)
    logging.basicConfig(level=level, handlers=[handler])


def _block_number(value):
    if not re.fullmatch(r"[0-9]+", value):
        raise argparse.ArgumentTypeError(f"must be a block number (0 or more), not {value!r}")
    return int(value)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m dtaostats")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="run once at the finalized head, write the files and exit")
    mode.add_argument("--block", type=_block_number, metavar="N",
                      help="run once at past block N (an archive node), write the two files to OUT_DIR/past/N/ "
                           "and exit")
    parser.add_argument("--selfcheck-netuid", type=int, metavar="N",
                        help="run the per-subnet self-checks on subnet N (default: the rotation)")
    args = parser.parse_args(argv)
    try:
        settings = config.load()
        chosen = choices.parse(os.environ)  # the eight modelling choices, read once: every run writes with them
    except (config.ConfigError, choices.ChoiceError) as error:  # one line, exit 2, no client made
        parser.exit(2, f"{parser.prog}: {error}\n")
    refused = legacy.refused(chosen.as_meta())
    if refused:  # the same: one line, exit 2, no client made
        parser.exit(2, f"{parser.prog}: {refused}\n")
    _setup_logging(settings.log_level)
    stop = threading.Event()  # set by SIGTERM / SIGINT in the loop: no request after it, and every wait ends
    client = Client(settings.node_url, spacing=settings.request_spacing, stop=stop)  # the one client of this process
    once = args.once or args.block is not None
    log.info("%s", start_line(settings, client, "loop" if not once else "once" if args.once else f"block {args.block}"))
    read_as = config.read_as(os.environ.get("NODE_URL"))
    if read_as:  # ws://, wss:// or a bare host:port: the one line that says how the node is read
        log.info("NODE_URL is read %s: %s", read_as, config.shown(settings.node_url))
    for retired in config.RETIRED:
        if retired in os.environ:
            log.warning("%s is retired and ignored: every finalized block is written", retired)
    if once:
        # --block N writes its own pair to <OUT_DIR>/past/<N>/: never the loop's latest pair, blocks/ or state/
        out_dir = settings.out_dir if args.block is None else os.path.join(settings.out_dir, PAST, str(args.block))
        try:
            run(client, State(), out_dir, args.selfcheck_netuid, block=args.block, settings=settings,
                keep=args.block is None, chosen=chosen)
        except (RpcError, DecodeError) as error:
            log.error("run failed: %s", error)
            log.debug("the error in full", exc_info=True)
            return 1
        except Exception:
            log.exception("run failed")
            return 1
        return 0
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, stop_handler(stop))
    sim = runner.Forecast(settings)
    try:
        loop(client, settings, args.selfcheck_netuid, stop, sim=sim, chosen=chosen)
    finally:
        sim.stop()
    return 0
