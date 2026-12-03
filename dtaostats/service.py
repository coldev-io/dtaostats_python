"""Follow the chain: a document for every block, as soon as it can be computed.

The loop asks the node for its head, reads the state of each new block in
one request, and hands the projection to a worker process so that the
next block is never missed while one is being computed. If every worker is
busy the newest block waits and replaces any older one still waiting:
fresh figures matter more than complete history.

The node may be down, restarting or behind the chain; the loop keeps
trying and says so once. A node that is catching up passes many heads a
second, and is read no more often than the chain makes blocks.
"""

from __future__ import annotations

import logging
import multiprocessing
import signal
import time
from dataclasses import dataclass
from multiprocessing.connection import Connection, wait

from . import __version__, output, report, verify
from .config import POLL_SECONDS, Config
from .rpc import NodeBusy, NodeClient, NodeUnavailable, RpcError, loggable
from .snapshot import Snapshot, fetch

log = logging.getLogger("dtaostats")

BLOCK_SECONDS = 12.0
FINALIZED_POLL_SECONDS = 2.0  # finality arrives in bursts, so there is nothing to time
BEHIND_SECONDS = 120.0  # a head older than this is not the chain's newest: the node is catching up
MAX_BACKOFF = 30.0


@dataclass
class Result:
    """What a worker sends back: the files' contents and a few numbers for the log."""

    block: int
    json_text: str
    csv_text: str | None
    seconds: float
    check: dict | None


@dataclass
class Job:
    block: int
    seen: float  # when the block was first seen, on the monotonic clock
    process: multiprocessing.Process
    conn: Connection


class Stop(Exception):
    """Raised by the SIGTERM handler to leave the loop."""


def compute(snap: Snapshot, parent: Snapshot | None, config: Config) -> Result:
    """Everything that is done for one block.

    With the parent block's state the model is first tested on this very
    block: what it predicts from the parent is compared with what the
    chain recorded.
    """
    check = verify.compare(parent, snap).summary() if parent is not None else None
    document = report.build(snap, config.horizons, config.scenarios, check)
    return Result(
        block=snap.block,
        json_text=output.to_json(document),
        csv_text=output.to_csv(document) if config.csv else None,
        seconds=document["meta"]["seconds"],
        check=check,
    )


def _work(conn: Connection, reader: Connection, snap: Snapshot, parent: Snapshot | None, config: Config) -> None:
    """Worker process entry: send back a Result, or the reason there is none."""
    reader.close()  # this process's copy of the parent's end; held open, it would hide that the parent is gone
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is for the parent to act on
    signal.signal(signal.SIGTERM, signal.SIG_DFL)  # not the parent's handler, inherited through fork
    try:
        try:
            result = compute(snap, parent, config)
        except Exception as error:  # noqa: BLE001 - whatever went wrong belongs in the parent's log
            result = f"{type(error).__name__}: {error}"
        conn.send(result)
    except OSError:
        pass  # the parent was killed: nobody is left to tell
    finally:
        conn.close()


class Service:
    def __init__(self, config: Config, client: NodeClient | None = None, writer: output.Writer | None = None):
        self.config = config
        # One immediate reconnect and no waiting in the client: outages and
        # a busy node are handled by the loop, which must not block.
        self.client = client or NodeClient(config.node_url, retries=1, wait_when_busy=False)
        self.writer = writer or output.Writer(config.out_dir, config.keep_blocks)
        self.jobs: list[Job] = []
        self.waiting: tuple[Snapshot, Snapshot | None, float] | None = None
        self.latest: Snapshot | None = None  # the newest block read
        self.next_poll = 0.0
        self.backoff = 1.0
        self.down_since: float | None = None
        self.warned_spec: int | None = None
        self.behind = False
        self.check_failing = False
        self.failing = False
        self.first_written = False
        self._reset_counters()

    def run(self) -> None:
        """Follow the chain until SIGTERM or Ctrl-C."""
        signal.signal(signal.SIGTERM, _stop)
        config = self.config
        log.info(
            "dtaostats-python %s: node %s (%s head), writing to %s, horizons %s, scenarios %s, %d worker(s)",
            __version__,
            loggable(config.node_url),
            config.head,
            self.writer.out_dir,
            " ".join(f"{label}={blocks}" for label, blocks in config.horizons.items()) or "none",
            " ".join(scenario.name for scenario in config.scenarios),
            config.workers,
        )
        try:
            while True:
                if time.monotonic() >= self.next_poll:
                    self._poll()
                self._start_waiting()
                self._collect(max(self.next_poll - time.monotonic(), 0.0))
        except (KeyboardInterrupt, Stop):
            log.info("stopping")
        finally:
            for job in self.jobs:
                job.process.terminate()
                job.process.join()
            self.client.close()

    # ------------------------------------------------------------------ the node

    def _poll(self) -> None:
        """Ask for the head; read the block if it is new."""
        finalized = self.config.head == "finalized"
        idle = FINALIZED_POLL_SECONDS if finalized else POLL_SECONDS
        try:
            head = self.client.head_hash(finalized=finalized)
            if self.latest is not None and head == self.latest.block_hash:
                self.next_poll = time.monotonic() + idle
                return
            seen = time.monotonic()
            snap = fetch(self.client, head, self.latest)
            parent = self._parent(snap)
        except (NodeUnavailable, RpcError) as error:
            self._node_trouble(error)
            return
        self._node_fine()
        self._note_runtime(snap)
        catching_up = self.behind
        self._note_age(snap)
        if self.waiting is not None:
            self.skipped += 1
            log.debug("block %d skipped: all workers were busy", self.waiting[0].block)
        unseen = snap.block - self.latest.block - 1 if self.latest is not None else 0
        if unseen > 0 and not (catching_up or self.behind):
            # After an outage, or with several blocks finalized at once. What a node passes while it
            # catches up is not counted: those were never the chain's newest blocks.
            self.skipped += unseen
            log.debug("blocks %d to %d skipped: they were never the head", self.latest.block + 1, snap.block - 1)
        self.waiting = (snap, parent, seen)
        self.latest = snap
        if self.behind:
            self.next_poll = seen + BLOCK_SECONDS - 1.0
        else:
            self.next_poll = seen + idle if finalized else _next_block_due(snap, seen)

    def _parent(self, snap: Snapshot) -> Snapshot | None:
        """The previous block's state: usually the block read last, otherwise fetched."""
        parent_hash = snap.values["ParentHash"]
        if self.latest is not None and self.latest.block_hash == parent_hash:
            return self.latest
        try:
            return fetch(self.client, parent_hash, snap)
        except (RpcError, NodeBusy):
            return None  # a node that has pruned that state, or rations it; the check is skipped for this block

    def _node_trouble(self, error: Exception) -> None:
        now = time.monotonic()
        busy = isinstance(error, NodeBusy)
        if self.down_since is None:
            self.down_since = now
            log.warning("node %s (%s); retrying until it answers", "busy" if busy else "not answering", error)
        self.next_poll = now + max(self.backoff, error.seconds if busy else 0.0)
        self.backoff = min(self.backoff * 2.0, MAX_BACKOFF)

    def _node_fine(self) -> None:
        if self.down_since is not None:
            log.info("node answering again after %.0f s", time.monotonic() - self.down_since)
        self.down_since = None
        self.backoff = 1.0

    def _note_age(self, snap: Snapshot) -> None:
        """Say when the node's head is not the chain's newest block, and when it is again."""
        age = time.time() - snap.values["Now"] / 1000.0
        behind = age > (BEHIND_SECONDS / 2.0 if self.behind else BEHIND_SECONDS)
        if behind and not self.behind:
            log.warning(
                "block %d is %.0f minutes old: the node is behind the chain, or this machine's clock is ahead; "
                "until its head is current, one block is read every %.0f s at most",
                snap.block,
                age / 60.0,
                BLOCK_SECONDS - 1.0,
            )
        elif self.behind and not behind:
            log.info("block %d: the node's head is current again", snap.block)
        self.behind = behind

    def _note_runtime(self, snap: Snapshot) -> None:
        spec = snap.values["LastRuntimeUpgrade"]
        if spec != report.CHECKED_SPEC and spec != self.warned_spec:
            self.warned_spec = spec
            log.warning(
                "runtime spec %d, the model was checked against %d; the per-block check tells whether it still holds",
                spec,
                report.CHECKED_SPEC,
            )

    # --------------------------------------------------------------- the workers

    def _start_waiting(self) -> None:
        if self.waiting is None or len(self.jobs) >= self.config.workers:
            return
        (snap, parent, seen), self.waiting = self.waiting, None
        receiver, sender = multiprocessing.Pipe(duplex=False)
        work = (sender, receiver, snap, parent, self.config)
        process = multiprocessing.Process(target=_work, args=work, daemon=True)
        process.start()
        sender.close()  # the worker holds the only sending end now, so its death shows as end of file
        self.jobs.append(Job(snap.block, seen, process, receiver))

    def _collect(self, timeout: float) -> None:
        """Wait up to `timeout` seconds for a worker to finish, and store what it sends."""
        if not self.jobs:
            time.sleep(timeout)
            return
        ready = wait([job.conn for job in self.jobs], timeout)
        for job in [job for job in self.jobs if job.conn in ready]:
            self.jobs.remove(job)
            try:
                result = job.conn.recv()
            except (EOFError, OSError):
                result = "the worker process died"
            job.conn.close()
            job.process.join()
            self._finish(job, result)

    def _finish(self, job: Job, result: Result | str) -> None:
        if isinstance(result, Result):
            try:
                self.writer.write(result.block, result.json_text, result.csv_text, order=job.seen)
            except OSError as error:
                result = f"cannot write to {self.writer.out_dir}: {error}"
        if isinstance(result, str):
            self.failed += 1
            # A full disk fails every block alike: said once, then counted in the summary.
            if self.failing:
                log.debug("block %d: no document: %s", job.block, result)
            else:
                log.error("block %d: no document: %s; said once until a document is written again", job.block, result)
            self.failing = True
        else:
            if self.failing:
                log.info("block %d: documents are written again", result.block)
                self.failing = False
            lag = time.monotonic() - job.seen
            self.written += 1
            self.compute_seconds += result.seconds
            self.lag_seconds += lag
            self.max_lag = max(self.max_lag, lag)
            self._note_check(result)
            if not self.first_written:
                self.first_written = True
                log.info(
                    "block %d written %.1f s after it appeared; a summary follows every %d blocks",
                    result.block,
                    lag,
                    self.config.log_every,
                )
        if self.written + self.failed + self.skipped >= self.config.log_every:
            self._summary(job.block)

    def _note_check(self, result: Result) -> None:
        """Say when the model stops agreeing with the chain, and when it agrees again."""
        check = result.check
        if check is None:
            return
        self.checked += 1
        if check["ok"]:
            if self.check_failing:
                log.info("block %d: the model agrees with the chain again", result.block)
            self.check_failing = False
            return
        self.check_failed += 1
        if not self.check_failing:
            self.check_failing = True
            log.warning(
                "block %d: the model disagrees with the chain on %s (largest difference %g); "
                "figures may be off, run `verify` for details",
                result.block,
                ", ".join(check["failed"]),
                check["max_diff"],
            )

    def _summary(self, block: int) -> None:
        written = max(self.written, 1)
        calls = self.client.calls - self.calls_before
        seen = self.written + self.failed + self.skipped
        check = "no check" if not self.checked else f"model check {self.checked - self.check_failed}/{self.checked} ok"
        log.info(
            "block %d: %d written, %d skipped, %d failed; compute %.1f s, lag %.1f s (max %.1f); "
            "%.1f node calls per block; %s",
            block,
            self.written,
            self.skipped,
            self.failed,
            self.compute_seconds / written,
            self.lag_seconds / written,
            self.max_lag,
            calls / seen,
            check,
        )
        self._reset_counters()

    def _reset_counters(self) -> None:
        self.written = self.skipped = self.failed = 0
        self.checked = self.check_failed = 0
        self.compute_seconds = self.lag_seconds = self.max_lag = 0.0
        self.calls_before = self.client.calls


def _next_block_due(snap: Snapshot, seen: float) -> float:
    """When to ask for the head again, on the monotonic clock.

    A block carries the time it was produced, and the next one follows
    twelve seconds later. Should this machine's clock be off, the time the
    block was seen bounds the wait instead.
    """
    by_chain_clock = seen + (snap.values["Now"] / 1000.0 + BLOCK_SECONDS - time.time())
    by_arrival = seen + BLOCK_SECONDS - 1.0
    return max(min(by_chain_clock, by_arrival), seen + POLL_SECONDS)


def _stop(signum, frame) -> None:
    raise Stop
